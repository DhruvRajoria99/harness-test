# 2. Getting started

## Requirements

| Need | Detail |
|------|--------|
| Python | 3.11 or newer. The core uses only the standard library. |
| Sign-in | A Microsoft Entra account that can see the target workspaces. Either `pip install azure-identity` (browser sign-in) **or** the Azure CLI signed in with `az login`. |
| Read the definition | Needed per model to download its TMDL. In practice workspace **Contributor or higher**. Models you cannot read are listed under "Not analysed" with a reason; the scan continues. |
| Read refresh history | Power BI requires **Write permission on the semantic model**. Without it that model is shown as `unknown`, never as stale. |
| Read owners | One Power BI request per workspace lists every model with its owner (`configuredBy`). If it is not readable, owners show as `owner unknown` and the scan continues. |
| Network | Reaches `api.fabric.microsoft.com` and `api.powerbi.com`. |

No install step is required. Run from the project folder, or `pip install -e .` to get an
`overlap-detector` command.

## Your first scan in four commands

```powershell
cd "C:\Skills\Semantic Model Overlap Detector"

# 1. What can I see?
python -m overlap_detector workspaces

# 2. Dry check: what does the refresh API say about my models? (reads no definitions, changes nothing)
python -m overlap_detector probe --workspace "Finance"

# 3. The real scan
python -m overlap_detector scan --workspace "Finance" --workspace "Marketing" --out out

# 4. Open out\dashboard.html
```

Example progress output of step 3 (illustrative numbers):

```text
workspaces: Finance, Marketing
exporting 14 semantic models (6 workers)...
  export: 10/14  (Revenue Model)
  export: 14/14  (Pipeline Tracker)
reading refresh history for 14 models...
  refresh: 14/14  (3f2a...)
scoring all pairs of 14 models
Analysed 14 models (91 pairs scored).
  duplicate clusters   : 2  (exact-clone groups: 1)
  RETIRE_CANDIDATE     : 1
  CONSOLIDATE          : 1
  REVIEW_CONFLICT      : 0
  VERIFY               : 0
  promotion chains     : 0   not analysed: 0
Reports: out
```

## Choosing what to scan

```powershell
# Several workspaces: duplicates are found ACROSS them
python -m overlap_detector scan --workspace "Finance" --workspace "Marketing"

# Patterns (* and ?), names are case-insensitive, ids also work
python -m overlap_detector scan --workspace "Sales*"

# From a file, one selector per line, # starts a comment
python -m overlap_detector scan --workspaces-file workspaces.txt

# Change the freshness window (default 7 days)
python -m overlap_detector scan --workspace "Finance" --stale-days 30

# Skip refresh lookups (faster; every model becomes freshness "unknown" -> VERIFY)
python -m overlap_detector scan --workspace "Finance" --no-refresh
```

Scanning **several** workspaces together is what lets the tool tell a healthy `-dev / -prod`
chain from a real duplicate, and find copies that live in different teams' workspaces.

## Gold vs incubation (second flow)

If you have an authoritative "gold" workspace and incubation workspaces where users make copies,
name the gold side with `--gold-workspace`. The other workspaces are the incubation side.

```powershell
python -m overlap_detector scan --gold-workspace "Gold" --incubation-workspace "Incubation A" --incubation-workspace "Incubation B" --out out
```

Gold is always the keeper and only gold x incubation pairs are compared. To use only some of the gold workspace's models, add `--gold-model "Name"` (repeatable). Full details, options and
a worked example: [Gold vs incubation flow](07-gold-vs-incubation.md).

Both flows show each model's **owner** (email) next to it. Skip the lookup with `--no-owner`.

## Sign-in options

| `--auth` | Behaviour |
|----------|-----------|
| `auto` (default) | Browser sign-in as you if `azure-identity` is installed, otherwise reuses your `az login`. |
| `interactive` | Always browser sign-in. |
| `device` | Device-code flow (for machines without a browser). |
| `az` | Reuse `az login`. Handy on a build machine or inside automation. |

Add `--tenant <id>` if your account belongs to several tenants.

## Offline mode (no sign-in)

If you already have exported TMDL, laid out as one folder per workspace:

```text
models/
  Finance/
    Revenue Model.SemanticModel/
      definition/
        tables/Fact Sales.tmdl
        relationships.tmdl
        ...
  Marketing/
    Revenue Model Copy.SemanticModel/...
```

```powershell
python -m overlap_detector scan --models-dir models --out out
```

Offline mode has no refresh history, so every refreshable model is `unknown` and gets `VERIFY`.
Use it to try the tool, or to analyse exports from Power BI Desktop projects (PBIP).

## Reading the results

Open `out\dashboard.html` first. Then see [Decisions and reports](05-decisions-and-reports.md)
for what each action means and a checklist before you retire anything.

## Safety notes

- The tool is **read only** on your tenant.
- `out\` and any `--cache` folder contain real model metadata (names, measures, DAX). Treat them
  as internal. The project `.gitignore` already excludes them.
- `--cache DIR` stores downloaded definitions so a re-run is quick. Use `--refresh-cache` to
  ignore it. Delete the folder when you no longer need it.
- Scheduled / unattended runs need a non-interactive sign-in. Today the supported routes are an
  already-signed-in `az login` session. Service-principal sign-in is not built in yet.

Next: [Execution flow](03-execution-flow.md).
