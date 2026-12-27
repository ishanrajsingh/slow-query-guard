"""Turns a plan into milliseconds.

PostgreSQL's cost adds up amounts of different work (pages read, rows checked, index entries
visited) at made-up prices. The amounts are useful, the prices are not: they were chosen for old
disks. So each kind of work is given a real price in milliseconds, and the result is corrected
with the times measured today. How this was chosen is described in docs/accuracy.md.
"""

import math
from collections.abc import Iterator
from dataclasses import dataclass
from statistics import median
from typing import Any

Tree = dict[str, Any]
# PostgreSQL's own prices, used when the snapshot does not list them.
UNITS = {
    "seq_page_cost": 1.0,
    "random_page_cost": 4.0,
    "cpu_tuple_cost": 0.01,
    "cpu_index_tuple_cost": 0.005,
    "cpu_operator_cost": 0.0025,
    "parallel_tuple_cost": 0.1,
    "parallel_setup_cost": 1000.0,
}
# Milliseconds per unit of work, fitted by benchmarks/techniques.py. Only their proportions
# matter much, because today's times correct for a faster or slower server.
PRICES = {
    "seq_page_cost": 4.6e-4,
    "random_page_cost": 7.1e-4,
    "cpu_tuple_cost": 6.7e-5,
    "cpu_index_tuple_cost": 4.3e-5,
    "cpu_operator_cost": 9.8e-6,
    "parallel_tuple_cost": 1.5e-3,
    "parallel_setup_cost": 5.0,
}
_FIXED = 0.018  # every query
# The range covers 9 in 10 real times: wider the more the time changes, and the less the future
# work is like today's.
_SPREAD, _SPREAD_TIME, _SPREAD_UNLIKE = 0.05, 0.2, 0.4


@dataclass(frozen=True)
class Plan:
    tree: Tree
    amounts: dict[str, float]  # units of each kind of work
    pages: dict[str, int]  # size of each table read in full


@dataclass(frozen=True)
class Estimate:
    ms: float
    low: float
    high: float


def walk(tree: Tree) -> Iterator[Tree]:
    yield tree
    for child in tree.get("Plans", []):
        yield from walk(child)


def workers_of(tree: Tree, workers: int = 0) -> Iterator[tuple[Tree, int]]:
    yield tree, workers
    for child in tree.get("Plans", []):
        yield from workers_of(child, tree.get("Workers Planned", workers))


def divisor(workers: int) -> float:
    """How PostgreSQL counts workers: the leader helps less when there are many."""
    return workers + max(0.0, 1 - 0.3 * workers) if workers else 1.0


def mix(plan: Plan) -> list[float]:
    """Milliseconds of each kind of work, before correcting for the server."""
    amounts = dict(plan.amounts)
    # PostgreSQL divides row work between parallel workers, but charges page reads as if one
    # worker did them all.
    for node, workers in workers_of(plan.tree):
        if workers and node["Node Type"] == "Seq Scan" and node.get("Parallel Aware"):
            pages = plan.pages.get(node["Relation Name"], 0)
            amounts["seq_page_cost"] -= pages * (1 - 1 / divisor(workers))
    return [_FIXED, *(max(0.0, amounts[kind]) * price for kind, price in PRICES.items())]


def server_error(timings: list[tuple[float, Plan]]) -> float:
    """How far off the prices are on this server, as the log of the typical error."""
    return median(math.log(ms / sum(mix(plan))) for ms, plan in timings)


def estimate(today_ms: float, today: Plan, later: Plan, server: float) -> Estimate:
    """Forecast the time of `later` for a query that takes `today_ms` with plan `today`.

    The query's own error today is trusted as far as its later work is like today's work. The
    rest of the correction comes from the server's other queries.
    """
    now, then = mix(today), mix(later)
    alike = sum(min(a / sum(now), b / sum(then)) for a, b in zip(now, then, strict=True))
    own = math.log(today_ms / sum(now))
    ms = sum(then) * math.exp(alike * own + (1 - alike) * server)
    change = abs(math.log(ms / today_ms))
    spread = math.exp(
        (_SPREAD if today is not later else 0)
        + _SPREAD_TIME * change
        + _SPREAD_UNLIKE * (1 - alike)
    )
    return Estimate(ms, ms / spread, ms * spread)
