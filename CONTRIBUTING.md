# Contributing

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e '.[dev,demo]'
docker compose up -d --wait
export SLOWGUARD_SANDBOX=postgresql://postgres:sandbox@127.0.0.1:5439/postgres
```

Before opening a pull request:

```bash
ruff format . && ruff check . && mypy
pytest
```

`pytest` skips the database tests when `SLOWGUARD_SANDBOX` is not set.

If you change how forecasts are made, run both scripts in `benchmarks/` and put the before and
after tables in the pull request. Update `docs/accuracy.md` even if the numbers got worse.
