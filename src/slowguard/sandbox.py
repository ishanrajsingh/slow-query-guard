"""An empty database that the planner believes is full-sized."""

import math
import re
import uuid
from types import TracebackType
from typing import Any

import psycopg
from psycopg import sql

from slowguard.snapshot import Snapshot, Table
from slowguard.timing import UNITS, Plan, Tree, walk

_PAGE = 8192
_SEGMENT_PAGES = 131072  # PostgreSQL splits files at 1 GB
_INDEX_ENTRY_BYTES = 16  # item pointer, tuple header and alignment
_INDEX_FILL = 0.9
# Prices are raised together to keep digits that EXPLAIN would round off.
SCALE = 1e7
_NUDGE = 1e-4
_PATH = re.compile(r"base/\d+/\d+")


class SandboxError(RuntimeError):
    pass


class Sandbox:
    """Creates its own temporary database and removes it afterwards.

    The planner takes table sizes from the files on disk, not from the statistics. The files
    are therefore extended to the right length without writing to them ("sparse" files), which
    uses almost no disk space. Queries are only planned here, never run.
    """

    def __init__(self, server_dsn: str, schema_sql: str) -> None:
        self._server = server_dsn
        self._schema = "\n".join(
            line for line in schema_sql.splitlines() if not line.startswith("\\")
        )
        self.name = f"slowguard_{uuid.uuid4().hex[:12]}"
        self._files: dict[str, tuple[str, str, list[str]]] = {}  # name: path, table, columns
        self._sizes: dict[str, int] = {}  # path: pages
        self._settings: dict[str, str] = {}
        self._columns: dict[tuple[str, str], tuple[Any, ...]] = {}  # already loaded

    def __enter__(self) -> "Sandbox":
        with psycopg.connect(self._server, autocommit=True) as admin:
            row = admin.execute(
                "SELECT current_setting('server_version_num')::int,"
                " current_setting('is_superuser') = 'on'"
            ).fetchone()
            assert row is not None
            if row[0] < 180000 or not row[1]:
                raise SandboxError(
                    "the sandbox needs superuser access to a disposable PostgreSQL 18+ server"
                )
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(self.name)))
        try:
            with self._connect() as conn:
                conn.execute(self._schema.encode())
            self.conn = self._connect()
            self.conn.execute("SET DateStyle = 'ISO'")
            self.conn.execute("SET TimeZone = 'UTC'")
            self._find_files()
        except BaseException:
            self._drop()
            raise
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.conn.close()
        self._drop()

    def _connect(self) -> psycopg.Connection[tuple[Any, ...]]:
        return psycopg.connect(self._server, dbname=self.name, autocommit=True)

    def _drop(self) -> None:
        with psycopg.connect(self._server, autocommit=True) as admin:
            admin.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(self.name))
            )

    def _find_files(self) -> None:
        """Look up the tables and indexes, and the file each is stored in."""
        rows = self.conn.execute(
            "SELECT c.relname, pg_relation_filepath(c.oid), coalesce(t.relname, c.relname),"
            " array(SELECT a.attname::text FROM pg_attribute a"
            "  WHERE a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey::int2[]))"
            " FROM pg_class c LEFT JOIN pg_index i ON i.indexrelid = c.oid"
            " LEFT JOIN pg_class t ON t.oid = i.indrelid"
            " WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'i', 'm')"
        ).fetchall()
        self._files = {name: (path, table, columns) for name, path, table, columns in rows}

    def load(self, snapshot: Snapshot) -> None:
        """Make the planner believe the database looks like `snapshot`.

        Everything goes to the server in one round trip, and column statistics that are already
        loaded are skipped, because forecasts load many versions of the same database.
        """
        resize: list[str] = []
        self._settings = snapshot.settings
        with self.conn.pipeline(), self.conn.transaction(), self.conn.cursor() as cur:
            for name, value in snapshot.settings.items():
                cur.execute("SELECT set_config(%s, %s, false)", (name, value))
            for table in snapshot.tables:
                sizes = [(table.name, table.pages, table.rows, table.all_visible)]
                sizes += [(i.name, i.pages, i.rows, 0) for i in table.indexes]
                sizes += self._new_indexes(table)
                for name, pages, rows, visible in sizes:
                    if name not in self._files:
                        continue  # the code change may have dropped this index
                    cur.execute(
                        "SELECT pg_restore_relation_stats('schemaname', 'public', 'relname',"
                        " %s::text, 'relpages', %s::int, 'reltuples', %s::real,"
                        " 'relallvisible', %s::int)",
                        (name, pages, rows, visible),
                    )
                    path = self._files[name][0]
                    if self._sizes.get(path) != pages:
                        resize += _resize_commands(path, self._sizes.get(path, 0), pages)
                        self._sizes[path] = pages
                for c in table.columns:
                    values = (
                        c.null_frac, c.avg_width, c.n_distinct, c.common_values, c.common_freqs,
                        c.histogram, c.correlation,
                    )  # fmt: skip
                    if self._columns.get((table.name, c.name)) == values:
                        continue
                    cur.execute(
                        "SELECT pg_restore_attribute_stats('schemaname', 'public', 'relname',"
                        " %s::text, 'attname', %s::text, 'inherited', false,"
                        " 'null_frac', %s::real, 'avg_width', %s::int, 'n_distinct', %s::real,"
                        " 'most_common_vals', %s::text[]::text,"
                        " 'most_common_freqs', %s::real[],"
                        " 'histogram_bounds', %s::text[]::text, 'correlation', %s::real)",
                        (table.name, c.name, *values),
                    )
                    self._columns[table.name, c.name] = values
        self._shell(resize)

    def add_index(self, statement: str) -> None:
        """Create an index. The caller must `load` a snapshot again afterwards."""
        # Emptying the files first stops PostgreSQL from scanning a full-sized pretend table.
        # Index files keep their first page, which the planner reads.
        tables = [path for name, (path, owner, _) in self._files.items() if name == owner]
        self._shell([c for p in tables for c in _resize_commands(p, self._sizes.get(p, 0), 0)])
        self._sizes |= dict.fromkeys(tables, 0)
        self.conn.execute(statement.encode())
        self._find_files()

    def drop_index(self, name: str) -> None:
        self.conn.execute(sql.SQL("DROP INDEX {}").format(sql.Identifier(name)))
        self._sizes.pop(self._files.pop(name)[0], None)

    def _new_indexes(self, table: Table) -> list[tuple[str, int, float, int]]:
        """Estimate sizes for indexes added since the snapshot, so they do not look free."""
        known = {table.name} | {i.name for i in table.indexes}
        widths = {c.name: c.avg_width for c in table.columns}
        sizes = []
        for name, (_, owner, columns) in self._files.items():
            if owner == table.name and name not in known:
                entry = _INDEX_ENTRY_BYTES + sum(widths.get(c, 8) for c in columns)
                pages = max(2, math.ceil(table.rows * entry / (_PAGE * _INDEX_FILL)))
                sizes.append((name, pages, table.rows, 0))
        return sizes

    def _shell(self, commands: list[str]) -> None:
        # COPY TO PROGRAM runs as the database server, so this works in any container without
        # extra access. Paths come from PostgreSQL itself and are checked before use.
        if commands:
            script = "cat >/dev/null; " + " && ".join(commands)
            self.conn.execute(sql.SQL("COPY (SELECT 1) TO PROGRAM {}").format(sql.Literal(script)))

    def plan(self, query: str, params: dict[str, str]) -> Plan:
        """Plan a query and find out how much of each kind of work the planner expects.

        The cost of a plan is the sum of (amount of work x price). Raising one price very
        slightly therefore shows the amount. Raising all prices together changes nothing else.
        """
        prices = {kind: float(self._settings.get(kind, UNITS[kind])) for kind in UNITS}
        priced = [kind for kind, price in prices.items() if price > 0]
        base, *raised = self._explain(query, params, prices, [None, *priced], _NUDGE)
        for i, (kind, tree) in enumerate(zip(priced, raised, strict=True)):
            if _shape(tree) != _shape(base):  # two plans were tied, so go the other way
                raised[i] = self._explain(query, params, prices, [kind], -_NUDGE)[0]
        amounts = dict.fromkeys(UNITS, 0.0)
        for kind, tree in zip(priced, raised, strict=True):
            change = abs(tree["Total Cost"] - base["Total Cost"])
            amounts[kind] = change / (prices[kind] * SCALE * _NUDGE)
        scanned = {n["Relation Name"] for n in walk(base) if n["Node Type"] == "Seq Scan"}
        files = {name: self._files[name][0] for name in scanned if name in self._files}
        return Plan(base, amounts, {n: self._sizes.get(path, 0) for n, path in files.items()})

    def _explain(
        self, query: str, params: dict[str, str], prices: dict[str, float],
        changes: list[str | None], nudge: float,
    ) -> list[Tree]:  # fmt: skip
        """Plan the query once for each change of price, in one round trip."""
        cursors = []
        with self.conn.pipeline(), self.conn.transaction():
            for change in changes:
                values = {
                    k: p * SCALE * (1 + nudge if k == change else 1) for k, p in prices.items()
                }
                self.conn.execute(
                    "SELECT " + ", ".join(["set_config(%s, %s, true)"] * len(values)),
                    [text for k, v in values.items() for text in (k, repr(v))],
                )
                cursors.append(
                    self.conn.execute(
                        ("EXPLAIN (FORMAT JSON) " + query).encode(), params, prepare=False
                    )
                )
        return [row[0][0]["Plan"] for cursor in cursors for row in cursor.fetchall()]


def _shape(tree: Tree) -> list[Any]:
    return [(n["Node Type"], n.get("Index Name"), n.get("Workers Planned")) for n in walk(tree)]


def _resize_commands(path: str, before: int, after: int) -> list[str]:
    """Commands that set a file's length. Files over 1 GB are split into segments."""
    if not _PATH.fullmatch(path):
        raise SandboxError(f"unexpected file path {path!r}")
    commands = []
    for i in range(max(before, after) // _SEGMENT_PAGES + 1):
        old, new = (min(max(n - i * _SEGMENT_PAGES, 0), _SEGMENT_PAGES) for n in (before, after))
        if old != new or (after == 0 and i == 0):
            commands.append(f"truncate -s {new * _PAGE} {_segment(path, i)}")
    return commands


def _segment(path: str, number: int) -> str:
    return f"{path}.{number}" if number else path


def ensure_disposable(server_dsn: str) -> None:
    """Refuse a server that holds other databases, in case it is a real one."""
    with psycopg.connect(server_dsn) as conn:
        rows = conn.execute(
            "SELECT datname FROM pg_database WHERE NOT datistemplate"
            " AND datname <> 'postgres' AND datname NOT LIKE 'slowguard\\_%'"
        ).fetchall()
    if rows:
        names = ", ".join(sorted(r[0] for r in rows))
        raise SandboxError(
            f"the sandbox server has other databases ({names}); use an empty server,"
            " or pass --allow-shared-server if you are sure"
        )
