# Documentation

> **Using these pages inside this repo.** The pages were written for the standalone tool, so they show
> `python -m overlap_detector <command>`. Here, run `python .github/skills/model-overlap-detector/scripts/run.py <command>`
> from the repo root instead (see [SKILL.md](../SKILL.md)). Leave out `--out`: reports then go to
> `.modeldev/overlap-detector/`, which is git-ignored. Examples that say `--out out` or `--cache` should use a folder
> under `.modeldev/`, because the output holds real tenant metadata and must not be committed.

Read in this order if you are new. Each page stands on its own.

| # | Page | Read it to learn... | Time |
|---|------|---------------------|------|
| 1 | [Concepts and idea](01-concepts-and-idea.md) | What problem the tool solves, the vocabulary, and the example used in every page | 5 min |
| 2 | [Getting started](02-getting-started.md) | Requirements, sign-in, permissions, your first scan | 5 min |
| 3 | [Execution flow](03-execution-flow.md) | What happens, step by step, from command to report | 10 min |
| 4 | [Algorithms](04-algorithms.md) | How models are compared, with worked numbers, and why each choice was made | 15 min |
| 5 | [Decisions and reports](05-decisions-and-reports.md) | How to read the output and what to do about each recommendation | 8 min |
| 6 | [Reference and FAQ](06-reference-and-faq.md) | Every command-line option, tunable threshold, file layout, limits, troubleshooting | lookup |
| 7 | [Gold vs incubation flow](07-gold-vs-incubation.md) | The second flow: compare authoritative (gold) models with users' copies, with owners | 10 min |

## The tool in one paragraph

You point it at one or more Fabric workspaces. It downloads the definition of every Power BI
semantic model, turns each into a comparable "model card", scores every pair of models on
measures, schema, data source and relationships, and groups the genuine duplicates into clusters.
For each cluster it picks the **freshest** copy to keep and, using each copy's refresh history,
marks older copies as **retirement candidates** only when that is safe. It writes an HTML
dashboard, a Markdown report, a CSV work-list and JSON. It never deletes anything: a person
confirms every action.

There are **two flows**. *All-vs-all* compares every model with every other and elects a keeper.
*Gold vs incubation* ([page 7](07-gold-vs-incubation.md)) compares your authoritative models with
the copies users make in incubation workspaces: gold is always the keeper, and every copy shows its
owner so you know who to contact.

## The one rule behind every decision

> **Absence of evidence is never treated as evidence.**
> A model is only called a duplicate when matching measures prove it, only called stale when
> refresh history was actually read and shows no recent success, and only offered for retirement
> when nothing differs from the copy being kept. Everything uncertain goes to a human, with the
> reason written next to it.
