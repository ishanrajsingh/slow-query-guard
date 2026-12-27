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

**Stretch the files.** The planner reads table size from the file on disk and scales the row count
to match, so statistics alone are not enough in an empty database. We extend the files with
`truncate`, which uses almost no disk space. It runs through `COPY ... TO PROGRAM`, so any
PostgreSQL container works without extra access. Queries are planned here and never run.

**Move the past, not the present.** `now()` cannot be changed in PostgreSQL. To plan "last 7 days"
a year ahead, existing rows are made a year older and new rows fill the gap.

**Two kinds of growth.** Each forecast is made for steady growth (the same number of rows a day)
and compound growth (the same percentage a day). The one that fits the history gives the likely
date, and both widen the range.

**Two speeds.** A full scan and an index lookup of equal planner cost take very different times.
When a query switches between them, its own past speed is useless, so we use the speed seen in the
other queries.

## Safety

- The snapshot uses a read-only session with a 15 second limit, and reads only the catalog.
- The sandbox makes its own temporary database and drops it afterwards. The command refuses a
  server that has other databases.
- Schema files run as superuser in the sandbox. Treat a schema from a stranger like any other code
  from a stranger: only run it in a throwaway container.
