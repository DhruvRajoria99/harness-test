"""Exact evidence behind every flagged pair: what differs, item by item.

The summary report says "6 relationship(s) the keeper lacks"; this module keeps the six. It is pure data (no
HTML): the same dicts are written to ``evidence.json`` and rendered by ``evidence_report``. Every drift sentence in
the summary carries a *kind* that maps to the section holding its items, so the two can never disagree.

Orientation: a pair is described as *reference* (the keeper, or gold) versus *copy*. For a neutral
"needs review" pair the first model is the reference and the second the copy.
"""

from __future__ import annotations

import hashlib
import re
from difflib import SequenceMatcher
from typing import Callable

from overlap_detector import relationships
from overlap_detector.engine import Engine, PairResult
from overlap_detector.model import ModelCard, Role, norm_key

MAX_DAX_CHARS = 4000  # per expression; longer text is cut with a "truncated" note
MAX_ITEMS = 200  # per list; the true total is kept next to it
MAX_REVIEW_PAIRS = 200  # neutral "needs review" pairs given evidence (best headline first)

# which evidence section explains each kind of drift line
SECTION_OF_KIND = {
    "source": "sources", "measure-logic": "measures", "extra-measures": "measures",
    "rel-extra": "relationships", "rel-behaviour": "relationships", "types": "columns",
    "extra-tables": "tables", "rls": "security", "calc-groups": "security",
}  # fmt: skip
SECTIONS = ("measures", "relationships", "columns", "tables", "sources", "security", "other")


def _digest(*parts: str) -> str:
    return hashlib.sha1("\x1f".join(parts).encode()).hexdigest()[:10]


def pair_id(uid_a: str, uid_b: str) -> str:
    """Stable id of a pair (order-independent): the same two models get the same id on every run."""
    return "e-" + _digest(*sorted((uid_a, uid_b)))


def group_id(key: str) -> str:
    """Stable id of a group of pairs (a cluster's keeper, or a gold model)."""
    return "g-" + _digest(key)


# ---- diffing DAX text ---------------------------------------------------------------------------
_CHUNK = re.compile(r"""\s+|\[[^\]]*\]|'[^']*'|"(?:[^"]|"")*"|[\w.]+\(\s*\)|[\w.]+|.""", re.S)  # an empty call like TRUE() is one unit


def _chunks(text: str) -> list[str]:
    return _CHUNK.findall(text)


def _key(chunk: str) -> str:
    return " " if chunk.isspace() else chunk


def diff_ops(a: str, b: str) -> list[tuple[str, str, str]]:
    """``[(tag, a_text, b_text)]`` with tag ``equal | replace | delete | insert``; whitespace differences are ignored."""
    ca, cb = _chunks(a), _chunks(b)
    matcher = SequenceMatcher(None, [_key(c) for c in ca], [_key(c) for c in cb], autojunk=False)
    return [(tag, "".join(ca[i1:i2]), "".join(cb[j1:j2])) for tag, i1, i2, j1, j2 in matcher.get_opcodes()]


def _short(text: str, width: int = 48) -> str:
    text = " ".join(text.split())
    return text if len(text) <= width else text[: width - 1] + "…"


def change_summary(a: str, b: str, limit: int = 3) -> tuple[list[str], int]:
    """Short ``old -> new`` phrases for the first differing places, and how many places differ in total."""
    out = []
    total = 0
    for tag, x, y in diff_ops(a, b):
        if tag == "equal" or not (x.strip() or y.strip()):
            continue
        total += 1
        if len(out) < limit:
            out.append(f"{_short(x)} → {_short(y)}" if x.strip() and y.strip() else (f"removed: {_short(x)}" if x.strip() else f"added: {_short(y)}"))
    return out, total


def clip(text: str, limit: int = MAX_DAX_CHARS) -> tuple[str, bool]:
    """Cut long expressions; the flag tells the page to say so."""
    text = text.strip()
    return (text, False) if len(text) <= limit else (text[:limit], True)


def _listing(items: list, cap: int = MAX_ITEMS) -> dict:
    return {"items": items[:cap], "total": len(items)}


# ---- sections -----------------------------------------------------------------------------------
def _measure_entry(ref, copy, score: float | None, kind: str) -> dict:
    ra, ta = clip(ref.dax) if ref is not None else ("", False)
    rb, tb = clip(copy.dax) if copy is not None else ("", False)
    entry = {
        "kind": kind, "name": (ref or copy).name, "table": (ref or copy).table, "similarity": score,
        "dax_reference": ra, "dax_copy": rb, "truncated": ta or tb,
    }  # fmt: skip
    if ref is not None and copy is not None:
        entry["name_copy"] = copy.name
        entry["table_copy"] = copy.table
        entry["changes"], entry["n_changes"] = change_summary(ra, rb)
    return entry


def _measures(engine: Engine, p: PairResult, ref: int, copy: int) -> dict:
    flip = p.i != ref  # p.a is the lower-index model; when that is the copy, a/b are swapped relative to reference/copy
    mm = p.measure
    ref_items, copy_items = engine.prepared[ref].items, engine.prepared[copy].items

    def oriented(i: int, j: int) -> tuple[int, int]:
        return (j, i) if flip else (i, j)

    matched = [(*oriented(i, j), s) for i, j, s in mm.pairs]
    matched_pairs = {(ri, cj) for ri, cj, _s in matched}
    conflicts = {oriented(i, j): s for i, j, s in mm.conflict_pairs}
    only_ref, only_copy = (mm.only_b, mm.only_a) if flip else (mm.only_a, mm.only_b)
    conflict_ref, conflict_copy = {k[0] for k in conflicts}, {k[1] for k in conflicts}

    identical, near, renamed, changed = [], [], [], []
    for ri, cj, score in matched:
        r, c = ref_items[ri], copy_items[cj]
        same_name = r.name_key == c.name_key
        same_dax = r.feats.digest == c.feats.digest
        if same_dax and same_name:
            identical.append(r.name)
        elif not same_name:
            renamed.append(_measure_entry(r, c, score, "renamed"))
        elif (ri, cj) in conflicts:
            changed.append(_measure_entry(r, c, conflicts[(ri, cj)], "changed"))
        else:
            near.append(_measure_entry(r, c, score, "near-identical"))
    for (ri, cj), score in conflicts.items():  # same name, too different to count as the same measure
        if (ri, cj) not in matched_pairs:
            changed.append(_measure_entry(ref_items[ri], copy_items[cj], score, "changed"))
    changed.sort(key=lambda e: (e["similarity"], e["name"].lower()))
    near.sort(key=lambda e: e["name"].lower())
    renamed.sort(key=lambda e: e["name"].lower())

    only_in_ref = [_measure_entry(ref_items[i], None, None, "only-reference") for i in only_ref if i not in conflict_ref]
    only_in_copy = [_measure_entry(None, copy_items[j], None, "only-copy") for j in only_copy if j not in conflict_copy]
    ref_card, copy_card = engine.cards[ref], engine.cards[copy]
    return {
        "counts": {
            "reference": len(ref_card.measures), "copy": len(copy_card.measures), "identical": len(identical),
            "changed": len(changed), "near_identical": len(near), "renamed": len(renamed),
            "only_reference": len(only_in_ref), "only_copy": len(only_in_copy),
            "without_expression": (len(ref_card.measures) - len(ref_items)) + (len(copy_card.measures) - len(copy_items)),
        },
        "changed": _listing(changed), "near_identical": _listing(near), "renamed": _listing(renamed),
        "only_reference": _listing(only_in_ref), "only_copy": _listing(only_in_copy),
        "identical": _listing(sorted(identical, key=str.lower)),
    }  # fmt: skip


def _relationships(ref_card: ModelCard, copy_card: ModelCard) -> dict:
    # compare(a, b): "only_a" is what the copy has and the reference lacks, "only_b" the opposite
    c = relationships.compare(copy_card.relationships, ref_card.relationships)
    return {
        "counts": {"reference": len(ref_card.relationships), "copy": len(copy_card.relationships), "shared": c["shared"]},
        "only_copy": _listing(c["only_a"]), "only_reference": _listing(c["only_b"]),
        "changed": _listing([{"copy": x["a"], "reference": x["b"], "what": x["what"]} for x in c["changed"]]),
    }


def _columns(ref_card: ModelCard, copy_card: ModelCard) -> dict:
    ref = {c.key: c for c in ref_card.columns}
    copy = {c.key: c for c in copy_card.columns}
    types = [
        {"column": f"{copy[k].table}[{copy[k].name}]", "reference": ref[k].data_type, "copy": copy[k].data_type}
        for k in sorted(ref.keys() & copy.keys())
        if ref[k].data_type and copy[k].data_type and ref[k].data_type != copy[k].data_type
    ]
    return {
        "counts": {"reference": len(ref), "copy": len(copy), "shared": len(ref.keys() & copy.keys())},
        "type_differences": _listing(types),
        "only_reference": _listing([f"{ref[k].table}[{ref[k].name}]" for k in sorted(ref.keys() - copy.keys())]),
        "only_copy": _listing([f"{copy[k].table}[{copy[k].name}]" for k in sorted(copy.keys() - ref.keys())]),
    }


def _tables(ref_card: ModelCard, copy_card: ModelCard) -> dict:
    ref = {norm_key(t): t for t in ref_card.tables}
    copy = {norm_key(t): t for t in copy_card.tables}
    return {
        "counts": {"reference": len(ref), "copy": len(copy), "shared": len(ref.keys() & copy.keys())},
        "only_reference": _listing([ref[k] for k in sorted(ref.keys() - copy.keys())]),
        "only_copy": _listing([copy[k] for k in sorted(copy.keys() - ref.keys())]),
    }


def _fmt_source(item: tuple[str, str]) -> str:
    left, right = item
    return f"{left} / {right}" if right else left


def _source_sets(ref: set, copy: set) -> dict:
    return {
        "shared": len(ref & copy),
        "only_reference": _listing(sorted(_fmt_source(i) for i in ref - copy)),
        "only_copy": _listing(sorted(_fmt_source(i) for i in copy - ref)),
    }


def _sources(ref_card: ModelCard, copy_card: ModelCard, p: PairResult) -> dict:
    return {
        "conflicts": list(p.source_conflicts),
        "connection": _source_sets(ref_card.source_physical, copy_card.source_physical),
        "direct_lake_tables": _source_sets(ref_card.source_logical, copy_card.source_logical),
        "source_tables": _source_sets(ref_card.source_objects, copy_card.source_objects),
    }


def _role(role: Role) -> dict:
    return {
        "name": role.name, "permission": role.permission,
        "filters": [{"table": t, "expression": clip(e)[0], "truncated": clip(e)[1]} for t, e in role.filters.items()],
    }  # fmt: skip


def _norm_expr(text: str) -> str:
    return " ".join(text.split()).lower()


def _security(ref_card: ModelCard, copy_card: ModelCard) -> dict:
    ref = {norm_key(r.name): r for r in ref_card.roles}
    copy = {norm_key(r.name): r for r in copy_card.roles}
    changed = []
    for k in sorted(ref.keys() & copy.keys()):
        r, c = ref[k], copy[k]
        tables = sorted(set(r.filters) | set(c.filters))
        filters = []
        for t in tables:
            er, ec = r.filters.get(t), c.filters.get(t)
            if er is not None and ec is not None and _norm_expr(er) == _norm_expr(ec):
                continue
            ra, ta = clip(er or "")
            rb, tb = clip(ec or "")
            filters.append({"table": t, "in_reference": er is not None, "in_copy": ec is not None, "dax_reference": ra, "dax_copy": rb,
                            "truncated": ta or tb, "changes": change_summary(ra, rb)[0] if er is not None and ec is not None else []})  # fmt: skip
        if filters:
            changed.append({"name": r.name, "filters": filters})
    return {
        "reference_has_rls": ref_card.has_rls, "copy_has_rls": copy_card.has_rls,
        "reference_roles": [_role(r) for r in ref_card.roles], "copy_roles": [_role(r) for r in copy_card.roles],
        "roles_only_reference": [ref[k].name for k in sorted(ref.keys() - copy.keys())],
        "roles_only_copy": [copy[k].name for k in sorted(copy.keys() - ref.keys())],
        "roles_changed": changed,
        "itemised": bool(ref_card.roles or copy_card.roles) or not (ref_card.has_rls or copy_card.has_rls),
        "calculation_groups": {"reference": ref_card.has_calc_groups, "copy": copy_card.has_calc_groups},
    }  # fmt: skip


def _other(ref_card: ModelCard, copy_card: ModelCard) -> dict:
    return {
        "storage_modes": {"reference": sorted(ref_card.partition_modes), "copy": sorted(copy_card.partition_modes)},
        "built_on": {"reference": sorted(ref_card.derived_from), "copy": sorted(copy_card.derived_from)},
    }


def build_pair_evidence(  # pylint: disable=too-many-arguments,too-many-positional-arguments,too-many-locals
    engine: Engine, ref: int, copy: int, *, flow: str, reference_role: str, group: dict, ref_info: dict, copy_info: dict,
    action: str | None, relation: str, drift: list[tuple[str, str]], notes: list[str],
) -> dict:  # fmt: skip
    """All the exact differences between ``ref`` (keeper / gold) and ``copy``, as JSON-able data."""
    p = engine.pair(ref, copy)
    ref_card, copy_card = engine.cards[ref], engine.cards[copy]
    flags = [{"kind": kind, "text": text, "section": SECTION_OF_KIND.get(kind)} for kind, text in drift]
    if not drift:
        flags = [{"kind": "note", "text": n, "section": None} for n in notes]
    return {
        "id": pair_id(ref_card.uid, copy_card.uid), "flow": flow, "group": group, "reference_role": reference_role,
        "reference": ref_info, "copy": copy_info, "action": action, "relation": relation, "band": p.band,
        "scores": {**p.facets, "headline": p.headline, "containment": p.measure.containment, "ref_backed_measures": p.measure.ref_backed},
        "flags": flags, "notes": list(notes),
        "measures": _measures(engine, p, ref, copy), "relationships": _relationships(ref_card, copy_card),
        "columns": _columns(ref_card, copy_card), "tables": _tables(ref_card, copy_card),
        "sources": _sources(ref_card, copy_card, p), "security": _security(ref_card, copy_card),
        "other": _other(ref_card, copy_card),
    }  # fmt: skip


# ---- collecting the records of a run ------------------------------------------------------------
def collect_all(res, info: Callable[[int], dict]) -> list[dict]:
    """Evidence for the all-vs-all flow: each cluster member versus its keeper, then the neutral review pairs."""
    engine = res.engine
    out: list[dict] = []
    for rec in res.recs:
        keeper = engine.cards[rec.keeper]
        group = {"id": group_id(keeper.uid), "label": f"keep {keeper.name} ({keeper.workspace})"}
        for m in rec.members:
            pair = engine.pair(m.idx, rec.keeper)
            out.append(build_pair_evidence(engine, rec.keeper, m.idx, flow="all", reference_role="keeper", group=group,
                                           ref_info=info(rec.keeper), copy_info=info(m.idx), action=m.action, relation=m.band,
                                           drift=list(zip(m.drift_kinds, m.drift)), notes=list(pair.warnings)))  # fmt: skip
    group = {"id": group_id("review-pairs"), "label": "Related / needs review"}
    for p in res.review_pairs[:MAX_REVIEW_PAIRS]:
        out.append(build_pair_evidence(engine, p.i, p.j, flow="all", reference_role="pair", group=group, ref_info=info(p.i),
                                       copy_info=info(p.j), action=None, relation=p.band, drift=[], notes=list(p.warnings)))  # fmt: skip
    return out


def collect_gold(res, info: Callable[[int], dict]) -> list[dict]:
    """Evidence for the gold flow: each related incubation model versus its gold model."""
    engine = res.engine
    out: list[dict] = []
    for g in res.groups:
        gold = engine.cards[g.gold]
        group = {"id": group_id(gold.uid), "label": f"gold {gold.name} ({gold.workspace})"}
        for m in [*g.copies, *g.partial]:
            out.append(build_pair_evidence(engine, g.gold, m.idx, flow="gold", reference_role="gold", group=group,
                                           ref_info=info(g.gold), copy_info=info(m.idx), action=m.action, relation=m.relation,
                                           drift=list(zip(m.drift_kinds, m.drift)), notes=list(m.notes)))  # fmt: skip
    return out
