# Contributing

Thanks for helping. Please follow the [code of conduct](CODE_OF_CONDUCT.md). Roles, and how to get
one, are in [GOVERNANCE.md](GOVERNANCE.md).

## Set up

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

## Pull requests

1. Fork, and branch from `main`.
2. Keep each pull request to one change, and add a test that fails without it.
3. Add a line to `CHANGELOG.md` if users will notice the change.
4. All checks must pass before a maintainer merges it.

## Releases (maintainers)

1. In a pull request, set the version in `pyproject.toml` and add its section to `CHANGELOG.md`.
2. After merging, tag that commit: `git tag v1.2.3 && git push origin v1.2.3`.

The release workflow tests the tag, builds the package and publishes it with the changelog notes.
