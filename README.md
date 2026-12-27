# Slow Query Guard

[![CI](https://github.com/ishanrajsingh/slow-query-guard/actions/workflows/ci.yml/badge.svg)](https://github.com/ishanrajsingh/slow-query-guard/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/ishanrajsingh/slow-query-guard)](https://github.com/ishanrajsingh/slow-query-guard/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

**Tells you the date a PostgreSQL query will become too slow, before it happens.**

A page can be fast on launch day and painful a year later, only because the data grew. Slow Query
Guard forecasts that day from the statistics PostgreSQL already keeps. It never copies your rows.

**[Try the live demo](https://slowguard-demo.mangosky-ab7211eb.centralindia.azurecontainerapps.io/)**:
a six-step tour that shows why apps get slow and how to stop it, then lets you try your own
numbers. The first visit can take a few seconds while the site wakes up.

![The demo: the same search with and without an index, two years from now](docs/demo.jpg)

For each query it reports:

- the likely date it crosses your time limit, with a range
- who is hit first, because one huge customer is often slow long before a typical one
- an index that helps, and how long that index should be enough

It also runs on pull requests and fails the check when a query would be too slow soon.

## How accurate is it?

We forecast from a small database, then really grew it up to 64 times and measured again.
There were 192 forecasts over 26 queries, two schemas and two kinds of growth.

| Method | Typical time error | 9 in 10 errors below | Slow queries caught | False alarms |
|---|---|---|---|---|
| Assume nothing changes | 13.37x | 76.13x | 0 of 22 | 0 |
| Multiply time by row growth | 1.12x | 5.83x | 21 of 22 | 3 |
| Change only the planner's row counts | 1.85x | 5.31x | 14 of 22 | 1 |
| **Slow Query Guard** | **1.08x** | **1.33x** | **21 of 22** | **1** |

An error of 1.08x means the forecast was typically 8% off. The data is synthetic and was
measured on one laptop. Forecasts for added or dropped indexes are much rougher.
[Full results and weak spots](docs/accuracy.md).

![Forecast showing product_sales crossing its limit on 21 May 2027](docs/report.jpg)

## Try it

You need Python 3.12+ and Docker. The example is a shop with 1.3 million orders.

```bash
pip install -e .
docker compose up -d --wait
export SLOWGUARD_SANDBOX=postgresql://postgres:sandbox@127.0.0.1:5439/postgres
slowguard check --snapshot examples/shop/snapshot.json --schema examples/shop/schema.sql \
  --queries examples/shop/queries --html report.html
```

Open `report.html`, then run `docker compose down` to stop the sandbox.

You can also [run the demo site yourself or deploy it to Azure](docs/deploy.md).

## Use it on your database

1. **Save the statistics.** This only reads PostgreSQL's catalog, in a read-only transaction.

   ```bash
   slowguard snapshot --dsn "$DATABASE_URL" --out slowguard.json
   pg_dump --schema-only --no-owner --no-privileges "$DATABASE_URL" > schema.sql
   ```

2. **Describe your important queries**, one `.sql` file each. `today_ms` is the average time now,
   for example from `pg_stat_statements`.

   ```sql
   -- slowguard: today_ms=3.2 limit_ms=60 customer=orders.customer_id
   SELECT sum(total) FROM orders WHERE customer_id = :customer;
   ```

   `customer=orders.customer_id` means "try realistic values from this column". A plain value
   such as `size=20` also works.

3. **Check pull requests.** The action writes the forecast to the job summary.

   ```yaml
   on: pull_request
   permissions:
     contents: read
   jobs:
     slow-queries:
       runs-on: ubuntu-latest
       steps:
         - uses: actions/checkout@v7
           with: { fetch-depth: 0 }
         - run: git show "origin/$GITHUB_BASE_REF:schema.sql" > /tmp/base.sql
         - uses: ishanrajsingh/slow-query-guard@v0.2.0
           with:
             snapshot: slowguard.json
             schema: schema.sql
             base-schema: /tmp/base.sql
             queries: queries
             fail-days: 90
   ```

### What is in the snapshot?

Table sizes, row counts and column statistics. PostgreSQL's statistics contain sample values, so
free text such as names and emails is replaced before saving. Numbers, dates and short status
labels are kept, including the ids of your most common customers. **Review the file before
sharing it.**

## How it works

1. Work out each table's growth from the ages of its rows.
2. Age the statistics to a future day: more rows, larger indexes, older history.
3. Load them into an empty PostgreSQL 18 database whose files are stretched to full size without
   using disk space. The real planner then behaves as if the data were there.
4. Ask it to plan each query, and turn its cost into time using today's measured time.
5. Search for the day the time crosses the limit.

[Design, sources and comparison with other tools](docs/design.md).

## Limits

- It predicts the effect of data growth, not of more traffic, locks or table bloat.
- It assumes tables keep growing the way they have so far.
- The sandbox needs superuser access to PostgreSQL 18+. **Never point it at a real database.**
- Partitioned tables, extended statistics and schemas other than `public` are not supported yet.

## Roadmap

- Partitioned tables and schemas other than `public`
- Read `today_ms` from `pg_stat_statements` instead of asking for it
- Better forecasts of which new plan PostgreSQL will pick
- Accuracy results from a real production database

## Project

| | |
|---|---|
| Ask a question | [Discussions](https://github.com/ishanrajsingh/slow-query-guard/discussions) |
| Report a bug or wrong forecast | [Issues](https://github.com/ishanrajsingh/slow-query-guard/issues/new/choose) |
| Contribute code | [CONTRIBUTING.md](CONTRIBUTING.md) |
| Who decides what, and how to get a role | [GOVERNANCE.md](GOVERNANCE.md) |
| Report a security problem | [SECURITY.md](SECURITY.md) |
| What changed | [CHANGELOG.md](CHANGELOG.md) |

Released under the [MIT license](LICENSE).
