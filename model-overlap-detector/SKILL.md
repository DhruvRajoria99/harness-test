---
name: model-overlap-detector
description: >
  Finds duplicate Power BI / Fabric semantic models and tells you which copy to
  keep, who owns each copy and whether it is still refreshed. Two flows: all-vs-all
  (every model in the chosen workspaces against every other) and gold-vs-incubation
  (the authoritative models of a gold workspace, all of them or a chosen subset,
  against the copies users made in incubation workspaces). Compares measures (DAX),
  schema, data sources and relationships, reads refresh history and owners, and
  writes a dashboard, report, CSV work-list and JSON, plus an evidence page with the
  exact differences behind each flag (which measures, relationships, columns,
  sources or RLS roles differ). Use when asked to find
  duplicate or overlapping semantic models, to check which user models copy a gold
  model, to find stale copies that could be retired, or to list the owners of copies.
  Read-only: never changes, moves or deletes a model; a human confirms every action.
test: pytest tests -v
version: "0.1.0"
category: Data Engineering
author: Yogi P (v-yogipatil)
---

# model-overlap-detector

Reads semantic-model definitions, owners and refresh history from Fabric, scores every pair of models and groups the real duplicates. Pure Python standard library. Run everything from the repo root.

`<OD>` below is `.github/skills/model-overlap-detector/scripts/run.py`. Sign in first with `az login` and pass `--auth az` (the default `--auth auto` opens a browser sign-in if `azure-identity` is installed, otherwise it uses `az`).

Reports contain real tenant metadata (model names, owners, DAX). Without `--out`, `scan` writes to `.modeldev/overlap-detector/` (git-ignored). Never write them into a tracked folder and never commit them.

## Pick the flow

| The user wants | Flow |
|---|---|
| "Which models in these workspaces duplicate each other?" | **All-vs-all**: every model against every other, a keeper is elected (the freshest copy) |
| "Which user models copy our gold models?" | **Gold vs incubation**: gold is always the keeper, only gold x incubation pairs are compared |
| "Only compare 5 of our 10 gold models" | Gold flow with `--gold-model` |

## Commands

```text
# What can I see? / what does the refresh API return for these models?
python "<OD>" workspaces --auth az
python "<OD>" probe --workspace "<ws>" --auth az

# All-vs-all (names, ids, patterns with * and ?; repeat --workspace; or --workspaces-file FILE)
python "<OD>" scan --workspace "Finance" --workspace "Sales*" --auth az

# Gold vs incubation: every model of the gold workspace(s) against the incubation workspace(s)
python "<OD>" scan --gold-workspace "Gold" --incubation-workspace "Incubation A" --incubation-workspace "Incubation B" --auth az

# ...with only some gold models (name, id, "workspace/name" or pattern; repeat, or --gold-models-file FILE)
python "<OD>" scan --gold-workspace "Gold" --gold-model "Revenue Model" --gold-model "Margin*" --incubation-workspace "Incubation*" --auth az

# Offline, from exported TMDL laid out <root>/<workspace>/<name>.SemanticModel/definition/...
python "<OD>" scan --models-dir <folder>
python "<OD>" scan --gold-dir <gold-folder> --incubation-dir <incubation-folder> [--gold-model "Name"]
```

Giving any `--gold-*` option switches to the gold flow. A workspace may be both gold and incubation when `--gold-model` picks the gold models: the picked ones are gold and the workspace's other models are the incubation side.

| Option | Meaning |
|---|---|
| `--stale-days N` | a copy with no successful refresh within N days is stale (default 7) |
| `--no-refresh` | skip refresh history (every refreshable model becomes `unknown`) |
| `--no-owner` | skip the owner lookup |
| `--no-evidence` | do not write `evidence.html` / `evidence.json` (the summary then has no evidence links) |
| `--cache DIR` | cache downloaded definitions (use `.modeldev/overlap-detector/cache`) |
| `--out DIR` | output folder (default `.modeldev/overlap-detector`) |
| `--workers N` | parallel downloads (default 6; lower it for a gentler run) |
| `--blocking auto/on/off` | skip unlikely pairs; automatic above 150 models |

Exit codes: `0` done, `1` nothing found or API/auth error, `2` bad options (nothing was downloaded).

## Input files (instead of repeating flags)

Any list of names can come from a text file: one name per line.

| Option | The file lists |
|---|---|
| `--workspaces-file FILE` (alias `--incubation-workspaces-file`) | workspaces to scan; in the gold flow, the incubation workspaces |
| `--gold-workspaces-file FILE` | the gold workspaces |
| `--gold-models-file FILE` | the gold models to use (name, id, `workspace/name` or a `*` / `?` pattern) |

```text
# gold-workspaces.txt   (blank lines and whole-line # comments are ignored; spaces around a name are trimmed)
Gold
Gold - Finance
```

```text
python "<OD>" scan --gold-workspaces-file gold-workspaces.txt --incubation-workspaces-file incubation.txt --gold-models-file gold-models.txt --auth az
```

A file can be combined with flags (the flags come first). Notepad and PowerShell 5.1 files work as saved (UTF-8 with or without BOM, UTF-16). A missing or unreadable file stops the run with exit code 2. The names are internal, so keep the files outside tracked folders (for example under `.modeldev/`).

## Read the result

Open `dashboard.html`, or `report.md` for text. `worklist.csv` is one row per model for the clean-up team (it includes the owner, creation date and link); `results.json` is for automation.

**Evidence.** `dashboard.html` is the summary. Each flagged row has an `evidence →` link and each drift sentence (for example "6 relationship(s) the keeper lacks") has a `details →` link to the exact items in `evidence.html`: changed measures with the two DAX texts side by side, relationships, columns, tables, sources and RLS roles. `evidence.json` holds the same data for automation. Keep the files in one folder (the links are relative). They contain DAX and filter expressions, so share the summary alone if the evidence must stay private. A section that is missing means no readable difference was found, not proof that the models are equal.

| Action | Meaning | What to do |
|---|---|---|
| `RETIRE_CANDIDATE` | identical to the keeper (gold), nothing differs, not refreshed within the window | confirm no reports use it, tell the owner, then retire |
| `CONSOLIDATE` | identical but still refreshed | move its users to the keeper first |
| `REVIEW_CONFLICT` | differs from the keeper (different logic, data source, relationships, extra measures, RLS...) | the owner decides; never retire blindly |
| `VERIFY` | freshness unknown (no permission, Direct Lake, offline) | get the missing information first |

In the gold flow, partial overlaps are listed without an action, "copies by owner" shows who to contact, and gold models with no copies are listed too.

## Rules

- **Read-only.** It never writes to Fabric and never deletes. Report findings; the human acts.
- **Absence of evidence is not evidence.** `unknown` is never treated as stale; a model is only a retirement candidate when nothing differs from the keeper.
- **Fresh is not used.** Before anyone retires a model, check its reports and users and contact the owner (the `owner` column).
- Refresh history needs Write permission on the model; owners come from one Power BI request per workspace. Anything unreadable is shown as `unknown` / `owner unknown` and never stops the scan.
- A `--gold-model` selector that matches nothing stops the run before any download and lists the models that exist.
- Do not paste report contents into Jira, PRs or chat beyond what the user asked for: they hold internal model names and DAX.

## References

Read only what the task needs. In these pages `python -m overlap_detector <command>` means `python "<OD>" <command>`.

| File | Read it for |
|---|---|
| [references/README.md](references/README.md) | index and the one rule behind every decision |
| [references/01-concepts-and-idea.md](references/01-concepts-and-idea.md) | vocabulary and a worked example |
| [references/02-getting-started.md](references/02-getting-started.md) | permissions, sign-in, first scan |
| [references/03-execution-flow.md](references/03-execution-flow.md) | what happens step by step |
| [references/04-algorithms.md](references/04-algorithms.md) | how models are compared, with numbers |
| [references/05-decisions-and-reports.md](references/05-decisions-and-reports.md) | actions, drift, freshness, the output files, the pre-retirement checklist |
| [references/06-reference-and-faq.md](references/06-reference-and-faq.md) | every option, thresholds, code map, limits, troubleshooting |
| [references/07-gold-vs-incubation.md](references/07-gold-vs-incubation.md) | the gold flow: options, choosing gold models, owners, example |

Tests: `pytest .github/skills/model-overlap-detector/tests -q` (178 tests, no network).
