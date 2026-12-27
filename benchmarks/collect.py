"""Measure many real queries once, so forecasting techniques can be compared on the same data.

python benchmarks/collect.py postgresql://postgres:sandbox@127.0.0.1:5439/postgres "shop, steady"

Writes benchmarks/data/<scenario>.json. Each record holds today's plan and time, the plan forecast
for later (or after an index change), and the time really measured then.
"""

import json
import sys
import time
from pathlib import Path
from typing import Any

import psycopg
from backtest import LIMIT_MS, SCENARIOS, Scenario, build, measure

from slowguard.forecast import growth_for
from slowguard.growth import age
from slowguard.queries import parse, variants
from slowguard.sandbox import Sandbox
from slowguard.snapshot import Snapshot, take

CHANGES = {
    "shop": ["orders_customer ON orders (customer_id)", "items_order ON items (order_id)",
             "items_product ON items (product_id)", "orders_total ON orders (total)"],
    "desk": ["messages_ticket ON messages (ticket_id)", "messages_created ON messages (created_at)",
             "tickets_assignee ON tickets (assignee, created_at)"],
    "social": ["likes_post ON likes (post_id)", "posts_topic ON posts (topic)",
               "likes_liker ON likes (liker, created_at)", "posts_score ON posts (score)",
               "likes_created ON likes (created_at)"],
}  # fmt: skip


def work(sandbox: Sandbox, sql: str, params: dict[str, str]) -> dict[str, Any]:
    plan = sandbox.plan(sql, params)
    return {"plan": plan.tree, "amounts": plan.amounts}


def pages(snapshot: Snapshot) -> dict[str, int]:
    out = {t.name: t.pages for t in snapshot.tables}
    return out | {i.name: i.pages for t in snapshot.tables for i in t.indexes}


def cases_for(scenario: Scenario, snapshot: Snapshot) -> list[Any]:
    out = []
    for name, text in scenario.spec[2].items():
        header, body = text.split("|", 1)
        query = parse(name, f"-- slowguard: today_ms=1 limit_ms={LIMIT_MS} {header}\n{body}")
        out += [(query, v, p) for v, p in variants(query, snapshot).items()]
    return out


def forecasts(server: str, schema: str, snapshot: Snapshot, cases: list[Any]) -> list[Any]:
    with Sandbox(server, schema) as sandbox:
        sandbox.load(snapshot)
        return [work(sandbox, q.sql, p) for q, _, p in cases]


def growth(server: str, scenario: Scenario, seed: float) -> list[dict[str, Any]]:
    build(server, "backtest", scenario, 0, seed)
    snapshot = take(psycopg.conninfo.make_conninfo(server, dbname="backtest"))
    cases = cases_for(scenario, snapshot)
    today = measure(server, "backtest", cases)
    rates = growth_for(snapshot, scenario.growth.shape)
    before = forecasts(server, scenario.spec[0], snapshot, cases)
    records = []
    for day in scenario.days:
        later = age(snapshot, rates, day)
        after = forecasts(server, scenario.spec[0], later, cases)
        build(server, "backtest", scenario, day, seed / 2)
        actual = measure(server, "backtest", cases)
        for i, (query, variant, _) in enumerate(cases):
            records.append({
                "kind": "growth", "group": scenario.name, "day": day, "query": query.name,
                "variant": variant, "today_ms": today[i][0], "actual_ms": actual[i][0],
                "today": before[i] | {"pages": pages(snapshot)},
                "later": after[i] | {"pages": pages(later)},
                "real_plan": actual[i][1],
            })  # fmt: skip
    return records


def index_changes(server: str, scenario: Scenario, seed: float) -> list[dict[str, Any]]:
    """Add and drop indexes on the database left behind by `growth`."""
    records = []
    dsn = psycopg.conninfo.make_conninfo(server, dbname="backtest")
    for body in CHANGES[scenario.name.split(",")[0]]:
        name = body.split()[0]
        without = "\n".join(x for x in scenario.spec[0].splitlines() if f" {name} " not in x)
        schemas = {"with": f"{without}\nCREATE INDEX {body};", "without": without}
        seen: dict[str, Any] = {}
        with psycopg.connect(dsn, autocommit=True) as conn:
            for state in ("with", "without"):
                conn.execute(f"DROP INDEX IF EXISTS {name}".encode())
                if state == "with":
                    conn.execute(f"CREATE INDEX {body}".encode())
                    conn.execute("VACUUM ANALYZE")
                snapshot = take(dsn)
                cases = [c for c in cases_for(scenario, snapshot) if c[1] == "typical"]
                seen[state] = (snapshot, cases, measure(server, "backtest", cases))
            if name in scenario.spec[0]:
                conn.execute(f"CREATE INDEX {body}".encode())
        for verb, old, new in (("add", "without", "with"), ("drop", "with", "without")):
            snapshot, cases, times = seen[old]
            before = forecasts(server, schemas[old], snapshot, cases)
            after = forecasts(server, schemas[new], snapshot, cases)
            for i, (query, variant, _) in enumerate(cases):
                records.append({
                    "kind": verb, "group": f"{scenario.name.split(',')[0]} {verb} {name}", "day": 0,
                    "query": query.name, "variant": variant, "today_ms": times[i][0],
                    "actual_ms": seen[new][2][i][0],
                    "today": before[i] | {"pages": pages(snapshot)},
                    "later": after[i] | {"pages": pages(seen[new][0])},
                    "real_plan": seen[new][2][i][1],
                })  # fmt: skip
    return records


def main(server: str, name: str, seed: float = 0.42) -> None:
    scenario = next(s for s in SCENARIOS if s.name == name)
    began = time.time()
    records = growth(server, scenario, seed)
    if name.endswith("steady"):
        records += index_changes(server, scenario, seed)
    out = Path(__file__).parent / "data" / f"{name.replace(', ', '-')}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(records))
    print(f"{name}: {len(records)} records in {time.time() - began:.0f} s")


if __name__ == "__main__":
    main(*sys.argv[1:3], *map(float, sys.argv[3:]))
