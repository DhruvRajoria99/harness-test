"""Render the evidence records: ``evidence.html`` (or one file per group when large) and ``evidence.json``.

The summary dashboard links here: ``evidence.html#<pair id>`` for a pair, ``...#<pair id>-<section>`` for the part
that explains one drift line. Every user-controlled string (model names, DAX, owners) is HTML-escaped; only
http(s) model links become hyperlinks. The page needs no network and uses a few lines of inline script only to
expand/collapse and filter.
"""

from __future__ import annotations

import html
import json
from dataclasses import dataclass, field
from pathlib import Path

from overlap_detector.evidence import SECTIONS, diff_ops
from overlap_detector.freshness import FRESH, NOT_APPLICABLE, STALE, UNKNOWN

SPLIT_BYTES = 5_000_000  # a single evidence.html above this is split into one file per group

_FRESH_COLOR = {FRESH: "#1e8449", STALE: "#c0392b", UNKNOWN: "#7f8c8d", NOT_APPLICABLE: "#5d6d7e"}
_ACTION_COLOR = {"RETIRE_CANDIDATE": "#c0392b", "CONSOLIDATE": "#2e86c1", "REVIEW_CONFLICT": "#d68910", "VERIFY": "#7f8c8d"}
_PARTIAL_COLOR = "#8e6bb0"
_ROLE_LABEL = {"keeper": ("Keeper", "Copy"), "gold": ("Gold", "Incubation copy"), "pair": ("Model A", "Model B")}
_TITLES = {
    "measures": "Measures", "relationships": "Relationships", "columns": "Columns", "tables": "Tables",
    "sources": "Data sources", "security": "Security (RLS) and calculation groups", "other": "Storage mode and lineage",
}  # fmt: skip

EXTRA_STYLE = """
.pair,.sec{scroll-margin-top:72px}
.pair{background:#fff;border:1px solid #dde;border-radius:8px;padding:12px 16px;margin:18px 0}
.pair h2{margin:0 0 6px;font-size:18px}.hdr{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin:8px 0}
.hdr>div{border:1px solid #e1e4e8;border-radius:6px;padding:8px 10px;background:#fafbfc}.hdr h5{margin:0 0 4px;color:#68727d;text-transform:uppercase;font-size:11px}
.flags li{margin:2px 0}.scores td{padding:2px 8px}.sec{border-top:1px solid #e1e4e8;margin-top:10px;padding-top:6px}
.sec>summary{cursor:pointer}.sec>summary h4{display:inline;margin:0}.m{margin:6px 0 6px 12px}.m>summary{cursor:pointer}
.two{display:grid;grid-template-columns:1fr 1fr;gap:12px}.two h5{margin:6px 0 2px;color:#68727d}
pre{white-space:pre-wrap;word-break:break-word;background:#f6f8fa;border:1px solid #e1e4e8;border-radius:4px;padding:8px;margin:2px 0;max-height:420px;overflow:auto;font:12px Consolas,monospace}
mark.del{background:#ffd7d5}mark.ins{background:#ccf3d5}.chg{color:#8a4b00}.note{color:#68727d;font-size:12px}
table.t{margin:4px 0 8px}table.t td,table.t th{font-size:13px}a{color:#0b5cad}.bar{position:sticky;top:0;background:#f6f8fa;padding:6px 0;z-index:2}
"""


def _e(value: object) -> str:
    return html.escape(str(value), quote=True)


def _badge(text: str, color: str) -> str:
    return f'<span class="b" style="background:{color}">{_e(text)}</span>'


def _safe_url(url: str | None) -> str | None:
    return url if url and url.lower().startswith(("https://", "http://")) else None


def diff_html(a: str, b: str) -> tuple[str, str]:
    """Both texts as escaped HTML with the differing places marked (reference: red, copy: green)."""
    ra, rb = [], []
    for tag, x, y in diff_ops(a, b):
        if tag == "equal":
            ra.append(_e(x))
            rb.append(_e(y))
            continue
        ra.append(f'<mark class="del">{_e(x)}</mark>' if x.strip() else _e(x))
        rb.append(f'<mark class="ins">{_e(y)}</mark>' if y.strip() else _e(y))
    return "".join(ra), "".join(rb)


def _more(listing: dict) -> str:
    extra = listing["total"] - len(listing["items"])
    return f'<p class="note">… and {extra} more (see evidence.json)</p>' if extra > 0 else ""


def _table(headers: list[str], rows: list[list[str]]) -> str:
    """``rows`` hold already-escaped cells."""
    head = "".join(f"<th>{_e(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f'<table class="t"><tr>{head}</tr>{body}</table>'


def _names(title: str, listing: dict) -> str:
    if not listing["total"]:
        return ""
    items = "".join(f"<li>{_e(i)}</li>" for i in listing["items"])
    return f"<h5>{_e(title)} ({listing['total']})</h5><ul>{items}</ul>{_more(listing)}"


# ---- measures ----------------------------------------------------------------------------------
def _trunc_note(e: dict) -> str:
    return '<p class="note">Expression truncated for display; the full text is in the model.</p>' if e.get("truncated") else ""


def _measure_diff(e: dict) -> str:
    ref, copy = diff_html(e["dax_reference"], e["dax_copy"])
    sim = f'<span class="note">similarity {e["similarity"]:.2f}</span>' if e.get("similarity") is not None else ""
    renamed = f' <span class="note">({_e(e["name"])} → {_e(e["name_copy"])})</span>' if e.get("name_copy") and e["name_copy"] != e["name"] else ""
    changes = "; ".join(f"<code>{_e(c)}</code>" for c in e.get("changes", []))
    more = e.get("n_changes", 0) - len(e.get("changes", []))
    changes += f' <span class="note">+{more} more</span>' if more > 0 else ""
    return (f'<details class="m"><summary><b>{_e(e["name"])}</b>{renamed} {sim} <span class="chg">{changes}</span></summary>'
            f'<div class="two"><div><h5>Reference</h5><pre>{ref}</pre></div><div><h5>Copy</h5><pre>{copy}</pre></div></div>{_trunc_note(e)}</details>')  # fmt: skip


def _measure_single(e: dict, side: str) -> str:
    text = e["dax_reference"] if side == "reference" else e["dax_copy"]
    table = f' <span class="note">({_e(e["table"])})</span>' if e.get("table") else ""
    return f'<details class="m"><summary><b>{_e(e["name"])}</b>{table}</summary><pre>{_e(text)}</pre>{_trunc_note(e)}</details>'


def _measures_body(m: dict) -> str:
    c = m["counts"]
    out = [f'<p class="note">Reference {c["reference"]} measures, copy {c["copy"]}: {c["identical"]} identical, {c["changed"]} changed, '
           f'{c["near_identical"]} near-identical, {c["renamed"]} renamed, {c["only_reference"]} only in the reference, {c["only_copy"]} only in the copy.'
           + (f' {c["without_expression"]} measure(s) have no readable expression and were not compared.' if c["without_expression"] else "") + "</p>"]  # fmt: skip
    for key, title in (("changed", "Same name, different logic"), ("near_identical", "Same name, tiny difference"), ("renamed", "Same logic under a different name")):
        if m[key]["total"]:
            out.append(f"<h5>{title} ({m[key]['total']})</h5>" + "".join(_measure_diff(e) for e in m[key]["items"]) + _more(m[key]))
    for key, title, side in (("only_copy", "Only in the copy", "copy"), ("only_reference", "Only in the reference", "reference")):
        if m[key]["total"]:
            out.append(f"<h5>{title} ({m[key]['total']})</h5>" + "".join(_measure_single(e, side) for e in m[key]["items"]) + _more(m[key]))
    if m["identical"]["total"]:
        names = ", ".join(_e(n) for n in m["identical"]["items"])
        out.append(f'<details class="m"><summary>{m["identical"]["total"]} identical measure(s)</summary><p>{names}</p>{_more(m["identical"])}</details>')
    return "".join(out)


# ---- the other sections --------------------------------------------------------------------------
def _rel_row(r: dict) -> list[str]:
    return [_e(r["from"]), _e(r["to"]), _e(r["cardinality"]), _e(r["filter"]), "yes" if r["active"] else "no"]


_REL_HEAD = ["From (many side)", "To", "Cardinality", "Filters", "Active"]


def _relationships_body(r: dict) -> str:
    c = r["counts"]
    out = [f'<p class="note">Reference {c["reference"]} relationships, copy {c["copy"]}, {c["shared"]} join the same columns.</p>']
    if r["only_copy"]["total"]:
        out.append(f"<h5>Only in the copy ({r['only_copy']['total']})</h5>" + _table(_REL_HEAD, [_rel_row(x) for x in r["only_copy"]["items"]]) + _more(r["only_copy"]))
    if r["only_reference"]["total"]:
        out.append(f"<h5>Only in the reference ({r['only_reference']['total']})</h5>" + _table(_REL_HEAD, [_rel_row(x) for x in r["only_reference"]["items"]]) + _more(r["only_reference"]))
    if r["changed"]["total"]:
        rows = []
        for x in r["changed"]["items"]:
            rows.append(["<br>".join(f'{_e(d["from"])} → {_e(d["to"])}' for d in x["reference"]),
                         "<br>".join(f'{_e(d["from"])} → {_e(d["to"])}<br><small>{_e(d["cardinality"])}, {_e(d["filter"])}, {"active" if d["active"] else "inactive"}</small>' for d in x["copy"]),
                         "<br>".join(f'<small>{_e(d["cardinality"])}, {_e(d["filter"])}, {"active" if d["active"] else "inactive"}</small>' for d in x["reference"]),
                         f'<span class="chg">{_e(x["what"])}</span>'])  # fmt: skip
        out.append(f"<h5>Same join, different behaviour ({r['changed']['total']})</h5>" + _table(["Join (reference)", "Copy", "Reference behaviour", "What differs"], rows) + _more(r["changed"]))
    return "".join(out)


def _columns_body(c: dict) -> str:
    k = c["counts"]
    out = [f'<p class="note">Reference {k["reference"]} columns, copy {k["copy"]}, {k["shared"]} in both.</p>']
    if c["type_differences"]["total"]:
        rows = [[_e(x["column"]), _e(x["reference"]), _e(x["copy"])] for x in c["type_differences"]["items"]]
        out.append(f"<h5>Data type differs ({c['type_differences']['total']})</h5>" + _table(["Column", "Reference type", "Copy type"], rows) + _more(c["type_differences"]))
    out += [_names("Only in the copy", c["only_copy"]), _names("Only in the reference", c["only_reference"])]
    return "".join(out)


def _tables_body(t: dict) -> str:
    k = t["counts"]
    return f'<p class="note">Reference {k["reference"]} tables, copy {k["copy"]}, {k["shared"]} in both.</p>' + _names("Only in the copy", t["only_copy"]) + _names("Only in the reference", t["only_reference"])


def _sources_body(s: dict) -> str:
    out = []
    if s["conflicts"]:
        out.append("<h5>Why the sources conflict</h5><ul>" + "".join(f"<li>{_e(x)}</li>" for x in s["conflicts"]) + "</ul>")
    for key, title in (("connection", "Connection"), ("direct_lake_tables", "Direct Lake tables"), ("source_tables", "Source tables / views")):
        d = s[key]
        if d["only_reference"]["total"] or d["only_copy"]["total"] or d["shared"]:
            out.append(f'<h5>{title}</h5><p class="note">{d["shared"]} in both.</p>' + _names("Only in the reference", d["only_reference"]) + _names("Only in the copy", d["only_copy"]))
    return "".join(out) or '<p class="note">No data-source information could be read for either model.</p>'


def _role_html(r: dict) -> str:
    body = "".join(f"<h5>{_e(f['table'])}</h5><pre>{_e(f['expression'])}</pre>" for f in r["filters"])
    return f'<details class="m"><summary><b>{_e(r["name"])}</b> <span class="note">{_e(r["permission"])}</span></summary>{body}</details>'


def _security_body(s: dict) -> str:
    out = [f'<p>Reference: RLS {"yes" if s["reference_has_rls"] else "no"} · copy: RLS {"yes" if s["copy_has_rls"] else "no"} · '
           f'calculation groups: reference {"yes" if s["calculation_groups"]["reference"] else "no"}, copy {"yes" if s["calculation_groups"]["copy"] else "no"}</p>']  # fmt: skip
    if not s["itemised"]:
        out.append('<p class="note">RLS exists but its roles are not itemised in this definition.</p>')
    out += [_names("Roles only in the reference", {"items": s["roles_only_reference"], "total": len(s["roles_only_reference"])}),
            _names("Roles only in the copy", {"items": s["roles_only_copy"], "total": len(s["roles_only_copy"])})]  # fmt: skip
    for role in s["roles_changed"]:
        parts = []
        for f in role["filters"]:
            if f["in_reference"] and f["in_copy"]:
                ref, copy = diff_html(f["dax_reference"], f["dax_copy"])
                parts.append(f'<h5>{_e(f["table"])}</h5><div class="two"><div><pre>{ref}</pre></div><div><pre>{copy}</pre></div></div>')
            else:
                side = "reference" if f["in_reference"] else "copy"
                parts.append(f'<h5>{_e(f["table"])} <span class="note">(only in the {side})</span></h5><pre>{_e(f["dax_reference"] or f["dax_copy"])}</pre>')
        out.append(f'<details class="m" open><summary><b>Role {_e(role["name"])}: filters differ</b></summary>{"".join(parts)}</details>')
    for title, roles in (("Reference roles", s["reference_roles"]), ("Copy roles", s["copy_roles"])):
        if roles:
            out.append(f"<h5>{title}</h5>" + "".join(_role_html(r) for r in roles))
    return "".join(out)


def _other_body(o: dict) -> str:
    modes, built = o["storage_modes"], o["built_on"]
    out = [f'<p>Storage mode: reference {_e("/".join(modes["reference"]) or "unknown")}, copy {_e("/".join(modes["copy"]) or "unknown")}</p>']
    if built["reference"] or built["copy"]:
        out.append(f'<p>Built on another model: reference {_e(", ".join(built["reference"]) or "no")}, copy {_e(", ".join(built["copy"]) or "no")}</p>')
    return "".join(out)


_BODY = {"measures": _measures_body, "relationships": _relationships_body, "columns": _columns_body, "tables": _tables_body,
         "sources": _sources_body, "security": _security_body, "other": _other_body}  # fmt: skip


def _differs(rec: dict, section: str) -> bool:
    d = rec[section]
    if section == "measures":
        c = d["counts"]
        return bool(c["changed"] or c["near_identical"] or c["renamed"] or c["only_reference"] or c["only_copy"])
    if section == "relationships":
        return bool(d["only_copy"]["total"] or d["only_reference"]["total"] or d["changed"]["total"])
    if section == "columns":
        return bool(d["type_differences"]["total"] or d["only_copy"]["total"] or d["only_reference"]["total"])
    if section == "tables":
        return bool(d["only_copy"]["total"] or d["only_reference"]["total"])
    if section == "sources":
        return bool(d["conflicts"] or any(d[k]["only_reference"]["total"] or d[k]["only_copy"]["total"] for k in ("connection", "direct_lake_tables", "source_tables")))
    if section == "security":
        return d["reference_has_rls"] != d["copy_has_rls"] or bool(d["roles_only_reference"] or d["roles_only_copy"] or d["roles_changed"]) or d["calculation_groups"]["reference"] != d["calculation_groups"]["copy"]
    return d["storage_modes"]["reference"] != d["storage_modes"]["copy"] or d["built_on"]["reference"] != d["built_on"]["copy"]


# ---- cards and pages -----------------------------------------------------------------------------
def _model_box(label: str, m: dict) -> str:
    name = _e(m["name"])
    if (url := _safe_url(m.get("web_url"))) is not None:
        name = f'<a href="{_e(url)}" target="_blank" rel="noopener">{name}</a>'
    fr = m["freshness"]
    return (f'<div><h5>{_e(label)}</h5><b>{name}</b><br><small>{_e(m["workspace"])} · {_e(m.get("owner") or "owner unknown")}</small><br>'
            f'{_badge(fr["state"], _FRESH_COLOR.get(fr["state"], "#7f8c8d"))} <small>{_e(fr["reason"])}</small></div>')  # fmt: skip


def render_pair(rec: dict, summary_prefix: str = "", summary_name: str = "dashboard.html") -> str:
    """One pair as an HTML card."""
    pid = rec["id"]
    ref_label, copy_label = _ROLE_LABEL.get(rec["reference_role"], _ROLE_LABEL["pair"])
    action = rec["action"]
    badge = _badge(action, _ACTION_COLOR.get(action, "#7f8c8d")) if action else _badge("PARTIAL / REVIEW", _PARTIAL_COLOR)
    flags = "".join(
        f'<li><a href="#{pid}-{f["section"]}">{_e(f["text"])}</a></li>' if f.get("section") else f'<li>{_e(f["text"])}</li>' for f in rec["flags"]
    ) or '<li class="note">Nothing flagged as drift; the sections below show the comparison.</li>'
    s = rec["scores"]
    scores = "".join(f"<tr><td>{_e(k.replace('_', ' '))}</td><td>{s[k]:.2f}</td></tr>" for k in ("headline", "measure", "schema", "source_logical", "source_physical", "rel", "containment") if k in s)
    sections = []
    for name in SECTIONS:
        differs = _differs(rec, name)
        mark = '<span class="chg"> · differs</span>' if differs else '<span class="note"> · no difference</span>'
        sections.append(f'<details class="sec" id="{pid}-{name}"{" open" if differs else ""}><summary><h4>{_TITLES[name]}</h4>{mark}</summary>{_BODY[name](rec[name])}</details>')
    return (f'<section class="pair" id="{pid}"><h2>{_e(rec["copy"]["name"])} {badge} <small>{_e(rec["relation"])} · {_e(rec["band"])}</small></h2>'
            f'<div class="note">{_e(rec["group"]["label"])} · <a href="{summary_prefix}{summary_name}#row-{pid}">↑ summary row</a></div>'
            f'<div class="hdr">{_model_box(ref_label, rec["reference"])}{_model_box(copy_label, rec["copy"])}</div>'
            f'<h5>What is flagged</h5><ul class="flags">{flags}</ul>'
            f'<details><summary class="note">Scores</summary><table class="scores">{scores}</table></details>{"".join(sections)}</section>')  # fmt: skip


@dataclass
class EvidenceIndex:
    """Where each pair's evidence lives, so the summary can link to it."""

    files: dict[str, str] = field(default_factory=dict)  # pair id -> relative file
    split: bool = False
    present: set[str] = field(default_factory=set)

    def link(self, pid: str, section: str | None = None) -> str | None:
        """Relative URL (from the summary) to a pair's evidence, or to one of its sections."""
        if pid not in self.files:
            return None
        return f"{self.files[pid]}#{pid}" + (f"-{section}" if section else "")


def _toc(records: list[dict], href_of) -> str:  # noqa: ANN001
    rows = []
    for r in records:
        action = r["action"]
        badge = _badge(action, _ACTION_COLOR.get(action, "#7f8c8d")) if action else _badge("PARTIAL", _PARTIAL_COLOR)
        rows.append(f'<tr><td>{_e(r["group"]["label"])}</td><td><a href="{_e(href_of(r))}">{_e(r["copy"]["name"])}</a><br><small>{_e(r["copy"]["workspace"])} · {_e(r["copy"].get("owner") or "owner unknown")}</small></td>'
                    f'<td>{badge}</td><td>{_e(r["relation"])}</td><td>{len(r["flags"])}</td></tr>')  # fmt: skip
    return f'<table><tr><th>Group</th><th>Copy</th><th>Action</th><th>Relation</th><th>Flagged</th></tr>{"".join(rows)}</table>'


_JS = ("<script>function expandAll(v){document.querySelectorAll('details').forEach(function(d){d.open=v})}"
       "function filt(q){q=q.toLowerCase();document.querySelectorAll('section.pair').forEach(function(s){s.style.display=s.textContent.toLowerCase().indexOf(q)<0?'none':''})}</script>")  # fmt: skip


def _page(title: str, intro: str, body: str, summary_href: str, controls: bool = True) -> str:
    from overlap_detector.report import STYLE  # lazy: report imports this module

    bar = ('<div class="bar"><input placeholder="filter pairs…" oninput="filt(this.value)"> <button onclick="expandAll(true)">Expand all</button> '
           '<button onclick="expandAll(false)">Collapse all</button></div>') if controls else ""
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{_e(title)}</title><style>{STYLE}{EXTRA_STYLE}</style></head><body>'
            f'<h1>{_e(title)}</h1><p><a href="{summary_href}">← back to the summary</a></p><p class="note">{intro}</p>{bar}{body}{_JS}</body></html>')  # fmt: skip


_INTRO = ("Exact differences behind each flagged item. This page contains real DAX and model internals: keep it with the other report "
          "files (they belong under .modeldev/) and do not share it beyond the people who need it. The summary has none of this detail.")


def write_evidence(records: list[dict], out_dir: Path, *, summary_name: str = "dashboard.html", title: str = "Evidence") -> EvidenceIndex:
    """Write ``evidence.json`` and the HTML (one file, or one per group when it would exceed ~5 MB)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "evidence.json").write_text(json.dumps(records, indent=1, ensure_ascii=False), encoding="utf-8")
    sub = out_dir / "evidence"
    for old in sub.glob("g-*.html") if sub.is_dir() else []:
        old.unlink()  # stale files of an earlier split run would otherwise mislead
    index = EvidenceIndex(present={r["id"] for r in records})

    cards = {r["id"]: render_pair(r, "", summary_name) for r in records}
    single = _page(title, _INTRO, _toc(records, lambda r: f"#{r['id']}") + "".join(cards.values()), summary_name)
    if len(single.encode("utf-8")) <= SPLIT_BYTES:
        (out_dir / "evidence.html").write_text(single, encoding="utf-8")
        index.files = {r["id"]: "evidence.html" for r in records}
        return index

    index.split = True
    sub.mkdir(exist_ok=True)
    groups: dict[str, list[dict]] = {}
    for r in records:
        groups.setdefault(r["group"]["id"], []).append(r)
    for gid, recs in groups.items():
        body = "".join(render_pair(r, "../", summary_name) for r in recs)
        page = _page(f"{title}: {recs[0]['group']['label']}", _INTRO, _toc(recs, lambda r: f"#{r['id']}") + body, f"../{summary_name}")
        (sub / f"{gid}.html").write_text(page, encoding="utf-8")
        for r in recs:
            index.files[r["id"]] = f"evidence/{gid}.html"
    note = f'This run is large, so the evidence is split into one file per group ({len(groups)} files). Open a group from the list.'
    (out_dir / "evidence.html").write_text(_page(title, f"{_e(note)} {_INTRO}", _toc(records, lambda r: index.files[r["id"]] + "#" + r["id"]), summary_name, controls=False), encoding="utf-8")
    return index
