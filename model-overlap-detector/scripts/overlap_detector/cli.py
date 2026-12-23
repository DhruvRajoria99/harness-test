"""Command line: ``scan`` (all-vs-all, or gold-vs-incubation), ``probe`` (refresh-API check) and ``workspaces``."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

from overlap_detector.auth import AuthError, TokenProvider
from overlap_detector.config import Settings
from overlap_detector.fabric_api import (
    ApiClient, ApiError, fetch_dataset_info, fetch_definitions, fetch_refresh_histories, list_models,
    list_workspaces, resolve_workspaces,
)  # fmt: skip
from overlap_detector.gold import analyze_gold
from overlap_detector.gold_report import write_gold_reports
from overlap_detector.pipeline import Unscored, analyze, compute_freshness, dedupe_labels
from overlap_detector.report import write_reports
from overlap_detector.selectors import select
from overlap_detector.tmdl import load_models_dir, parse_model


class UsageError(Exception):
    """Bad combination of options (exit code 2)."""


def _log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def _progress(label: str):  # noqa: ANN202
    def cb(done: int, total: int, name: str) -> None:
        if done == total or done % 10 == 0:
            _log(f"  {label}: {done}/{total}  ({name[:40]})")

    return cb


def _client(args: argparse.Namespace) -> ApiClient:
    return ApiClient(TokenProvider(args.auth, args.tenant))


def _read_text_file(path: str) -> str:
    """Read a selector file as Notepad (UTF-8, with or without BOM) or PowerShell 5.1 (UTF-16) writes it."""
    try:
        raw = Path(path).read_bytes()
    except OSError as err:
        raise UsageError(f"cannot read selector file {path}: {err.strerror or err}") from err
    try:
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            return raw.decode("utf-16")  # the codec consumes the BOM and picks the byte order
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as err:
        raise UsageError(f"selector file {path} is not UTF-8 or UTF-16 text; save it as UTF-8") from err


def _read_selectors(items: list[str] | None, file: str | None) -> list[str]:
    selectors = list(items or [])
    if file:
        lines = _read_text_file(file).splitlines()
        selectors += [ln.strip() for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]
    return selectors


def _selectors(args: argparse.Namespace) -> list[str]:
    """Workspaces to scan (in the gold flow: the incubation workspaces)."""
    return _read_selectors(args.workspace, getattr(args, "workspaces_file", None))


def _gold_selectors(args: argparse.Namespace) -> list[str]:
    return _read_selectors(getattr(args, "gold_workspace", None), getattr(args, "gold_workspaces_file", None))


def _gold_model_selectors(args: argparse.Namespace) -> list[str]:
    """Individual models to treat as gold (empty = every model of the gold workspaces)."""
    return _read_selectors(getattr(args, "gold_model", None), getattr(args, "gold_models_file", None))


def cmd_workspaces(args: argparse.Namespace) -> int:
    """List workspaces visible to the signed-in user."""
    for ws in list_workspaces(_client(args)):
        print(f"{ws.id}  {ws.name}")
    return 0


def cmd_probe(args: argparse.Namespace) -> int:
    """Show what the refresh-history API returns for each model (no analysis)."""
    api = _client(args)
    models = [m for ws in resolve_workspaces(api, _selectors(args)) for m in list_models(api, ws)]
    hist = fetch_refresh_histories(api, models, top=args.history_top)
    print(f"{'model':48} {'entries':>7}  {'last status':11} {'last refresh (UTC)':20} type / note")
    for m in sorted(models, key=lambda x: x.name.lower()):
        h, err = hist[m.id]
        if err:
            print(f"{m.name[:48]:48} {'-':>7}  {'ERROR':11} {'':20} {err[:70]}")
        elif not h:
            print(f"{m.name[:48]:48} {0:>7}  {'-':11} {'':20} no refresh recorded")
        else:
            print(f"{m.name[:48]:48} {len(h):>7}  {h[0].get('status', '?'):11} {(h[0].get('endTime') or h[0].get('startTime') or '')[:19]:20} {h[0].get('refreshType', '')}")
    return 0


# ---- shared online loading ---------------------------------------------------------------------------
def _export_models(api: ApiClient, models, settings: Settings, args: argparse.Namespace, role: str = ""):  # noqa: ANN001, ANN202
    """Download and parse the given models. Returns ``(cards, model_refs, unscored)``."""
    _log(f"exporting {len(models)} {role + ' ' if role else ''}semantic models ({settings.workers} workers)...")
    cache = Path(args.cache) if args.cache else None
    fetched = fetch_definitions(api, models, workers=settings.workers, cache_dir=cache,
                                refresh_cache=args.refresh_cache, progress=_progress(f"export {role}".strip()))  # fmt: skip
    cards, unscored = [], []
    for res in fetched:
        ref = res.model
        if res.files is None:
            unscored.append(Unscored(ref.workspace.name, ref.name, res.error or "export failed", role))
            continue
        card = parse_model(ref.name, ref.workspace.name, res.files, model_id=ref.id, workspace_id=ref.workspace.id)
        if card.tables:
            cards.append(card)
        else:
            unscored.append(Unscored(ref.workspace.name, ref.name, "no tables (empty / default model)", role))
    return cards, models, unscored


def _export_workspaces(api: ApiClient, workspaces, settings: Settings, args: argparse.Namespace, role: str = ""):  # noqa: ANN001, ANN202
    """Download and parse every model of ``workspaces``."""
    return _export_models(api, [m for ws in workspaces for m in list_models(api, ws)], settings, args, role)


def _attach_owners(api: ApiClient, workspaces, cards, args: argparse.Namespace) -> None:  # noqa: ANN001
    """Fill owner / created / link on each card (one Power BI request per workspace). Never fatal."""
    if args.no_owner:
        return
    info, errors = fetch_dataset_info(api, workspaces)
    for card in cards:
        if (d := info.get(card.model_id or "")) is not None:
            card.owner, card.created, card.web_url = d.owner, d.created, d.web_url
    for ws in workspaces:
        if ws.id in errors:
            _log(f"  owner details unavailable for {ws.name}: {errors[ws.id]}")
    unknown = sum(1 for c in cards if not c.owner)
    if unknown:
        _log(f"  owner unknown for {unknown} of {len(cards)} models")


def _read_histories(api: ApiClient, cards, models, settings: Settings, args: argparse.Namespace):  # noqa: ANN001, ANN202
    if args.no_refresh:
        return None
    _log(f"reading refresh history for {len(cards)} models...")
    by_id = {m.id: m for m in models}
    return fetch_refresh_histories(api, [by_id[c.uid] for c in cards], top=settings.history_top, progress=_progress("refresh"))


def _load_online(args: argparse.Namespace, settings: Settings):  # noqa: ANN202
    api = _client(args)
    workspaces = resolve_workspaces(api, _selectors(args))
    _log(f"workspaces: {', '.join(w.name for w in workspaces)}")
    cards, models, unscored = _export_workspaces(api, workspaces, settings, args)
    _attach_owners(api, workspaces, cards, args)
    return cards, _read_histories(api, cards, models, settings, args), unscored


def _load_gold_online(args: argparse.Namespace, settings: Settings):  # noqa: ANN202
    api = _client(args)
    gold_ws = resolve_workspaces(api, _gold_selectors(args))
    inc_ws = resolve_workspaces(api, _selectors(args))
    picks = _gold_model_selectors(args)

    gold_models = [m for ws in gold_ws for m in list_models(api, ws)]
    if picks:
        available = gold_models
        gold_models, missing = select(available, picks, lambda m: (m.name, m.workspace.name, m.id))
        if missing:
            names = sorted({m.name for m in available})
            raise UsageError(f"--gold-model matched no model in the gold workspaces: {', '.join(missing)}. "
                             f"Models there: {', '.join(names[:12])}{' ...' if len(names) > 12 else ''}")  # fmt: skip
    gold_ids = {m.id for m in gold_models}

    # A model that is gold is never also compared as incubation, so a workspace can be both: the models picked as
    # gold are the authority and its remaining models are incubation.
    all_inc = [m for ws in inc_ws for m in list_models(api, ws)]
    inc_models = [m for m in all_inc if m.id not in gold_ids]
    if all_inc and not inc_models:
        raise UsageError("no incubation model left to compare (every incubation model is also gold)")
    shared = [w.name for w in inc_ws if w.id in {g.id for g in gold_ws}]
    if shared:
        _log(f"note: {', '.join(shared)} is both a gold and an incubation workspace; models chosen as gold are not compared with themselves")
    _log(f"gold workspaces      : {', '.join(w.name for w in gold_ws)}")
    if picks:
        _log(f"gold models selected : {len(gold_models)} ({', '.join(m.name for m in gold_models[:8])}{'...' if len(gold_models) > 8 else ''})")
    _log(f"incubation workspaces: {', '.join(w.name for w in inc_ws)}")
    gold, gold_refs, gold_unscored = _export_models(api, gold_models, settings, args, "gold")
    inc, inc_refs, inc_unscored = _export_models(api, inc_models, settings, args, "incubation")
    workspaces = list({w.id: w for w in gold_ws + inc_ws}.values())
    _attach_owners(api, workspaces, gold + inc, args)
    histories = _read_histories(api, gold + inc, gold_refs + inc_refs, settings, args)
    return gold, inc, histories, gold_unscored + inc_unscored


# ---- scan flows ------------------------------------------------------------------------------------
def _settings(args: argparse.Namespace) -> Settings:
    return Settings(
        stale_days=args.stale_days, retention_days=args.retention_days, history_top=args.history_top,
        link_threshold=args.link_threshold, blocking=args.blocking, workers=args.workers,
    )  # fmt: skip


def _print_evidence(paths: dict) -> None:
    if "evidence.html" in paths:
        print(f"Evidence: {paths['evidence.html']}  (exact differences behind each flag; contains DAX, keep it private)")


def _scan_all(args: argparse.Namespace, settings: Settings) -> int:
    """Existing flow: every model is compared with every other model."""
    if args.models_dir:
        cards, histories, unscored = load_models_dir(Path(args.models_dir)), None, []
        _log(f"offline: loaded {len(cards)} models from {args.models_dir} (refresh history and owners not fetched)")
    elif _selectors(args):
        cards, histories, unscored = _load_online(args, settings)
    else:
        raise UsageError("give --workspace NAME (repeatable), --workspaces-file FILE, or --models-dir DIR")
    if not cards:
        _log("no semantic models with tables were found")
        return 1
    cards = dedupe_labels(cards)
    freshness = compute_freshness(cards, histories, settings, datetime.now(timezone.utc))
    res = analyze(cards, freshness, settings, unscored, progress=_log)
    paths = write_reports(res, Path(args.out), evidence=not args.no_evidence)
    s = [m.action for r in res.recs for m in r.members]
    print(f"Analysed {len(res.cards)} models ({len(res.pairs)} pairs scored).")
    print(f"  duplicate clusters   : {len(res.recs)}  (exact-clone groups: {len(res.exact_groups)})")
    for action in ("RETIRE_CANDIDATE", "CONSOLIDATE", "REVIEW_CONFLICT", "VERIFY"):
        print(f"  {action:<21}: {s.count(action)}")
    print(f"  promotion chains     : {len(res.chains)}   not analysed: {len(res.unscored)}")
    print(f"Reports: {paths['dashboard.html'].parent}")
    _print_evidence(paths)
    return 0


def _scan_gold(args: argparse.Namespace, settings: Settings) -> int:
    """Gold flow: every gold model is compared with every incubation model (only those pairs)."""
    picks = _gold_model_selectors(args)
    if not args.gold_dir and not _gold_selectors(args):
        raise UsageError("--gold-model / --gold-models-file choose models INSIDE the gold workspaces: "
                         "add --gold-workspace (or --gold-dir)")  # fmt: skip
    if args.gold_dir:
        if _gold_selectors(args) or _selectors(args):
            raise UsageError("--gold-dir is offline: pair it with --incubation-dir, not with workspace options")
        if not args.models_dir:
            raise UsageError("offline gold flow needs both --gold-dir and --incubation-dir")
        gold, inc = load_models_dir(Path(args.gold_dir)), load_models_dir(Path(args.models_dir))
        if picks:
            gold, missing = select(gold, picks, lambda c: (c.name, c.workspace, c.model_id))
            if missing:
                raise UsageError(f"--gold-model matched no model in --gold-dir: {', '.join(missing)}")
        histories, unscored = None, []
        _log(f"offline: {len(gold)} gold and {len(inc)} incubation models loaded (refresh history and owners not fetched)")
    else:
        if args.models_dir:
            raise UsageError("--incubation-dir is offline: pair it with --gold-dir, not with --gold-workspace")
        if not _selectors(args):
            raise UsageError("gold flow needs incubation workspaces: --incubation-workspace NAME (or --workspace), "
                             "or --incubation-workspaces-file FILE")  # fmt: skip
        gold, inc, histories, unscored = _load_gold_online(args, settings)
    if not gold:
        _log("no gold models with tables were found")
        return 1
    if not inc:
        _log("no incubation models with tables were found")
        return 1
    res = analyze_gold(gold, inc, histories, settings, unscored, progress=_log, gold_selection=picks)
    paths = write_gold_reports(res, Path(args.out), evidence=not args.no_evidence)
    counts = res.action_counts()
    with_copies = sum(1 for g in res.groups if g.found)
    print(f"Compared {res.n_gold} gold models with {res.n_incubation} incubation models ({res.pairs_scored} pairs scored).")
    print(f"  gold models with copies: {with_copies} of {len(res.groups)}")
    for action in ("RETIRE_CANDIDATE", "CONSOLIDATE", "REVIEW_CONFLICT", "VERIFY"):
        print(f"  {action:<21}: {counts.get(action, 0)}")
    print(f"  partial overlaps     : {sum(len(g.partial) for g in res.groups)}   built on gold: {len(res.built_on_gold)}"
          f"   unrelated incubation: {len(res.unmatched)}   not analysed: {len(res.unscored)}")  # fmt: skip
    print(f"Reports: {paths['dashboard.html'].parent}")
    _print_evidence(paths)
    return 0


def cmd_scan(args: argparse.Namespace) -> int:
    """Scan for duplicates: all-vs-all by default, gold-vs-incubation when a gold workspace / folder is given."""
    settings = _settings(args)
    if args.gold_workspace or args.gold_workspaces_file or args.gold_dir or args.gold_model or args.gold_models_file:
        return _scan_gold(args, settings)
    return _scan_all(args, settings)


def build_parser() -> argparse.ArgumentParser:
    """Create the argument parser."""
    p = argparse.ArgumentParser(prog="overlap-detector", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--auth", choices=["auto", "interactive", "device", "az"], default="auto",
                        help="sign-in method (auto = browser sign-in if azure-identity is installed, else az CLI)")  # fmt: skip
        sp.add_argument("--tenant", help="Entra tenant id (optional)")

    def targets(sp: argparse.ArgumentParser, gold_aliases: bool = False) -> None:
        ws = ["--workspace"] + (["--incubation-workspace"] if gold_aliases else [])
        files = ["--workspaces-file"] + (["--incubation-workspaces-file"] if gold_aliases else [])
        sp.add_argument(*ws, dest="workspace", action="append",
                        help="workspace name, id or pattern like 'CESBI_*' (repeatable). In the gold flow these are the INCUBATION workspaces")  # fmt: skip
        sp.add_argument(*files, dest="workspaces_file", help="text file with one workspace selector per line")

    w = sub.add_parser("workspaces", help="list workspaces you can access")
    common(w)
    w.set_defaults(func=cmd_workspaces)

    pr = sub.add_parser("probe", help="check what the refresh-history API returns (phase-0 validation)")
    common(pr)
    targets(pr)
    pr.add_argument("--history-top", type=int, default=20)
    pr.set_defaults(func=cmd_probe)

    sc = sub.add_parser(
        "scan",
        help="find duplicate models and flag stale copies (all-vs-all, or gold-vs-incubation with --gold-workspace)",
    )
    common(sc)
    targets(sc, gold_aliases=True)
    sc.add_argument("--gold-workspace", action="append",
                    help="GOLD workspace (name, id or pattern, repeatable). Turns on the gold flow: each gold model is "
                         "compared with the models of the incubation workspaces")  # fmt: skip
    sc.add_argument("--gold-workspaces-file", help="text file with one gold workspace selector per line")
    sc.add_argument("--gold-model", action="append",
                    help="only THESE models of the gold workspaces are gold (model name, id, 'workspace/name' or a * / ? pattern, "
                         "repeatable). Default: every model of the gold workspaces")  # fmt: skip
    sc.add_argument("--gold-models-file", help="text file with one gold model selector per line")
    sc.add_argument("--gold-dir", help="offline gold flow: folder laid out <root>/<workspace>/<name>.SemanticModel (pair with --incubation-dir)")
    sc.add_argument("--models-dir", "--incubation-dir", dest="models_dir",
                    help="offline: folder laid out as <root>/<workspace>/<name>.SemanticModel (in the gold flow: the incubation models)")  # fmt: skip
    sc.add_argument("--out", default="out", help="output folder")
    sc.add_argument("--stale-days", type=float, default=7.0, help="a copy with no successful refresh within N days is stale")
    sc.add_argument("--retention-days", type=float, default=None, help="set if your tenant truncates refresh history")
    sc.add_argument("--history-top", type=int, default=20, help="refresh entries to read per model")
    sc.add_argument("--no-refresh", action="store_true", help="skip refresh-history lookups")
    sc.add_argument("--no-owner", action="store_true", help="skip owner lookups (one Power BI request per workspace)")
    sc.add_argument("--no-evidence", action="store_true",
                    help="do not write evidence.html / evidence.json (the exact differences behind each flag); the summary then has no links")  # fmt: skip
    sc.add_argument("--blocking", choices=["auto", "on", "off"], default="auto")
    sc.add_argument("--link-threshold", type=float, default=0.55, help="average-linkage cut for clusters (all-vs-all flow only)")
    sc.add_argument("--workers", type=int, default=6)
    sc.add_argument("--cache", help="folder to cache exported definitions (contains tenant metadata!)")
    sc.add_argument("--refresh-cache", action="store_true", help="ignore cached definitions")
    sc.set_defaults(func=cmd_scan)
    return p


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except UsageError as err:
        _log(f"error: {err}")
        return 2
    except (AuthError, ApiError) as err:
        _log(f"error: {err}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
