import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest

from slowguard.cli import main
from slowguard.forecast import Forecaster
from slowguard.growth import rebase
from slowguard.queries import load
from slowguard.sandbox import SCALE, Sandbox, SandboxError, ensure_disposable
from slowguard.snapshot import Snapshot, take
from slowguard.timing import UNITS

pytestmark = pytest.mark.integration
SHOP = Path(__file__).parents[1] / "examples" / "shop"


def check(server, tmp_path, *extra, schema=SHOP / "schema.sql"):
    out = tmp_path / "out.json"
    code = main([
        "check", "--sandbox", server, "--allow-shared-server", "--schema", str(schema),
        "--snapshot", str(SHOP / "snapshot.json"), "--queries", str(SHOP / "queries"),
        "--json", str(out), *extra,
    ])  # fmt: skip
    return code, {(r["query"], r["variant"]): r for r in json.loads(out.read_text())}


def databases(server):
    with psycopg.connect(server) as conn:
        return {r[0] for r in conn.execute("SELECT datname FROM pg_database")}


def test_planner_believes_the_pretend_size(server):
    snapshot = Snapshot.load(SHOP / "snapshot.json")
    snapshot.table("items").pages = 300_000  # over 2 GB, so it needs three files
    with Sandbox(server, (SHOP / "schema.sql").read_text()) as sandbox:
        sandbox.load(snapshot)
        plan = sandbox.plan("SELECT * FROM items", {})
        size = sandbox.conn.execute("SELECT pg_relation_size('items')").fetchone()
    assert size == (300_000 * 8192,)
    assert plan.tree["Plan Rows"] == pytest.approx(snapshot.table("items").rows, rel=0.01)
    assert plan.amounts["seq_page_cost"] == pytest.approx(300_000)


def test_sandbox_cleans_up_even_after_an_error(server):
    with pytest.raises(psycopg.Error), Sandbox(server, "CREATE TABLE broken ("):
        pass
    assert not {d for d in databases(server) if d.startswith("slowguard_")}


def test_finds_the_date_and_a_fix(server, tmp_path):
    page = tmp_path / "report.html"
    code, results = check(server, tmp_path, "--html", str(page))
    sales = results["product_sales", "typical"]
    assert code == 0
    assert 90 < sales["earliest_day"] < sales["likely_day"] < sales["latest_day"]
    assert sales["fix"] == "CREATE INDEX CONCURRENTLY ON items (product_id);"
    assert "product_sales" in page.read_text()


def test_fails_when_a_query_is_slow_soon(server, tmp_path):
    assert check(server, tmp_path, "--fail-days", "365")[0] == 1


def test_notices_a_dropped_index(server, tmp_path):
    changed = tmp_path / "schema.sql"
    lines = (SHOP / "schema.sql").read_text().splitlines()
    changed.write_text("\n".join(x for x in lines if "orders_customer" not in x))
    _, results = check(server, tmp_path, "--base-schema", str(SHOP / "schema.sql"), schema=changed)
    order_total = results["customer_order_total", "typical"]
    assert order_total["today_ms"] > 10  # it is well under 1 ms with the index
    assert order_total["fix"] == "CREATE INDEX CONCURRENTLY ON orders (customer_id);"


def test_snapshot_reads_statistics_without_personal_text(server, tmp_path):
    with Sandbox(
        server, "CREATE TABLE people (id int PRIMARY KEY, email text, seen date)"
    ) as sandbox:
        sandbox.conn.execute(
            "INSERT INTO people SELECT g, 'user' || g % 7 || '@example.com', now()::date - g % 300"
            " FROM generate_series(1, 5000) g"
        )
        sandbox.conn.execute("ANALYZE")
        dsn = psycopg.conninfo.make_conninfo(server, dbname=sandbox.name)
        assert main(["snapshot", "--dsn", dsn, "--out", str(tmp_path / "s.json")]) == 0
        saved = take(dsn)
    assert "example.com" not in (tmp_path / "s.json").read_text()
    assert saved.table("people").rows == 5000
    assert saved.table("people").columns[1].redacted


def test_refuses_a_server_with_real_databases(server):
    name = "slowguard-test-real"
    with psycopg.connect(server, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"'.encode())
        try:
            with pytest.raises(SandboxError, match=name):
                ensure_disposable(server)
        finally:
            conn.execute(f'DROP DATABASE "{name}"'.encode())


def test_errors_are_short_and_exit_with_2(capsys):
    files = ["--schema", str(SHOP / "schema.sql"), "--queries", str(SHOP / "queries")]
    snapshot = ["--snapshot", str(SHOP / "snapshot.json")]
    assert main(["check", "--sandbox", "postgresql://127.0.0.1:1/x", *snapshot, *files]) == 2
    assert capsys.readouterr().err.startswith("slowguard: ")


def test_an_old_snapshot_gives_the_same_forecast(server):
    """The planner's now() moves on after a snapshot is saved, so its dates must move too."""
    query = [q for q in load(SHOP / "queries") if q.name == "weekly_sales_by_region"]
    schema = (SHOP / "schema.sql").read_text()
    days = []
    for snapshot_age in (0, 60):
        taken = datetime.now(UTC) - timedelta(days=snapshot_age)
        snapshot = rebase(Snapshot.load(SHOP / "snapshot.json"), taken)
        with Sandbox(server, schema) as sandbox:
            days.append(Forecaster(sandbox, snapshot).run(query)[0].likely_day)
    assert days[0] == pytest.approx(days[1], abs=3)


def test_work_adds_up_to_the_planners_cost(server):
    query = "SELECT o.id FROM orders o JOIN items i ON i.order_id = o.id WHERE o.total > 100"
    with Sandbox(server, (SHOP / "schema.sql").read_text()) as sandbox:
        sandbox.load(Snapshot.load(SHOP / "snapshot.json"))
        plan = sandbox.plan(query, {})
        price = {"random_page_cost": 1.1}  # a price the server's owner changed
        snapshot = Snapshot.load(SHOP / "snapshot.json")
        snapshot.settings |= {k: str(v) for k, v in price.items()}
        sandbox.load(snapshot)
        repriced = sandbox.plan(query, {})
    for found, prices in ((plan, UNITS), (repriced, UNITS | price)):
        total = sum(prices[kind] * amount for kind, amount in found.amounts.items())
        assert total * SCALE == pytest.approx(found.tree["Total Cost"], rel=0.001)


def test_quick_search_agrees_with_planning_many_days(server, monkeypatch):
    queries = load(SHOP / "queries")
    found = []
    for fine, close in ((46, 0.02), (12, -1.0)):
        monkeypatch.setattr("slowguard.forecast._FINE_DAYS", fine)
        monkeypatch.setattr("slowguard.forecast._CLOSE", close)
        with Sandbox(server, (SHOP / "schema.sql").read_text()) as sandbox:
            snapshot = Snapshot.load(SHOP / "snapshot.json")
            found.append(Forecaster(sandbox, snapshot, suggest=False).run(queries))
    for quick, slow in zip(*found, strict=True):
        for name in ("earliest_day", "likely_day", "latest_day"):
            a, b = getattr(quick, name), getattr(slow, name)
            assert a == b or abs(a - b) <= 5, (quick.query, name, a, b)
