"""Parse TMDL (as returned by Fabric ``getDefinition`` or exported to disk) into a ModelCard.

Works on in-memory ``{path: text}`` so the online path never touches disk. Parsing is single-pass:
each file is read once (the original tool re-read every file 3+ times).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from overlap_detector.model import Column, Measure, ModelCard, Relationship, Role, norm_key

_USAGE_METRICS_RE = re.compile(r"usage\s*metrics|report\s*usage", re.IGNORECASE)

# One connector argument: a quoted literal, or a bare identifier (an M parameter, kept symbolically).
_ARG = r'(?:"([^"]+)"|(\w+))'
_TWO_ARG = {
    "sql": re.compile(rf"\bSql\.Database\(\s*{_ARG}\s*,\s*{_ARG}", re.IGNORECASE),
    "postgres": re.compile(rf"\bPostgreSQL\.Database\(\s*{_ARG}\s*,\s*{_ARG}", re.IGNORECASE),
    "mysql": re.compile(rf"\bMySQL\.Database\(\s*{_ARG}\s*,\s*{_ARG}", re.IGNORECASE),
    "snowflake": re.compile(rf"\bSnowflake\.Databases?\(\s*{_ARG}\s*,\s*{_ARG}", re.IGNORECASE),
    "databricks": re.compile(rf"\bDatabricks\.Catalogs\(\s*{_ARG}\s*,\s*{_ARG}", re.IGNORECASE),
}
_ONE_ARG = {
    "bigquery": re.compile(rf"\bGoogleBigQuery\.Database\(\s*{_ARG}?", re.IGNORECASE),
    "csv": re.compile(rf"\bCsv\.Document\(\s*File\.Contents\(\s*{_ARG}\s*\)", re.IGNORECASE),
    "parquet": re.compile(rf"\bParquet\.Document\(\s*File\.Contents\(\s*{_ARG}\s*\)", re.IGNORECASE),
}
# A shared parameter *name* ("Server") is not evidence of a shared server.
_GENERIC_PARAMS = {
    "server", "database", "host", "hostname", "warehouse", "instance", "catalog", "schema",
    "port", "endpoint", "source", "db", "path", "filepath", "file", "url", "connection", "conn",
}  # fmt: skip
_UPSTREAM_MODEL_RE = re.compile(
    r'AnalysisServices\.Database\(\s*"(?:pbiazure|powerbi)[^"]*"\s*,\s*"([^"]+)"', re.IGNORECASE
)
# String-aware M comment stripper: a "//" inside "https://..." is part of a string, not a comment.
_M_COMMENT_OR_STRING = re.compile(r'"(?:[^"]|"")*"|/\*.*?\*/|//[^\n]*', re.DOTALL)
_PARTITION_PROP_RE = re.compile(r"^\s*(mode|entityName|schemaName)\s*:\s*(.+?)\s*$")
_PROP_RE = re.compile(r"^(\w+)\s*:\s*(.*)$")
_COL_REF_RE = re.compile(r"^(?:'((?:[^']|'')+)'|([^.]+))\.(?:'((?:[^']|'')+)'|(.+))$")


def _indent(line: str) -> int:
    n = 0
    for ch in line:
        if ch != "\t":
            break
        n += 1
    return n


def _unquote(name: str) -> str:
    name = name.strip()
    if len(name) >= 2 and name[0] == "'" and name[-1] == "'":
        name = name[1:-1].replace("''", "'")
    return name.strip()


def _decl(rest: str) -> tuple[str, str | None]:
    """Split ``Name = expr`` / ``'Quoted = Name' = expr`` into (name, expression-or-None)."""
    rest = rest.strip()
    if rest.startswith("'"):
        i = 1
        while i < len(rest):
            if rest[i] == "'":
                if i + 1 < len(rest) and rest[i + 1] == "'":
                    i += 2
                    continue
                break
            i += 1
        name, tail = rest[1:i].replace("''", "'"), rest[i + 1 :].strip()
    else:
        k = rest.find("=")
        if k < 0:
            return rest.strip(), None
        name, tail = rest[:k].strip(), rest[k:]
    return name, (tail[1:].strip() if tail.startswith("=") else None)


def _read_expression(lines: list[str], i: int, indent: int, inline: str) -> tuple[str, int]:
    """Read a (possibly multi-line / fenced) expression; newlines are preserved for comment handling."""
    parts: list[str] = []
    if inline == "```":
        while i < len(lines) and lines[i].strip() != "```":
            parts.append(lines[i].strip())
            i += 1
        return "\n".join(parts), i + 1
    if inline:
        parts.append(inline)
    while i < len(lines):
        cur = lines[i]
        if cur.strip() == "" or cur.strip() == "```":
            i += 1
            continue
        if _indent(cur) <= indent + 1:  # a child property or the next sibling
            break
        parts.append(cur.strip())
        i += 1
    return "\n".join(parts), i


def _read_props(lines: list[str], i: int, indent: int) -> tuple[dict[str, str], int]:
    """Collect first-level ``key: value`` / bare-flag properties of a block; skip deeper content."""
    props: dict[str, str] = {}
    while i < len(lines):
        cur = lines[i]
        if cur.strip() == "":
            i += 1
            continue
        if _indent(cur) <= indent:
            break
        if _indent(cur) == indent + 1:
            s = cur.strip()
            if (m := _PROP_RE.match(s)) is not None:
                props[m.group(1)] = m.group(2).strip()
            elif re.fullmatch(r"\w+", s):
                props[s] = "true"
        i += 1
    return props, i


@dataclass
class _Partition:
    kind: str
    mode: str
    entity: str | None
    schema: str | None


@dataclass
class _Table:
    name: str
    columns: list[Column]
    measures: list[Measure]
    partitions: list[_Partition]
    is_calc_group: bool


def _read_partition(lines: list[str], i: int, indent: int, kind: str) -> tuple[_Partition, int]:
    mode = entity = schema = None
    while i < len(lines):
        cur = lines[i]
        if cur.strip() == "":
            i += 1
            continue
        if _indent(cur) <= indent:
            break
        if (m := _PARTITION_PROP_RE.match(cur)) is not None:
            key, value = m.group(1), _unquote(m.group(2))
            if key == "mode":
                mode = value.lower()
            elif key == "entityName":
                entity = value.lower()
            else:
                schema = value.lower()
        i += 1
    kind = kind.strip().lower()
    if mode is None:
        mode = {"entity": "directlake", "calculated": "calculated"}.get(kind, "import")
    return _Partition(kind, mode, entity, schema), i


def parse_table(text: str) -> _Table | None:
    """Parse one ``tables/*.tmdl`` file."""
    lines = text.splitlines()
    name = ""
    columns: list[Column] = []
    measures: list[Measure] = []
    partitions: list[_Partition] = []
    calc_group = False
    doc: list[str] = []
    found = False
    i = 0
    while i < len(lines):
        line = lines[i]
        s = line.strip()
        ind = _indent(line)
        if not s:
            i += 1
            continue
        if s.startswith("///"):
            doc.append(s[3:].strip())
            i += 1
            continue
        if ind == 0 and s.startswith("table "):
            name, found, doc = _decl(s[6:])[0], True, []
            i += 1
        elif ind == 1 and s.startswith("measure "):
            mname, inline = _decl(s[8:])
            expr, i = _read_expression(lines, i + 1, ind, inline or "")
            _, i = _read_props(lines, i, ind)
            measures.append(Measure(mname, expr, name, " ".join(doc)))
            doc = []
        elif ind == 1 and s.startswith("column "):
            cname, inline = _decl(s[7:])
            expr = None
            j = i + 1
            if inline is not None:
                expr, j = _read_expression(lines, j, ind, inline)
            props, i = _read_props(lines, j, ind)
            columns.append(
                Column(name, cname, props.get("dataType"), "isHidden" in props, expr or None)
            )
            doc = []
        elif ind == 1 and s.startswith("partition "):
            _, kind = _decl(s[10:])
            part, i = _read_partition(lines, i + 1, ind, kind or "")
            partitions.append(part)
            doc = []
        else:
            if ind == 1 and s.startswith("calculationGroup"):
                calc_group = True
            doc = []
            i += 1
    return _Table(name, columns, measures, partitions, calc_group) if found else None


def _col_ref(text: str) -> str:
    m = _COL_REF_RE.match(text.strip())
    if not m:
        return norm_key(text)
    table = (m.group(1) or m.group(2) or "").replace("''", "'")
    col = (m.group(3) or m.group(4) or "").replace("''", "'")
    return f"{norm_key(table)}[{norm_key(col)}]"


def _col_label(text: str) -> str:
    """``'Fact Sales'.'Date Key'`` -> ``Fact Sales[Date Key]`` (original casing, for display)."""
    m = _COL_REF_RE.match(text.strip())
    if not m:
        return text.strip()
    table = (m.group(1) or m.group(2) or "").replace("''", "'")
    col = (m.group(3) or m.group(4) or "").replace("''", "'")
    return f"{table}[{_unquote(col)}]"


def parse_role(text: str) -> Role | None:
    """Parse one ``roles/*.tmdl`` file: the role name and the DAX filter of each ``tablePermission``."""
    lines = text.splitlines()
    role: Role | None = None
    i = 0
    while i < len(lines):
        line = lines[i]
        s = line.strip()
        ind = _indent(line)
        if not s or s.startswith("///"):
            i += 1
        elif ind == 0 and s.startswith("role "):
            role = Role(_decl(s[5:])[0])
            i += 1
        elif role is not None and ind == 1 and s.startswith("modelPermission:"):
            role.permission = s.split(":", 1)[1].strip()
            i += 1
        elif role is not None and ind == 1 and s.startswith("tablePermission "):
            table, inline = _decl(s[len("tablePermission ") :])
            expr, i = _read_expression(lines, i + 1, ind, inline or "")
            _, i = _read_props(lines, i, ind)
            role.filters[table] = expr
        else:
            i += 1
    return role


def parse_relationships(text: str) -> list[Relationship]:
    """Parse ``relationships.tmdl`` into direction-free, normalised relationships."""
    lines = text.splitlines()
    out: list[Relationship] = []
    i = 0
    while i < len(lines):
        if _indent(lines[i]) == 0 and lines[i].strip().startswith("relationship "):
            props, i = _read_props(lines, i + 1, 0)
            if "fromColumn" in props and "toColumn" in props:
                out.append(
                    Relationship(
                        _col_ref(props["fromColumn"]),
                        _col_ref(props["toColumn"]),
                        props.get("isActive", "true").lower() != "false",
                        props.get("fromCardinality", "many").lower(),
                        props.get("toCardinality", "one").lower(),
                        props.get("crossFilteringBehavior", "oneDirection").lower(),
                        _col_label(props["fromColumn"]),
                        _col_label(props["toColumn"]),
                    )
                )
        else:
            i += 1
    return out


def _strip_m_comments(text: str) -> str:
    return _M_COMMENT_OR_STRING.sub(lambda m: m.group(0) if m.group(0).startswith('"') else " ", text)


_ANCHORS = {
    "sql": "sql.database", "postgres": "postgresql.database", "mysql": "mysql.database",
    "snowflake": "snowflake.database", "databricks": "databricks.catalogs",
    "bigquery": "googlebigquery.database", "csv": "csv.document", "parquet": "parquet.document",
}  # fmt: skip

# Connection arguments are often parameters ("Sql.Database(varServer, varDatabase)"). Their VALUES are
# what identifies the source, so they are resolved from `expression varServer = "..."` declarations
# and from simple `Name = "literal"` let-bindings. An unresolvable name stays symbolic.
_PARAM_EXPR_RE = re.compile(r"""^expression\s+(?:'((?:[^']|'')+)'|([\w.]+))\s*=\s*(?:\n\s*)?"((?:[^"]|"")*)\"""", re.M | re.I)
_LET_LITERAL_RE = re.compile(r'^\s*(\w+)\s*=\s*"((?:[^"]|"")*)"\s*,?\s*$', re.M)
# Direct Lake over OneLake / ADLS: the location is the URL path (workspace id / lakehouse id).
_ONELAKE_RE = re.compile(rf"\bAzureStorage\.DataLake(?:Gen2)?\(\s*{_ARG}", re.IGNORECASE)
# Table / view picked in a navigation step: Source{[Schema="dbo",Item="sales_eu"]}[Data]
_NAV_RECORD_RE = re.compile(r"\{\s*\[([^\[\]]*)\]\s*\}")
_KV_RE = re.compile(r'(\w+)\s*=\s*"((?:[^"]|"")*)"')


def _parameters(text: str) -> dict[str, str]:
    params: dict[str, str] = {}
    for m in _LET_LITERAL_RE.finditer(text):
        params[m.group(1).lower()] = m.group(2).replace('""', '"')
    for m in _PARAM_EXPR_RE.finditer(text):  # a shared parameter wins over a same-named let binding
        params[(m.group(1) or m.group(2)).lower()] = m.group(3).replace('""', '"')
    return params


def _resolve(literal: str, ident: str, params: dict[str, str]) -> tuple[str, bool]:
    """``(value, resolved)``: a literal, a parameter's value, or the bare identifier (unresolved)."""
    if literal:
        return literal.lower(), True
    if ident and (value := params.get(ident.lower())):
        return value.lower(), True
    return ident.lower(), False


def _lake_key(url: str) -> tuple[str, str]:
    """Normalise a OneLake / ADLS URL to ``(host, path)``; every OneLake endpoint variant maps to ``onelake``."""
    host, sep, rest = url.partition("://")[2].partition("/") if "://" in url else ("", "", url)
    host = host.lower()
    if host.endswith("onelake.dfs.fabric.microsoft.com"):
        host = "onelake"
    return host, rest.split("?", 1)[0].strip("/").lower()


def _physical_sources(text: str, params: dict[str, str]) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    low = text.lower()  # cheap substring pre-check: skip a connector's regex unless its name appears
    for name, rx in _TWO_ARG.items():
        if _ANCHORS[name] not in low:
            continue
        for lit1, id1, lit2, id2 in rx.findall(text):
            a, ra = _resolve(lit1, id1, params)
            b, rb = _resolve(lit2, id2, params)
            # two unresolved generic names ("Server", "Database") are not evidence of a shared server
            if a and b and not (not ra and not rb and a in _GENERIC_PARAMS and b in _GENERIC_PARAMS):
                found.add((a, b))
    for name, rx in _ONE_ARG.items():
        if _ANCHORS[name] not in low:
            continue
        for lit, ident in rx.findall(text):
            arg, ok = _resolve(lit, ident, params)
            if arg and (ok or arg not in _GENERIC_PARAMS):
                found.add((arg, ""))
    if "azurestorage.datalake" in low:
        for lit, ident in _ONELAKE_RE.findall(text):
            arg, ok = _resolve(lit, ident, params)
            if not arg or (not ok and arg in _GENERIC_PARAMS):
                continue
            found.add(_lake_key(arg) if ok else (arg, ""))
    return found


def _source_objects(text: str) -> set[tuple[str, str]]:
    """``(schema, table-or-view)`` chosen in navigation steps (not the connection itself)."""
    out: set[tuple[str, str]] = set()
    for rec in _NAV_RECORD_RE.finditer(text):
        kv = {k.lower(): v.replace('""', '"') for k, v in _KV_RE.findall(rec.group(1))}
        if "item" in kv:
            out.add((kv.get("schema", "").lower(), kv["item"].lower()))
        elif "name" in kv and kv.get("kind", "").lower() in ("table", "view"):
            out.add(("", kv["name"].lower()))
    return out


def parse_model(
    name: str,
    workspace: str,
    files: Mapping[str, str],
    *,
    model_id: str | None = None,
    workspace_id: str | None = None,
) -> ModelCard:
    """Build a ModelCard from ``{relative_path: text}`` TMDL files."""
    card = ModelCard(name=name, workspace=workspace, model_id=model_id, workspace_id=workspace_id)
    m_text: list[str] = []
    for path in sorted(files):
        text = files[path]
        low = "/" + path.replace("\\", "/").lower()
        if not low.endswith(".tmdl"):
            continue
        if "tablePermission" in text:
            card.has_rls = True
        if "/tables/" in low:
            table = parse_table(text)
            if table is None:
                continue
            card.tables.append(table.name)
            card.columns.extend(table.columns)
            card.measures.extend(table.measures)
            card.has_calc_groups = card.has_calc_groups or table.is_calc_group
            for part in table.partitions:
                if part.mode != "calculated":
                    card.partition_modes.add(part.mode)
                if part.entity:
                    card.source_logical.add((part.schema or "", part.entity))
        elif low.endswith("/relationships.tmdl"):
            card.relationships = parse_relationships(text)
        elif "/roles/" in low and (role := parse_role(text)) is not None:
            card.roles.append(role)
        m_text.append(text)
    cleaned = _strip_m_comments("\n".join(m_text))
    card.source_physical = _physical_sources(cleaned, _parameters(cleaned))
    card.source_objects = _source_objects(cleaned)
    card.derived_from = {m.lower() for m in _UPSTREAM_MODEL_RE.findall(cleaned)}
    card.system_generated = bool(_USAGE_METRICS_RE.search(name))
    return card


def read_model_dir(model_dir: Path) -> dict[str, str]:
    """Read ``definition/**/*.tmdl`` of an exported ``<name>.SemanticModel`` folder into memory."""
    base = model_dir / "definition"
    return {
        p.relative_to(model_dir).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted(base.rglob("*.tmdl"))
    }


def load_models_dir(root: Path, *, keep_empty: bool = False) -> list[ModelCard]:
    """Load ``<root>/<workspace>/<name>.SemanticModel`` folders (also a lone ``*.SemanticModel``)."""
    dirs = sorted(root.glob("*/*.SemanticModel"))
    if root.name.endswith(".SemanticModel"):
        dirs = [root]
    cards: list[ModelCard] = []
    for d in dirs:
        card = parse_model(d.name.removesuffix(".SemanticModel"), d.parent.name, read_model_dir(d))
        if card.tables or keep_empty:
            cards.append(card)
    return cards
