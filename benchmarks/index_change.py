"""Check forecasts for adding and dropping an index, by really doing both.

python benchmarks/index_change.py postgresql://postgres:pg@127.0.0.1:5434/postgres
"""

import statistics
import sys
from dataclasses import replace

import psycopg
from backtest import SCENARIOS, build, measure

from slowguard.forecast import Forecaster
from slowguard.queries import Query, parse, variants
from slowguard.sandbox import Sandbox
from slowguard.snapshot import Snapshot, take

SHOP, DESK = SCENARIOS[0], SCENARIOS[2]
CHANGES = [
    (SHOP, "CREATE INDEX orders_customer ON orders (customer_id);"),
    (SHOP, "CREATE INDEX items_order ON items (order_id);"),
    (SHOP, "CREATE INDEX items_product ON items (product_id);"),
    (SHOP, "CREATE INDEX orders_total ON orders (total);"),
    (DESK, "CREATE INDEX messages_ticket ON messages (ticket_id);"),
    (DESK, "CREATE INDEX messages_created ON messages (created_at);"),
    (DESK, "CREATE INDEX tickets_assignee ON tickets (assignee, created_at);"),
]


def forecast(
    server: str, snapshot: Snapshot, queries: list[Query], before: str, after: str
) -> dict[str, float]:
    with Sandbox(server, before) as sandbox:
        base = Forecaster(sandbox, snapshot).today_plans(queries)
    with Sandbox(server, after) as sandbox:
        results = Forecaster(sandbox, snapshot, horizon=45, base=base).run(queries)
    return {r.query: r.today_ms for r in results if r.variant == "typical"}


def main(server: str) -> None:
    print("| Change | Query | Before | Forecast after | Really after |\n|---|---|---|---|---|")
    errors: dict[str, list[float]] = {"add": [], "drop": []}
    built = None
    for scenario, index in CHANGES:
        name = index.split()[2]
        if built is not scenario:
            build(server, "backtest", scenario, 365, 0.61)
            built = scenario
        without = "\n".join(x for x in scenario.spec[0].splitlines() if f" {name} " not in x)
        queries = []
        dsn = psycopg.conninfo.make_conninfo(server, dbname="backtest")
        with psycopg.connect(dsn, autocommit=True) as conn:
            times, snapshots = {}, {}
            for state in ("with", "without"):
                conn.execute(f"DROP INDEX IF EXISTS {name}".encode())
                if state == "with":
                    conn.execute(index.encode())
                snapshots[state] = take(dsn)
                queries = [
                    parse(n, "-- slowguard: today_ms=1 {}\n{}".format(*text.split("|", 1)))
                    for n, text in scenario.spec[2].items()
                ]
                cases = [(q, "", variants(q, snapshots[state])["typical"]) for q in queries]
                times[state] = [m[0] for m in measure(server, "backtest", cases)]
            if name in scenario.spec[0]:
                conn.execute(index.encode())  # put it back for the next change
        schemas = {"with": without + "\n" + index, "without": without}
        for verb, old, new in (("add", "without", "with"), ("drop", "with", "without")):
            timed = [replace(q, today_ms=t) for q, t in zip(queries, times[old], strict=True)]
            guess = forecast(server, snapshots[old], timed, schemas[old], schemas[new])
            for q, a, b in zip(queries, times[old], times[new], strict=True):
                if max(a / b, b / a) > 2 and max(a, b) > 1:
                    errors[verb].append(max(guess[q.name] / b, b / guess[q.name]))
                    print(
                        f"| {verb} {name} | {q.name} | {a:.2f} ms | {guess[q.name]:.2f} ms | {b:.2f} ms |"
                    )
    print()
    for verb, values in errors.items():
        print(f"{verb}: typical error {statistics.median(values):.1f}x, worst {max(values):.1f}x")


if __name__ == "__main__":
    main(sys.argv[1])
