"""Command line: `slowguard snapshot` and `slowguard check`."""

import argparse
import json
import os
import sys
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path

import psycopg

from slowguard import queries, report
from slowguard.forecast import Forecaster
from slowguard.sandbox import Sandbox, SandboxError, ensure_disposable
from slowguard.snapshot import Snapshot, take


def _growth(value: str) -> tuple[str, float]:
    table, separator, percent = value.partition("=")
    try:
        if not separator:
            raise ValueError
        return table, float(percent.removesuffix("%")) / 100
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected table=percent per day, got {value!r}") from None


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="slowguard", description="Forecast when a PostgreSQL query will become slow."
    )
    parser.add_argument("--version", action="version", version=version("slow-query-guard"))
    commands = parser.add_subparsers(dest="command", required=True)
    snap = commands.add_parser("snapshot", help="save planner statistics from a live database")
    snap.add_argument("--dsn", default=os.environ.get("DATABASE_URL"), help="or DATABASE_URL")
    snap.add_argument("--out", type=Path, default=Path("slowguard.json"))
    check = commands.add_parser("check", help="forecast queries; exit 1 if any is slow soon")
    check.add_argument("--snapshot", type=Path, default=Path("slowguard.json"))
    check.add_argument("--schema", type=Path, required=True, help="pg_dump --schema-only file")
    check.add_argument("--base-schema", type=Path, help="schema before this change")
    check.add_argument("--queries", type=Path, required=True, help="folder of .sql files")
    check.add_argument(
        "--sandbox",
        default=os.environ.get("SLOWGUARD_SANDBOX"),
        help="empty PostgreSQL 18+ server you can throw away, or SLOWGUARD_SANDBOX",
    )
    check.add_argument("--allow-shared-server", action="store_true")
    check.add_argument("--fail-days", type=int, default=90)
    check.add_argument(
        "--growth", type=_growth, action="append", default=[], metavar="TABLE=PERCENT",
        help="daily growth, when it cannot be worked out from a creation time column",
    )  # fmt: skip
    check.add_argument("--markdown", type=Path)
    check.add_argument("--html", type=Path)
    check.add_argument("--json", type=Path)
    return parser


def _check(args: argparse.Namespace) -> int:
    if not args.sandbox:
        raise SandboxError("give --sandbox or set SLOWGUARD_SANDBOX")
    if not args.allow_shared_server:
        ensure_disposable(args.sandbox)
    snapshot = Snapshot.load(args.snapshot)
    wanted = queries.load(args.queries)
    overrides = dict(args.growth)
    unknown = set(overrides) - {t.name for t in snapshot.tables}
    if unknown:
        raise queries.QueryError(f"--growth names unknown tables: {', '.join(sorted(unknown))}")
    base = None
    if args.base_schema:
        with Sandbox(args.sandbox, args.base_schema.read_text()) as sandbox:
            base = Forecaster(sandbox, snapshot, overrides).today_plans(wanted)
    with Sandbox(args.sandbox, args.schema.read_text()) as sandbox:
        forecaster = Forecaster(sandbox, snapshot, overrides, base=base)
        still = [t.name for t in snapshot.tables if t.name not in forecaster.growing]
        if still:
            print(
                f"note: assuming no growth for {', '.join(still)}; use --growth to set it",
                file=sys.stderr,
            )
        results = forecaster.run(wanted)
    text = report.markdown(results, snapshot.taken_at, args.fail_days)
    print(text)
    if args.markdown:
        args.markdown.write_text(text)
    if args.html:
        args.html.write_text(report.html(results, snapshot.taken_at, forecaster.growing))
    if args.json:
        args.json.write_text(json.dumps([asdict(r) for r in results], indent=1) + "\n")
    return int(any(r.likely_day is not None and r.likely_day <= args.fail_days for r in results))


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "check":
            return _check(args)
        if not args.dsn:
            raise SandboxError("give --dsn or set DATABASE_URL")
        snapshot = take(args.dsn)
        snapshot.save(args.out)
        hidden = sum(c.redacted for t in snapshot.tables for c in t.columns)
        print(f"Saved {len(snapshot.tables)} tables to {args.out}; {hidden} text columns redacted.")
        return 0
    except (OSError, ValueError, SandboxError, psycopg.Error) as error:
        print(f"slowguard: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
