"""Reads planner statistics from a live database. Never reads table rows."""

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import psycopg

_TEXT = {"text", "varchar", "bpchar", "name", "citext"}
_NUMERIC = {"int2", "int4", "int8", "numeric", "float4", "float8"}
_TIME = {"date", "timestamp", "timestamptz"}
_ENUM_LIKE = re.compile(r"[A-Za-z][A-Za-z0-9_ -]{0,31}")
_MAX_LABELS = 50
_WHOLE = {"int2", "int4", "int8"}
_MIN_IDS = 100  # fewer values than this match a range of ids too easily


@dataclass
class Column:
    name: str
    type: str
    null_frac: float
    avg_width: int
    n_distinct: float
    common_values: list[str] | None = None
    common_freqs: list[float] | None = None
    histogram: list[str] | None = None
    correlation: float | None = None
    references: str | None = None
    redacted: bool = False


@dataclass
class Index:
    name: str
    pages: int
    rows: float


@dataclass
class Table:
    name: str
    pages: int
    rows: float
    all_visible: int
    columns: list[Column] = field(default_factory=list)
    indexes: list[Index] = field(default_factory=list)


@dataclass
class Snapshot:
    taken_at: str
    server_version: int
    tables: list[Table]
    settings: dict[str, str] = field(default_factory=dict)

    def table(self, name: str) -> Table:
        for table in self.tables:
            if table.name == name:
                return table
        raise KeyError(f"no statistics for table {name!r}")

    def save(self, path: Path) -> None:
        path.write_text(json.dumps(asdict(self), indent=1) + "\n")

    @classmethod
    def load(cls, path: Path) -> "Snapshot":
        raw = json.loads(path.read_text())
        raw["tables"] = [
            Table(
                **{
                    **t,
                    "columns": [Column(**c) for c in t["columns"]],
                    "indexes": [Index(**i) for i in t["indexes"]],
                }
            )
            for t in raw["tables"]
        ]
        return cls(**raw)


def scrub(column: Column) -> Column:
    """Remove sampled values that could identify a person.

    PostgreSQL keeps real values from the table in its statistics. Numbers and dates are kept
    because the forecast needs them. Text is kept only when it looks like a status label.
    """
    if column.type in _NUMERIC | _TIME | {"bool"}:
        return column
    values = column.common_values or []
    label_column = (
        column.type in _TEXT
        and 0 < column.n_distinct <= _MAX_LABELS
        and not column.histogram
        and all(_ENUM_LIKE.fullmatch(v) for v in values)
    )
    if label_column:
        return column
    column.redacted = bool(values or column.histogram)
    if column.type in _TEXT:
        # Stand-ins keep the counts and frequencies, which are what the planner uses.
        column.common_values = [f"redacted_{i:04d}" for i in range(len(values))] or None
        if column.histogram:
            column.histogram = [f"redacted_h{i:04d}" for i in range(len(column.histogram))]
    else:
        column.common_values = column.common_freqs = column.histogram = None
    return column


_SETTINGS = (
    "work_mem", "random_page_cost", "seq_page_cost", "effective_cache_size", "cpu_tuple_cost",
    "cpu_index_tuple_cost", "cpu_operator_cost", "max_parallel_workers_per_gather", "jit",
)  # fmt: skip


def take(dsn: str, schema: str = "public") -> Snapshot:
    with psycopg.connect(dsn, options="-c default_transaction_read_only=on") as conn:
        conn.execute("SET statement_timeout = '15s'")
        conn.execute("SET DateStyle = 'ISO'")
        conn.execute("SET TimeZone = 'UTC'")
        now, version = conn.execute(
            "SELECT now(), current_setting('server_version_num')::int"
        ).fetchone() or (datetime.min, 0)
        settings: dict[str, str] = {}
        for name in _SETTINGS:
            row = conn.execute("SELECT current_setting(%s)", (name,)).fetchone()
            assert row is not None
            settings[name] = row[0]
        tables = {
            oid: Table(name, pages, max(rows, 0), visible)
            for oid, name, pages, rows, visible in conn.execute(
                "SELECT oid, relname, relpages, reltuples, relallvisible FROM pg_class"
                " WHERE relnamespace = %s::regnamespace AND relkind = 'r' ORDER BY relname",
                (schema,),
            )
        }
        for oid, name, pages, rows in conn.execute(
            "SELECT i.indrelid, c.relname, c.relpages, c.reltuples FROM pg_index i"
            " JOIN pg_class c ON c.oid = i.indexrelid"
            " WHERE i.indrelid = ANY(%s) AND c.relkind = 'i' ORDER BY c.relname",
            (list(tables),),
        ):
            tables[oid].indexes.append(Index(name, pages, max(rows, 0)))
        parents: dict[tuple[int, str], str] = {
            (row[0], row[1]): row[2]
            for row in conn.execute(
                "SELECT k.conrelid, a.attname, p.relname FROM pg_constraint k"
                " JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = k.conkey[1]"
                " JOIN pg_class p ON p.oid = k.confrelid"
                " WHERE k.contype = 'f' AND cardinality(k.conkey) = 1 AND k.conrelid = ANY(%s)",
                (list(tables),),
            )
        }
        rows_: list[tuple[Any, ...]] = conn.execute(
            "SELECT c.oid, s.attname, t.typname, s.null_frac, s.avg_width, s.n_distinct,"
            " s.most_common_vals::text::text[], s.most_common_freqs,"
            " s.histogram_bounds::text::text[], s.correlation"
            " FROM pg_stats s JOIN pg_class c ON c.relname = s.tablename"
            "  AND c.relnamespace = %s::regnamespace"
            " JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = s.attname"
            " JOIN pg_type t ON t.oid = a.atttypid"
            " WHERE s.schemaname = %s AND NOT s.inherited AND c.oid = ANY(%s) ORDER BY a.attnum",
            (schema, schema, list(tables)),
        ).fetchall()
    for oid, *values in rows_:
        column = Column(*values)
        column.references = parents.get((oid, column.name))
        tables[oid].columns.append(scrub(column))
    link_ids(list(tables.values()))
    return Snapshot(now.isoformat(), version, list(tables.values()), settings)


def link_ids(tables: list[Table]) -> None:
    """Notice columns that hold another table's ids although no foreign key says so.

    Without the link, a forecast would assume that for example the number of customers never
    changes while their orders pile up. The guess is saved in the snapshot, where it can be seen
    and corrected.
    """

    def ends(column: Column) -> tuple[int, int] | None:
        if column.type not in _WHOLE or not column.histogram:
            return None
        return int(column.histogram[0]), int(column.histogram[-1])

    ids = [(t, e) for t in tables for c in t.columns if c.n_distinct == -1 and (e := ends(c))]
    for table in tables:
        for column in table.columns:
            found = ends(column)
            if column.references or column.n_distinct == -1 or not found:
                continue
            distinct = (
                column.n_distinct if column.n_distinct > 0 else -column.n_distinct * table.rows
            )
            for parent, (low, high) in ids:
                slack = (high - low) * 0.02
                if (
                    distinct >= max(_MIN_IDS, parent.rows * 0.5)
                    and abs(found[0] - low) <= slack
                    and abs(found[1] - high) <= slack
                ):
                    column.references = parent.name
                    break
