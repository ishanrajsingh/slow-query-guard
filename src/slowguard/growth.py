"""Ages planner statistics to what they would look like on a future day."""

import copy
import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from slowguard.snapshot import Column, Snapshot, Table

Shape = Literal["steady", "compound"]
_TIME = {"date", "timestamp", "timestamptz"}
_INTEGER = {"int2", "int4", "int8"}


@dataclass(frozen=True)
class Growth:
    """How a table grows.

    steady: the same number of new rows every day. compound: the same percentage every day.
    `daily` is the share of today's rows added on the first day.
    """

    daily: float
    shape: Shape

    def factor(self, days: float) -> float:
        if self.shape == "steady":
            return 1 + self.daily * days
        return math.exp(self.daily * days)

    def days_until(self, factor: float) -> float:
        """The inverse of `factor`."""
        if factor <= 1 or self.daily <= 0:
            return 0
        return (factor - 1 if self.shape == "steady" else math.log(factor)) / self.daily


def _parse(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        parsed = datetime.combine(date.fromisoformat(value), datetime.min.time())
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _is_recent(column: Column, now: datetime) -> bool:
    """Whether a time column runs up to the present, unlike for example a date of birth."""
    if column.type not in _TIME or not column.histogram or len(column.histogram) < 10:
        return False
    low, high = _parse(column.histogram[0]), _parse(column.histogram[-1])
    return abs(now - high) <= max((high - low) * 0.05, timedelta(days=2))


def _format(value: datetime, type_: str) -> str:
    return value.date().isoformat() if type_ == "date" else value.isoformat()


def rebase(snapshot: Snapshot, now: datetime) -> Snapshot:
    """Return the snapshot as if it had been taken at `now`.

    The planner compares dates with the real present, so an older snapshot would otherwise
    look like a database that received no rows for weeks.
    """
    taken = datetime.fromisoformat(snapshot.taken_at)
    result = copy.deepcopy(snapshot)
    result.taken_at = now.isoformat()
    for column in (c for t in result.tables for c in t.columns):
        if _is_recent(column, taken):
            moved = [_parse(v) + (now - taken) for v in column.histogram or []]
            column.histogram = [_format(v, column.type) for v in moved]
    return result


def clock_column(table: Table, now: datetime) -> Column | None:
    """The column that records when each row was created, if there is one."""
    best: Column | None = None
    for column in table.columns:
        if _is_recent(column, now) and (
            best is None or abs(column.correlation or 0) > abs(best.correlation or 0)
        ):
            best = column
    return best


def infer(table: Table, now: datetime, shape: Shape) -> Growth | None:
    """Estimate growth from the creation-time histogram, so one snapshot is enough."""
    clock = clock_column(table, now)
    if clock is None or clock.histogram is None:
        return None
    bounds = [_parse(v) for v in clock.histogram]
    # The newest quarter of rows shows the current pace; older history can mislead.
    start = bounds[int((len(bounds) - 1) * 0.75)]
    days = max((now - start) / timedelta(days=1), 1e-6)
    return Growth(0.25 / days if shape == "steady" else -math.log(0.75) / days, shape)


def best_shape(snapshot: Snapshot) -> Shape:
    """Whether the history of the largest table looks steady or keeps speeding up."""
    now = datetime.fromisoformat(snapshot.taken_at)
    for table in sorted(snapshot.tables, key=lambda t: -t.rows):
        clock = clock_column(table, now)
        steady, compound = infer(table, now, "steady"), infer(table, now, "compound")
        if clock is None or not clock.histogram or steady is None or compound is None:
            continue
        # Both shapes match the newest quarter, so the age of the middle row tells them apart.
        age_days = (now - _parse(clock.histogram[len(clock.histogram) // 2])) / timedelta(days=1)
        misses = abs(0.5 / steady.daily - age_days), abs(math.log(2) / compound.daily - age_days)
        return "steady" if misses[0] <= misses[1] else "compound"
    return "steady"


def _at(bounds: list[datetime], position: float) -> datetime:
    index = min(int(position), len(bounds) - 2)
    return bounds[index] + (bounds[index + 1] - bounds[index]) * (position - index)


def _age_clock(
    histogram: list[str], type_: str, growth: Growth, days: float, now: datetime
) -> list[str]:
    """Shift old rows back in time and fill the gap up to now with new ones.

    The planner always evaluates now() as the present, so the future is modelled by moving
    the past further away instead of moving the clock forward.
    """
    factor = growth.factor(days)
    old = [_parse(v) - timedelta(days=days) for v in histogram]
    steps = len(histogram) - 1
    aged = []
    for i in range(steps + 1):
        rows = i / steps * factor
        if rows <= 1:
            aged.append(_at(old, rows * steps))
        else:
            aged.append(now - timedelta(days=days - growth.days_until(rows)))
    return [_format(v, type_) for v in aged]


def _is_serial(column: Column) -> bool:
    return column.type in _INTEGER and column.n_distinct == -1


def _stretch(histogram: list[str], factor: float) -> list[str]:
    low = int(histogram[0])
    return [str(low + round((int(v) - low) * factor)) for v in histogram]


def age(snapshot: Snapshot, growth: dict[str, Growth], days: float) -> Snapshot:
    """Return a copy of the snapshot as it would look `days` from now."""
    now = datetime.fromisoformat(snapshot.taken_at)
    result = copy.deepcopy(snapshot)
    factors = {
        t.name: growth[t.name].factor(days) if t.name in growth else 1.0 for t in result.tables
    }
    for table in result.tables:
        factor = factors[table.name]
        clock = clock_column(table, now)
        table.rows *= factor
        table.pages = math.ceil(table.pages * factor)
        table.all_visible = min(table.pages, math.ceil(table.all_visible * factor))
        for index in table.indexes:
            index.rows *= factor
            # The first page is a fixed header, which matters for small indexes.
            index.pages = 1 + math.ceil(max(index.pages - 1, 0) * factor)
        for column in table.columns:
            if column is clock and column.histogram and table.name in growth:
                column.histogram = _age_clock(
                    column.histogram, column.type, growth[table.name], days, now
                )
                continue
            parent = factors.get(column.references or "", 1.0)
            if column.references:
                if column.n_distinct > 0:
                    column.n_distinct = min(column.n_distinct * parent, table.rows)
                else:
                    # Stored as a share of rows; it changes if parent and child grow unevenly.
                    column.n_distinct = max(column.n_distinct * parent / factor, -1.0)
                if column.histogram and column.type in _INTEGER:
                    column.histogram = _stretch(column.histogram, parent)
            elif _is_serial(column) and column.histogram:
                column.histogram = _stretch(column.histogram, factor)
    return result
