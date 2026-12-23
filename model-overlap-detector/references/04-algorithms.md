# 4. Algorithms

Each section answers: **what problem, what idea, a worked example, why this and not something
simpler, where in the code.** Numbers come from real runs of the tool on small illustrative models.

Contents: [1 Names](#1-normalising-names) · [2 DAX](#2-dax-tokenising-and-canonical-form) ·
[3 Fingerprints](#3-fingerprints-exact-clones-in-one-pass) · [4 Measure similarity](#4-comparing-two-measures) ·
[5 Pairing](#5-pairing-measures-optimal-assignment) · [6 Model measure score](#6-from-matched-measures-to-a-model-score) ·
[7 Schema](#7-schema-similarity-with-rarity-weights) · [8 Relationships](#8-relationships-structure-and-behaviour) ·
[9 Data sources](#9-data-source-identity) · [10 Headline](#10-five-facets-into-a-headline) · [11 Bands](#11-bands-evidence-gated-labels) ·
[12 Blocking](#12-blocking-fewer-pairs-for-big-estates) · [13 Clusters](#13-clusters-average-linkage-and-cohesion) ·
[14 Promotion chains](#14-promotion-chains) · [15 Freshness](#15-freshness) · [16 Keeper](#16-choosing-the-keeper) ·
[17 Not chosen](#17-choices-we-deliberately-did-not-make)

---

## 1. Normalising names

**Problem.** `CustomerID`, `customer_id`, `Customer ID` and `CUSTOMER ID` are the same column.
**Idea.** Case-fold and drop every non-alphanumeric character (letters from any language are kept).
`Fact Sales[Customer ID]` becomes `factsales[customerid]`.
**Why.** Cosmetic differences between copies must not hide an overlap.
*Code:* `model.norm_key`.

## 2. DAX tokenising and canonical form

**Problem.** Two measures can be the same formula written differently: spaces, case, variable names, comments.

**Idea.** Break the DAX into tokens, then rewrite them in one standard form:

- case and whitespace ignored, comments dropped (but newlines kept so a `//` comment ends at its line),
- `VAR` variables renamed by position (`v1`, `v2`...),
- `Table[Column]` joined into one token.

Example: these two measures look different but have the **same canonical form and digest**.

Copy 1:

```dax
VAR _total = SUM(Sales[Amount])  // sum it
RETURN _total * 2
```

Copy 2:

```dax
var Other=
   sum( SALES[amount] )
return Other*2
```

Both become:

```text
k:var v:v1 o:= f:sum o:( r:sales[amount] o:) k:return v:v1 o:* n:2
```

And `CALCULATE(SUM('Fact Sales'[Amount]), 'Fact Sales'[Region] = "EU")` becomes:

```text
f:calculate o:( f:sum o:( r:fact sales[amount] o:) o:, r:fact sales[region] o:= s:eu o:)
```

**Why not plain text or a regex bag of functions.** A text compare breaks on formatting. A bag
of functions cannot tell `a + b` from `a * b`, and a comment inside the formula could hide the
rest of it. Tokens fix both.
*Code:* [dax.py](../scripts/overlap_detector/dax.py).

## 3. Fingerprints: exact clones in one pass

**Problem.** Comparing every pair to discover that four models are identical is wasteful and,
for clones, unnecessary.

**Idea.** Hash each model's normalised design: sorted tables and columns + the digest of each
measure + each relationship's behaviour. **Equal hash means identical design.** Group by hash.

Example: in the nine-model scan, Revenue Model, Revenue Model Copy, Revenue Legacy and Revenue
Archive share one fingerprint, and Headcount dev and prod share another: **2 groups found with
no pair scoring at all**. The edited copy (Revenue Model v2) and the both-directions copy
(Revenue Model Both) have different fingerprints, which is exactly right.

**Why.** O(n), certain, and it feeds a fast path: when two models hold exactly the same
expressions, measure matching is skipped entirely.
*Code:* `engine.Engine.exact_groups`, `measures._exact_multiset_match`.

## 4. Comparing two measures

**Problem.** Decide how alike two *different* formulas are, so that a copy with one edited
literal still scores high and an unrelated formula scores about zero.

**Idea, three parts.**

**(a) Shingles.** Slide a 3-token window over the token stream. Each window is a "phrase".
Phrases keep order, so `a + b` and `a * b` differ.

**(b) Rarity weights (IDF).** A phrase that appears in every measure (like the start of
`CALCULATE(SUM(`) says little. A phrase seen in one or two measures says a lot. Weight
`log((N+1)/(df+1)) + 1`, where `df` = measures containing it:

```text
10 measures, all contain "calculate"  ->  weight 1.00
only 1 measure contains "rare"        ->  weight 2.70
```

Similarity is then a **weighted Jaccard** `shared weight / total weight`. Example: A = {x, y, z},
B = {x, y, w}; `y` is rare (2.7), the rest weigh 1.0. Plain Jaccard = 2/4 = 0.50. Weighted
= (1.0 + 2.7) / (1.0 + 2.7 + 1.0 + 1.0) = **0.65**: sharing something distinctive counts for more.
Weights are counted over **distinct** formulas, so five identical copies do not make their own
content look common.

**(c) Four views blended.**

| View | Weight | Compares |
|------|--------|----------|
| content | 40% | weighted phrases, names kept |
| shape | 20% | weighted phrases with every name, number and string replaced by a placeholder |
| refs | 30% | weighted set of `Table[Column]` references |
| funcs | 10% | set of functions used |

Two safety rules:

- **Structural twin floor.** If the *shape* is identical and the formula has at least 8 tokens,
  the score is at least `0.65 + 0.25 x (reference similarity)`. This keeps a renamed-table clone
  from being lost. These matches are **not** counted as ref-backed evidence.
- **Incompatible aggregator penalty.** If both use aggregators but share none (`SUM` vs
  `AVERAGE`) over the same column, multiply by 0.6.

Real results (small corpus):

| Measure A | Measure B | Score | Reason |
|-----------|-----------|-------|--------|
| `SUM(Sales[Amount])` | `SUM( sales[amount] )` | **1.00** | same canonical form |
| `CALCULATE([Total Sales], Sales[Region] = "EU")` | same with `"US"` | **0.90** | same shape and refs: one literal differs |
| `SUM(Sales[Amount])` | `AVERAGE(Sales[Amount])` | **0.28** | aggregator penalty |
| `DIVIDE(SUM(Sales[Amount]), SUM(Sales[Qty]), 0)` | same on table `Revenue` | **0.65** | structural twin, different references |
| `SUM(Sales[Amount])` | `DISTINCTCOUNT(Employees[Id])` | **0.00** | nothing shared |

**Why not embeddings.** A general text model puts `SUM` and `AVERAGE` very close together. Here
they are far apart, and every score can be explained.
*Code:* [measures.py](../scripts/overlap_detector/measures.py) (`measure_similarity`), [weights.py](../scripts/overlap_detector/weights.py).

## 5. Pairing measures: optimal assignment

**Problem.** Model A and model B each have many measures. Which measure in A corresponds to
which in B, one-to-one?

**Idea.** Build a table of scores and choose the one-to-one pairing with the **highest total
score** (the Hungarian algorithm). Measures scoring below 0.60 are not eligible.

```text
          B0    B1
   A0    0.90  0.85          Greedy (best score first):  A0-B0 = 0.90, A1 left over.
   A1    0.88   -            Optimal:  A0-B1 + A1-B0 = 0.85 + 0.88 = 1.73  (both matched)
```

**Why.** Greedy matching depends on the order it looks at pairs and can strand a measure that
had a perfectly good partner. The optimal solution does not. A 0.60 floor (instead of a hard
0.80) means a measure with one small edit is still matched, then reported as a conflict.

To keep it fast, only measures connected by a score above the floor are solved together,
so each solve is tiny.
*Code:* [assignment.py](../scripts/overlap_detector/assignment.py) (checked in tests against brute force and `scipy`), `measures.match_measures`.

## 6. From matched measures to a model score

After pairing, three numbers describe how two models' measure sets relate. Each measure has an
**informativeness weight**: generic names like "Total" or "Count" count less, more complex
formulas count more.

| Number | Formula | Reading |
|--------|---------|---------|
| similarity | matched weight / the **larger** model's total weight | "how much of the bigger model is covered" |
| containment | matched weight / the **smaller** model's total weight | "is the smaller model inside the bigger" |
| ref-backed count | matched pairs that share real references | evidence, not coincidence |

Example: a 5-measure model whose measures all sit inside a 12-measure model has similarity
about 5/12 = 0.42 but containment about 1.0. That is a **trimmed copy** (`subset`), not a twin.

**Conflicts.** Separately, for every measure with the **same name** in both models whose
formulas differ (similarity below 0.95), the tool records a conflict, even when the formulas were
too different to be matched. Example from a real tenant: `... = "Yes"` in one copy and
`... = TRUE()` in the other, meaning the same column is text in one and boolean in the other.
Conflicts become drift ([page 5](05-decisions-and-reports.md)).

## 7. Schema similarity with rarity weights

**Idea.** Compare the set of tables and the set of `table[column]` names, each as a weighted
Jaccard (same rarity weighting as for measures), then average the two.
A shared `Date[Date]` column is in almost every model so it counts for little; a shared
`Contract[RenewalRiskBand]` column counts for a lot. Weights are counted over distinct
schemas, so clones do not skew them.
*Code:* `engine.Engine._score`.

## 8. Relationships: structure and behaviour

**Problem.** Two models can join the same columns yet filter differently. A bidirectional
filter, or an inactive relationship that needs `USERELATIONSHIP`, changes what the *same* DAX returns.

**Idea.** Compare on two levels:

| Level | Compares | Used for |
|-------|----------|----------|
| structure | which two columns are joined | similarity facet |
| behaviour | filter direction, active flag, cardinality | drift (blocks retirement) |

A join present in both with equal behaviour counts 1.0; the same join with different behaviour
counts **0.5**; a join in only one model counts 0.

**Orientation.** Microsoft defines a one-direction filter as: rows selected on the **To** end
filter the **From** end. The tool therefore compares *who filters whom*, not how the join was
written. Stating the same join with From and To swapped flips the filter, and is reported as
`filter direction dim -> fact vs fact -> dim`. Bidirectional joins are symmetric.

Real example: `Fact Sales` to `Dim Product`, one model one-direction, the other both
directions: relationship facet 0.5, band downgraded from `exact-clone` to `strong-duplicate`,
action `REVIEW_CONFLICT`: *"filter direction dimproduct -> factsales vs both directions"*.
*Code:* [relationships.py](../scripts/overlap_detector/relationships.py).

## 9. Data source identity

**Problem.** Same table names, same columns, same measures, but a **different lakehouse, database or
source table** means different data. Merging those models would change numbers or lose data, so they
are not duplicates to consolidate. (They are still worth seeing: a copied template or regional shard
means duplicated maintenance.)

**Idea.** Work out *where each model reads from*, in three layers:

| Layer | What it is | Example value |
|-------|------------|---------------|
| physical | the connection | SQL server and database; a OneLake path `workspaceId/lakehouseId`; a file path |
| logical | the Direct Lake table | `dbo.sales_eu` |
| objects | the table or view picked inside a connection | `Source{[Schema="dbo", Item="sales_eu"]}` gives `dbo / sales_eu` |

Three details make this reliable:

- **Parameters are resolved to their values.** A model that connects with
  `Sql.Database(varServer, varDatabase)` is identified by what those parameters *contain*
  (`expression varDatabase = "LakehouseEU"`), not by their names. Two models with the same
  parameter names but different values are different sources. An unresolvable name stays symbolic
  and counts as evidence only if it is not a generic word like `Server`.
- **OneLake paths are recognised.** `AzureStorage.DataLake("https://onelake.dfs.fabric.microsoft.com/<ws>/<lakehouse>")`
  becomes `(onelake, ws/lakehouse)`. Endpoint spellings such as `msit-onelake...` and `onelake...`
  are the same place.
- **Comments are ignored**, so a commented-out old connection is not counted.

**Comparison rule.**

| Layer | Rule | Why |
|-------|------|-----|
| physical | must be **exactly equal** when both models have one | a different connection is a different source |
| logical, objects | conflict only if **neither side's set contains the other** | a trimmed copy that reads a *subset* of the other model's tables is fine; two models that each read something the other doesn't (`sales_eu` vs `sales_us`) conflict |
| either side has no evidence | never a conflict | absence of evidence is not evidence |

| Situation | Result |
|-----------|--------|
| Direct Lake, same table, different lakehouse (SQL endpoint **or** OneLake path) | conflict |
| Same lakehouse, different table (`sales_eu` vs `sales_us`) | conflict |
| Import, same server, different table or view | conflict |
| Connection via parameters, different parameter values | conflict |
| Trimmed copy reading a subset of the other's tables | no conflict |
| Same OneLake ids, different endpoint spelling | no conflict |

**Effect.** A source conflict blocks `exact-clone`, `strong-duplicate` and `subset` (the pair falls
to `needs-review` with the reason shown, e.g. *"different source table/view: dbo/sales_eu vs
dbo/sales_us"*), and counts as drift if it appears between a cluster member and its keeper.

**Not covered yet.** The comparison is per model, not per table (a model reading
sources A and B into tables 1 and 2 looks the same as one reading them into 2 and 1); native SQL
queries and filters written in the M code (`WHERE Region = 'EU'`) are not compared.
*Code:* [sources.py](../scripts/overlap_detector/sources.py), source parsing in [tmdl.py](../scripts/overlap_detector/tmdl.py).

## 10. Five facets into a headline

| Facet | Weight | Active only if both models have... |
|-------|--------|-------------------------------------|
| measure | 0.40 | at least one measure with DAX |
| schema | 0.20 | at least one table |
| source_logical | 0.22 | Direct Lake / entity tables |
| source_physical | 0.08 | a parsed connection (SQL, Snowflake, CSV...) |
| rel | 0.10 | at least one relationship |

Weights are **renormalised over the active facets**. Example (Revenue Model vs Revenue Model Both):
logical source inactive; measure 1.0, schema 1.0, physical 1.0, rel 0.5:
`(0.40 + 0.20 + 0.08 + 0.10 x 0.5) / (0.40 + 0.20 + 0.08 + 0.10) = 0.73 / 0.78 = 0.94`.

A missing facet is *not* scored as 0, it is left out. The headline only **ranks** pairs.

## 11. Bands: evidence-gated labels

Checked top to bottom; the first rule that matches wins.

| Order | Band | Needs |
|-------|------|-------|
| 0 | (gate) | A **source conflict** ([section 9](#9-data-source-identity): different connection, Direct Lake table, or source table/view) blocks bands 1 to 3: merging models that read different data can lose data. |
| 1 | `exact-clone` | measure >= 0.95 **and** schema >= 0.95 (or identical fingerprint) |
| 2 | `strong-duplicate` | >= 3 ref-backed matches, measure >= 0.55, and schema or logical source >= 0.50 |
| 3 | `subset` | >= 3 ref-backed, containment >= 0.80, schema >= 0.40, measure < 0.55 |
| 4 | `related-source` | logical source >= 0.60 and measure < 0.30 |
| 5 | `needs-review` | measure >= 0.85, **or** headline >= 0.45, **or** (>= 5 ref-backed matches covering >= 40% of the smaller model) |
| 6 | `unrelated` | everything else |

Downgrade rule: an `exact-clone` with a same-name measure conflict, or a relationship
behaviour difference, becomes `strong-duplicate`. **"Exact" means nothing differs.**

Why gates, not just a score: schema or source overlap alone must never produce a duplicate, and
different sources must never be ignored. In the
example, Revenue Model vs Headcount shares only the data source (facet 1.00) and scores a headline of 0.12: `unrelated`.
*Code:* `engine.classify_band`.

## 12. Blocking: fewer pairs for big estates

**Problem.** 2,000 models means about 2 million pairs.

**Idea.** An inverted index. For each model collect "keys": its distinctive measure names,
its measure fingerprints and its `table[column]` names. Index key to models. Only pairs that
share **at least 3 keys** are scored. Keys held by more than `max(10, 40% of models)` are ignored
(no signal, and they cause the blow-up). Exact-clone groups are always kept.

Automatic: **off below 150 models** (full scoring is fast and complete), on above. Force with
`--blocking on|off`. Tests confirm blocking yields the same clusters as full scoring on synthetic
families; it has not been measured at tenant scale.
*Code:* [blocking.py](../scripts/overlap_detector/blocking.py).

## 13. Clusters: average-linkage and cohesion

**Problem.** Linking every duplicate pair and taking connected groups is fragile: if A~B and B~C,
A and C land together even when A and C barely resemble each other.

**Idea.** Start from those groups, then refine each with **average-linkage**: two sub-groups
merge only if the **mean** headline between all their members is at least 0.55.

```text
A~B = 0.95    B~C = 0.90    A~C = 0.05
Merge A,B (0.95).  Merge C into {A,B}? average = (0.90 + 0.05) / 2 = 0.475 < 0.55  ->  C stays out.
(Connected groups alone would have put all three together.)
```

Then `subset` models attach to their single best container, so a small shared model cannot
bridge two unrelated clusters. Each cluster reports **cohesion**: the mean and the weakest
pairwise headline, so you can see how tight it is.
*Code:* [cluster.py](../scripts/overlap_detector/cluster.py).

## 14. Promotion chains

**Problem.** `Sales-dev`, `Sales-test`, `Sales-prod` holding the same model is healthy.

**Idea.** Parse each workspace name into *(family, environment)*: strip a trailing environment
word only when it is a separate token.

```text
People-dev      -> family "people"      env dev
People-prod     -> family "people"      env prod
Sales_Team_QA   -> family "sales team"  env qa
Finance         -> family "finance"     env base
Sales-feature-x -> family "sales"       env feat
```

Models with the same normalised name in the same family but different environments form a
**chain** and are excluded from duplicate clusters. Environment rank (prod highest) also breaks ties
when picking a keeper.
*Code:* [lifecycle.py](../scripts/overlap_detector/lifecycle.py).

## 15. Freshness

| Condition | State |
|-----------|-------|
| No partitions found | `unknown` |
| Only DirectQuery / live | `not-applicable` |
| Refresh history could not be read (permission, unsupported type) | `unknown` |
| A completed refresh within the window | `fresh` |
| Completed refreshes exist but all older than the window | `stale` |
| Only failed / cancelled / running refreshes | `stale` (reason: no completed refresh) |
| Empty history, Import model | `stale` ("never refreshed or history purged") |
| Empty history, Direct Lake only | `unknown` (refreshes may not be logged) |
| Empty history but `--retention-days` is shorter than the window | `unknown` |

Unknown is never turned into stale. A **failed** latest attempt does not erase an earlier success
inside the window.
*Code:* [freshness.py](../scripts/overlap_detector/freshness.py).

## 16. Choosing the keeper

Pick the member with the highest tuple, compared left to right:

```text
( freshness rank,  most recent successful refresh,  measure count,  table count,  environment rank )
   fresh 3 > unknown / n-a 2 > stale 1
```

In the example: Finance's Revenue Model (refreshed 0.4 days ago) beats every other copy.
Different from picking "the biggest": a large copy nobody refreshes loses to a smaller live one.
*Code:* `recommend.pick_keeper`.

## 17. Choices we deliberately did not make

| Not done | Reason |
|----------|--------|
| Embeddings / neural similarity | blur `SUM` and `AVERAGE`; scores cannot be explained |
| Full DAX parser (syntax tree) | not needed for the evidence rules; known limit: `(A+B)*C` vs `A+(B*C)` can look alike |
| Comparing data rows | needs query access and is slow; the tool is about design overlap |
| Using report usage | needs more permissions; stated as a limit, see [page 6](06-reference-and-faq.md#known-limits) |
| Auto-deleting | decision support only |

Next: [Decisions and reports](05-decisions-and-reports.md).
