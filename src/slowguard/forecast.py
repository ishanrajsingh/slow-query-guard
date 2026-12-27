"""Finds the day a query crosses its time limit."""

import math
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from statistics import median
from typing import Any, Literal

import psycopg

from slowguard.growth import Growth, Shape, age, best_shape, infer, rebase
from slowguard.queries import Query, variants
from slowguard.sandbox import Sandbox
from slowguard.snapshot import Snapshot

HORIZON_DAYS = 730
_STEP_DAYS = 45
# Forecasts get less certain the further a query grows. Chosen on one benchmark run and checked
# on another; see docs/accuracy.md.
UNCERTAINTY = 0.15
SWITCH_SPREAD = 3.0  # from benchmarks/index_change.py
_COLUMN = re.compile(r"\((?:\w+\.)?(\w+) (=|<|>|<=|>=) ")
Plan = dict[str, Any]
Edge = Literal["low", "likely", "high"]
Access = Literal["full", "index"]
# Milliseconds per unit of planner cost, measured in the benchmark. Used only when a query
# switches between index lookups and full scans and no other query shows the real rate.
DEFAULT_RATES: dict[Access, float] = {"full": 0.0015, "index": 0.0002}


@dataclass
class Result:
    query: str
    variant: str
    params: dict[str, str]
    today_ms: float
    limit_ms: float
    likely_day: int | None  # None means not within the horizon
    earliest_day: int | None
    latest_day: int | None
    reason: str = ""
    fix: str | None = None
    fix_lasts_days: int | None = None  # HORIZON_DAYS means at least that long
    # day, likely ms, low ms, high ms
    points: list[tuple[int, float, float, float]] = field(default_factory=list)


def walk(plan: Plan) -> Iterator[Plan]:
    yield plan
    for child in plan.get("Plans", []):
        yield from walk(child)


def steps(plan: Plan) -> list[str]:
    out = []
    for node in walk(plan):
        target = node.get("Index Name") or node.get("Relation Name")
        out.append(node["Node Type"] + (f" on {target}" if target else ""))
    return out


def growth_for(
    snapshot: Snapshot, shape: Shape, overrides: dict[str, float] | None = None
) -> dict[str, Growth]:
    now = datetime.fromisoformat(snapshot.taken_at)
    result = {}
    for table in snapshot.tables:
        override = (overrides or {}).get(table.name)
        growth = Growth(override, shape) if override is not None else infer(table, now, shape)
        if growth is not None:
            result[table.name] = growth
    # A child table without its own creation time grows with its fastest-growing parent.
    changed = True
    while changed:
        changed = False
        for table in snapshot.tables:
            if table.name in result:
                continue
            parents = [result[c.references] for c in table.columns if c.references in result]
            if parents:
                result[table.name] = max(parents, key=lambda g: g.daily)
                changed = True
    return result


def access(plan: Plan) -> Access:
    """Whether most of the reading is full table scans or index lookups."""
    scans = [n for n in walk(plan) if n.get("Relation Name")]
    heaviest = max(scans, key=lambda n: n["Total Cost"], default=plan)
    return "full" if heaviest["Node Type"] == "Seq Scan" else "index"


def learn_rates(timings: list[tuple[float, Plan]]) -> dict[Access, float]:
    """Learn a server's speed for full scans and index lookups from today's timings."""
    seen: dict[Access, list[float]] = {"full": [], "index": []}
    for ms, plan in timings:
        seen[access(plan)].append(ms / plan["Total Cost"])
    return {kind: median(v) if v else DEFAULT_RATES[kind] for kind, v in seen.items()}


@dataclass(frozen=True)
class Estimate:
    ms: float
    low: float
    high: float


def estimate(today_ms: float, today: Plan, plan: Plan, rates: dict[Access, float]) -> Estimate:
    """Convert the planner's cost to time using today's measured time for this query.

    A full scan and an index lookup of equal cost take very different times, so a query that
    switches between them uses the rate seen in other queries, and gets a wider range.
    """
    cost: float = plan["Total Cost"]
    switched = access(plan) != access(today)
    ms = cost * (rates[access(plan)] if switched else today_ms / today["Total Cost"])
    spread = math.exp(UNCERTAINTY * abs(math.log(ms / today_ms))) * (
        SWITCH_SPREAD if switched else 1
    )
    return Estimate(ms, ms / spread, ms * spread)


class Forecaster:
    def __init__(
        self,
        sandbox: Sandbox,
        snapshot: Snapshot,
        overrides: dict[str, float] | None = None,
        horizon: int = HORIZON_DAYS,
        base: dict[str, Plan] | None = None,
        suggest: bool = True,
    ) -> None:
        self._sandbox = sandbox
        snapshot = rebase(snapshot, datetime.now(UTC))
        self._snapshot = snapshot
        self._horizon = horizon
        self._base = dict(base or {})
        self._suggest_fixes = suggest
        self._rates = DEFAULT_RATES
        self.shape = best_shape(snapshot)
        self._growth: dict[Shape, dict[str, Growth]] = {
            "steady": growth_for(snapshot, "steady", overrides),
            "compound": growth_for(snapshot, "compound", overrides),
        }
        self._loaded: tuple[Shape, int] | None = None
        self._plans: dict[tuple[Shape, int, str, str], Plan] = {}

    @property
    def growing(self) -> dict[str, Growth]:
        return self._growth[self.shape]

    def _days(self) -> list[int]:
        return [*range(0, self._horizon, _STEP_DAYS), self._horizon]

    def _load(self, shape: Shape, day: int) -> None:
        if self._loaded != (shape, day):
            self._sandbox.load(age(self._snapshot, self._growth[shape], day))
            self._loaded = (shape, day)

    def _plan(
        self, shape: Shape, day: int, query: Query, variant: str, params: dict[str, str]
    ) -> Plan:
        key = (shape, day, query.name, variant)
        if key not in self._plans:
            self._load(shape, day)
            self._plans[key] = self._sandbox.plan(query.sql, params)
        return self._plans[key]

    def run(self, queries: list[Query], calibration: list[Query] | None = None) -> list[Result]:
        """Forecast `queries`. `calibration` lists more queries whose timings show the speed."""
        cases = [(q, v, p) for q in queries for v, p in variants(q, self._snapshot).items()]
        # Loading statistics is the slow part, so every query is planned once per load.
        for shape in self._growth:
            for day in self._days():
                for query, variant, params in cases:
                    self._plan(shape, day, query, variant, params)
        self._rates = learn_rates([(q.today_ms, self._today(q)) for q in calibration or queries])
        return [self._result(*case) for case in cases]

    def today_plans(self, queries: list[Query]) -> dict[str, Plan]:
        """Plan of each query now. Used to compare a changed schema with the old one."""
        return {q.name: self._today(q) for q in queries}

    def _today(self, query: Query) -> Plan:
        if query.name not in self._base:
            params = variants(query, self._snapshot)["typical"]
            self._base[query.name] = self._plan("steady", 0, query, "typical", params)
        return self._base[query.name]

    def _estimate(self, shape: Shape, day: int, *case: Any) -> Estimate:
        query = case[0]
        plan = self._plan(shape, day, *case)
        return estimate(query.today_ms, self._today(query), plan, self._rates)

    def _crossing(
        self, shape: Shape, edge: Edge, query: Query, variant: str, params: dict[str, str]
    ) -> int | None:
        def slow(day: int) -> bool:
            guess = self._estimate(shape, day, query, variant, params)
            return {"low": guess.low, "likely": guess.ms, "high": guess.high}[edge] > query.limit_ms

        low = 0
        for high in self._days():
            if slow(high):
                while high - low > 1:
                    middle = (low + high) // 2
                    low, high = (low, middle) if slow(middle) else (middle, high)
                return high
            low = high
        return None

    def _point(
        self, day: int, query: Query, variant: str, params: dict[str, str]
    ) -> tuple[int, float, float, float]:
        guesses = {s: self._estimate(s, day, query, variant, params) for s in self._growth}
        low, high = min(g.low for g in guesses.values()), max(g.high for g in guesses.values())
        return day, round(guesses[self.shape].ms, 3), round(low, 3), round(high, 3)

    def _result(self, query: Query, variant: str, params: dict[str, str]) -> Result:
        case = (query, variant, params)
        first = [self._crossing(s, "high", *case) for s in self._growth]
        last = [self._crossing(s, "low", *case) for s in self._growth]
        early, late = [d for d in first if d is not None], [d for d in last if d is not None]
        likely = self._crossing(self.shape, "likely", *case)
        result = Result(
            query.name,
            variant,
            params,
            round(self._estimate("steady", 0, *case).ms, 3),
            query.limit_ms,
            likely,
            min(early) if early else None,
            max(late) if len(late) == len(last) else None,
            points=[self._point(d, *case) for d in self._days()],
        )
        if likely is not None:
            before = steps(self._plan(self.shape, 0, *case))
            plan = self._plan(self.shape, likely, *case)
            new = [s for s in steps(plan) if s not in before]
            scans = [
                n["Relation Name"]
                for n in walk(plan)
                if n["Node Type"] == "Seq Scan" and n["Total Cost"] > plan["Total Cost"] * 0.3
            ]
            if likely and new:
                result.reason = "the plan changes to " + ", ".join(dict.fromkeys(new))
            elif scans:
                result.reason = "it reads all of " + ", ".join(dict.fromkeys(scans))
            else:
                result.reason = "it reads more rows as the data grows"
            if self._suggest_fixes:
                self._suggest(result, self.shape, likely, *case, plan)
        return result

    def _suggest(
        self, result: Result, shape: Shape, day: int, query: Query, variant: str,
        params: dict[str, str], plan: Plan,
    ) -> None:  # fmt: skip
        """Try indexes on the pretend future database and keep one only if it clearly helps."""
        best: tuple[float, str, int] | None = None
        for number, (table, columns) in enumerate(_candidates(plan)):
            name = f"slowguard_try_{number}"
            body = f"{table} ({', '.join(columns)})"
            self._loaded = None  # adding an index empties the pretend tables
            try:
                self._sandbox.add_index(f"CREATE INDEX {name} ON {body}")
            except psycopg.Error:
                continue  # a view, a type that cannot be indexed, or a name that needs quoting
            try:
                self._sandbox.load(age(self._snapshot, self._growth[shape], day))
                cost: float = self._sandbox.plan(query.sql, params)["Total Cost"]
                if cost < plan["Total Cost"] / 2 and (best is None or cost < best[0]):
                    lasts = self._lasts(shape, day, query, params)
                    if lasts is not None:
                        best = (cost, f"CREATE INDEX CONCURRENTLY ON {body};", lasts)
            finally:
                self._sandbox.drop_index(name)
        if best:
            _, result.fix, result.fix_lasts_days = best

    def _lasts(self, shape: Shape, start: int, query: Query, params: dict[str, str]) -> int | None:
        """The last day the query stays under its limit, or None if it never does."""
        lasted = None
        for day in [start, *(d for d in self._days() if d > start)]:
            self._sandbox.load(age(self._snapshot, self._growth[shape], day))
            plan = self._sandbox.plan(query.sql, params)
            if estimate(query.today_ms, self._today(query), plan, self._rates).ms > query.limit_ms:
                break
            lasted = day
        return lasted


def _candidates(plan: Plan) -> list[tuple[str, list[str]]]:
    """Indexes worth trying: equality columns first, then a sort or range column."""
    found: list[tuple[str, list[str]]] = []
    sort: list[str] = []
    for node in walk(plan):
        if node["Node Type"] in ("Sort", "Incremental Sort"):
            sort = [k.split(".")[-1].removesuffix(" DESC") for k in node["Sort Key"]]
        table = node.get("Relation Name")
        if not table:
            continue
        text = " ".join(str(node.get(k, "")) for k in ("Filter", "Index Cond", "Recheck Cond"))
        matches = _COLUMN.findall(text)
        equal = list(dict.fromkeys(c for c, op in matches if op == "="))
        ranged = [c for c, op in matches if op != "=" and c not in equal]
        for tail in ([s for s in sort if s.isidentifier()][:1], ranged[:1], []):
            columns = equal + [c for c in tail if c not in equal]
            if columns and (table, columns) not in found:
                found.append((table, columns))
    return found
