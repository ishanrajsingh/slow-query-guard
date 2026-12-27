"""Forecast from a small database, then really grow it and compare.

python benchmarks/backtest.py postgresql://postgres:pg@127.0.0.1:5434/postgres
"""

import argparse
import copy
import json
import math
import re
import statistics
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import previous
import psycopg
from psycopg import sql

from slowguard.forecast import growth_for, steps
from slowguard.growth import Growth, age
from slowguard.queries import Query, parse, variants
from slowguard.sandbox import Sandbox
from slowguard.snapshot import Snapshot, take
from slowguard.timing import estimate, server_error

LIMIT_MS = 50.0
TIMEOUT_MS = 20_000

SHOP = (
    """
CREATE TABLE customers (id int PRIMARY KEY, region text, created_at timestamptz);
CREATE TABLE orders (id int PRIMARY KEY, customer_id int REFERENCES customers, status text,
  total numeric(10,2), created_at timestamptz, note text);
CREATE TABLE items (id int PRIMARY KEY, order_id int REFERENCES orders, product_id int, qty int);
CREATE INDEX orders_customer ON orders (customer_id);
CREATE INDEX orders_created ON orders (created_at);
CREATE INDEX items_order ON items (order_id);
""",
    [
        ("customers", 0.6, 1000,
         "g, (ARRAY['n','s','e','w'])[1+g%4], {created}"),
        ("orders", 1.0, 20000,
         "g, CASE WHEN random()<.05 THEN 1 WHEN random()<.03 THEN 2"
         " ELSE 1+floor({customers}*random()^2)::int END,"
         " (ARRAY['delivered','delivered','delivered','delivered','delivered','delivered',"
         "'delivered','shipped','cancelled','pending'])[1+floor(random()*10)::int],"
         " (random()*5000)::numeric(10,2), {created}, repeat('x',60)"),
        ("items", 1.0, 40000, "g, (g+1)/2, 1+floor(random()*500)::int, 1"),
    ],
    {
        "recent orders of customer": "customer=orders.customer_id|SELECT * FROM orders WHERE customer_id=:customer ORDER BY created_at DESC LIMIT 20",
        "customer total": "customer=orders.customer_id|SELECT sum(total) FROM orders WHERE customer_id=:customer",
        "customer items": "customer=orders.customer_id|SELECT o.id,i.product_id FROM orders o JOIN items i ON i.order_id=o.id WHERE o.customer_id=:customer",
        "pending queue": "|SELECT * FROM orders WHERE status='pending' ORDER BY created_at LIMIT 50",
        "week by region": "|SELECT region,sum(total) FROM orders o JOIN customers c ON c.id=o.customer_id WHERE o.created_at>now()-interval '7 days' GROUP BY 1",
        "count by status": "|SELECT status,count(*) FROM orders GROUP BY 1",
        "largest orders": "|SELECT * FROM orders WHERE total>4995 ORDER BY total DESC LIMIT 100",
        "top products month": "|SELECT product_id,count(*) FROM items i JOIN orders o ON o.id=i.order_id WHERE o.created_at>now()-interval '30 days' GROUP BY 1 ORDER BY 2 DESC LIMIT 10",
        "order by id": "|SELECT * FROM orders WHERE id=777",
        "deep page": "|SELECT * FROM orders ORDER BY created_at DESC OFFSET 5000 LIMIT 20",
        "best customers": "|SELECT customer_id,sum(total) FROM orders GROUP BY 1 ORDER BY 2 DESC LIMIT 10",
        "product sales": "product=items.product_id|SELECT sum(qty) FROM items WHERE product_id=:product",
        "customers without orders": "|SELECT count(*) FROM customers c WHERE NOT EXISTS (SELECT 1 FROM orders o WHERE o.customer_id=c.id)",
        "all orders sorted": "|SELECT id,total FROM orders ORDER BY total",
    },
)  # fmt: skip

DESK = (
    """
CREATE TABLE accounts (id int PRIMARY KEY, plan text, created_at timestamptz);
CREATE TABLE tickets (id int PRIMARY KEY, account_id int REFERENCES accounts, state text,
  priority int, assignee int, created_at timestamptz, subject text);
CREATE TABLE messages (id int PRIMARY KEY, ticket_id int REFERENCES tickets, body text,
  created_at timestamptz);
CREATE INDEX tickets_account ON tickets (account_id, created_at);
CREATE INDEX messages_ticket ON messages (ticket_id);
CREATE INDEX tickets_open ON tickets (assignee) WHERE state = 'open';
""",
    [
        ("accounts", 0.5, 500, "g, (ARRAY['free','pro','team'])[1+g%3], {created}"),
        ("tickets", 1.0, 15000,
         "g, CASE WHEN random()<.2 THEN 1 ELSE 1+floor({accounts}*random()^3)::int END,"
         " CASE WHEN random()<.03 THEN 'open' ELSE 'closed' END, 1+floor(random()*4)::int,"
         " 1+floor(random()*40)::int, {created}, md5(g::text)"),
        ("messages", 1.0, 60000, "g, (g+3)/4, repeat('m',120), {created}"),
    ],
    {
        "account inbox": "account=tickets.account_id|SELECT * FROM tickets WHERE account_id=:account ORDER BY created_at DESC LIMIT 25",
        "account open count": "account=tickets.account_id|SELECT count(*) FROM tickets WHERE account_id=:account AND state='open'",
        "account messages": "account=tickets.account_id|SELECT count(*) FROM tickets t JOIN messages m ON m.ticket_id=t.id WHERE t.account_id=:account",
        "agent open tickets": "agent=tickets.assignee|SELECT * FROM tickets WHERE state='open' AND assignee=:agent",
        "agent history": "agent=tickets.assignee|SELECT * FROM tickets WHERE assignee=:agent ORDER BY created_at DESC LIMIT 20",
        "messages today": "|SELECT count(*) FROM messages WHERE created_at>now()-interval '1 day'",
        "tickets by plan": "|SELECT plan,count(*) FROM tickets t JOIN accounts a ON a.id=t.account_id GROUP BY 1",
        "urgent open": "|SELECT * FROM tickets WHERE state='open' AND priority=4 ORDER BY created_at LIMIT 20",
        "one ticket": "|SELECT * FROM messages WHERE ticket_id=500 ORDER BY id",
        "subject search": "|SELECT * FROM tickets WHERE subject LIKE '%abc12%'",
        "busiest tickets": "|SELECT ticket_id,count(*) FROM messages GROUP BY 1 ORDER BY 2 DESC LIMIT 10",
        "accounts newest": "|SELECT * FROM accounts ORDER BY created_at DESC LIMIT 10",
    },
)  # fmt: skip


# Used only to check the final choice. Nothing was tuned on it.
SOCIAL = (
    """
CREATE TABLE users (id int PRIMARY KEY, country text, name text, created_at timestamptz);
CREATE TABLE posts (id int PRIMARY KEY, user_id int REFERENCES users, topic int, score int,
  created_at timestamptz, body text);
CREATE TABLE likes (id int PRIMARY KEY, post_id int REFERENCES posts, liker int,
  created_at timestamptz);
CREATE INDEX posts_user ON posts (user_id, created_at);
CREATE INDEX posts_topic ON posts (topic);
CREATE INDEX likes_post ON likes (post_id);
CREATE INDEX likes_created ON likes (created_at);
""",
    [
        ("users", 0.7, 2000,
         "g, 'c'||(1+floor(30*random()^2)::int), md5(g::text), {created}"),
        ("posts", 1.0, 12000,
         "g, CASE WHEN random()<.04 THEN 1 ELSE 1+floor({users}*random()^2)::int END,"
         " 1+floor(200*random()^2)::int, floor(random()*1000)::int, {created}, repeat('p',200)"),
        ("likes", 1.0, 70000,
         "g, 1+floor({posts}*random())::int, 1+floor({users}*random())::int, {created}"),
    ],
    {
        "profile": "user=posts.user_id|SELECT * FROM posts WHERE user_id=:user ORDER BY created_at DESC LIMIT 30",
        "user reach": "user=posts.user_id|SELECT count(*) FROM posts p JOIN likes l ON l.post_id=p.id WHERE p.user_id=:user",
        "topic page": "topic=posts.topic|SELECT * FROM posts WHERE topic=:topic ORDER BY score DESC LIMIT 20",
        "topic size": "topic=posts.topic|SELECT count(*) FROM posts WHERE topic=:topic",
        "likes by person": "liker=likes.liker|SELECT * FROM likes WHERE liker=:liker ORDER BY created_at DESC LIMIT 50",
        "find name": "|SELECT * FROM users WHERE name LIKE 'abc%'",
        "likes this week": "|SELECT count(*) FROM likes WHERE created_at>now()-interval '7 days'",
        "trending": "|SELECT post_id,count(*) FROM likes WHERE created_at>now()-interval '30 days' GROUP BY 1 ORDER BY 2 DESC LIMIT 10",
        "active people": "|SELECT count(DISTINCT liker) FROM likes",
        "top per topic": "|SELECT * FROM (SELECT id,topic,row_number() OVER (PARTITION BY topic ORDER BY score DESC) n FROM posts) x WHERE n<=3",
        "posts by country": "|SELECT country,count(*) FROM posts p JOIN users u ON u.id=p.user_id GROUP BY 1",
        "best posts": "|SELECT id,score FROM posts WHERE score>=998 ORDER BY score DESC",
        "one post": "|SELECT * FROM likes WHERE post_id=321",
        "quiet posts": "|SELECT count(*) FROM posts p WHERE NOT EXISTS (SELECT 1 FROM likes l WHERE l.post_id=p.id)",
    },
)  # fmt: skip


@dataclass(frozen=True)
class Scenario:
    name: str
    spec: tuple[str, list[tuple[str, float, int, str]], dict[str, str]]
    growth: Growth
    days: tuple[int, ...]


SCENARIOS = [
    Scenario("shop, compound", SHOP, Growth(math.log(64) / 730, "compound"), (243, 487, 730)),
    Scenario("shop, steady", SHOP, Growth(1 / 45, "steady"), (180, 365, 730)),
    Scenario("desk, compound", DESK, Growth(math.log(64) / 730, "compound"), (243, 487, 730)),
    Scenario("desk, steady", DESK, Growth(1 / 45, "steady"), (180, 365, 730)),
    Scenario("social, compound", SOCIAL, Growth(math.log(64) / 730, "compound"), (243, 487, 730)),
    Scenario("social, steady", SOCIAL, Growth(1 / 45, "steady"), (180, 365, 730)),
]


def build(server: str, name: str, scenario: Scenario, day: int, seed: float) -> None:
    schema, tables, _ = scenario.spec
    with psycopg.connect(server, autocommit=True) as admin:
        admin.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name)))
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    head, *indexes = schema.split("CREATE INDEX")
    with psycopg.connect(server, dbname=name, autocommit=True) as conn:
        conn.execute(re.sub(r" REFERENCES \w+", "", head).encode())
        conn.execute("SELECT setseed(%s)", (seed,))
        counts: dict[str, int] = {}
        for table, pace, start, columns in tables:
            growth = Growth(scenario.growth.daily * pace, scenario.growth.shape)
            rows = counts[table] = round(start * growth.factor(day))
            if growth.shape == "compound":
                back = f"ln({rows}::float8/g)/{growth.daily}"
            else:
                back = f"({day}+{1 / growth.daily})*(1-g::float8/{rows})"
            created = f"now()-({back})*interval '1 day'"
            select = columns.format(created=created, **counts)
            conn.execute(
                f"INSERT INTO {table} SELECT {select} FROM generate_series(1,{rows}) g".encode()
            )
        for index in indexes:
            conn.execute(("CREATE INDEX" + index).encode())
        for table, *_ in tables:
            for line in head.split("CREATE TABLE ")[1:]:
                if line.startswith(table + " "):
                    words = line.replace("(", " ").replace(",", " ").split()
                    for i, word in enumerate(words):
                        if word == "REFERENCES":
                            conn.execute(
                                f"ALTER TABLE {table} ADD FOREIGN KEY ({words[i - 2]})"
                                f" REFERENCES {words[i + 1].rstrip(',')} NOT VALID".encode()
                            )
        conn.execute("VACUUM ANALYZE")


def measure(server: str, name: str, cases: list[tuple[Query, str, dict[str, str]]]) -> list[Any]:
    out = []
    with psycopg.connect(server, dbname=name, autocommit=True) as conn:
        conn.execute(f"SET statement_timeout = {TIMEOUT_MS}".encode())
        for query, _, params in cases:
            text = ("EXPLAIN (ANALYZE, TIMING OFF, FORMAT JSON) " + query.sql).encode()
            runs, plan = [], None
            for _ in range(6):
                row = conn.execute(text, params, prepare=False).fetchone()
                assert row is not None
                plan = row[0][0]["Plan"]
                runs.append(row[0][0]["Execution Time"])
            out.append((statistics.median(runs[1:]), plan))
    return out


def rows_only(snapshot: Snapshot, growth: dict[str, Growth], day: float) -> Snapshot:
    """The published manual trick: multiply row counts and leave everything else alone."""
    result = copy.deepcopy(snapshot)
    for table in result.tables:
        factor = growth[table.name].factor(day) if table.name in growth else 1.0
        table.rows *= factor
        for index in table.indexes:
            index.rows *= factor
    return result


def run(server: str, scenario: Scenario, seed: float) -> list[dict[str, Any]]:
    build(server, "backtest", scenario, 0, seed)
    snapshot = take(psycopg.conninfo.make_conninfo(server, dbname="backtest"))
    cases = []
    for name, text in scenario.spec[2].items():
        header, body = text.split("|", 1)
        query = parse(name, f"-- slowguard: today_ms=1 limit_ms={LIMIT_MS} {header}\n{body}")
        cases += [(query, v, p) for v, p in variants(query, snapshot).items()]
    today = measure(server, "backtest", cases)
    growth = growth_for(snapshot, scenario.growth.shape)  # inferred, not given
    records = []
    plans: dict[tuple[str, int], list[Any]] = {}
    with Sandbox(server, scenario.spec[0]) as sandbox:
        for day in (0, *scenario.days):
            for method, stats in (
                ("slowguard", age(snapshot, growth, day)),
                ("rows only", rows_only(snapshot, growth, day)),
            ):
                sandbox.load(stats)
                plans[method, day] = [sandbox.plan(q.sql, p) for q, _, p in cases]
    first = plans["slowguard", 0]
    server_off = server_error([(t[0], p) for t, p in zip(today, first, strict=True)])
    for day in scenario.days:
        build(server, "backtest", scenario, day, seed / 2)
        actual = measure(server, "backtest", cases)
        later = plans["slowguard", day]
        old = previous.forecast(
            [(t[0], a.tree, b.tree) for t, a, b in zip(today, first, later, strict=True)]
        )
        rows = max(growth.values(), key=lambda g: g.daily).factor(day)
        for i, (query, variant, _) in enumerate(cases):
            now_ms = today[i][0]
            ours = estimate(now_ms, first[i], later[i], server_off)
            guesses = {"no change": now_ms, "times row growth": now_ms * rows}
            costs = [plans["rows only", d][i].tree["Total Cost"] for d in (day, 0)]
            guesses["rows only"] = now_ms * costs[0] / costs[1]
            guesses["v0.2"] = old[i]
            guesses["slowguard"] = ours.ms
            records.append({
                "scenario": scenario.name, "day": day, "query": query.name, "variant": variant,
                "today_ms": now_ms, "actual_ms": actual[i][0], "guess_ms": guesses, "range_ms": [ours.low, ours.high],
                "plan_changed": steps(today[i][1]) != steps(actual[i][1]),
                "plan_right": {m: steps(plans[m, day][i].tree) == steps(actual[i][1])
                               for m in ("rows only", "slowguard")}
                              | {"no change": steps(today[i][1]) == steps(actual[i][1])},
                "actual_plan": steps(actual[i][1]), "guess_plan": steps(later[i].tree),
            })  # fmt: skip
    return records


def summarise(records: list[dict[str, Any]]) -> str:
    slow = [r for r in records if r["today_ms"] <= LIMIT_MS]
    changed = [r for r in records if r["plan_changed"]]
    lines = [
        f"{len(records)} forecasts; the real plan changed in {len(changed)};"
        f" {sum(r['actual_ms'] > LIMIT_MS for r in slow)} really became slower than"
        f" {LIMIT_MS:.0f} ms.",
        "",
        "| Method | Right plan | Right plan when it changed | Typical time error |"
        " 9 in 10 errors below | Slow ones caught | False alarms |",
        "|---|---|---|---|---|---|---|",
    ]
    for method in ("no change", "times row growth", "rows only", "v0.2", "slowguard"):
        errors = sorted(
            max(r["guess_ms"][method] / r["actual_ms"], r["actual_ms"] / r["guess_ms"][method])
            for r in records
            if max(r["actual_ms"], r["guess_ms"][method]) >= 1  # ignore sub-millisecond noise
        )
        hit = sum(r["guess_ms"][method] > LIMIT_MS and r["actual_ms"] > LIMIT_MS for r in slow)
        real = sum(r["actual_ms"] > LIMIT_MS for r in slow)
        false = sum(r["guess_ms"][method] > LIMIT_MS >= r["actual_ms"] for r in slow)

        def share(rows: list[dict[str, Any]], method: str = method) -> str:
            if method not in rows[0]["plan_right"]:
                return "n/a"
            return f"{sum(r['plan_right'][method] for r in rows)}/{len(rows)}"

        lines.append(
            f"| {method} | {share(records)} | {share(changed) if changed else 'n/a'}"
            f" | {statistics.median(errors):.2f}x | {errors[int(len(errors) * 0.9)]:.2f}x"
            f" | {hit}/{real} | {false} |"
        )
    timed = [r for r in records if max(r["actual_ms"], r["guess_ms"]["slowguard"]) >= 1]
    inside = 0
    for r in timed:
        low, high = r["range_ms"]
        inside += low <= r["actual_ms"] <= high
    lines += ["", f"The real time fell inside slowguard's range in {inside} of {len(timed)} cases."]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("server")
    parser.add_argument("--out", type=Path, default=Path("benchmarks/results.json"))
    parser.add_argument("--seed", type=float, default=0.42)
    parser.add_argument("--only", choices=[s.name for s in SCENARIOS], help="run one scenario")
    args = parser.parse_args()
    records = []
    for scenario in [s for s in SCENARIOS if args.only in (None, s.name)]:
        began = time.time()
        records += run(args.server, scenario, args.seed)
        print(f"{scenario.name}: {time.time() - began:.0f} s", flush=True)
    args.out.write_text(json.dumps(records, indent=1) + "\n")
    print("\n" + summarise(records))


if __name__ == "__main__":
    main()
