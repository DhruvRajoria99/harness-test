"""Reports: results.json, worklist.csv, report.md and a self-contained dashboard.html."""

from __future__ import annotations

import csv
import html
import json
from pathlib import Path

from overlap_detector.evidence import SECTION_OF_KIND, collect_all, pair_id
from overlap_detector.freshness import FRESH, NOT_APPLICABLE, STALE, UNKNOWN, Freshness
from overlap_detector.model import ModelCard
from overlap_detector.pipeline import Result
from overlap_detector.recommend import ACT_CONFLICT, ACT_CONSOLIDATE, ACT_RETIRE, ACT_VERIFY


def _iso(dt) -> str | None:  # noqa: ANN001
    return dt.isoformat(timespec="seconds") if dt else None


def ev_link(ev, pid: str, section: str | None = None) -> str | None:  # noqa: ANN001
    """URL of a pair's (or one section's) evidence, or None when there is no evidence page."""
    return ev.link(pid, section) if ev is not None else None


def _fresh_dict(f: Freshness) -> dict:
    return {
        "state": f.state, "reason": f.reason, "last_success": _iso(f.last_success),
        "last_status": f.last_status, "days_since_success": f.days_since_success,
    }  # fmt: skip


def _model_dict(card: ModelCard, f: Freshness) -> dict:
    return {
        "id": card.uid, "name": card.name, "workspace": card.workspace, "tables": len(card.tables),
        "measures": len(card.measures), "storage_modes": sorted(card.partition_modes),
        "has_rls": card.has_rls, "system_generated": card.system_generated, "freshness": _fresh_dict(f),
        "owner": card.owner, "created": card.created, "web_url": card.web_url,
    }  # fmt: skip


def who(m: dict) -> str:
    """Owner text for a model record (never blank, so a missing owner is visible)."""
    return m.get("owner") or "owner unknown"


def safe_url(url: str | None) -> str | None:
    """Only http(s) links are rendered as hyperlinks."""
    return url if url and url.lower().startswith(("https://", "http://")) else None


def to_dict(res: Result, ev=None) -> dict:  # noqa: ANN001  # pylint: disable=too-many-locals
    """Machine-readable results. ``ev`` (an ``EvidenceIndex``) adds links to the evidence page."""
    cards, fresh = res.cards, res.freshness
    actions = [m.action for r in res.recs for m in r.members]
    clusters = []
    for n, rec in enumerate(res.recs, 1):
        keeper = cards[rec.keeper]
        members = []
        for m in rec.members:
            pid = pair_id(keeper.uid, cards[m.idx].uid)
            members.append({
                **_model_dict(cards[m.idx], m.freshness), "action": m.action, "band": m.band,
                "similarity_to_keeper": m.similarity, "reasons": m.reasons, "drift": m.drift,
                "trimmed_copy": m.idx in rec.cluster.subsets,
                "drift_kinds": m.drift_kinds, "evidence_id": pid, "evidence_url": ev_link(ev, pid),
                "drift_urls": [ev_link(ev, pid, SECTION_OF_KIND.get(k)) for k in m.drift_kinds],
            })  # fmt: skip
        clusters.append(
            {
                "id": f"C{n}",
                "cohesion_avg": rec.cluster.cohesion_avg,
                "cohesion_min": rec.cluster.cohesion_min,
                "all_stale": rec.all_stale,
                "keeper": {**_model_dict(keeper, fresh[keeper.uid]), "basis": rec.keeper_basis},
                "members": members,
            }
        )  # fmt: skip
    return {
        "generated_at": _iso(res.generated_at),
        "settings": {"stale_days": res.settings.stale_days, "link_threshold": res.settings.link_threshold, "blocking_used": res.blocking_used},
        "summary": {
            "models": len(cards), "pairs_scored": len(res.pairs), "clusters": len(res.recs),
            "retire_candidates": actions.count(ACT_RETIRE), "consolidate": actions.count(ACT_CONSOLIDATE),
            "review_conflict": actions.count(ACT_CONFLICT), "verify": actions.count(ACT_VERIFY),
            "promotion_chains": len(res.chains), "exact_clone_groups": len(res.exact_groups),
            "system_generated": sum(c.system_generated for c in cards), "unscored": len(res.unscored),
            "freshness": {s: sum(f.state == s for f in fresh.values()) for s in (FRESH, STALE, UNKNOWN, NOT_APPLICABLE)},
        },
        "models": [_model_dict(c, fresh[c.uid]) for c in cards],
        "clusters": clusters,
        "promotion_chains": [
            {
                "family": ci.chain.family, "item": ci.chain.item, "environments": ci.chain.environments,
                "members": [m.label for m in ci.chain.members],
                "min_measure_similarity": ci.min_measure_similarity,
            }
            for ci in res.chains
        ],  # fmt: skip
        "review_pairs": [
            {
                "a": p.a.label, "b": p.b.label, "band": p.band, "headline": p.headline,
                "measure": p.facets["measure"], "schema": p.facets["schema"],
                "matched_measures": len(p.measure.matches), "conflicts": len(p.measure.conflicts),
                "notes": p.warnings, "evidence_id": pair_id(p.a.uid, p.b.uid), "evidence_url": ev_link(ev, pair_id(p.a.uid, p.b.uid)),
            }
            for p in res.review_pairs
        ],  # fmt: skip
        "unscored": [{"workspace": u.workspace, "model": u.model, "reason": u.reason} for u in res.unscored],
    }


def write_csv(data: dict, path: Path) -> None:
    """One row per cluster member (keeper included) - the cleanup worklist."""
    cols = ["cluster", "role", "action", "workspace", "model", "model_id", "owner", "created", "web_url", "keeper", "band",
            "similarity_to_keeper", "freshness", "last_success", "days_since_success", "storage_modes", "reasons", "drift",
            "evidence_link"]  # fmt: skip
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for c in data["clusters"]:
            k = c["keeper"]
            rows = [(k, "KEEP", "KEEP", "", None, [], [])] + [
                (m, "duplicate", m["action"], k["name"], m["similarity_to_keeper"], m["reasons"], m["drift"])
                for m in c["members"]
            ]
            for m, role, action, keeper, sim, reasons, drift in rows:
                w.writerow({
                    "cluster": c["id"], "role": role, "action": action, "workspace": m["workspace"], "model": m["name"],
                    "model_id": m["id"], "owner": m.get("owner") or "", "created": m.get("created") or "",
                    "web_url": m.get("web_url") or "", "keeper": keeper, "band": m.get("band", ""), "similarity_to_keeper": sim,
                    "freshness": m["freshness"]["state"], "last_success": m["freshness"]["last_success"],
                    "days_since_success": m["freshness"]["days_since_success"], "storage_modes": "/".join(m["storage_modes"]),
                    "reasons": " | ".join(reasons), "drift": " | ".join(drift), "evidence_link": m.get("evidence_url") or "",
                })  # fmt: skip


def to_markdown(data: dict) -> str:
    """Human-readable report."""
    s = data["summary"]
    f = s["freshness"]
    out = [
        "# Semantic Model Overlap Detector - report", "",
        f"Analysed **{s['models']}** models ({s['pairs_scored']} pairs scored) - stale window: **{data['settings']['stale_days']:g} days**. "
        "Decision support: a human confirms every action.", "",
        "## Summary",
        f"- Duplicate clusters: **{s['clusters']}** (exact-clone fingerprint groups: {s['exact_clone_groups']})",
        f"- Retirement candidates: **{s['retire_candidates']}** · consolidate: {s['consolidate']} · conflicts to review: {s['review_conflict']} · verify: {s['verify']}",
        f"- Freshness: fresh {f[FRESH]} · stale {f[STALE]} · unknown {f[UNKNOWN]} · not-applicable {f[NOT_APPLICABLE]}",
        f"- Promotion chains (dev/test/prod, not duplicates): {s['promotion_chains']} · system models excluded: {s['system_generated']} · not analysed: {s['unscored']}",
        "", "## 1. Duplicate clusters", "",
    ]  # fmt: skip
    if not data["clusters"]:
        out.append("_None found._")
    for c in data["clusters"]:
        k = c["keeper"]
        flag = " - **all copies stale: review the whole group**" if c["all_stale"] else ""
        out += [f"### {c['id']} - keep `{k['name']}` ({k['workspace']}, {who(k)}){flag}",
                f"Cohesion: mean {c['cohesion_avg']:.2f}, weakest pair {c['cohesion_min']:.2f}. Keeper basis: {k['basis']}", ""]  # fmt: skip
        for m in c["members"]:
            ev_md = f" - [evidence]({m['evidence_url']})" if m.get("evidence_url") else ""
            out.append(f"- **{m['action']}** `{m['name']}` ({m['workspace']}, {who(m)}) - {m['band']}, similarity {m['similarity_to_keeper']:.2f}, "
                       f"freshness **{m['freshness']['state']}** ({m['freshness']['reason']}){ev_md}")  # fmt: skip
            urls = m.get("drift_urls") or [None] * len(m["drift"])
            out += [f"  - drift: {d}" + (f" ([details]({u}))" if u else "") for d, u in zip(m["drift"], urls)]
        out.append("")
    out += ["## 2. Promotion chains (expected, no action)", ""]
    out += [f"- `{c['family']}` / `{c['item']}`: {', '.join(c['environments'])} (min measure similarity {c['min_measure_similarity']:.2f})" for c in data["promotion_chains"]] or ["_None._"]  # fmt: skip
    out += ["", "## 3. Related / needs review", ""]
    if data["review_pairs"]:
        out += ["| headline | band | measure | schema | matched | conflicts | pair | notes | evidence |", "|---|---|---|---|---|---|---|---|---|"]
        out += [f"| {p['headline']:.2f} | {p['band']} | {p['measure']:.2f} | {p['schema']:.2f} | {p['matched_measures']} | {p['conflicts']} | `{p['a']}` ~ `{p['b']}` | {'; '.join(p['notes'])} | "
                + (f"[details]({p['evidence_url']})" if p.get("evidence_url") else "") + " |" for p in data["review_pairs"]]  # fmt: skip
    else:
        out.append("_None._")
    out += ["", "## 4. Not analysed", ""]
    out += [f"- `{u['workspace']}/{u['model']}` - {u['reason']}" for u in data["unscored"]] or ["_None._"]
    return "\n".join(out) + "\n"


_BADGE = {ACT_RETIRE: "#c0392b", ACT_CONSOLIDATE: "#2e86c1", ACT_CONFLICT: "#d68910", ACT_VERIFY: "#7f8c8d", "KEEP": "#1e8449"}
_FRESH = {FRESH: "#1e8449", STALE: "#c0392b", UNKNOWN: "#7f8c8d", NOT_APPLICABLE: "#5d6d7e"}
STYLE = (  # shared by the all-vs-all and gold dashboards
    "body{font:14px Segoe UI,Arial,sans-serif;margin:24px;color:#2c3e50;background:#f6f8fa}h1{margin:0 0 4px}"
    ".kp{display:flex;gap:12px;flex-wrap:wrap;margin:16px 0}.k{background:#fff;border:1px solid #dde;border-radius:8px;padding:10px 16px;min-width:120px}"
    ".v{font-size:26px;font-weight:600}table{border-collapse:collapse;width:100%;background:#fff}"
    "th,td{border:1px solid #e1e4e8;padding:6px 8px;text-align:left;vertical-align:top}"
    "th{background:#eef1f4}.c{margin:18px 0}.b{color:#fff;border-radius:10px;padding:2px 8px;font-size:12px;white-space:nowrap}"
    ".keep{background:#eafaf1}small{color:#68727d}input{padding:6px;width:320px;margin:8px 0}"
)


def to_html(data: dict) -> str:  # pylint: disable=too-many-locals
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

    cards = []
    for c in data["clusters"]:
        k = c["keeper"]
        rows = [f'<tr class="keep"><td>{badge("KEEP", _BADGE["KEEP"])}</td><td>{name_cell(k)}</td>'
                f'<td>-</td><td>{fresh_cell(k["freshness"])}</td><td><small>{e(k["basis"])}</small></td></tr>']  # fmt: skip
        for m in c["members"]:
            urls = m.get("drift_urls") or [None] * len(m["drift"])
            why = "<br>".join([e(x) for x in m["reasons"]] + [f"drift: {e(d)}{link(u)}" for d, u in zip(m["drift"], urls)])
            rows.append(f'<tr id="row-{e(m["evidence_id"])}"><td>{badge(m["action"], _BADGE[m["action"]])}{"<br>" + link(m.get("evidence_url"), "evidence →").strip() if m.get("evidence_url") else ""}</td><td>{name_cell(m)}</td>'
                        f'<td>{m["similarity_to_keeper"]:.2f}<br><small>{e(m["band"])}</small></td><td>{fresh_cell(m["freshness"])}</td><td><small>{why}</small></td></tr>')  # fmt: skip
        warn = " - all copies stale" if c["all_stale"] else ""
        cards.append(f'<section class="c"><h3>{c["id"]} <small>cohesion {c["cohesion_avg"]:.2f} (weakest {c["cohesion_min"]:.2f}){warn}</small></h3>'
                     f'<table><tr><th>Action</th><th>Model</th><th>Similarity</th><th>Refresh</th><th>Why</th></tr>{"".join(rows)}</table></section>')  # fmt: skip
    review = "".join(
        f'<tr id="row-{e(p["evidence_id"])}"><td>{p["headline"]:.2f}</td><td>{e(p["band"])}</td><td>{p["measure"]:.2f}</td><td>{p["matched_measures"]}</td><td>{p["conflicts"]}</td>'
        f'<td>{e(p["a"])}<br>{e(p["b"])}</td><td><small>{e("; ".join(p["notes"]))}</small>{link(p.get("evidence_url"))}</td></tr>' for p in data["review_pairs"]
    )  # fmt: skip
    models = "".join(
        f'<tr><td>{e(m["name"])}</td><td>{e(m["workspace"])}</td><td>{e(who(m))}</td><td>{m["measures"]}</td><td>{e("/".join(m["storage_modes"]))}</td><td>{fresh_cell(m["freshness"])}</td></tr>'
        for m in data["models"]
    )  # fmt: skip
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Semantic Model Overlap Detector</title>
<style>{STYLE}</style></head><body>
<h1>Semantic Model Overlap Detector</h1><div><small>Generated {e(data["generated_at"])} · stale window {data["settings"]["stale_days"]:g} days · decision support - a human confirms every action</small></div>
<div class="kp">{kpi("models", s["models"])}{kpi("duplicate clusters", s["clusters"])}{kpi("retire candidates", s["retire_candidates"], "#c0392b")}{kpi("consolidate", s["consolidate"], "#2e86c1")}
{kpi("conflicts", s["review_conflict"], "#d68910")}{kpi("verify", s["verify"], "#7f8c8d")}{kpi("promotion chains", s["promotion_chains"])}{kpi("not analysed", s["unscored"])}</div>
<h2>Duplicate clusters</h2>{"".join(cards) or "<p>None found.</p>"}
<h2>Related / needs review</h2><table><tr><th>Headline</th><th>Band</th><th>Measure</th><th>Matched</th><th>Conflicts</th><th>Pair</th><th>Notes</th></tr>{review or "<tr><td colspan=7>None.</td></tr>"}</table>
<h2>All models</h2><input id="f" placeholder="filter models..." oninput="for(const r of document.querySelectorAll('#m tr.d'))r.style.display=r.textContent.toLowerCase().includes(this.value.toLowerCase())?'':'none'">
<table id="m"><tr><th>Model</th><th>Workspace</th><th>Owner</th><th>Measures</th><th>Mode</th><th>Refresh</th></tr>{models.replace("<tr>", '<tr class="d">')}</table></body></html>"""


def write_reports(res: Result, out_dir: Path, *, evidence: bool = True) -> dict[str, Path]:
    """Write all report files and return their paths. With ``evidence`` the summary links to ``evidence.html``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    ev = None
    if evidence:
        from overlap_detector.evidence_report import write_evidence  # lazy: that module imports report.STYLE

        ev = write_evidence(collect_all(res, lambda i: _model_dict(res.cards[i], res.freshness[res.cards[i].uid])), out_dir, title="Evidence")
    data = to_dict(res, ev)
    paths = {name: out_dir / name for name in ("results.json", "worklist.csv", "report.md", "dashboard.html")}
    if ev is not None:
        paths["evidence.html"], paths["evidence.json"] = out_dir / "evidence.html", out_dir / "evidence.json"
    paths["results.json"].write_text(json.dumps(data, indent=2), encoding="utf-8")
    write_csv(data, paths["worklist.csv"])
    paths["report.md"].write_text(to_markdown(data), encoding="utf-8")
    paths["dashboard.html"].write_text(to_html(data), encoding="utf-8")
    return paths
