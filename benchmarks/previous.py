"""How version 0.2 turned cost into time. Kept so that newer versions can be compared with it."""

from statistics import median

from slowguard.timing import Tree, walk

DEFAULT_RATES = {"full": 0.0015, "index": 0.0002}  # milliseconds per unit of cost


def access(tree: Tree) -> str:
    """Whether most of the reading is full table scans or index lookups."""
    scans = [n for n in walk(tree) if n.get("Relation Name")]
    heaviest = max(scans, key=lambda n: n["Total Cost"], default=tree)
    return "full" if heaviest["Node Type"] == "Seq Scan" else "index"


def forecast(cases: list[tuple[float, Tree, Tree]]) -> list[float]:
    """Times for one server's queries, given today's time, today's plan and the later plan."""
    seen: dict[str, list[float]] = {"full": [], "index": []}
    for ms, today, _ in cases:
        seen[access(today)].append(ms / today["Total Cost"])
    rates = {kind: median(v) if v else DEFAULT_RATES[kind] for kind, v in seen.items()}
    out = []
    for ms, today, later in cases:
        same = access(later) == access(today)
        rate = ms / today["Total Cost"] if same else rates[access(later)]
        out.append(later["Total Cost"] * rate)
    return out
