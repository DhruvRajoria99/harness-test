# 1. Concepts and idea

## The problem

A Power BI estate sprawls. Someone copies "Revenue Model" for a one-off report, another team
rebuilds it from the same source, a developer saves "Revenue Model v2" and forgets it. Years
later nobody knows which copies matter. Keeping them all costs refresh capacity, causes
**"which number is right?"** arguments, and makes every change risky.

This tool answers three questions for the workspaces you choose:

1. **Which semantic models are duplicates of each other?**
2. **Which copy should we keep?** (the one that is actually being refreshed)
3. **Which other copies are stale and safe to *review for retirement*?**

## What it is not

- It does **not delete, move or change** anything. It reads definitions and refresh history only.
- It does **not compare data**. Two models are compared on their *design* (measures, tables,
  columns, relationships, data source), never on row contents.
- It does **not know who uses a model**. "Recently refreshed" is not "used". Check report usage
  before acting (see [Decisions and reports](05-decisions-and-reports.md)).

## How it thinks, in six ideas

1. **Model card.** Every model is reduced to a small comparable summary: its tables, columns,
   measures with their DAX, relationships, data source, and whether it has row-level security.
2. **Pair comparison.** Every pair of models is compared on five *facets*: measures, schema,
   logical source, physical source, relationships.
3. **Evidence-gated labels.** A pair is labelled `exact-clone`, `strong-duplicate`, `subset`,
   `needs-review` and so on by rules that demand real evidence. Sharing a data source, or a
   table list, can never by itself make two models "duplicates".
4. **Clusters.** Models that are duplicates of each other are grouped. Each cluster gets a
   **keeper** (the freshest, most complete copy).
5. **Freshness.** Each model's refresh history decides whether it is `fresh`, `stale`,
   `unknown` or `not-applicable` within your window (default 7 days).
6. **Actions.** Combining the label, any differences from the keeper, and freshness gives each
   non-keeper copy an action: `RETIRE_CANDIDATE`, `CONSOLIDATE`, `REVIEW_CONFLICT` or `VERIFY`.

## Glossary

| Term | Meaning |
|------|---------|
| **Semantic model** | A Power BI dataset: tables, relationships, measures, data connections. |
| **TMDL** | Text format for a model's definition (`table`, `measure`, `relationship` files). What Fabric returns from `getDefinition`. |
| **Measure** | A named DAX formula such as `Total Sales = SUM('Fact Sales'[Amount])`. |
| **DAX** | The formula language used by measures. |
| **Facet** | One dimension of similarity (measures, schema, ...), scored 0 to 1. |
| **Headline score** | Weighted blend of the active facets. **Used only to rank** pairs; it never decides the label. |
| **Band** | The label of a pair, decided by evidence rules (e.g. `strong-duplicate`). |
| **Ref-backed match** | A matched pair of measures that share real references (identical DAX or the same `Table[Column]`), not just a similar shape. |
| **Cluster** | A group of models that duplicate each other. |
| **Keeper** | The copy to keep in a cluster. |
| **Drift** | A real difference between a copy and the keeper: reads different data (another lakehouse, database or source table), same-name measure with different logic, extra relationships, different column types, different filter direction, RLS on one side only. Drift means numbers may not tie out. |
| **Promotion chain** | The same model in `-dev`, `-test`, `-prod` workspaces. Healthy, not a duplicate. |
| **Fingerprint** | A hash of a model's normalised design. Equal fingerprints mean identical models. |

## The example used in every page

Nine models in nine workspaces. "Revenue" models are copies of one design; the rest are bystanders.
Refresh ages are as seen on the day of the scan.

| Workspace | Model | Last successful refresh | What it really is |
|-----------|-------|-------------------------|-------------------|
| Finance | Revenue Model | 0.4 days ago | the original, well maintained |
| Marketing | Revenue Model Copy | 40 days ago | an identical copy nobody refreshes |
| Sales Team | Revenue Legacy | 3 days ago | an identical copy that *is* refreshed |
| Ops | Revenue Model v2 | 25 days ago | same, but one measure was edited (`"EU"` became `"US"`) |
| Planning | Revenue Model Both | 30 days ago | same, but its relationship filters in **both** directions |
| Archive | Revenue Archive | unknown | identical copy, but we are not allowed to read its refresh history |
| People-dev | Headcount | 1 day ago | dev copy of an HR model |
| People-prod | Headcount | 0.5 days ago | prod copy of the same HR model |
| Facilities | Space Utilization | 2 days ago | unrelated model |

What the tool concludes (real output, shortened):

| Model | Action | Why |
|-------|--------|-----|
| Revenue Model (Finance) | **KEEP** | freshest and complete |
| Revenue Model Copy (Marketing) | **RETIRE_CANDIDATE** | exact clone, no drift, stale 40 days |
| Revenue Legacy (Sales Team) | **CONSOLIDATE** | exact clone but fresh, so redirect its users first |
| Revenue Model v2 (Ops) | **REVIEW_CONFLICT** | one measure differs, decide which is right |
| Revenue Model Both (Planning) | **REVIEW_CONFLICT** | same design, different filter direction |
| Revenue Archive (Archive) | **VERIFY** | exact clone, but freshness unknown, never assumed stale |
| Headcount dev / prod | (promotion chain) | expected, no action |
| Space Utilization | (not in any cluster) | unrelated |

Continue with [Getting started](02-getting-started.md).
