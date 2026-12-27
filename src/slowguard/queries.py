"""Query files: plain SQL with a one-line header.

-- slowguard: today_ms=12 limit_ms=200 customer=orders.customer_id
SELECT * FROM orders WHERE customer_id = :customer
"""

import re
from dataclasses import dataclass, replace
from pathlib import Path

from slowguard.snapshot import Column, Snapshot

_HEADER = re.compile(r"^--\s*slowguard:(.*)$", re.MULTILINE)
# Quoted strings and comments are matched first so that colons inside them are left alone.
_TOKEN = re.compile(r"'(?:[^']|'')*'|\"[^\"]*\"|--[^\n]*|::|:([A-Za-z_]\w*)|%")
DEFAULT_LIMIT_MS = 200.0


class QueryError(ValueError):
    pass


@dataclass(frozen=True)
class Query:
    name: str
    sql: str  # psycopg placeholders
    today_ms: float
    limit_ms: float
    bindings: dict[str, str]


def parse(name: str, text: str) -> Query:
    options: dict[str, str] = {}
    for header in _HEADER.findall(text):
        for item in header.split():
            key, separator, value = item.partition("=")
            if not separator or not value:
                raise QueryError(f"{name}: expected key=value, got {item!r}")
            options[key] = value
    try:
        today = float(options.pop("today_ms"))
        limit = float(options.pop("limit_ms", DEFAULT_LIMIT_MS))
    except KeyError:
        raise QueryError(f"{name}: add today_ms=<average time now> to the header") from None
    except ValueError:
        raise QueryError(f"{name}: today_ms and limit_ms must be numbers") from None
    if today <= 0 or limit <= 0:
        raise QueryError(f"{name}: today_ms and limit_ms must be above zero")

    used: set[str] = set()

    def convert(match: re.Match[str]) -> str:
        if match[1]:
            used.add(match[1])
            return f"%({match[1]})s"
        return match[0].replace("%", "%%")

    sql = _TOKEN.sub(convert, _HEADER.sub("", text)).strip().rstrip(";")
    if used != set(options):
        wrong = ", ".join(sorted(used ^ set(options)))
        raise QueryError(f"{name}: header and SQL disagree about parameters: {wrong}")
    return Query(name, sql, today, limit, options)


def replace_limit(query: Query, limit_ms: float) -> Query:
    return replace(query, limit_ms=limit_ms)


def load(folder: Path) -> list[Query]:
    files = sorted(folder.glob("*.sql"))
    if not files:
        raise QueryError(f"no .sql files in {folder}")
    return [parse(f.stem, f.read_text()) for f in files]


def _column(snapshot: Snapshot, reference: str) -> Column | None:
    table, _, name = reference.partition(".")
    try:
        columns = snapshot.table(table).columns
    except KeyError:
        return None
    return next((c for c in columns if c.name == name), None)


def _average_share(snapshot: Snapshot, reference: str, column: Column) -> float:
    distinct = column.n_distinct
    if distinct < 0:  # PostgreSQL stores a negative share of the row count
        distinct *= -snapshot.table(reference.partition(".")[0]).rows
    return 1 / max(distinct, 1)


def variants(query: Query, snapshot: Snapshot) -> dict[str, dict[str, str]]:
    """Choose parameter values: a typical one and, where data is uneven, the most common one."""
    typical: dict[str, str] = {}
    largest: dict[str, str] = {}
    for param, reference in query.bindings.items():
        column = _column(snapshot, reference)
        if column is None:
            typical[param] = largest[param] = reference  # a literal value
            continue
        common, histogram = column.common_values, column.histogram
        if not common and not histogram:
            raise QueryError(f"{query.name}: no statistics for {reference}; use a literal value")
        typical[param] = histogram[len(histogram) // 2] if histogram else (common or [])[-1]
        uneven = common and (column.common_freqs or [0])[0] >= 2 * _average_share(
            snapshot, reference, column
        )
        largest[param] = common[0] if common and uneven else typical[param]
    return {"typical": typical} if typical == largest else {"typical": typical, "largest": largest}
