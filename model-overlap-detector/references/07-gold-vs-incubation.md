# 7. Gold vs incubation flow

A second way to run the tool, for estates with a **governed "gold" workspace** and **incubation
workspaces** where people build their own copies. The first flow (every model against every other
model) is unchanged. This one answers a different question:

> **Which incubation models are copies of our authoritative (gold) models, who owns them, and what should happen to each?**

## When to use which flow

| | All-vs-all (`scan --workspace ...`) | Gold vs incubation (`scan --gold-workspace ...`) |
|---|---|---|
| Question | "Which models in this estate duplicate each other?" | "Which user models copy our gold models?" |
| Who is the keeper? | Elected: the freshest, most complete copy | **Always gold.** No election. |
| What is compared | every pair | **only** gold x incubation pairs |
| Gold vs gold, incubation vs incubation | compared | **never compared** |
| Dev / test / prod naming | recognised as a promotion chain, not a duplicate | **ignored**: you chose the roles yourself |
| Result unit | clusters | one section per gold model, listing its copies |

## Running it

Giving **any** gold option switches the flow on. Everything else is the same command.

```powershell
# Gold workspace vs two incubation workspaces
python -m overlap_detector scan --gold-workspace "Gold" --incubation-workspace "Incubation A" --incubation-workspace "Incubation B" --out out

# Patterns, several gold workspaces, and files all work (names, ids, * and ?)
python -m overlap_detector scan --gold-workspace "Gold*" --incubation-workspace "Incubation*"
python -m overlap_detector scan --gold-workspaces-file gold.txt --incubation-workspaces-file incubation.txt

# Offline, from exported TMDL folders (<root>/<workspace>/<name>.SemanticModel/definition/...)
python -m overlap_detector scan --gold-dir exports\gold --incubation-dir exports\incubation
```

| Option | Meaning |
|--------|---------|
| `--gold-workspace X` | gold workspace (name, id or pattern). Repeatable. **Turns the gold flow on.** |
| `--gold-workspaces-file F` | file with one gold selector per line (`#` = comment) |
| `--gold-model X` | **only these models** of the gold workspaces are gold: model name, id, `workspace/name`, or a `*` / `?` pattern. Repeatable. Default: every model of the gold workspaces. See [Choosing individual gold models](#choosing-individual-gold-models). |
| `--gold-models-file F` | file with one gold model selector per line (`#` = comment) |
| `--incubation-workspace X` | incubation workspace. Repeatable. Same option as `--workspace`; either spelling works. |
| `--incubation-workspaces-file F` | file with one incubation selector per line (same as `--workspaces-file`) |
| `--gold-dir D` / `--incubation-dir D` | offline folders. Must be used together. |
| `--stale-days`, `--no-refresh`, `--no-owner`, `--no-evidence`, `--blocking`, `--cache`, `--workers`, `--out` | as in the other flow |

Rules the tool enforces (exit code 2 with a message):

- Gold workspaces need at least one incubation workspace, and the other way round.
- A workspace can be **both** gold and incubation (see below). If, after removing the gold models, no incubation model is left, the run stops.
- Online and offline options cannot be mixed (`--gold-dir` with workspaces, or `--gold-workspace` with `--incubation-dir`).
- `--gold-model` needs a gold workspace (or `--gold-dir`) to choose from, and every selector must match at least one model.
- `--link-threshold` is ignored: there is no clustering in this flow.

## Choosing individual gold models

By default **every model** in the gold workspaces is gold. If your gold workspace holds 10 models and
only 5 should be compared with the incubation models, name those 5:

```powershell
# By name (case-insensitive); repeat the option for each model
python -m overlap_detector scan --gold-workspace "Gold" --incubation-workspace "Incubation*" `
    --gold-model "Revenue Model" --gold-model "Margin Model" --gold-model "Pipeline Model" --gold-model "Churn Model" --gold-model "Forecast Model"

# Wildcards, a workspace-qualified name, or a model id
python -m overlap_detector scan --gold-workspace "Gold" --incubation-workspace "Incubation*" --gold-model "Sales*" --gold-model "Gold/Headcount Model" --gold-model 3f2a1c9e-...

# A file, one selector per line (# = comment); can be combined with --gold-model
python -m overlap_detector scan --gold-workspace "Gold" --incubation-workspace "Incubation*" --gold-models-file gold-models.txt
```

How a selector matches (all case-insensitive): the **whole** model name, the model **id**, or
`workspace/name`. `*` means any text and `?` one character; every other character, including `[ ]` and
`( )`, is literal. So `Sales*` matches `Sales Model` and `Sales (EU)`, but `Sales` alone matches only a
model named exactly `Sales`.

What happens:

- **Only the selected models are gold**, downloaded and compared. The other 5 gold-workspace models are not downloaded and not compared with anything.
- **Every selector must match something.** If one matches nothing (a typo), the run stops before any download (exit code 2) and lists the models that do exist.
- **The report says what was selected:** a line under the title, and `settings.gold_selection` in `results.json`.
- **A workspace can be both gold and incubation.** If you list the same workspace on both sides, the models you picked are gold and the workspace's *other* models are compared as incubation. A model that is gold is never compared with itself. This is handy for a first try on one workspace, or when your gold workspace also holds work in progress:

  ```powershell
  python -m overlap_detector scan --gold-workspace "Team Dev" --gold-model "Sales_Gold" --incubation-workspace "Team Dev"
  ```

  Without `--gold-model`, a workspace listed on both sides has all its models as gold, so nothing from it is incubation.
- **Offline:** `--gold-model` also filters `--gold-dir`.

## What is compared

```mermaid
flowchart LR
    subgraph G["Gold workspace(s)"]
      G1["Revenue Model"]
      G2["Headcount Model"]
    end
    subgraph I["Incubation workspaces"]
      I1["Revenue Copy"]
      I2["Revenue v2"]
      I3["Space Dashboard"]
    end
    G1 --- I1
    G1 --- I2
    G1 --- I3
    G2 --- I1
    G2 --- I2
    G2 --- I3
```

Only the lines drawn are scored. With G gold and I incubation models that is **G x I** pairs (the
all-vs-all flow would score (G+I)(G+I-1)/2). The scoring of a pair is exactly the one described in
[Algorithms](04-algorithms.md): measures, schema, data sources, relationships, evidence-gated bands,
drift. What changes is how the pairs are used.

## Execution flow

1. **Resolve** gold and incubation workspaces. If `--gold-model` is given, keep only the matching gold models (a selector that matches nothing stops the run). Any model that is gold is removed from the incubation side.
2. **Download and parse** every model of both sides (same as before; failures are recorded with the role `[gold]` or `[incubation]`).
3. **Owners:** one Power BI request per workspace returns every model's owner, creation date and link ([owners](#owners)).
4. **Refresh history** for every model (gold too, for display).
5. **Score** the gold x incubation pairs (blocking is used only above 150 models in total).
6. **File each incubation model under its best gold match.** Ranking: `exact-clone` > `strong-duplicate` > `subset` > `needs-review`, then by headline score. Models that only read the same source tables ("related-source") are **not copies** and are not filed.
7. **Decide an action** for each filed copy, with gold as the keeper.
8. **Write reports.**

An incubation model that resembles **several** gold models appears once, under the best one, and
lists the other strong matches ("also resembles ...") so nothing is hidden.

## What each incubation model is called

| Relation | When | Meaning |
|----------|------|---------|
| exact copy | band `exact-clone` | nothing differs |
| near copy | band `strong-duplicate` | same measures and schema with a difference (see drift) |
| trimmed copy of gold | band `subset`, smaller than gold | gold with parts removed |
| extension of gold | band `subset`, larger than gold | contains all of gold plus more |
| same design, different data source | `needs-review`, design matches but it reads other data | a template copied onto another lakehouse / database |
| partial overlap | `needs-review` otherwise | shares part of gold; for a person to judge |

## Actions (gold is always the keeper)

Same action names as the other flow, with gold as the reference.

| Action | When | What to do |
|--------|------|------------|
| **RETIRE_CANDIDATE** | duplicate of gold, **no drift**, `stale` | confirm nobody uses it, tell the owner, retire |
| **CONSOLIDATE** | duplicate of gold, no drift, still `fresh` | find its users, move them to gold, then retire |
| **REVIEW_CONFLICT** | differs from gold (drift) | the owner decides: contribute the change to gold, or keep a deliberate variant |
| **VERIFY** | no drift, freshness `unknown` or `not-applicable` | get the missing information first |
| *(no action)* partial overlap | `needs-review` | listed for review only |

**Drift** is the same list as before (different logic in a same-name measure, different data
source, extra relationships, different column types, different filter direction, RLS on one side
only) **plus two checks that matter only when gold is the authority**:

- `N measure(s) not in gold (lost if retired)`: the user added their own measures. Retiring the copy would lose them.
- `N table(s) not in gold`: the user added tables.

Things the copy *lacks* compared with gold are normal for a trimmed copy and are not drift.

## Worked example

Gold workspace `Gold` holds two authoritative models. Two incubation workspaces hold eight models.
Refresh ages are as seen on the scan day; window is 7 days.

| Incubation model | Owner | Refreshed | What it really is |
|------------------|-------|-----------|-------------------|
| Revenue Copy | alex | 40 days ago | identical copy |
| Revenue Sandbox | sam | 2 days ago | identical copy, still refreshed |
| Revenue v2 (my edits) | priya | 25 days ago | every measure's filter changed (`"Yes"` to `"No"`) |
| Revenue Extended | lee | 3 days ago | gold's 12 measures plus 8 of its own |
| Revenue Lite | kim | 60 days ago | 5 of gold's 12 measures |
| Revenue EU | omar | 5 days ago | same design, reads another lakehouse |
| Revenue Archive | alex | unknown | identical copy; refresh history not readable |
| Space Dashboard | dana | 1 day ago | unrelated |

Real output (shortened):

```text
### G1 - gold `Revenue Model` (Gold, gold.team@contoso.com)
Gold freshness: fresh (refreshed 0.4d ago)

- RETIRE_CANDIDATE `Revenue Copy` (Incubation A, alex@contoso.com) - exact copy, similarity 1.00, freshness stale (40.0d ago)
- RETIRE_CANDIDATE `Revenue Lite` (Incubation A, kim@contoso.com) - trimmed copy of gold, subset, similarity 0.42, stale (60.0d ago)
- CONSOLIDATE `Revenue Sandbox` (Incubation A, sam@contoso.com) - exact copy, fresh (2.0d ago)
- REVIEW_CONFLICT `Revenue v2 (my edits)` (Incubation B, priya@contoso.com) - near copy, similarity 0.90
    - drift: 12 same-name measure(s) with different logic: Revenue Measure 0, Revenue Measure 1, ...
- REVIEW_CONFLICT `Revenue Extended` (Incubation B, lee@contoso.com) - near copy, similarity 0.60
    - drift: 8 measure(s) not in gold (lost if retired): Revenue Measure 12, Revenue Measure 13, ...
- VERIFY `Revenue Archive` (Incubation B, alex@contoso.com) - exact copy, freshness unknown (no permission ...)

Partial overlaps (no action, review):
- `Revenue EU` (Incubation B, omar@contoso.com) - same design, different data source, headline 0.90
    different physical source / endpoint: srv/gold_lakehouse vs srv/eu_lakehouse

## 2. Gold models with no copies found
- `Headcount Model` (Gold, gold.team@contoso.com)

## 3. Copies by owner (who to contact)
| owner | copies | retire | consolidate | conflict | verify | partial overlaps |
| alex@contoso.com | 2 | 1 | 0 | 0 | 1 | 0 |
| kim@contoso.com  | 1 | 1 | 0 | 0 | 0 | 0 |
| lee@contoso.com  | 1 | 0 | 0 | 1 | 0 | 0 |
| omar@contoso.com | 0 | 0 | 0 | 0 | 0 | 1 |
| priya@contoso.com| 1 | 0 | 0 | 1 | 0 | 0 |
| sam@contoso.com  | 1 | 0 | 1 | 0 | 0 | 0 |

## 5. Incubation models with no copy relationship to gold
- `Space Dashboard` (Incubation A, dana@contoso.com)
```

How to read it:

- **Revenue Extended** is flagged although it looks like gold plus more: retiring it would lose lee's 8 measures. lee should decide whether those belong in gold.
- **Revenue v2** is the "edited copy" case: priya changed logic, so the numbers will not match gold. Resolve the difference first.
- **Revenue EU** is *not* offered for retirement: it reads different data. It is listed as an overlap so someone can decide whether it is a legitimate regional variant.
- **Headcount Model** having no copies is a finding too.

## Owners

Both flows now show who owns each model, in the report, dashboard, CSV and JSON.

- **Source:** the Power BI dataset record's `configuredBy` field, normally the owner's email. It is fetched with **one request per workspace** (`GET /groups/{workspace}/datasets`), together with the creation date and a link to the model. The Fabric items API has no owner field.
- **Meaning:** `configuredBy` is whoever last configured or took over the model. It is the best contact available from the API, but it can change when someone takes the model over.
- **Name vs email:** the API returns an email / UPN, not a display name. Resolving display names would need Microsoft Graph (a separate permission) and is not done.
- **Missing owner:** shown as `owner unknown`. This happens if the list cannot be read (no access) or the field is empty. It never stops a scan; the log says which workspace.
- **Skip it** with `--no-owner`. Offline folders carry no owner, so owner fields are empty there.
- **Contact list:** section 3 of the report ("Copies by owner") groups the copies per person, so you can send each owner one message.

## Output files

Same four files as the other flow, in `--out`:

| File | Contents |
|------|----------|
| `dashboard.html` | KPIs, one card per gold model with its copies and partial overlaps, copies by owner, gold models without copies, built-on-gold, unrelated models, not analysed. Model names link to the Power BI service. |
| `report.md` | the same as text (sections 1 to 6) |
| `worklist.csv` | one row per related incubation model: gold model and owner, kind (`copy` / `partial overlap`), action, relation, band, similarity, incubation workspace / model / id, **owner, created, web_url**, freshness, reasons, drift, notes, also resembles |
| `results.json` | `"mode": "gold"`, `summary`, `gold_models` (each with `gold`, `copies`, `partial_overlaps`), `owners`, `built_on_gold`, `incubation_unmatched`, `unscored` |

Unless you pass `--no-evidence`, two more files are written: `evidence.html` and `evidence.json`. Every copy
and partial overlap in the dashboard has an `evidence →` link, and each drift sentence has a `details →` link
to the exact measures, relationships, columns, tables, sources or security roles that differ from the gold
model (gold is the reference side). See [5. Decisions and reports](05-decisions-and-reports.md).

`summary` has: gold_models, incubation_models, gold_with_copies, gold_without_copies, copies_found,
retire_candidates, consolidate, review_conflict, verify, partial_overlaps, built_on_gold,
incubation_unmatched, system_excluded, pairs_scored, unscored, freshness.

Two other sections in the report:

- **Built on gold:** an incubation model that is a composite layer *on top of* a gold model is a consumer, not a copy, and is listed separately.
- **Not analysed:** models that could not be read, tagged `[gold]` or `[incubation]`. A gold model that could not be read is worth chasing, since its copies cannot be checked.

## Limits and tips

- **Gold with no measures.** Duplicate labels need measure evidence (at least 3 matching measures). A gold model that is only tables, or an incubation copy where users renamed every table and column, will not be matched. Check "unrelated" models if you expect copies.
- **Renamed copies.** If a user renames the tables or columns, their measures still match gold *by structure*, but without shared references, so the pair usually lands in "partial overlap" (needs-review), not as a duplicate. A copy where both measures and tables were rewritten will look unrelated.
- **Same-name models in different workspaces** are always kept apart (Fabric ids).
- **Gold freshness** is shown for information. It never changes which model is the keeper, but a stale gold model is flagged in the report because it affects your trust in the comparison.
- **"Fresh" is not "used".** As before, check report usage and downstream reports before retiring anything. Contact the owner first: that is what the owner column is for.
- **Scale.** Pairs grow as G x I. Hundreds of gold models against thousands of copies is a large job; blocking turns on automatically above 150 models in total.
- **Per-table source comparison** and **native query filters** remain open limits (see [Reference](06-reference-and-faq.md#known-limits)).

Back to the [index](README.md).
