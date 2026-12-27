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
There were 306 forecasts over 40 queries, three schemas and two kinds of growth.

| Method | Typical time error | 9 in 10 errors below | Slow queries caught | False alarms |
|---|---|---|---|---|
| Assume nothing changes | 8.82x | 41.21x | 0 of 40 | 0 |
| Multiply time by row growth | 1.59x | 9.12x | 38 of 40 | 20 |
| Change only the planner's row counts | 1.60x | 6.76x | 31 of 40 | 7 |
| Slow Query Guard 0.2 | 1.18x | 1.93x | 35 of 40 | 10 |
| **Slow Query Guard 0.3** | **1.11x** | **1.61x** | **36 of 40** | **3** |

An error of 1.11x means the forecast was typically 11% off. The time after adding an index is
typically 1.3x off, and after dropping one 1.8x. The data is synthetic and was measured on one
laptop. [Full results, techniques we compared and weak spots](docs/accuracy.md).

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
         - uses: ishanrajsingh/slow-query-guard@v0.3.0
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

### Workflow

```mermaid
flowchart LR
    A[Your live database] -->|"slowguard snapshot<br/>statistics only, no rows"| B[slowguard.json]
    C[Your key queries] --> D
    B --> D{"slowguard check<br/>on every pull request"}
    E["Schema before and after<br/>the change"] --> D
    D -->|slow within 90 days| F["Check fails: date,<br/>reason and index to add"]
    D -->|safe| G[Check passes]
```

### Architecture

```mermaid
flowchart TB
    subgraph input [Your project]
        S[snapshot.json] ~~~ Q[queries/*.sql] ~~~ P[schema.sql]
    end
    subgraph core [slowguard, a Python package]
        G["growth.py<br/>ages the statistics to a future day"]
        F["forecast.py<br/>picks the days to check, finds the date"]
        T["timing.py<br/>turns planned work into milliseconds"]
        X["sandbox.py<br/>makes PostgreSQL believe that day has come"]
    end
    DB[("Empty PostgreSQL 18 in Docker<br/>its real planner, no data")]
    R["report.py<br/>Markdown, HTML, JSON, exit code"]
    S --> G
    Q --> F
    P --> X
    F <--> G
    F <--> X
    X <-->|"statistics in, plans out"| DB
    X --> T --> F
    F --> R
    R --> CI[GitHub Action]
    R --> CLI[Command line]
    F --> W[Live demo on Azure]
```

1. **Growth.** Work out how fast each table grows from the ages of its rows.
2. **Ageing.** Change the statistics to those of a future day: more rows, larger indexes, older
   history.
3. **Pretend database.** Load them into an empty PostgreSQL 18 whose files are stretched to full
   size without using disk space. The real planner behaves as if the data were there.
4. **Work, not cost.** Nudge each of the planner's prices to learn how many pages, rows and index
   entries it expects to handle. Give each kind of work a measured time, corrected with how long
   your queries take today.
5. **Search.** Load only the days needed to find when the time crosses the limit, then try indexes
   on that future database.

[Design decisions, research and other tools](docs/design.md).

### Tech stack

| Part | Built with |
|---|---|
| Forecasting | Python 3.12+, psycopg 3, PostgreSQL 18 planner |
| Choosing the time model | NumPy, SciPy, scikit-learn (benchmarks only, not needed to use the tool) |
| Live demo | FastAPI, plain JavaScript and SVG, no frontend framework |
| Hosting | Azure Container Apps (scales to zero), Bicep, GitHub Container Registry |
| Delivery | Docker, GitHub Actions, passwordless Azure sign-in (OIDC) |
| Quality | pytest on a real PostgreSQL, mypy strict, Ruff, monthly accuracy benchmark |

### Project layout

```text
src/slowguard/   the tool
demo/            the live demo
infra/           Azure template and one-time setup
benchmarks/      accuracy tests and the comparison of techniques
examples/shop/   a small example to run
tests/           unit and integration tests
```

## Limits

- It predicts the effect of data growth, not of more traffic, locks or table bloat.
- It assumes tables keep growing the way they have so far.
- Columns that hold another table's ids are recognised by a foreign key or by matching values. If
  one is missed, set its `references` in the snapshot file.
- The sandbox needs superuser access to PostgreSQL 18+. **Never point it at a real database.**
- Partitioned tables, extended statistics and schemas other than `public` are not supported yet.

## Roadmap

- Partitioned tables and schemas other than `public`
- Read `today_ms` from `pg_stat_statements` instead of asking for it
- Accuracy results from a real production database
- A separate price for tables too big for PostgreSQL's cache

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
