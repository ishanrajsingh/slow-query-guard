# Accuracy

All numbers come from scripts in `benchmarks/`, on one Apple laptop with PostgreSQL 18 in Docker
(1.2 GB memory, 128 MB shared buffers). The data is synthetic. Expect other numbers on other
machines, and please report them.

## Growth forecasts

`benchmarks/backtest.py` builds a small database, takes a snapshot and forecasts. Then it builds
the same database at the later size and measures every query. Growth is estimated from the
snapshot, not given. The time limit is 50 ms.

192 forecasts. The real plan changed in 6, and 22 queries became slower than 50 ms.

| Method | Right plan | Right plan when it changed | Typical error | 9 in 10 errors below | Caught | False alarms |
|---|---|---|---|---|---|---|
| No change | 186/192 | 0/6 | 13.37x | 76.13x | 0/22 | 0 |
| Time x row growth | n/a | n/a | 1.12x | 5.83x | 21/22 | 3 |
| Row counts only | 176/192 | 5/6 | 1.85x | 5.31x | 14/22 | 1 |
| Slow Query Guard | 185/192 | 2/6 | 1.08x | 1.33x | 21/22 | 1 |

The real time was inside the forecast range in 93 of 101 cases of at least 1 ms.

What this does and does not show:

- **Most queries simply slow down with row count.** Multiplying by growth catches as many of them.
  The gain is in queries that do not follow that rule: fewer false alarms and smaller large errors.
- **Predicting the exact new plan is a weak spot** (2 of 6). Changing only row counts predicted
  more of the changed plans, but also predicted changes that did not happen. In an earlier run
  most of the missed changes were between plans that both took under 1 ms.
- Times are guessed too low once data no longer fits in memory, by up to about 1.5x at 64x growth.
- The width of the range (exponent 0.15) was chosen on a run with seed 0.42. The table uses seed
  0.77: new data, but the same schemas and queries.

## Adding and dropping indexes

`benchmarks/index_change.py` forecasts seven index changes, then really makes them. The forecast
direction was right in all 22 cases where time at least doubled or halved. Exact times are rough:

| Change | Typical error | Worst error |
|---|---|---|
| Drop an index | 2.1x | 5.5x |
| Add an index | 5.5x | 16.0x |

Times after adding an index are usually guessed too high, so "should last until" dates tend to be
cautious.

## Run it yourself

```bash
pip install -e '.[dev]'
docker compose up -d --wait
python benchmarks/backtest.py "$SLOWGUARD_SANDBOX"
python benchmarks/index_change.py "$SLOWGUARD_SANDBOX"
```

`--only "shop, steady"` runs one part of the backtest.
