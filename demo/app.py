"""Live demo: change a pretend shop's growth and watch the forecast move.

Visitors can only choose from fixed options. No SQL or free text reaches the database.
"""

import math
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import Any, Literal

from fastapi import FastAPI, Response
from fastapi.responses import HTMLResponse

from slowguard import queries
from slowguard.forecast import Forecaster, Plan
from slowguard.growth import rebase
from slowguard.report import asset
from slowguard.sandbox import Sandbox
from slowguard.snapshot import Snapshot

ROOT = Path(__file__).parents[1]
SHOP = ROOT / "examples" / "shop"
SERVER = os.environ.get("SLOWGUARD_SANDBOX", "")
SCHEMA = (SHOP / "schema.sql").read_text()
QUERIES = {q.name: q for q in queries.load(SHOP / "queries")}
DAYS_PER_MONTH = 365 / 12

Name = Literal[
    "product_sales", "large_orders", "customer_order_total", "weekly_sales_by_region",
    "pending_orders",
]  # fmt: skip
Months = Literal["6", "12", "24"]
Limit = Literal["100", "150", "300", "1000"]

_one_at_a_time = Lock()


@lru_cache
def _today() -> tuple[Snapshot, dict[str, Plan]]:
    snapshot = rebase(Snapshot.load(SHOP / "snapshot.json"), datetime.now(UTC))
    with Sandbox(SERVER, SCHEMA) as sandbox:
        return snapshot, Forecaster(sandbox, snapshot).today_plans(list(QUERIES.values()))


@lru_cache  # every combination of options fits, so each is worked out at most once
def _forecast(name: Name, months: Months, limit: Limit, fix: str | None) -> dict[str, Any]:
    snapshot, base = _today()
    daily = math.log(2) / (int(months) * DAYS_PER_MONTH)
    # New orders come mostly from existing customers, so customers grow at half the pace.
    growth = {"orders": daily, "customers": daily / 2}
    everything = list(QUERIES.values())
    query = queries.replace_limit(QUERIES[name], float(limit))
    schema = SCHEMA + (fix.replace("CONCURRENTLY ", "") if fix else "")
    with Sandbox(SERVER, schema) as sandbox:
        forecaster = Forecaster(sandbox, snapshot, growth, base=dict(base))
        results = forecaster.run([query], calibration=everything)
    # The last one is the largest customer when customers differ, and the only one otherwise.
    return asdict(results[-1]) | {"taken_at": snapshot.taken_at}


def answer(name: Name, months: Months, limit: Limit, index: bool) -> dict[str, Any]:
    with _one_at_a_time:
        before = _forecast(name, months, limit, None)
        if not index or before["fix"] is None:
            return before | {"added": None}
        return _forecast(name, months, limit, before["fix"]) | {"added": before["fix"]}


@asynccontextmanager
async def _warm_up(_: FastAPI) -> AsyncIterator[None]:
    answer("product_sales", "6", "150", False)
    yield


app = FastAPI(title="Slow Query Guard demo", lifespan=_warm_up, docs_url=None, redoc_url=None)


@app.get("/api/forecast")
def forecast(
    response: Response,
    query: Name = "product_sales",
    months: Months = "6",
    limit: Limit = "150",
    index: bool = False,
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "public, max-age=3600"
    return answer(query, months, limit, index)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse)
def home() -> HTMLResponse:
    page = (Path(__file__).parent / "index.html").read_text()
    page = page.replace("/*CHART_CSS*/", asset("chart.css")).replace(
        "/*CHART_JS*/", asset("chart.js")
    )
    source = os.environ.get("SOURCE_URL", "")
    link = f'<a href="{source}">Source code on GitHub</a>' if source.startswith("https://") else ""
    headers = {
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
        "script-src 'unsafe-inline'; connect-src 'self'; img-src data:; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
    }
    return HTMLResponse(page.replace("<!--SOURCE-->", link), headers=headers)
