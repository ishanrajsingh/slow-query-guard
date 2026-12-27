"""An empty database that the planner believes is full-sized."""

import math
import re
import uuid
from types import TracebackType
from typing import Any

import psycopg
from psycopg import sql

from slowguard.snapshot import Snapshot, Table

_PAGE = 8192
_SEGMENT_PAGES = 131072  # PostgreSQL splits files at 1 GB
_INDEX_ENTRY_BYTES = 16  # item pointer, tuple header and alignment
_INDEX_FILL = 0.9
Cursor = psycopg.Cursor[tuple[Any, ...]]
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
        self._sizes: dict[str, int] = {}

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

    def load(self, snapshot: Snapshot) -> None:
        for name, value in snapshot.settings.items():
            self.conn.execute("SELECT set_config(%s, %s, false)", (name, value))
        resize: list[str] = []
        self._sizes = {}
        with self.conn.transaction(), self.conn.cursor() as cur:
            for table in snapshot.tables:
                sizes = [(table.name, table.pages, table.rows, table.all_visible)]
                sizes += [(i.name, i.pages, i.rows, 0) for i in table.indexes]
                sizes += self._new_indexes(cur, table)
                for name, pages, rows, visible in sizes:
                    cur.execute(
                        "SELECT pg_relation_filepath(to_regclass(quote_ident(%s)))", (name,)
                    )
                    found = cur.fetchone()
                    if found is None or found[0] is None:
                        continue  # the code change may have dropped this index
                    cur.execute(
                        "SELECT pg_restore_relation_stats('schemaname', 'public', 'relname',"
                        " %s::text, 'relpages', %s::int, 'reltuples', %s::real,"
                        " 'relallvisible', %s::int)",
                        (name, pages, rows, visible),
                    )
                    resize += _resize_commands(found[0], pages)
                    if name == table.name:
                        self._sizes[found[0]] = pages
                for c in table.columns:
                    cur.execute(
                        "SELECT pg_restore_attribute_stats('schemaname', 'public', 'relname',"
                        " %s::text, 'attname', %s::text, 'inherited', false,"
                        " 'null_frac', %s::real, 'avg_width', %s::int, 'n_distinct', %s::real,"
                        " 'most_common_vals', %s::text[]::text,"
                        " 'most_common_freqs', %s::real[],"
                        " 'histogram_bounds', %s::text[]::text, 'correlation', %s::real)",
                        (table.name, c.name, c.null_frac, c.avg_width, c.n_distinct,
                         c.common_values, c.common_freqs, c.histogram, c.correlation),
                    )  # fmt: skip
        self._shell(resize)

    def add_index(self, statement: str) -> None:
        """Create an index. The caller must `load` a snapshot again afterwards."""
        # Emptying the files first stops PostgreSQL from scanning a full-sized pretend table.
        self._shell(
            [
                f"truncate -s 0 {_segment(path, i)}"
                for path, pages in self._sizes.items()
                for i in range(pages // _SEGMENT_PAGES + 1)
            ]
        )
        self.conn.execute(statement.encode())

    def drop_index(self, name: str) -> None:
        self.conn.execute(sql.SQL("DROP INDEX {}").format(sql.Identifier(name)))

    @staticmethod
    def _new_indexes(cur: Cursor, table: Table) -> list[tuple[str, int, float, int]]:
        """Estimate sizes for indexes added since the snapshot, so they do not look free."""
        cur.execute(
            "SELECT c.relname, array(SELECT a.attname::text FROM pg_attribute a"
            "  WHERE a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey::int2[]))"
            " FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid"
            " WHERE i.indrelid = to_regclass(quote_ident(%s))",
            (table.name,),
        )
        known = {i.name for i in table.indexes}
        widths = {c.name: c.avg_width for c in table.columns}
        sizes = []
        for name, columns in cur.fetchall():
            if name not in known:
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

    def plan(self, query: str, params: dict[str, str]) -> dict[str, Any]:
        row = self.conn.execute(
            ("EXPLAIN (FORMAT JSON) " + query).encode(), params, prepare=False
        ).fetchone()
        assert row is not None
        plan: dict[str, Any] = row[0][0]["Plan"]
        return plan


def _resize_commands(path: str, pages: int) -> list[str]:
    if not _PATH.fullmatch(path):
        raise SandboxError(f"unexpected file path {path!r}")
    full, rest = divmod(pages, _SEGMENT_PAGES)
    commands = [f"truncate -s {_SEGMENT_PAGES * _PAGE} {_segment(path, i)}" for i in range(full)]
    return [*commands, f"truncate -s {rest * _PAGE} {_segment(path, full)}"]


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
