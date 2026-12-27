"""Compare ways to turn a plan into a time, on the data from collect.py.

python benchmarks/techniques.py            # choose: tested on unseen queries of shop and desk
python benchmarks/techniques.py --final    # check: train on shop and desk, test on social
"""

import json
import math
import statistics
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import previous
from scipy.optimize import least_squares
from sklearn.ensemble import GradientBoostingRegressor

from slowguard.forecast import steps
from slowguard.sandbox import SCALE
from slowguard.timing import UNITS, divisor, workers_of

Record = dict[str, Any]
Technique = Callable[[list[Record], list[Record]], list[float]]
SHARED_BUFFERS = 16384  # pages, the server's 128 MB
NAMES = [*UNITS, "uncached_page", "fixed"]
# Rough milliseconds per unit on any recent computer with the data in memory.
START = dict(zip(NAMES, [7e-4, 7e-4, 7e-5, 3e-5, 1e-5, 1e-3, 3.0, 5e-4, 0.015], strict=True))


def load(schemas: list[str]) -> list[Record]:
    folder = Path(__file__).parent / "data"
    out = []
    for path in sorted(folder.glob("*.json")):
        if path.stem.split("-")[0] in schemas:
            out += [r for r in json.loads(path.read_text()) if complete(r["today"], r["later"])]
    return out


def cost(state: Record) -> float:
    return sum(UNITS[kind] * n for kind, n in state["amounts"].items())


def complete(*states: Record) -> bool:
    """Whether the work adds up to the plan's cost. It does not if a nudge changed the plan."""
    return all(abs(cost(s) * SCALE / s["plan"]["Total Cost"] - 1) < 0.01 for s in states)


def folds(records: list[Record], number: int = 8) -> list[Any]:
    """Split by query, so a technique is always tested on queries it has not seen."""
    names = sorted({r["query"] for r in records})
    held = [set(names[i::number]) for i in range(number)]
    return [([r for r in records if r["query"] not in h], records, h) for h in held]


def amounts(state: Record, share_pages: bool = True) -> list[float]:
    """How much of each kind of work. Big full scans skip PostgreSQL's own cache.

    PostgreSQL divides row work between parallel workers but charges page reads as if one worker
    did them all. `share_pages` corrects that for full scans.
    """
    uncached = shared = 0.0
    for node, workers in workers_of(state["plan"]):
        if node["Node Type"] == "Seq Scan":
            size = state["pages"].get(node["Relation Name"], 0)
            split = divisor(workers) if node["Parallel Aware"] else 1.0
            shared += size * (1 - 1 / split)
            if size > SHARED_BUFFERS / 4:
                uncached += size / split
    found = [max(0.0, state["amounts"][u]) for u in UNITS]
    if share_pages:
        found[0] = max(0.0, found[0] - shared)
    return [*found, uncached, 1.0]


def groups(records: list[Record]) -> dict[str, list[int]]:
    """Records whose 'today' was measured on the same database, as a real user would have."""
    out: dict[str, list[int]] = {}
    for i, r in enumerate(records):
        out.setdefault(f"{r['group']}/{r['day']}", []).append(i)
    return out


# Techniques. Each takes training records (with real times) and test records, returns forecasts.


def cost_scaling(_: list[Record], test: list[Record]) -> list[float]:
    """Time grows like the planner's cost."""
    return [r["today_ms"] * cost(r["later"]) / cost(r["today"]) for r in test]


def previous_version(_: list[Record], test: list[Record]) -> list[float]:
    """Version 0.2: cost scaling, with separate speeds for full scans and index lookups."""
    out = [0.0] * len(test)
    for members in groups(test).values():
        cases = [
            (test[i]["today_ms"], test[i]["today"]["plan"], test[i]["later"]["plan"])
            for i in members
        ]
        for i, ms in zip(members, previous.forecast(cases), strict=True):
            out[i] = ms
    return out


def fit(train: list[Record], use: list[str]) -> Any:
    """Milliseconds per unit of each kind of work, found by comparing logs of real times."""
    keep = [NAMES.index(n) for n in use]
    x = np.array([amounts(r[s]) for r in train for s in ("today", "later")])[:, keep]
    y = np.log([r[k] for r in train for k in ("today_ms", "actual_ms")])
    ok = np.array([_same_plan(r) if s else True for r in train for s in (0, 1)])
    start = np.log([START[n] for n in use])

    def loss(w: Any) -> Any:
        miss = np.log(x[ok] @ np.exp(w)) - y[ok]
        return np.concatenate([miss, (w - start) * 0.3])  # stay near plausible prices

    found = least_squares(loss, start, loss="soft_l1", f_scale=0.3)
    out = np.zeros(len(NAMES))
    out[keep] = np.exp(found.x)
    return out


def _same_plan(r: Record) -> bool:
    return steps(r["later"]["plan"]) == steps(r["real_plan"])


def calibrated(uncached: bool, anchor: str) -> Technique:
    use = [n for n in NAMES if uncached or n != "uncached_page"]

    def run(train: list[Record], test: list[Record]) -> list[float]:
        weights = fit(train, use)
        return anchored(lambda state: float(np.dot(amounts(state), weights)), anchor)(test)

    return run


def anchored(
    model: Callable[[Record], float], anchor: str
) -> Callable[[list[Record]], list[float]]:
    """Correct a general model with today's real times.

    query: assume it is as wrong later as it is today for the same query.
    server: assume it is as wrong as it is today for a typical query on this server.
    mixed: the query's own error if the plan stays, moving to the server's if it changes.
    """

    def run(test: list[Record]) -> list[float]:
        out = [0.0] * len(test)
        for members in groups(test).values():
            errors = [math.log(test[i]["today_ms"] / model(test[i]["today"])) for i in members]
            server = statistics.median(errors)
            for i, own in zip(members, errors, strict=True):
                r = test[i]
                same = previous.access(r["today"]["plan"]) == previous.access(r["later"]["plan"])
                trust = {"none": None, "query": 1.0, "server": 0.0, "mixed": 1.0 if same else 0.3}[
                    anchor
                ]
                shift = 0.0 if trust is None else trust * own + (1 - trust) * server
                out[i] = model(r["later"]) * math.exp(shift)
        return out

    return run


def blended(use: list[str], power: float = 1.0, personal: float = 0.0) -> Technique:
    """Trust the query's own error only as far as the later work looks like today's work.

    The likeness is the overlap between the two, by share of time: 1 for the same mix of work,
    0 for nothing in common. The rest of the correction comes from the server's other queries.
    `personal` also refits the prices to the server's own timings, starting from the general ones.
    """

    def run(train: list[Record], test: list[Record]) -> list[float]:
        general = fit(train, use)
        out = [0.0] * len(test)
        for members in groups(test).values():
            weights = general
            if personal:
                x = np.array([amounts(test[i]["today"]) for i in members])
                y = np.log([test[i]["today_ms"] for i in members])
                known = general > 0

                def loss(shift: Any, x: Any = x, y: Any = y, known: Any = known) -> Any:
                    miss = np.log(x[:, known] @ (general[known] * np.exp(shift))) - y
                    return np.concatenate([miss, shift * personal])

                found = least_squares(loss, np.zeros(known.sum()), loss="soft_l1", f_scale=0.3)
                weights = general.copy()
                weights[known] *= np.exp(found.x)
            now = [np.array(amounts(test[i]["today"])) * weights for i in members]
            wrong = [
                math.log(test[i]["today_ms"] / t.sum()) for i, t in zip(members, now, strict=True)
            ]
            server = statistics.median(wrong)
            for i, t, own in zip(members, now, wrong, strict=True):
                later = np.array(amounts(test[i]["later"])) * weights
                alike = float(np.minimum(t / t.sum(), later / later.sum()).sum()) ** power
                out[i] = float(later.sum()) * math.exp(alike * own + (1 - alike) * server)
        return out

    return run


def boosted(anchor: str) -> Technique:
    """Machine learning on the same work amounts, as in learned cost models."""

    def run(train: list[Record], test: list[Record]) -> list[float]:
        def x(states: list[Record]) -> Any:
            return np.log1p([[*amounts(s), cost(s)] for s in states])

        rows = [
            (r[s], r[k]) for r in train for s, k in (("today", "today_ms"), ("later", "actual_ms"))
        ]
        model = GradientBoostingRegressor(n_estimators=300, max_depth=3, learning_rate=0.05,
                                          subsample=0.8, loss="huber", random_state=0)  # fmt: skip
        model.fit(x([s for s, _ in rows]), np.log([t for _, t in rows]))
        states = [r[s] for r in test for s in ("today", "later")]
        known = {
            id(s): float(np.exp(p)) for s, p in zip(states, model.predict(x(states)), strict=True)
        }
        return anchored(lambda s: known[id(s)], anchor)(test)

    return run


PLAIN = [n for n in NAMES if n != "uncached_page"]
TECHNIQUES: dict[str, Technique] = {
    "scale by planner cost": cost_scaling,
    "v0.2 (two speeds)": previous_version,
    "machine learning (boosted trees)": boosted("none"),
    "machine learning + today's times": boosted("mixed"),
    "work breakdown": calibrated(False, "none"),
    "work breakdown + own query": calibrated(False, "query"),
    "work breakdown + likeness": blended(PLAIN),
    "work breakdown + likeness squared": blended(PLAIN, 2),
    "work breakdown + likeness + cache": blended(NAMES),
    "work breakdown + likeness squared + cache": blended(NAMES, 2),
    "work breakdown + likeness + own prices": blended(PLAIN, 1, 1.0),
    "work breakdown + likeness + cache + own prices": blended(NAMES, 1, 1.0),
}


def errors(records: list[Record], guesses: list[float], kind: str) -> list[float]:
    out = []
    for r, g in zip(records, guesses, strict=True):
        a, t = r["actual_ms"], r["today_ms"]
        if r["kind"] != kind:
            continue
        if kind == "growth" and max(a, g) < 1:
            continue  # noise
        if kind != "growth" and (max(a / t, t / a) <= 2 or max(a, t) <= 1):
            continue  # this change did not matter to this query
        out.append(max(g / a, a / g))
    return sorted(out)


def main() -> None:
    known = load(["shop", "desk"])
    data = [(known, load(["social"]), None)] if "--final" in sys.argv else folds(known)
    kinds = ("growth", "add", "drop")
    print("| Technique | average | " + " | ".join(f"{k}: typical, 9 in 10" for k in kinds) + " |")
    print("|---|---|---|---|---|")
    for name, technique in TECHNIQUES.items():
        found: dict[str, list[float]] = {k: [] for k in kinds}
        for train, test, held in data:
            pairs = zip(test, technique(train, test), strict=True)
            kept = [(r, g) for r, g in pairs if held is None or r["query"] in held]
            for kind in kinds:
                found[kind] += errors([r for r, _ in kept], [g for _, g in kept], kind)
        average = math.exp(statistics.mean(math.log(v) for k in kinds for v in found[k]))
        cells = [f"{average:.2f}x"]
        for values in map(sorted, found.values()):
            tail = values[int(len(values) * 0.9)]
            cells.append(f"{statistics.median(values):.2f}x, {tail:.2f}x ({len(values)})")
        print(f"| {name} | " + " | ".join(cells) + " |")


if __name__ == "__main__":
    main()
