# 5. Decisions and reports

## Actions

Every copy in a cluster that is not the keeper gets exactly one action. They are checked in this order.

| Action | When | What it means | What you do |
|--------|------|---------------|-------------|
| **KEEP** | highest freshness, then completeness | the copy to keep in this cluster | nothing; point users here |
| **REVIEW_CONFLICT** | the copy differs from the keeper in a way that could change the numbers (see drift below) | a duplicate by design, but not a safe one to drop | decide which version is the source of truth; fix or merge the difference first |
| **RETIRE_CANDIDATE** | no drift **and** freshness is `stale` | identical to the keeper and nobody refreshes it | confirm no reports use it, tell the owner, then retire |
| **CONSOLIDATE** | no drift **and** freshness is `fresh` | identical to the keeper, but also actively refreshed | find who uses it and move them to the keeper; retire after |
| **VERIFY** | no drift and freshness `unknown` or `not-applicable` | we could not prove it is stale | get the missing information (permission, usage) before any decision |

A cluster flagged **all copies stale** means even the keeper has not refreshed in the window.
The whole group may be abandoned: review it as a group.

## Drift: what blocks a retirement

A copy shows drift against the keeper if any of these is true:

| Drift | Example in the report |
|-------|-----------------------|
| reads different data (connection, Direct Lake table, source table/view) | `different source table/view: dbo/sales_eu vs dbo/sales_us` |
| same-name measure, different logic | `1 same-name measure(s) with different logic: Regional Sales` |
| relationships the keeper lacks | `2 relationship(s) the keeper lacks` |
| relationship behaves differently (filter direction, active flag, cardinality) | `relationship behaviour differs: dimproduct[key] ~ factsales[key]: filter direction dimproduct -> factsales vs both directions` |
| a shared column has a different data type | `data types differ on 1 column(s): factsales[region]` |
| row-level security on one side only | `RLS present on one side only` |
| calculation groups on one side only | `calculation groups present on one side only` |

Drift does **not** include measures or relationships the *keeper* has that the copy lacks. That is
the normal shape of a trimmed copy.

## Freshness states

| State | Meaning | Shown as in the report |
|-------|---------|------------------------|
| `fresh` | a completed refresh within the window | `refreshed 0.4d ago` |
| `stale` | history was read and holds no completed refresh within the window (or the model was never refreshed) | `last successful refresh 40.0d ago (> 7d)` |
| `unknown` | we could not tell: no permission, unsupported dataset type, Direct Lake with no history, or history not fetched | the reason is spelled out |
| `not-applicable` | DirectQuery / live: nothing to refresh | `directquery model: nothing to refresh` |

## Band labels (how alike two models are)

| Band | Plain meaning |
|------|---------------|
| `exact-clone` | same design in every compared respect |
| `strong-duplicate` | same measures and schema, with a small difference (see drift) |
| `subset` | a trimmed copy living inside a bigger model |
| `related-source` | mostly the same Direct Lake source, different measures |
| `needs-review` | partial overlap worth a human look |
| `unrelated` | nothing meaningful in common |

Full thresholds: [Algorithms, section 11](04-algorithms.md#11-bands-evidence-gated-labels).

---

## The files the tool writes

All in `--out` (default `out\`).

| File | For | Contents |
|------|-----|----------|
| `dashboard.html` | everyone | one self-contained page: KPIs, every cluster with actions and reasons, review pairs, all models with freshness, a filter box |
| `report.md` | reading / tickets | the same findings as text |
| `worklist.csv` | the clean-up team | one row per model in a cluster (keeper included), ready for Excel (UTF-8 with BOM) |
| `results.json` | automation | everything, machine-readable (summaries and counts; the exact differences are in `evidence.json`) |
| `evidence.html` | the person checking a flag | the exact differences behind each flag: which measures, relationships, columns, tables, sources and security roles differ, with the DAX of changed measures side by side |
| `evidence.json` | automation, a later AI review | the same evidence, structured (`pairs` with sections and items, each with a stable `id`) |

`dashboard.html` is the summary and stays small. Each flagged row has an `evidence →` link, and each drift
sentence ("6 relationship(s) the keeper lacks") has a `details →` link that opens the matching section of
`evidence.html`. Each evidence entry links back to its row in the dashboard. Keep the files in one folder:
the links are relative.

### Evidence: the exact differences

For every pair that is flagged, the evidence page lists what the summary only counts:

| Section | What it shows |
|---------|---------------|
| Measures | changed measures (reference DAX and copy DAX side by side, the differing part marked), near-identical, renamed, and present on one side only |
| Relationships | each relationship the copy lacks, adds or changes (tables, columns, direction, cardinality, active) |
| Columns, Tables | missing and extra columns and tables |
| Sources | connection, Direct Lake table, parameter values or source table that differ |
| Security | row-level-security roles that differ, with the table filters |
| Other | anything else the drift line mentions |

- **Reference side:** in the all-vs-all flow the keeper is the reference; in the gold flow the gold model is.
  Review pairs, which have no keeper, are shown as A and B.
- **Limits:** a DAX text is cut at 4000 characters (marked), a section lists at most 200 items, and at most
  200 review pairs are included. If one `evidence.html` would exceed about 5 MB, the tool writes one page per
  cluster in `evidence/` and turns `evidence.html` into an index.
- **Privacy:** the evidence files contain DAX, filter expressions and relationship names. The summary does not
  carry DAX. Share the summary alone if the evidence should stay inside the team.
- **Off switch:** `--no-evidence` writes only the four summary files.
- **Not evidence of a difference:** a section that is missing means the tool found no difference it can read,
  not proof that the models are the same (see the known limits).

### Real example: `report.md` for the nine-model scan

```text
## Summary
- Duplicate clusters: 1 (exact-clone fingerprint groups: 2)
- Retirement candidates: 1 · consolidate: 1 · conflicts to review: 2 · verify: 1
- Freshness: fresh 5 · stale 3 · unknown 1 · not-applicable 0
- Promotion chains (dev/test/prod, not duplicates): 1

### C1 - keep `Revenue Model` (Finance)
Cohesion: mean 0.98, weakest pair 0.93. Keeper basis: refreshed 0.4d ago · 6 measures · 2 tables

- RETIRE_CANDIDATE `Revenue Model Copy` (Marketing) - exact-clone, similarity 1.00,
    freshness stale (last successful refresh 40.0d ago (> 7d))
- CONSOLIDATE `Revenue Legacy` (Sales Team) - exact-clone, similarity 1.00,
    freshness fresh (refreshed 3.0d ago)
- REVIEW_CONFLICT `Revenue Model v2` (Ops) - strong-duplicate, similarity 0.99, freshness stale
    - drift: 1 same-name measure(s) with different logic: Regional Sales
- REVIEW_CONFLICT `Revenue Model Both` (Planning) - strong-duplicate, similarity 0.94, freshness stale
    - drift: relationship behaviour differs: dimproduct[key] ~ factsales[key]:
      filter direction dimproduct -> factsales vs both directions
- VERIFY `Revenue Archive` (Archive) - exact-clone, similarity 1.00,
    freshness unknown (no permission to read refresh history (needs Write access on the semantic model))

## 2. Promotion chains (expected, no action)
- `people` / `headcount`: dev, prod (min measure similarity 1.00)
```

### `worklist.csv` columns

| Column | Meaning |
|--------|---------|
| cluster | `C1`, `C2`, ... |
| role | `KEEP` or `duplicate` |
| action | as above |
| workspace, model, model_id | identity (model_id is the Fabric item id online, `workspace/name` offline) |
| owner, created, web_url | the model's owner email (`configuredBy`), creation time and link; empty offline or when unreadable |
| keeper | the model to move users to |
| band, similarity_to_keeper | how alike, 0 to 1 |
| freshness, last_success, days_since_success | refresh evidence |
| storage_modes | `import`, `directlake`, `directquery`... |
| reasons, drift | the explanation, items separated by a vertical bar |

### `results.json` shape

```text
{
  "generated_at", "settings": {stale_days, link_threshold, blocking_used},
  "summary":  {models, pairs_scored, clusters, retire_candidates, consolidate, review_conflict,
               verify, promotion_chains, exact_clone_groups, freshness: {fresh, stale, unknown, not-applicable}},
  "models":   [ {id, name, workspace, tables, measures, storage_modes, freshness:{state, reason, last_success, ...}} ],
  "clusters": [ {id, cohesion_avg, cohesion_min, all_stale, keeper:{...}, members:[{..., action, band,
                 similarity_to_keeper, reasons[], drift[], trimmed_copy}]} ],
  "promotion_chains": [...], "review_pairs": [...], "unscored": [{workspace, model, reason}]
}
```

---

## Reading the dashboard

1. **KPI strip** at the top: models, clusters, retire candidates (red), consolidate (blue), conflicts (amber), verify (grey).
2. **Cluster cards.** Green row is the keeper. Each other row shows the action badge, similarity and band, freshness, and the reasons or drift in small type. "All copies stale" is shown in the card title.
3. **Related / needs review.** Pairs that overlap but did not make a cluster, with how many measures matched and how many conflict.
4. **All models** with freshness and storage mode. Use the filter box.

---

## Before you retire anything: checklist

The tool proves *design* equality and *refresh* staleness. It cannot see people. For each
`RETIRE_CANDIDATE`:

- [ ] **Reports.** Are any reports still bound to this model? (In the Fabric lineage view, or the Power BI admin Scanner API.) A "stale" model with live reports is a bug waiting to happen.
- [ ] **Owners.** Has the owner been told and agreed?
- [ ] **Usage.** Check usage metrics: refresh age is not use.
- [ ] **Downstream.** Any dataflows, apps, composite models or notebooks reading it?
- [ ] **Certification / endorsement.** Is it endorsed? Treat as high risk.
- [ ] **Recoverability.** Is its definition saved somewhere (git, a copy) if someone needs it back?

For `CONSOLIDATE`: first list consumers and move them, *then* treat it like a candidate.
For `REVIEW_CONFLICT`: the difference listed is the work item; resolve it before any other step.

Next: [Reference and FAQ](06-reference-and-faq.md). For the second flow, see [Gold vs incubation](07-gold-vs-incubation.md).
