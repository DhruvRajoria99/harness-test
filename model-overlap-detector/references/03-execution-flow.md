# 3. Execution flow

## Overview

```mermaid
flowchart TD
    A["scan --workspace Finance --workspace Marketing"] --> B["1 Resolve workspaces<br/>names, ids, patterns"]
    B --> C["2 List semantic models"]
    C --> D["3 Download each definition (TMDL)<br/>6 in parallel, retries, optional cache"]
    D --> E["4 Parse into ModelCards"]
    C --> F["5 Read refresh history<br/>per model"]
    E --> G["6 Prepare once<br/>tokens, IDF weights, fingerprints"]
    F --> H["7 Classify freshness<br/>fresh / stale / unknown / n-a"]
    G --> I["8 Choose candidate pairs<br/>all pairs, or blocking when large"]
    I --> J["9 Score each pair<br/>5 facets, headline, band"]
    J --> K["10 Build clusters<br/>average-linkage, cohesion"]
    H --> L
    K --> L["11 Keeper and action per copy"]
    L --> M["12 Write reports<br/>dashboard, md, csv, json"]
```

The same flow in the code: [cli.py](../scripts/overlap_detector/cli.py) drives it, and
[pipeline.py](../scripts/overlap_detector/pipeline.py) runs steps 6 to 11.

We follow the nine-model example from [page 1](01-concepts-and-idea.md) through every step.

---

## Step 1-2: Resolve workspaces and list models

`--workspace Finance` is matched against the workspaces you can see (case-insensitive name, id,
or a pattern like `Sales*`). An unknown name stops the run with a clear error rather than
silently scanning less than you asked for. Then each workspace's semantic models are listed.

*Module:* `fabric_api.resolve_workspaces`, `fabric_api.list_models`.

## Step 3: Download each definition

For every model the tool calls Fabric's `getDefinition?format=TMDL`. Large models answer
"202 Accepted, come back later": the tool polls (honouring `Retry-After`) until done, then reads the
result. Details that matter:

- 6 downloads at once by default (`--workers`).
- Throttling (HTTP 429) and transient server errors are retried with back-off.
- A model that cannot be read (no access, paused capacity) is **recorded and skipped**, never
  fatal. It appears later under "Not analysed" with a reason.
- `--cache DIR` keeps downloaded definitions so a second run does not download again.

*Module:* `fabric_api.get_definition`, `fabric_api.fetch_definitions`.

## Step 4: Parse each definition into a ModelCard

TMDL is plain text. This TMDL fragment:

```text
table 'Fact Sales'
	measure 'Total Sales' = SUM('Fact Sales'[Amount])
	column Amount
		dataType: double
	partition 'Fact Sales' = m
		mode: import
		source =
			let
				Source = Sql.Database("srv1", "db1")
			in
				Source
```

contributes to the card of the "Revenue Model":

| Card field | Value from this fragment |
|------------|--------------------------|
| tables | `Fact Sales` |
| columns | `Fact Sales[Amount]` (double) |
| measures | `Total Sales` = `SUM('Fact Sales'[Amount])` |
| storage modes | `import` |
| physical source | `("srv1", "db1")`; also OneLake paths (`workspaceId/lakehouseId`), with parameters resolved to their values |
| source objects | the table or view picked in the M navigation, e.g. `("dbo", "sales")` |
| relationships | read from `relationships.tmdl`, with direction, active flag, cardinality |
| flags | row-level security? calculation groups? system-generated (e.g. "Usage Metrics")? |

Each file is read once. Names are normalised so `CustomerID`, `customer_id` and
`Customer ID` are the same thing.

*Module:* [tmdl.py](../scripts/overlap_detector/tmdl.py), [model.py](../scripts/overlap_detector/model.py).

## Step 5: Read refresh history and owners

Owners come from **one** Power BI request per workspace (`GET /groups/{workspace}/datasets`): the
owner email (`configuredBy`), creation date and a link for every model. A workspace that cannot be
read leaves its models as `owner unknown`; it never stops the scan. Skip with `--no-owner`.

Refresh history is then read per model.

For each model, `GET .../datasets/{id}/refreshes?$top=20` returns its recent refreshes.
Failures here are **captured per model**, never fatal:

| API answer | Recorded as |
|------------|-------------|
| list of refreshes | history to classify |
| empty list | "no refresh recorded" |
| 403 / 401 | "no permission to read refresh history" |
| 415 | "not supported for this dataset type" (system models such as Usage Metrics, some DirectQuery) |

*Module:* `fabric_api.fetch_refresh_histories`, `fabric_api.fetch_dataset_info`.

> The gold flow ([page 7](07-gold-vs-incubation.md)) reuses steps 1 to 7 and 9. In step 8 it scores only gold x incubation pairs. It replaces steps 10 to 12: each incubation model is filed under its best gold match instead of being clustered, gold is the keeper, and the reports are gold-oriented.

## Step 6: Prepare once

Everything expensive is done **once per model**, not once per pair:

1. Every measure's DAX is tokenised and canonicalised ([algorithms](04-algorithms.md#2-dax-tokenising-and-canonical-form)).
2. Rarity (IDF) weights are computed across all measures and all schemas in the scan.
3. A fingerprint is computed per model. Models with equal fingerprints are exact clones, found
   immediately: in the example, **Revenue Model, Revenue Model Copy, Revenue Legacy and Revenue
   Archive share one fingerprint**, and the two Headcount models share another.

*Module:* `engine.Engine.__init__`, [dax.py](../scripts/overlap_detector/dax.py), [weights.py](../scripts/overlap_detector/weights.py).

## Step 7: Classify freshness

Using the history and the model's storage modes, with a 7-day window:

| Model | Evidence | State |
|-------|----------|-------|
| Revenue Model | completed 0.4 d ago | **fresh** |
| Revenue Model Copy | last completed 40 d ago | **stale** |
| Revenue Archive | permission error | **unknown** (never assumed stale) |

*Module:* [freshness.py](../scripts/overlap_detector/freshness.py). Full rules on [page 5](05-decisions-and-reports.md#freshness-states).

## Step 8: Choose candidate pairs

Nine models make 9 x 8 / 2 = **36 pairs**. Below 150 models every pair is scored (exact, fast).
Above that, an inverted index keeps only pairs that share enough distinctive measure names, DAX
fingerprints or columns ([blocking](04-algorithms.md#12-blocking-fewer-pairs-for-big-estates)).

*Module:* [blocking.py](../scripts/overlap_detector/blocking.py).

## Step 9: Score each pair

For each pair the tool computes five facet scores (0 to 1), blends them into a headline, and
applies the evidence rules to get a band. Pair **Revenue Model vs Revenue Model Both**:

| Facet | Score | Meaning |
|-------|-------|---------|
| measure | 1.00 | all 6 measures match |
| schema | 1.00 | same tables and columns |
| source_logical | inactive | neither model has Direct Lake tables |
| source_physical | 1.00 | same server and database |
| rel | 0.50 | same join, but filter direction differs: half credit |

Headline = (0.40 x 1.0 + 0.20 x 1.0 + 0.08 x 1.0 + 0.10 x 0.5) / (0.40 + 0.20 + 0.08 + 0.10) = **0.94**.
The band is **strong-duplicate**, not `exact-clone`, because the relationship behaves differently.

Pair **Revenue Model vs Headcount**: the only thing in common is the data source (1.00), so the
headline is 0.12 and the band is **unrelated**. A shared source alone never makes a duplicate.

The reverse also matters: **two models with identical design that read different data** (a
different lakehouse, database, or source table) get a *source conflict*. That blocks the duplicate
labels, and the pair shows as `needs-review` with the reason ([algorithms, section 9](04-algorithms.md#9-data-source-identity)).

*Module:* [engine.py](../scripts/overlap_detector/engine.py), [measures.py](../scripts/overlap_detector/measures.py), [relationships.py](../scripts/overlap_detector/relationships.py).

## Step 10: Build clusters

1. Pairs labelled `exact-clone` or `strong-duplicate` become links. Dev/prod pairs, composite
   models built on another model, and system models are excluded.
2. Linked models form candidate groups, then **average-linkage** checks each group: two
   sub-groups only merge if their *average* headline is high enough (default 0.55).
3. `subset` (trimmed copy) models attach to their single best container.
4. Each cluster reports its cohesion (mean and weakest pair).

Example result: one cluster of six Revenue models, cohesion mean 0.98, weakest 0.93. The two
Headcount models are a promotion chain, not a cluster. Space Utilization is alone.

*Module:* [cluster.py](../scripts/overlap_detector/cluster.py), [lifecycle.py](../scripts/overlap_detector/lifecycle.py).

## Step 11: Keeper and action per copy

**Keeper** = highest of: freshness state, then most recent successful refresh, then most
measures, then most tables, then closest to production. Here that is **Revenue Model (Finance)**.

Each other member then gets one action from this order of checks:

```mermaid
flowchart TD
    S["copy vs keeper"] --> D{"any drift?<br/>different logic, filters,<br/>types, RLS, extra relationships"}
    D -- yes --> C["REVIEW_CONFLICT"]
    D -- no --> F{"freshness"}
    F -- stale --> R["RETIRE_CANDIDATE"]
    F -- fresh --> O["CONSOLIDATE"]
    F -- "unknown / n-a" --> V["VERIFY"]
```

*Module:* [recommend.py](../scripts/overlap_detector/recommend.py).

## Step 12: Write reports

`dashboard.html`, `report.md`, `worklist.csv`, `results.json` into `--out`. One run, one folder.

Then the evidence step: for every flagged pair the exact differences are collected (the same comparison objects
that produced the counts, so the numbers in the summary and in the evidence always agree) and written to
`evidence.html` and `evidence.json`. The summary rows link to them. Skip with `--no-evidence`.
See [5. Decisions and reports](05-decisions-and-reports.md).

*Modules:* [report.py](../scripts/overlap_detector/report.py), [evidence.py](../scripts/overlap_detector/evidence.py),
[evidence_report.py](../scripts/overlap_detector/evidence_report.py).

---

## Timing, for expectations

On 43 real models (903 pairs): parsing about 1 s, preparing and scoring about 0.5 s. In a live
scan the time is dominated by **downloading definitions and reading refresh history**, which
depends on your tenant and the number of workers.

Next: [Algorithms](04-algorithms.md).
