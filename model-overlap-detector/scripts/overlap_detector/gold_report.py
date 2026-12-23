"""Reports for the gold-vs-incubation flow: results.json, worklist.csv, report.md and dashboard.html."""

from __future__ import annotations

import csv
import html
import json
from pathlib import Path

from overlap_detector.evidence import SECTION_OF_KIND, collect_gold, pair_id
from overlap_detector.freshness import FRESH, NOT_APPLICABLE, STALE, UNKNOWN
from overlap_detector.gold import GoldMatch, GoldResult
from overlap_detector.recommend import ACT_CONFLICT, ACT_CONSOLIDATE, ACT_RETIRE, ACT_VERIFY
from overlap_detector.report import STYLE, _BADGE, _FRESH, _iso, _model_dict, ev_link, safe_url, who

_PARTIAL_COLOR = "#8e6bb0"
_ACTIONS = (ACT_RETIRE, ACT_CONSOLIDATE, ACT_CONFLICT, ACT_VERIFY)


def _match_dict(res: GoldResult, m: GoldMatch, gold_uid: str, ev=None) -> dict:  # noqa: ANN001
    cards, fresh = res.cards, res.freshness
    card = cards[m.idx]
    pid = pair_id(gold_uid, card.uid)
    return {
        **_model_dict(card, fresh[card.uid]), "action": m.action, "relation": m.relation, "band": m.band,
        "headline": m.headline, "measure_similarity": m.measure_similarity, "matched_measures": m.matched_measures,
        "reasons": m.reasons, "drift": m.drift, "notes": m.notes,
        "drift_kinds": m.drift_kinds, "evidence_id": pid, "evidence_url": ev_link(ev, pid),
        "drift_urls": [ev_link(ev, pid, SECTION_OF_KIND.get(k)) for k in m.drift_kinds],
        "also_resembles": [
            {"gold": cards[a.gold].label, "gold_id": cards[a.gold].uid, "band": a.band, "headline": a.headline} for a in m.also
        ],
    }  # fmt: skip


def gold_to_dict(res: GoldResult, ev=None) -> dict:  # noqa: ANN001  # pylint: disable=too-many-locals
    """Machine-readable results. ``ev`` (an ``EvidenceIndex``) adds links to the evidence page."""
    cards, fresh = res.cards, res.freshness

    def model(i: int) -> dict:
        return _model_dict(cards[i], fresh[cards[i].uid])

    groups = [
        {
            "gold": model(g.gold),
            "copies": [_match_dict(res, m, cards[g.gold].uid, ev) for m in g.copies],
            "partial_overlaps": [_match_dict(res, m, cards[g.gold].uid, ev) for m in g.partial],
        }
        for g in res.groups
    ]
    counts = res.action_counts()
    partial = sum(len(g.partial) for g in res.groups)

    by_owner: dict[str, dict] = {}
    for g in res.groups:
        for kind, items in (("copy", g.copies), ("partial", g.partial)):
            for m in items:
                o = by_owner.setdefault(cards[m.idx].owner or "owner unknown",
                                        {"owner": cards[m.idx].owner or "owner unknown", "copies": 0, "partial_overlaps": 0,
                                         **{a: 0 for a in _ACTIONS}, "models": []})  # fmt: skip
                o["copies" if kind == "copy" else "partial_overlaps"] += 1
                if m.action:
                    o[m.action] += 1
                o["models"].append(f"{cards[m.idx].name} ({cards[m.idx].workspace}) -> gold: {cards[g.gold].name}")
    owners = sorted(by_owner.values(), key=lambda o: (-(o["copies"] + o["partial_overlaps"]), o["owner"]))

    return {
        "mode": "gold",
        "generated_at": _iso(res.generated_at),
        "settings": {"stale_days": res.settings.stale_days, "blocking_used": res.blocking_used, "gold_selection": res.gold_selection},
        "summary": {
            "gold_models": sum(1 for g in res.groups), "incubation_models": res.n_incubation,
            "gold_with_copies": sum(1 for g in res.groups if g.found), "gold_without_copies": sum(1 for g in res.groups if not g.found),
            "copies_found": sum(counts.values()), "retire_candidates": counts.get(ACT_RETIRE, 0),
            "consolidate": counts.get(ACT_CONSOLIDATE, 0), "review_conflict": counts.get(ACT_CONFLICT, 0),
            "verify": counts.get(ACT_VERIFY, 0), "partial_overlaps": partial, "built_on_gold": len(res.built_on_gold),
            "incubation_unmatched": len(res.unmatched), "system_excluded": res.system_excluded,
            "pairs_scored": res.pairs_scored, "unscored": len(res.unscored),
            "freshness": {s: sum(f.state == s for f in fresh.values()) for s in (FRESH, STALE, UNKNOWN, NOT_APPLICABLE)},
        },
        "gold_models": groups,
        "owners": owners,
        "built_on_gold": [{"gold": model(g), "model": model(i)} for g, i in res.built_on_gold],
        "incubation_unmatched": [model(i) for i in res.unmatched],
        "unscored": [{"workspace": u.workspace, "model": u.model, "reason": u.reason, "role": u.role} for u in res.unscored],
    }


def write_gold_csv(data: dict, path: Path) -> None:
    """One row per related incubation model: the cleanup / outreach work-list."""
    cols = ["gold_model", "gold_workspace", "gold_owner", "gold_model_id", "kind", "action", "relation", "band",
            "similarity_to_gold", "headline", "incubation_workspace", "incubation_model", "incubation_model_id", "owner",
            "created", "web_url", "freshness", "last_success", "days_since_success", "storage_modes", "reasons", "drift",
            "notes", "also_resembles", "evidence_link"]  # fmt: skip
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for g in data["gold_models"]:
            gold = g["gold"]
            for kind, items in (("copy", g["copies"]), ("partial overlap", g["partial_overlaps"])):
                for m in items:
                    w.writerow({
                        "gold_model": gold["name"], "gold_workspace": gold["workspace"], "gold_owner": gold.get("owner") or "",
                        "gold_model_id": gold["id"], "kind": kind, "action": m["action"] or "", "relation": m["relation"],
                        "band": m["band"], "similarity_to_gold": m["measure_similarity"], "headline": m["headline"],
                        "incubation_workspace": m["workspace"], "incubation_model": m["name"], "incubation_model_id": m["id"],
                        "owner": m.get("owner") or "", "created": m.get("created") or "", "web_url": m.get("web_url") or "",
                        "freshness": m["freshness"]["state"], "last_success": m["freshness"]["last_success"],
                        "days_since_success": m["freshness"]["days_since_success"], "storage_modes": "/".join(m["storage_modes"]),
                        "reasons": " | ".join(m["reasons"]), "drift": " | ".join(m["drift"]), "notes": " | ".join(m["notes"]),
                        "also_resembles": " | ".join(f"{a['gold']} ({a['band']}, {a['headline']:.2f})" for a in m["also_resembles"]),
                        "evidence_link": m.get("evidence_url") or "",
                    })  # fmt: skip


def _also(m: dict) -> str:
    return "; ".join(f"{a['gold']} ({a['band']}, {a['headline']:.2f})" for a in m["also_resembles"])


def gold_to_markdown(data: dict) -> str:  # pylint: disable=too-many-locals
    """Human-readable report."""
    s = data["summary"]
    out = [
        "# Semantic Model Overlap Detector - gold vs incubation report", "",
        f"Compared **{s['gold_models']}** gold models with **{s['incubation_models']}** incubation models "
        f"({s['pairs_scored']} pairs scored) - stale window: **{data['settings']['stale_days']:g} days**. "
        "Gold is the authority; decision support only, a human confirms every action.",
        *([f"Gold models were selected with: {', '.join(data['settings']['gold_selection'])}"] if data["settings"].get("gold_selection") else []),
        "",
        "## Summary",
        f"- Gold models with copies: **{s['gold_with_copies']}** · without copies: {s['gold_without_copies']}",
        f"- Copies found: **{s['copies_found']}** - retirement candidates: **{s['retire_candidates']}** · consolidate: {s['consolidate']} · "
        f"conflicts to review: {s['review_conflict']} · verify: {s['verify']}",
        f"- Partial overlaps (review): {s['partial_overlaps']} · built on gold (consumers): {s['built_on_gold']} · "
        f"incubation models with no copy relationship to gold: {s['incubation_unmatched']}",
        f"- System models excluded: {s['system_excluded']} · not analysed: {s['unscored']}",
        "", "## 1. Gold models and their copies", "",
    ]  # fmt: skip
    with_copies = [g for g in data["gold_models"] if g["copies"] or g["partial_overlaps"]]
    if not with_copies:
        out.append("_No incubation model resembles a gold model._")
    for n, g in enumerate(with_copies, 1):
        gold = g["gold"]
        warn = " - **gold itself is not freshly refreshed**" if gold["freshness"]["state"] == STALE else ""
        out += [f"### G{n} - gold `{gold['name']}` ({gold['workspace']}, {who(gold)}){warn}",
                f"Gold freshness: {gold['freshness']['state']} ({gold['freshness']['reason']})", ""]  # fmt: skip
        for m in g["copies"]:
            ev_md = f" - [evidence]({m['evidence_url']})" if m.get("evidence_url") else ""
            out.append(f"- **{m['action']}** `{m['name']}` ({m['workspace']}, {who(m)}) - {m['relation']}, {m['band']}, similarity {m['measure_similarity']:.2f}, "
                       f"freshness **{m['freshness']['state']}** ({m['freshness']['reason']}){ev_md}")  # fmt: skip
            urls = m.get("drift_urls") or [None] * len(m["drift"])
            out += [f"  - drift: {d}" + (f" ([details]({u}))" if u else "") for d, u in zip(m["drift"], urls)]
            if m["also_resembles"]:
                out.append(f"  - also resembles: {_also(m)}")
        if g["partial_overlaps"]:
            out += ["", "Partial overlaps (no action, review):"]
            for m in g["partial_overlaps"]:
                ev_md = f" - [evidence]({m['evidence_url']})" if m.get("evidence_url") else ""
                out.append(f"- `{m['name']}` ({m['workspace']}, {who(m)}) - {m['relation']}, headline {m['headline']:.2f}, freshness {m['freshness']['state']}"
                           + (f"; {'; '.join(m['notes'])}" if m["notes"] else "") + ev_md)  # fmt: skip
                if m["also_resembles"]:
                    out.append(f"  - also resembles: {_also(m)}")
        out.append("")
    out += ["## 2. Gold models with no copies found", ""]
    out += [f"- `{g['gold']['name']}` ({g['gold']['workspace']}, {who(g['gold'])})" for g in data["gold_models"] if not g["copies"] and not g["partial_overlaps"]] or ["_None._"]  # fmt: skip
    out += ["", "## 3. Copies by owner (who to contact)", ""]
    if data["owners"]:
        out += ["| owner | copies | retire | consolidate | conflict | verify | partial overlaps |", "|---|---|---|---|---|---|---|"]
        out += [f"| {o['owner']} | {o['copies']} | {o[ACT_RETIRE]} | {o[ACT_CONSOLIDATE]} | {o[ACT_CONFLICT]} | {o[ACT_VERIFY]} | {o['partial_overlaps']} |" for o in data["owners"]]  # fmt: skip
    else:
        out.append("_None._")
    out += ["", "## 4. Built on gold (consumers, not copies)", ""]
    out += [f"- `{b['model']['name']}` ({b['model']['workspace']}, {who(b['model'])}) is built on gold `{b['gold']['name']}`" for b in data["built_on_gold"]] or ["_None._"]  # fmt: skip
    out += ["", "## 5. Incubation models with no copy relationship to gold", ""]
    out += [f"- `{m['name']}` ({m['workspace']}, {who(m)})" for m in data["incubation_unmatched"]] or ["_None._"]
    out += ["", "## 6. Not analysed", ""]
    out += [f"- {'[' + u['role'] + '] ' if u['role'] else ''}`{u['workspace']}/{u['model']}` - {u['reason']}" for u in data["unscored"]] or ["_None._"]
    return "\n".join(out) + "\n"


def gold_to_html(data: dict) -> str:  # pylint: disable=too-many-locals
    """Self-contained dashboard."""
    e = html.escape
    s = data["summary"]

    def badge(text: str, color: str) -> str:
        return f'<span class="b" style="background:{color}">{e(text)}</span>'

    def kpi(label: str, value, color: str = "#2c3e50") -> str:  # noqa: ANN001
        return f'<div class="k"><div class="v" style="color:{color}">{value}</div><div>{e(label)}</div></div>'

    def fresh_cell(fr: dict) -> str:
        return badge(fr["state"], _FRESH[fr["state"]]) + f' <small>{e(fr["reason"])}</small>'

    def name_cell(m: dict) -> str:
        name = e(m["name"])
        if (url := safe_url(m.get("web_url"))) is not None:
            name = f'<a href="{e(url)}" target="_blank" rel="noopener">{name}</a>'
        return f'{name}<br><small>{e(m["workspace"])} · {e(who(m))}</small>'

    def link(url: str | None, text: str = "details →") -> str:
        return f' <a href="{e(url)}">{e(text)}</a>' if url else ""

    def action_cell(m: dict, badge_html: str) -> str:
        return badge_html + (f"<br>{link(m.get('evidence_url'), 'evidence →').strip()}" if m.get("evidence_url") else "")

    sections = []
    for n, g in enumerate((g for g in data["gold_models"] if g["copies"] or g["partial_overlaps"]), 1):
        gold = g["gold"]
        warn = " - gold itself not freshly refreshed" if gold["freshness"]["state"] == STALE else ""
        rows = [f'<tr class="keep"><td>{badge("GOLD", _BADGE["KEEP"])}</td><td>{name_cell(gold)}</td><td>-</td><td>{fresh_cell(gold["freshness"])}</td><td></td></tr>']
        for m in g["copies"]:
            urls = m.get("drift_urls") or [None] * len(m["drift"])
            why = "<br>".join([e(x) for x in m["reasons"]] + [f"drift: {e(d)}{link(u)}" for d, u in zip(m["drift"], urls)] + ([e(f"also resembles: {_also(m)}")] if m["also_resembles"] else []))
            rows.append(f'<tr id="row-{e(m["evidence_id"])}"><td>{action_cell(m, badge(m["action"], _BADGE[m["action"]]))}</td><td>{name_cell(m)}</td><td>{m["measure_similarity"]:.2f}<br><small>{e(m["relation"])}</small></td>'
                        f'<td>{fresh_cell(m["freshness"])}</td><td><small>{why}</small></td></tr>')  # fmt: skip
        for m in g["partial_overlaps"]:
            why = "<br>".join(e(x) for x in m["reasons"] + m["notes"] + ([f"also resembles: {_also(m)}"] if m["also_resembles"] else []))
            rows.append(f'<tr id="row-{e(m["evidence_id"])}"><td>{action_cell(m, badge("PARTIAL", _PARTIAL_COLOR))}</td><td>{name_cell(m)}</td><td>{m["headline"]:.2f}<br><small>{e(m["relation"])}</small></td>'
                        f'<td>{fresh_cell(m["freshness"])}</td><td><small>{why}</small></td></tr>')  # fmt: skip
        sections.append(f'<section class="c"><h3>G{n} <small>{len(g["copies"])} copies, {len(g["partial_overlaps"])} partial{warn}</small></h3>'
                        f'<table><tr><th>Role / action</th><th>Model · workspace · owner</th><th>Similarity</th><th>Refresh</th><th>Why</th></tr>{"".join(rows)}</table></section>')  # fmt: skip
    no_copies = "".join(f'<li>{name_cell(g["gold"])}</li>' for g in data["gold_models"] if not g["copies"] and not g["partial_overlaps"])
    owners = "".join(
        f'<tr><td>{e(o["owner"])}</td><td>{o["copies"]}</td><td>{o[ACT_RETIRE]}</td><td>{o[ACT_CONSOLIDATE]}</td><td>{o[ACT_CONFLICT]}</td><td>{o[ACT_VERIFY]}</td>'
        f'<td>{o["partial_overlaps"]}</td><td><small>{e("; ".join(o["models"]))}</small></td></tr>' for o in data["owners"]
    )  # fmt: skip
    built = "".join(f'<li>{name_cell(b["model"])} built on gold <b>{e(b["gold"]["name"])}</b></li>' for b in data["built_on_gold"])
    unmatched = "".join(f'<li>{name_cell(m)}</li>' for m in data["incubation_unmatched"])
    unscored = "".join(f'<li>{e("[" + u["role"] + "] " if u["role"] else "")}{e(u["workspace"])}/{e(u["model"])} - {e(u["reason"])}</li>' for u in data["unscored"])
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Gold vs incubation - Semantic Model Overlap Detector</title>
<style>{STYLE}</style></head><body>
<h1>Gold vs incubation</h1><div><small>Generated {e(data["generated_at"])} · stale window {data["settings"]["stale_days"]:g} days · gold is the authority{e(" · gold models selected with: " + ", ".join(data["settings"]["gold_selection"])) if data["settings"].get("gold_selection") else ""} · decision support - a human confirms every action</small></div>
<div class="kp">{kpi("gold models", s["gold_models"])}{kpi("incubation models", s["incubation_models"])}{kpi("gold with copies", s["gold_with_copies"])}{kpi("copies found", s["copies_found"])}
{kpi("retire candidates", s["retire_candidates"], "#c0392b")}{kpi("consolidate", s["consolidate"], "#2e86c1")}{kpi("conflicts", s["review_conflict"], "#d68910")}{kpi("verify", s["verify"], "#7f8c8d")}
{kpi("partial overlaps", s["partial_overlaps"], _PARTIAL_COLOR)}{kpi("not analysed", s["unscored"])}</div>
<h2>Gold models and their copies</h2>{"".join(sections) or "<p>No incubation model resembles a gold model.</p>"}
<h2>Copies by owner (who to contact)</h2><table><tr><th>Owner</th><th>Copies</th><th>Retire</th><th>Consolidate</th><th>Conflict</th><th>Verify</th><th>Partial</th><th>Models</th></tr>{owners or "<tr><td colspan=8>None.</td></tr>"}</table>
<h2>Gold models with no copies found</h2><ul>{no_copies or "<li>None.</li>"}</ul>
<h2>Built on gold (consumers, not copies)</h2><ul>{built or "<li>None.</li>"}</ul>
<h2>Incubation models with no copy relationship to gold</h2><ul>{unmatched or "<li>None.</li>"}</ul>
<h2>Not analysed</h2><ul>{unscored or "<li>None.</li>"}</ul></body></html>"""


def write_gold_reports(res: GoldResult, out_dir: Path, *, evidence: bool = True) -> dict[str, Path]:
    """Write all report files and return their paths. With ``evidence`` the summary links to ``evidence.html``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    ev = None
    if evidence:
        from overlap_detector.evidence_report import write_evidence  # lazy: that module imports report.STYLE

        ev = write_evidence(collect_gold(res, lambda i: _model_dict(res.cards[i], res.freshness[res.cards[i].uid])), out_dir, title="Evidence: gold vs incubation")
    data = gold_to_dict(res, ev)
    paths = {name: out_dir / name for name in ("results.json", "worklist.csv", "report.md", "dashboard.html")}
    if ev is not None:
        paths["evidence.html"], paths["evidence.json"] = out_dir / "evidence.html", out_dir / "evidence.json"
    paths["results.json"].write_text(json.dumps(data, indent=2), encoding="utf-8")
    write_gold_csv(data, paths["worklist.csv"])
    paths["report.md"].write_text(gold_to_markdown(data), encoding="utf-8")
    paths["dashboard.html"].write_text(gold_to_html(data), encoding="utf-8")
    return paths
