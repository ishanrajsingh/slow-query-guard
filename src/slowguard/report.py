"""Turns forecasts into a pull request comment and a web page."""

import json
from dataclasses import asdict
from datetime import datetime, timedelta
from importlib import resources

from slowguard.forecast import HORIZON_DAYS, Result
from slowguard.growth import Growth


def day_name(taken_at: str, day: int | None) -> str:
    if day is None:
        return f"after {HORIZON_DAYS // 365} years"
    if day == 0:
        return "now"
    return f"{datetime.fromisoformat(taken_at) + timedelta(days=day):%-d %b %Y}"


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def who(result: Result) -> str:
    """The parameter values forecast, so a customer id can be looked up."""
    if not result.params:
        return "everyone"
    values = ", ".join(f"{k} = {v}" for k, v in result.params.items())
    return f"{result.variant} ({values})"


def fix_text(result: Result, taken_at: str) -> str:
    if not result.fix:
        return "no single index helps enough"
    if (result.fix_lasts_days or 0) >= HORIZON_DAYS:
        lasts = f"should last over {HORIZON_DAYS // 365} years"
    else:
        lasts = f"should last at least until about {day_name(taken_at, result.fix_lasts_days)}"
    return f"`{result.fix}` ({lasts})"


def ordered(results: list[Result]) -> list[Result]:
    far = HORIZON_DAYS * 10
    return sorted(
        results,
        key=lambda r: (
            far if r.likely_day is None else r.likely_day,
            far if r.earliest_day is None else r.earliest_day,
        ),
    )


def markdown(results: list[Result], taken_at: str, fail_days: int) -> str:
    failing = [r for r in results if r.likely_day is not None and r.likely_day <= fail_days]
    slow = [r for r in ordered(results) if r.earliest_day is not None]
    names = len({r.query for r in failing})
    title = (
        f"{names} {'query' if names == 1 else 'queries'} likely too slow within {fail_days} days"
        if failing
        else f"No query is likely to be too slow within {fail_days} days"
    )
    lines = [f"## Slow Query Guard: {title}", ""]
    if slow:
        lines += [
            "| Query | Who | Time now | Limit | Likely slow | Range | Why | Suggested fix |",
            "|---|---|---|---|---|---|---|---|",
        ]
    for r in slow:
        start, end = day_name(taken_at, r.earliest_day), day_name(taken_at, r.latest_day)
        cells = [
            r.query, who(r), f"{r.today_ms:.3g} ms", f"{r.limit_ms:g} ms",
            f"**{day_name(taken_at, r.likely_day)}**",
            start if start == end else f"{start} to {end}",
            r.reason or "only if growth or timing is worse than expected",
            fix_text(r, taken_at) if r.likely_day is not None else "none needed yet",
        ]  # fmt: skip
        lines.append("| " + " | ".join(_cell(c) for c in cells) + " |")
    fine = len(results) - len(slow)
    if fine:
        other = "other " if slow else ""
        checks = "check stays" if fine == 1 else "checks stay"
        lines += ["", f"{fine} {other}{checks} under the limit for {HORIZON_DAYS // 365} years."]
    return "\n".join(lines) + "\n"


def html(results: list[Result], taken_at: str, growing: dict[str, Growth]) -> str:
    data = {
        "taken_at": taken_at,
        "growth": {t: round(g.daily * 100, 3) for t, g in growing.items()},
        "results": [
            asdict(r)
            | {
                "who": who(r),
                "likely": day_name(taken_at, r.likely_day),
                "earliest": day_name(taken_at, r.earliest_day),
                "latest": day_name(taken_at, r.latest_day),
                "fix_text": fix_text(r, taken_at).replace("`", "")
                if r.likely_day is not None
                else "",
            }
            for r in ordered(results)
        ],
    }
    page = asset("report.html")
    page = page.replace("/*CHART_CSS*/", asset("chart.css")).replace(
        "/*CHART_JS*/", asset("chart.js")
    )
    return page.replace("/*DATA*/null", json.dumps(data).replace("<", "\\u003c"))


def asset(name: str) -> str:
    return resources.files("slowguard").joinpath(name).read_text()
