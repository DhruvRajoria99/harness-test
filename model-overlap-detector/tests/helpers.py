"""Test helpers: build small synthetic TMDL models in memory."""

from __future__ import annotations

from overlap_detector.model import ModelCard
from overlap_detector.tmdl import parse_model


def tmdl_table(name, columns=(), measures=(), mode="import", source='Sql.Database("srv1", "db1")'):
    q = f"'{name}'" if " " in name else name
    lines = [f"table {q}"]
    for mname, dax in measures:
        mq = f"'{mname}'" if " " in mname else mname
        lines.append(f"\tmeasure {mq} =")
        lines += [f"\t\t\t{dl}" for dl in dax.split("\n")]
        lines.append("\t\tformatString: 0")
    for cname, dtype in columns:
        lines += [f"\tcolumn {cname}", f"\t\tdataType: {dtype}", f"\t\tsourceColumn: {cname}"]
    lines += [f"\tpartition {q} = m", f"\t\tmode: {mode}", "\t\tsource =", "\t\t\tlet",
              f"\t\t\t\tSource = {source}", "\t\t\tin", "\t\t\t\tSource"]  # fmt: skip
    return "\n".join(lines) + "\n"


def make_model(name, workspace, tables, rels=(), mode="import", source='Sql.Database("srv1", "db1")', extra_files=None):
    """tables: {table_name: (columns, measures)}; rels: [(from 'T'.'C', to 'T'.'C')]."""
    files = {
        f"definition/tables/{t}.tmdl": tmdl_table(t, cols, ms, mode, source) for t, (cols, ms) in tables.items()
    }
    if rels:
        files["definition/relationships.tmdl"] = "".join(
            f"relationship r{i}\n\tfromColumn: {r[0]}\n\ttoColumn: {r[1]}\n"
            + "".join(f"\t{line}\n" for line in (r[2] if len(r) > 2 else ()))
            + "\n"
            for i, r in enumerate(rels)
        )  # a rel is (from, to) or (from, to, ["crossFilteringBehavior: bothDirections", ...])
    files.update(extra_files or {})
    return parse_model(name, workspace, files)


def domain_model(prefix, workspace="WS", name=None, n=12, flag="Yes", rel_props=(), **kw) -> ModelCard:
    """A model whose tables / columns / measures are unique to ``prefix`` (so domains never overlap)."""
    fact, dim = f"Fact {prefix}", f"Dim {prefix}"
    measures = [
        (f"{prefix} Measure {i}", f"CALCULATE(SUM('{fact}'[Amt{i}]), '{dim}'[{prefix}Flag] = \"{flag}{i}\")")
        for i in range(n)
    ]
    tables = {
        fact: ([("Key", "int64")] + [(f"Amt{i}", "double") for i in range(n)], measures),
        dim: ([("Key", "int64"), (f"{prefix}Flag", "string")], []),
    }
    return make_model(name or prefix, workspace, tables, rels=[(f"'{fact}'.Key", f"'{dim}'.Key", list(rel_props))], **kw)


def write_model(root, workspace, name, prefix, n=12, flag="Yes", relationship=True):
    """Write a ``domain_model`` look-alike to ``<root>/<workspace>/<name>.SemanticModel/definition`` and return its card."""
    m = domain_model(prefix, workspace, name, n=n, flag=flag)
    base = root / workspace / f"{name}.SemanticModel" / "definition"
    (base / "tables").mkdir(parents=True, exist_ok=True)
    fact, dim = f"Fact {prefix}", f"Dim {prefix}"
    cols = [("Key", "int64")] + [(f"Amt{i}", "double") for i in range(n)]
    measures = [(f"{prefix} Measure {i}", f"CALCULATE(SUM('{fact}'[Amt{i}]), '{dim}'[{prefix}Flag] = \"{flag}{i}\")") for i in range(n)]
    (base / "tables" / f"{fact}.tmdl").write_text(tmdl_table(fact, cols, measures), encoding="utf-8")
    (base / "tables" / f"{dim}.tmdl").write_text(tmdl_table(dim, [("Key", "int64"), (f"{prefix}Flag", "string")]), encoding="utf-8")
    if relationship:
        (base / "relationships.tmdl").write_text(f"relationship r\n\tfromColumn: '{fact}'.Key\n\ttoColumn: '{dim}'.Key\n", encoding="utf-8")
    return m
