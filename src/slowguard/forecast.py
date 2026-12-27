"""Finds the day a query crosses its time limit."""

import re
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

import psycopg

from slowguard.growth import Growth, Shape, age, best_shape, infer, rebase
from slowguard.queries import Query, variants
from slowguard.sandbox import Sandbox
from slowguard.snapshot import Snapshot
from slowguard.timing import Estimate, Plan, Tree, estimate, server_error, walk

HORIZON_DAYS = 730
_CHART_DAYS = 45
_FINE_DAYS = 46  # do not look for plan changes closer together than this
_CLOSE = 0.02  # a straight line this close to the real curve is good enough
_COLUMN = re.compile(r"\((?:\w+\.)?(\w+) (=|<|>|<=|>=) ")
Edge = Literal["low", "likely", "high"]
Case = tuple[Query, str, dict[str, str]]  # query, variant, values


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


def steps(tree: Tree) -> list[str]:
    out = []
    for node in walk(tree):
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
        self._server = 0.0
        self.shape = best_shape(snapshot)
        self._growth: dict[Shape, dict[str, Growth]] = {
            "steady": growth_for(snapshot, "steady", overrides),
            "compound": growth_for(snapshot, "compound", overrides),
        }
        self._loaded: tuple[Shape, int] | None = None
        self._straight: set[tuple[Shape, str, str, int, int]] = set()
        self._plans: dict[tuple[Shape, str, str], dict[int, Plan]] = {}

    @property
    def growing(self) -> dict[str, Growth]:
        return self._growth[self.shape]

    def _load(self, shape: Shape, day: int) -> None:
        if self._loaded != (shape, day):
            self._sandbox.load(age(self._snapshot, self._growth[shape], day))
            self._loaded = (shape, day)

    def _plan(self, shape: Shape, day: int, case: Case) -> Plan:
        query, variant, params = case
        if day == 0:
            shape = "steady"  # today is the same whichever way the data grows
        known = self._plans.setdefault((shape, query.name, variant), {})
        if day not in known:
            self._load(shape, day)
            known[day] = self._sandbox.plan(query.sql, params)
        return known[day]

    def run(self, queries: list[Query], calibration: list[Query] | None = None) -> list[Result]:
        """Forecast `queries`. `calibration` lists more queries whose timings show the speed."""
        cases = [(q, v, p) for q in queries for v, p in variants(q, self._snapshot).items()]
        for case in cases:
            self._plan("steady", 0, case)
        self._server = server_error([(q.today_ms, self._today(q)) for q in calibration or queries])
        for shape in self._growth:
            self._explore(shape, cases)
        return [self._result(case) for case in cases]

    def _explore(self, shape: Shape, cases: list[Case]) -> None:
        """Plan every query on just enough days to know its time on any day.

        Loading a day is the slow part. While a plan stays the same its time follows the size of
        the data in a straight line, so days are added only where the middle of a stretch is off
        that line or the plan changes.
        """
        for case in cases:
            self._plan(shape, self._horizon, case)
        stretches = [(0, self._horizon, case) for case in cases]
        while stretches:
            # Queries that need the same day share one load.
            stretches.sort(key=lambda s: s[:2])
            following = []
            for low, high, case in stretches:
                middle = (low + high) // 2
                expected = self._between(shape, low, high, middle, case)
                self._plan(shape, middle, case)
                straight = _close(expected, self._estimate(shape, middle, case))
                for part in ((low, middle), (middle, high)):
                    if straight and self._same_steps(shape, *part, case):
                        self._straight.add((shape, case[0].name, case[1], *part))
                    elif part[1] - part[0] > _FINE_DAYS:
                        following.append((*part, case))
            stretches = following

    def _same_steps(self, shape: Shape, low: int, high: int, case: Case) -> bool:
        return steps(self._plan(shape, low, case).tree) == steps(self._plan(shape, high, case).tree)

    def today_plans(self, queries: list[Query]) -> dict[str, Plan]:
        """Plan of each query now. Used to compare a changed schema with the old one."""
        return {q.name: self._today(q) for q in queries}

    def _today(self, query: Query) -> Plan:
        if query.name not in self._base:
            params = variants(query, self._snapshot)["typical"]
            self._base[query.name] = self._plan("steady", 0, (query, "typical", params))
        return self._base[query.name]

    def _size(self, shape: Shape, day: int) -> float:
        """How many times larger the fastest-growing table is."""
        return max((g.factor(day) for g in self._growth[shape].values()), default=1.0)

    def _between(self, shape: Shape, low: int, high: int, day: int, case: Case) -> Estimate:
        a, b = self._estimate(shape, low, case), self._estimate(shape, high, case)
        start, end = self._size(shape, low), self._size(shape, high)
        part = (self._size(shape, day) - start) / (end - start) if end > start else 0.0
        return Estimate(
            a.ms + (b.ms - a.ms) * part,
            a.low + (b.low - a.low) * part,
            a.high + (b.high - a.high) * part,
        )

    def _planned_days(self, shape: Shape, case: Case) -> list[int]:
        return sorted({0, *self._plans.get((shape, case[0].name, case[1]), {})})

    def _estimate(self, shape: Shape, day: int, case: Case) -> Estimate:
        days = self._planned_days(shape, case)
        if day not in days:
            after = bisect_left(days, day)
            return self._between(shape, days[after - 1], days[after], day, case)
        query = case[0]
        return estimate(
            query.today_ms, self._today(query), self._plan(shape, day, case), self._server
        )

    def _crossing(self, shape: Shape, edge: Edge, case: Case) -> int | None:
        """The first day the query is over its limit."""

        def slow(day: int) -> bool:
            guess = self._estimate(shape, day, case)
            value = {"low": guess.low, "likely": guess.ms, "high": guess.high}[edge]
            return value > case[0].limit_ms

        low = 0
        for high in self._planned_days(shape, case):
            if slow(high):
                if high == 0:
                    return 0
                exact = (shape, case[0].name, case[1], low, high) not in self._straight

                def check(day: int, exact: bool = exact) -> bool:
                    if exact:  # the plan changes or the line bends in here, so do not guess
                        self._plan(shape, day, case)
                    return slow(day)

                return _first(check, low, high)
            low = high
        return None

    def _point(self, day: int, case: Case) -> tuple[int, float, float, float]:
        guesses = {s: self._estimate(s, day, case) for s in self._growth}
        low, high = min(g.low for g in guesses.values()), max(g.high for g in guesses.values())
        return day, round(guesses[self.shape].ms, 3), round(low, 3), round(high, 3)

    def _result(self, case: Case) -> Result:
        query, variant, params = case
        first = [self._crossing(s, "high", case) for s in self._growth]
        last = [self._crossing(s, "low", case) for s in self._growth]
        early, late = [d for d in first if d is not None], [d for d in last if d is not None]
        likely = self._crossing(self.shape, "likely", case)
        result = Result(
            query.name,
            variant,
            params,
            round(self._estimate("steady", 0, case).ms, 3),
            query.limit_ms,
            likely,
            min(early) if early else None,
            max(late) if len(late) == len(last) else None,
            points=[
                self._point(d, case) for d in [*range(0, self._horizon, _CHART_DAYS), self._horizon]
            ],
        )
        if likely is not None:
            before = steps(self._plan(self.shape, 0, case).tree)
            days = self._planned_days(self.shape, case)
            plan = self._plan(self.shape, days[bisect_left(days, likely)], case)
            new = [s for s in steps(plan.tree) if s not in before]
            cost = plan.tree["Total Cost"]
            scans = [
                n["Relation Name"]
                for n in walk(plan.tree)
                if n["Node Type"] == "Seq Scan" and n["Total Cost"] > cost * 0.3
            ]
            if likely and new:
                result.reason = "the plan changes to " + ", ".join(dict.fromkeys(new))
            elif scans:
                result.reason = "it reads all of " + ", ".join(dict.fromkeys(scans))
            else:
                result.reason = "it reads more rows as the data grows"
            if self._suggest_fixes:
                self._suggest(result, likely, case, plan)
        return result

    def _suggest(self, result: Result, day: int, case: Case, plan: Plan) -> None:
        """Try indexes on the pretend future database and keep one only if it clearly helps."""
        query, _, params = case

        def time_on(day: int) -> float:
            self._sandbox.load(age(self._snapshot, self._growth[self.shape], day))
            later = self._sandbox.plan(query.sql, params)
            return estimate(query.today_ms, self._today(query), later, self._server).ms

        slow_ms = self._estimate(self.shape, day, case).ms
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
                ms = time_on(day)
                if ms < slow_ms / 2 and ms <= query.limit_ms and (best is None or ms < best[0]):
                    lasts = self._horizon
                    if time_on(self._horizon) > query.limit_ms:
                        lasts = _first(
                            lambda d: time_on(d) > query.limit_ms, day, self._horizon, within=8
                        )
                    best = (ms, f"CREATE INDEX CONCURRENTLY ON {body};", lasts)
            finally:
                self._sandbox.drop_index(name)
        if best:
            _, result.fix, result.fix_lasts_days = best


def _close(guess: Estimate, real: Estimate) -> bool:
    pairs = (guess.ms, real.ms), (guess.low, real.low), (guess.high, real.high)
    return all(abs(a / b - 1) < _CLOSE for a, b in pairs)


def _first(slow: Callable[[int], bool], low: int, high: int, within: int = 1) -> int:
    """The first slow day, when `low` is fast and `high` is slow.

    With `within`, stop early and return a day that is at most that much too soon.
    """
    while high - low > within:
        middle = (low + high) // 2
        low, high = (low, middle) if slow(middle) else (middle, high)
    return high if within == 1 else low


def _candidates(plan: Plan) -> list[tuple[str, list[str]]]:
    """Indexes worth trying: equality columns first, then a sort or range column."""
    found: list[tuple[str, list[str]]] = []
    sort: list[str] = []
    for node in walk(plan.tree):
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
