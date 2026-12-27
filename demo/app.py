"""Live demo: describe your app in plain words and see when it will get slow.

Visitors send numbers and menu choices only. No SQL or free text reaches the database.
"""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Query, Response
from fastapi.responses import HTMLResponse

from demo import model
from slowguard.forecast import Forecaster, Result
from slowguard.queries import parse
from slowguard.report import asset
from slowguard.sandbox import Sandbox

SERVER = os.environ.get("SLOWGUARD_SANDBOX", "")
Page = Literal["open", "owner", "search", "newest", "week", "total"]
_one_at_a_time = Lock()


def _summary(result: Result) -> dict[str, Any]:
    return {
        "today_ms": result.today_ms,
        "likely_day": result.likely_day,
        "earliest_day": result.earliest_day,
        "latest_day": result.latest_day,
        "points": result.points,
    }


def _answer(results: list[Result]) -> dict[str, Any]:
    """The answer for a typical customer, plus the largest one if they are hit much earlier."""
    answer = _summary(results[0]) | {"big_customer": None}
    typical, largest = results[0].likely_day, results[-1].likely_day
    if largest is not None and (typical is None or largest < typical * 0.7):
        answer["big_customer"] = _summary(results[-1])
    return answer


@lru_cache(maxsize=1024)
def _check(
    page: Page, rows: int, growth: float, now_ms: float, limit_ms: float, indexed: bool, today: str
) -> dict[str, Any]:
    now = datetime.fromisoformat(today)
    header = "owner=records.owner_id" if page == "owner" else ""
    query = parse(
        page, f"-- slowguard: today_ms={now_ms} limit_ms={limit_ms} {header}\n{model.QUERIES[page]}"
    )
    snapshot = model.snapshot(rows, growth, now)
    daily = model.daily_growth(growth)
    # New records come mostly from existing customers, so customers grow at half the pace.
    pace = {"records": daily, "owners": daily / 2}
    index = model.INDEXES.get(page)

    def forecast(schema: str, base: dict[str, Any] | None = None) -> tuple[list[Result], Any]:
        with Sandbox(SERVER, schema) as sandbox:
            forecaster = Forecaster(sandbox, snapshot, pace, base=base, suggest=False)
            return forecaster.run([query]), forecaster.today_plans([query])

    has_index = indexed and index is not None
    results, base = forecast(model.SCHEMA + (index or "" if has_index else ""))
    answer = _answer(results) | {"taken_at": today, "limit_ms": limit_ms, "fix": None}
    if index and not has_index:
        fixed, _ = forecast(model.SCHEMA + index, base)
        if fixed[0].points[-1][1] < results[0].points[-1][1] / 2:
            answer["fix"] = _answer(fixed) | {"index": index}
    return answer


def _rounded(value: float) -> float:
    """Two significant digits are plenty for a rough answer, and repeat visits are faster."""
    return float(f"{value:.2g}")


@asynccontextmanager
async def _warm_up(_: FastAPI) -> AsyncIterator[None]:
    check(Response())
    yield


app = FastAPI(title="Slow Query Guard demo", lifespan=_warm_up, docs_url=None, redoc_url=None)


@app.get("/api/check")
def check(
    response: Response,
    page: Page = "search",
    rows: Annotated[int, Query(ge=1_000, le=50_000_000)] = 1_000_000,
    growth: Annotated[float, Query(ge=1, le=20)] = 10,
    now_ms: Annotated[float, Query(ge=0.1, le=60_000)] = 250,
    limit_ms: Annotated[float, Query(ge=10, le=60_000)] = 1000,
    indexed: bool = False,
) -> dict[str, Any]:
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    response.headers["Cache-Control"] = "public, max-age=3600"
    with _one_at_a_time:
        return _check(
            page, int(_rounded(rows)), _rounded(growth), _rounded(now_ms), _rounded(limit_ms),
            indexed, today,
        )  # fmt: skip


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


def _page(name: str) -> HTMLResponse:
    page = _read(name)
    for mark, text in {
        "/*CHART_CSS*/": asset("chart.css"),
        "/*CHART_JS*/": asset("chart.js"),
        "/*DEMO_CSS*/": _read("style.css"),
        "/*DEMO_JS*/": _read("common.js"),
        "SOURCE_URL": os.environ.get("SOURCE_URL")
        or "https://github.com/ishanrajsingh/slow-query-guard",
    }.items():
        page = page.replace(mark, text)
    headers = {
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
        "script-src 'unsafe-inline'; connect-src 'self'; img-src data:; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
    }
    return HTMLResponse(page, headers=headers)


def _read(name: str) -> str:
    return (Path(__file__).parent / name).read_text()


@app.get("/", response_class=HTMLResponse)
def tour() -> HTMLResponse:
    return _page("index.html")


@app.get("/explore", response_class=HTMLResponse)
def explore() -> HTMLResponse:
    return _page("explore.html")
