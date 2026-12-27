# Accuracy

All numbers come from scripts in `benchmarks/`, on one Apple laptop with PostgreSQL 18 in Docker
(1.2 GB memory, 128 MB shared buffers). The data is synthetic. Expect other numbers on other
machines, and please report them.

## Growth forecasts

`benchmarks/backtest.py` builds a small database, takes a snapshot and forecasts. Then it builds
the same database at the later size and measures every query. Growth is estimated from the
snapshot, not given. The time limit is 50 ms.

306 forecasts (seed 0.31). The real plan changed in 77, and 40 queries became slower than 50 ms.

| Method | Right plan | Right plan when it changed | Typical error | 9 in 10 errors below | Caught | False alarms |
|---|---|---|---|---|---|---|
| No change | 229/306 | 0/77 | 8.82x | 41.21x | 0/40 | 0 |
| Time x row growth | n/a | n/a | 1.59x | 9.12x | 38/40 | 20 |
| Row counts only | 223/306 | 10/77 | 1.60x | 6.76x | 31/40 | 7 |
| Version 0.2 | same as 0.3 | same as 0.3 | 1.18x | 1.93x | 35/40 | 10 |
| Version 0.3 | 285/306 | 59/77 | 1.11x | 1.61x | 36/40 | 3 |

The real time was inside the forecast range in 158 of 173 cases of at least 1 ms. Version 0.2 is
scored with the same plans as 0.3, so its row shows only the change in turning plans into time.

These numbers cannot be compared with those published for version 0.2 (1.08x). That test had two
schemas and almost no parallel plans, which made it easier.

## Adding and dropping indexes

`benchmarks/index_change.py` forecasts seven index changes, then really makes them. The direction
was right in all 22 cases where time at least doubled or halved.

| Change | 0.2: typical, worst | 0.3: typical, worst |
|---|---|---|
| Add an index | 4.1x, 15.1x | 1.3x, 2.0x |
| Drop an index | 2.2x, 3.4x | 1.8x, 2.2x |

Times after dropping an index are usually guessed too high.

## Techniques we compared

All use the same planned future, and differ in how they turn a plan into milliseconds.
`benchmarks/collect.py` measures the queries once and `benchmarks/techniques.py` compares.

We chose on two schemas (shop, desk), always testing on queries left out of the fitting. The third
schema (social) was used only to check the choice. Numbers are typical errors.

| Technique | Choosing: average | Growth | Add | Drop | Checking: average | Growth | Add | Drop |
|---|---|---|---|---|---|---|---|---|
| Scale by planner cost | 1.52x | 1.16x | 2.65x | 2.65x | 1.70x | 1.17x | 2.82x | 3.18x |
| Version 0.2: two speeds | 1.52x | 1.16x | 3.90x | 2.58x | 1.72x | 1.22x | 5.01x | 1.51x |
| Machine learning (boosted trees) | 1.56x | 1.51x | 1.33x | 1.51x | 1.65x | 1.54x | 1.67x | 1.98x |
| Machine learning, corrected with today's times | 1.48x | 1.36x | 1.47x | 1.71x | 1.63x | 1.46x | 1.21x | 1.42x |
| Work breakdown | 1.58x | 1.48x | 1.38x | 1.40x | 1.52x | 1.55x | 1.50x | 1.56x |
| Work breakdown, corrected with the query's own time | 1.33x | 1.15x | 2.01x | 2.01x | 1.46x | 1.17x | 1.89x | 1.89x |
| **Work breakdown, corrected by likeness (used)** | **1.30x** | **1.12x** | **1.49x** | **1.65x** | **1.40x** | **1.15x** | **1.45x** | **1.63x** |
| The same, with a price for uncached pages | 1.31x | 1.13x | 1.51x | 1.96x | 1.37x | 1.15x | 1.43x | 1.61x |
| The same, with prices refitted per server | 1.30x | 1.12x | 1.41x | 1.61x | 1.38x | 1.16x | 1.42x | 1.57x |

The last two did slightly better when checking, but not when choosing, so we kept the simpler one.
[What each idea means](design.md#decisions).

## Speed

The example (6 queries, two of them also for the largest customer) takes 1.3 s instead of 4.8 s,
because 40 future databases are loaded instead of 155. The dates are within 2 days of planning
about eight times as long.

## Weak spots

- **Two of the first test's misses came from a missing foreign key.** The tool did not know that
  `likes.liker` held user ids and guessed 7 ms where the real time was 366 ms. Matching values are
  now recognised, but because we found this on the checking schema, that schema no longer counts as
  unseen for this fix.
- Exact new plans are right in 3 of 4 cases when the plan changes.
- Times are guessed too low once data no longer fits in memory.
- Prices were fitted on one computer. Today's times correct for a faster or slower one, but not for
  one where, for example, only the disk is slower.

## Run it yourself

```bash
pip install -e '.[bench]'
docker run -d --name slowguard-bench --memory 1200m --shm-size 256m -p 127.0.0.1:5440:5432 \
  -e POSTGRES_PASSWORD=sandbox postgres:18-alpine -c autovacuum=off -c fsync=off
export SERVER=postgresql://postgres:sandbox@127.0.0.1:5440/postgres
python benchmarks/backtest.py "$SERVER" --seed 0.31
python benchmarks/index_change.py "$SERVER"
```

To compare techniques, run `python benchmarks/collect.py "$SERVER" "shop, steady"` for each of the
six scenarios in `backtest.py`, then `python benchmarks/techniques.py`, with `--final` for the
check. Run nothing else meanwhile, and use a server on disk: with little memory left, timings
become unreliable.
