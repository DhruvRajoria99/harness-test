# 6. Reference and FAQ

## Command line

```text
python -m overlap_detector <command> [options]
```

### `workspaces`
List the workspaces you can see (`id  name`).

### `probe`
Show what the refresh-history API returns for each model, without downloading definitions or
analysing anything. Use it first on a new tenant to confirm permissions.

### `scan`
Find duplicates and flag stale copies.

| Option | Default | Meaning |
|--------|---------|---------|
| `--workspace X` | | workspace name, id or pattern (`*`, `?`). Repeatable. In the gold flow these are the **incubation** workspaces (alias `--incubation-workspace`). |
| `--workspaces-file F` | | file with one selector per line; `#` starts a comment (alias `--incubation-workspaces-file`) |
| `--gold-workspace X` | | **turns on the gold flow**: gold workspace (name, id or pattern). Repeatable. See [page 7](07-gold-vs-incubation.md). |
| `--gold-workspaces-file F` | | file with one gold selector per line |
| `--gold-model X` | | choose individual gold models inside the gold workspaces (name, id, `workspace/name`, `*` / `?` pattern). Repeatable. See [page 7](07-gold-vs-incubation.md#choosing-individual-gold-models). |
| `--gold-models-file F` | | file with one gold model selector per line |
| `--gold-dir D` | | offline gold flow: gold folder; pair with `--incubation-dir` |
| `--models-dir D` | | **offline**: folder laid out `<D>/<workspace>/<name>.SemanticModel/definition/...` (alias `--incubation-dir` in the gold flow) |
| `--out D` | `out` | output folder |
| `--stale-days N` | 7 | a copy with no successful refresh within N days is stale |
| `--retention-days N` | none | set only if your tenant truncates refresh history; then empty history with a longer window becomes `unknown` |
| `--history-top N` | 20 | refreshes to read per model |
| `--no-refresh` | off | skip refresh lookups (everything refreshable becomes `unknown`) |
| `--no-owner` | off | skip owner lookups (one Power BI request per workspace) |
| `--no-evidence` | off | do not write `evidence.html` / `evidence.json` (the summary then has no `evidence →` links) |
| `--blocking auto/on/off` | auto | candidate-pair selection; auto = on above 150 models |
| `--link-threshold X` | 0.55 | average-linkage cut for clusters; higher = tighter clusters (all-vs-all flow only) |
| `--workers N` | 6 | parallel downloads |
| `--cache D` | none | cache downloaded definitions in D (contains tenant metadata) |
| `--refresh-cache` | off | ignore the cache |

Common to all commands: `--auth auto/interactive/device/az` and `--tenant ID`.

Exit codes: `0` success, `1` nothing found or an API/auth error, `2` usage error (no target given).

## Tunable thresholds

These are constants in the code, chosen from reasoning and checked on a real tenant, not fitted to a
labelled data set. Change them in one place if your estate needs it.

| Setting | Value | File | Effect of raising it |
|---------|-------|------|----------------------|
| Measure match floor | 0.60 | `measures.py` `MATCH_FLOOR` | fewer measures count as matched |
| Conflict ceiling | 0.95 | `measures.py` `CONFLICT_CEIL` | more same-name measures flagged as conflicts |
| View weights | content .40, shape .20, refs .30, funcs .10 | `measures.py` | |
| Structural twin | >= 8 tokens, floor 0.65 + 0.25 x refs | `measures.py` | |
| Aggregator penalty | x0.6 | `measures.py` | |
| Facet weights | measure .40, schema .20, logical .22, physical .08, rel .10 | `engine.py` `FACET_WEIGHTS` | |
| Exact clone | measure and schema >= 0.95 | `engine.py` | |
| Strong duplicate | >= 3 ref-backed, measure >= 0.55, support >= 0.50 | `engine.py` | |
| Subset | contain >= 0.80, schema >= 0.40 | `engine.py` | |
| Review | measure >= 0.85, headline >= 0.45, or >= 5 ref-backed and containment >= 0.40 | `engine.py` | |
| Relationship partial credit | 0.5 | `relationships.py` | |
| Source conflict | physical: exactly equal; logical and objects: conflict only if neither set contains the other | `sources.py` | |
| Link threshold | 0.55 | `config.py` / `--link-threshold` | fewer, tighter clusters |
| Blocking | auto above 150 models, >= 3 shared keys, ignore keys in more than max(10, 40%) of models | `blocking.py` | |
| Stale window | 7 days | `config.py` / `--stale-days` | |

## Code map

| Module | Responsibility |
|--------|----------------|
| `cli.py` | commands, wiring, progress output |
| `auth.py` | tokens: browser, device code, or `az` |
| `fabric_api.py` | Fabric / Power BI REST: workspaces, models, `getDefinition`, refresh history; retry, paging, long-running operations |
| `tmdl.py` | TMDL text to a `ModelCard` (also folder loader) |
| `model.py` | data classes: `ModelCard`, `Measure`, `Column`, `Relationship` |
| `dax.py` | tokenising, canonical form, features, digests |
| `weights.py` | rarity (IDF) weights, weighted Jaccard |
| `assignment.py` | optimal one-to-one assignment |
| `measures.py` | measure similarity, matching, conflicts, ref-backed rule |
| `relationships.py` | relationship structure vs behaviour |
| `sources.py` | do two models read the same data? (connection, Direct Lake table, source table/view) |
| `engine.py` | preparation, fingerprints, five facets, headline, bands |
| `blocking.py` | candidate-pair selection |
| `cluster.py` | clusters with average-linkage and cohesion |
| `lifecycle.py` | workspace environment parsing, promotion chains |
| `freshness.py` | refresh classification |
| `recommend.py` | keeper, drift, actions |
| `pipeline.py` | runs the all-vs-all analysis end to end |
| `gold.py` | the gold-vs-incubation analysis: gold x incubation pairs, best gold per copy, actions with gold as keeper |
| `selectors.py` | match models by name, id, `workspace/name` or `*` / `?` pattern (used by `--gold-model`) |
| `report.py` | JSON, CSV, Markdown, HTML for the all-vs-all flow (also the shared dashboard style and owner helpers) |
| `gold_report.py` | JSON, CSV, Markdown, HTML for the gold flow |
| `evidence.py` | collects the exact differences behind each flag (pure data, no HTML); stable pair and group ids; size limits |
| `evidence_report.py` | writes `evidence.html` / `evidence.json` (splits per cluster above about 5 MB) and builds the links the summary uses |
| `config.py` | settings |

## ModelCard: what is extracted per model

| Field | From |
|-------|------|
| name, workspace, model_id, workspace_id | listing (offline: folder names) |
| owner, created, web_url | Power BI dataset record (`configuredBy`, `createdDate`, `webUrl`), one request per workspace; empty offline |
| tables, columns (name, type, hidden, calculated expression) | `tables/*.tmdl` |
| measures (name, DAX, table, description from `///`) | `tables/*.tmdl` |
| relationships (columns, active, cardinality, filter direction) | `relationships.tmdl` |
| source_logical | Direct Lake entity partitions (`entityName`, `schemaName`) |
| source_physical | connection calls in the M code: SQL Server, PostgreSQL, MySQL, Snowflake, Databricks, BigQuery, CSV, Parquet, and OneLake / ADLS paths (`AzureStorage.DataLake`). Parameters are resolved to their values; commented-out code is ignored |
| source_objects | the table or view picked in a navigation step: `{[Schema="dbo", Item="sales"]}` or `{[Name="sales", Kind="Table"]}` |
| partition_modes | `mode:` on partitions: import, directLake, directQuery, dual |
| has_rls, has_calc_groups | `tablePermission` anywhere; `calculationGroup` in a table |
| derived_from | composite models built on another model (`AnalysisServices.Database("pbiazure://...", "Name")`) |
| system_generated | name matches "usage metrics" / "report usage" |

## Known limits

- **DAX is compared as tokens, not parsed.** Reordered arithmetic (`(A+B)*C` vs `A+(B*C)`) can look alike.
- **Not compared:** calculated columns and tables (beyond schema), Power Query steps (beyond the connection, the parameters it uses, and the source table or view chosen), native SQL queries and filters written in M, hierarchies, role definitions (only RLS presence), perspectives, translations.
- **Source comparison is per model, not per table.** A model that reads sources A and B into tables 1 and 2 looks the same as one that reads them into 2 and 1. Per-table comparison is planned.
- **Data is never compared**, only design.
- **Refresh is not use.** Report usage and downstream reports are not read.
- **Refresh history needs Write permission** on each model; others are `unknown`.
- **Direct Lake** models may log no refresh history; they are `unknown` when history is empty.
- **Scale.** Blocking exists but has not been measured on a whole tenant. Start with workspaces, not the tenant.
- **Sign-in is interactive** (or an existing `az` session). Service-principal sign-in is not built in.
- **Owner is the Power BI `configuredBy` field**: an email, not a display name, and it changes when someone takes a model over. Display names would need Microsoft Graph.
- **Thresholds are not fitted** to a labelled set. A small labelled-pairs harness is a good next step.

## FAQ and troubleshooting

**A model shows `owner unknown`.**
Either the Power BI dataset list for its workspace could not be read (the log names the workspace), the owner field is empty (for example a model owned by a service principal), or you ran offline or with `--no-owner`.

**A model shows `unknown`. Why?**
Read the reason beside it. Usually: you lack Write permission on that semantic model (history
cannot be read), it is a system or non-model-based dataset (HTTP 415), it is Direct Lake with no
refresh history, or you ran with `--no-refresh` / `--models-dir`. Unknown is never treated as stale.

**HTTP 415 on refresh history?**
Power BI says "This API can only be called on a Model-based dataset". Seen on system models like
Report Usage Metrics Model and some DirectQuery models. Expected and harmless.

**A model appears under "Not analysed".**
Its definition could not be downloaded (no access, paused capacity, workload failure) or it has no
tables. The reason is written next to it. The rest of the scan is unaffected.

**Two obvious copies are not in the same cluster.**
Look at section 3 "Related / needs review". They overlap but missed a gate (for example fewer than 3
ref-backed matches, or a physical source mismatch). Or average-linkage kept a weak bridge out:
check the cluster's cohesion; lower `--link-threshold` to be more permissive.

**A pair labelled `exact-clone` last week is `strong-duplicate` now.**
"Exact" requires that nothing differs. Someone changed a measure or a relationship in one copy.
Open the member's drift list.

**The keeper looks wrong.**
The keeper is the freshest, then most complete. It ignores usage and ownership. If the "right" copy
is stale, the cluster shows **all copies stale** so you can decide yourself.

**Can I run it on a schedule?**
Yes with a signed-in `az` session (`--auth az`). Keep `out\` and any cache private.

**Does it slow down my tenant?**
It reads definitions and refresh history only, 6 requests at a time by default, retrying on
throttling. Lower `--workers` for a gentler run.

**Can I trust the number of duplicates?**
The labels are conservative by design: schema or source overlap alone never produces a duplicate.
The report always shows the evidence so a person can overrule it.

## Tests

```powershell
python -m pytest
```

178 tests, no network. They cover parsing, DAX normalisation, the assignment solver (against brute
force and scipy), measure scoring, bands, relationships, blocking, clustering, freshness, the
recommendation rules, the evidence pages (links, escaping, splitting), the API client against a scripted
fake server, and the full CLI end to end.
Test models are built in memory by `tests/helpers.py`, for example `domain_model("Sales")`.

## Credits

Parsing conventions and the evidence-gated band idea come from the MIT-licensed `semantic-sweep`
project, (c) 2026 Guust Franssens. The comparison algorithms, relationship behaviour, clustering,
refresh classification, API client and reports in this tool are new.
