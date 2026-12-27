# Design

## The problem

Tests run on small databases, so a query that will be slow at full size passes. Even a
production-sized copy only shows today. Plans can also change with no code change at all:
GitLab.com was degraded for 69 minutes on 24 October 2020 after lost index statistics changed a
plan.

## Other tools

Checked in December 2026, from public READMEs and websites. We may have missed something.

| Tool | What it does | Difference |
|---|---|---|
| [RegreSQL](https://github.com/boringSQL/regresql) | Compares results and plans with a baseline, can use production statistics | Looks at today, not later |
| [DBLab](https://github.com/postgres-ai/database-lab-engine) | Fast full-size database clones | Needs a copy of production data |
| [qnta](https://qnta.dev/) | Forecasts plan cost at larger row counts and replays load | The closest. We found no dates, no per-customer forecast and no published accuracy, but could only read a summary of its site |
| [sql-regression-detector](https://github.com/Ansh24-09/sql-regression-detector) | Predicts regressions from a migration with machine learning | Needs realistic seed data |
| [HypoPG](https://github.com/HypoPG/hypopg) | Pretend indexes | Looks at today's data size |

Pretending a table is larger is not new. A
[blog post](https://dev.to/hitoshi1964/lie-to-the-postgres-planner-explain-your-query-at-10000-the-rows-2gkp)
does it by changing row counts, and [older research](https://dl.acm.org/doi/pdf/10.1145/2938503.2938552)
estimates query time at larger volumes on Oracle. What we did not find together elsewhere is a
date with a range, a separate forecast for the largest customer, how long a fix lasts, and
published accuracy.

## Decisions

**Use the real planner.** We do not model PostgreSQL. A
[2025 study](https://arxiv.org/abs/2502.01229) found that learned cost models still often choose
worse plans than PostgreSQL's own.

**Count work instead of scaling cost.** Research from
[2013](https://www.microsoft.com/en-us/research/publication/predicting-query-execution-time-are-optimizer-cost-models-really-unusable/)
found that scaling the planner's cost predicts time badly, while the same cost model with measured
prices works well. That needs the amounts of work behind the cost, which `EXPLAIN` does not show.
A plan's cost is a sum of amounts x prices, so we raise one price by 0.01% at a time and see how
much the total moves. All prices are raised 10 million times so that `EXPLAIN`'s two decimals are
enough. A test checks that the amounts add up to the planner's cost.

**Trust a query's history only as far as it applies.** If the later plan does the same kind of work
as today's, the query's own measured speed is the best guide. If the plan changes, it says little,
and the speed of the server's other queries is better. We blend the two by how alike the work is.

**Load few days.** Loading a future day is the slow part. While the plan stays the same, time
follows data size in a straight line, so we check the middle of a stretch and split it only if it
is off that line. A test compares the result with planning many more days.

**Stretch the files.** The planner reads table size from the file on disk and scales the row count
to match, so statistics alone are not enough in an empty database. We extend the files with
`truncate`, which uses almost no disk space. It runs through `COPY ... TO PROGRAM`, so any
PostgreSQL container works without extra access. Queries are planned here and never run.

**Move the past, not the present.** `now()` cannot be changed in PostgreSQL. To plan "last 7 days"
a year ahead, existing rows are made a year older and new rows fill the gap.

**Two kinds of growth.** Each forecast is made for steady growth (the same number of rows a day)
and compound growth (the same percentage a day). The one that fits the history gives the likely
date, and both widen the range.

**A range that means something.** The width depends on how much the time changes and how different
the work becomes. It was set so that 9 in 10 real times fall inside, on queries that were not used
to fit the prices. The idea of deriving uncertainty from the cost model comes from
[this 2014 paper](https://arxiv.org/abs/1408.6589).

## Tried and not used

| Idea | Why not |
|---|---|
| Machine learning (boosted trees) on the same amounts of work | Worse for growth, because trees cannot predict times beyond those they were trained on. [Earlier research](https://www.microsoft.com/en-us/research/?p=162681) reports the same problem |
| Fitting prices to each server | No clear gain over one correction per server, and more to go wrong |
| A separate price for tables larger than PostgreSQL's cache | No clear gain when we chose. It did better in the final check, so it is worth another look with new data |

Numbers for each are in [accuracy.md](accuracy.md).

## Safety

- The snapshot uses a read-only session with a 15 second limit, and reads only the catalog.
- The sandbox makes its own temporary database and drops it afterwards. The command refuses a
  server that has other databases.
- Schema files run as superuser in the sandbox. Treat a schema from a stranger like any other code
  from a stranger: only run it in a throwaway container.
