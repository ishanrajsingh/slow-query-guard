"""Builds the statistics of a visitor's table from a few numbers.

Nobody uploads a database to a demo, so a typical table is described instead: when its rows
arrived, who owns them and how large they are. The forecast itself is the normal one.
"""

import math
from datetime import datetime, timedelta

from slowguard.snapshot import Column, Index, Snapshot, Table

SCHEMA = """
CREATE TABLE owners (id bigint PRIMARY KEY);
CREATE TABLE records (
    id bigint PRIMARY KEY,
    owner_id bigint REFERENCES owners,
    code text,
    amount numeric(10, 2),
    created_at timestamptz,
    details text
);
"""
QUERIES = {
    "open": "SELECT * FROM records WHERE id = 1000",
    "owner": "SELECT * FROM records WHERE owner_id = :owner",
    "search": "SELECT * FROM records WHERE code = 'A1B2C3'",
    "newest": "SELECT * FROM records ORDER BY created_at DESC LIMIT 20",
    "week": "SELECT sum(amount) FROM records WHERE created_at > now() - interval '7 days'",
    "total": "SELECT sum(amount) FROM records",
}
INDEXES = {
    "owner": "CREATE INDEX records_owner ON records (owner_id);",
    "search": "CREATE INDEX records_code ON records (code);",
    "newest": "CREATE INDEX records_created ON records (created_at);",
    "week": "CREATE INDEX records_created ON records (created_at);",
}
BIG_CUSTOMER_SHARE = 0.02
_ROWS_PER_OWNER = 50
_ROW_BYTES = 150  # with PostgreSQL's own overhead
_KEY_BYTES = 22
_PAGE = 8192


def daily_growth(percent_a_month: float) -> float:
    return math.log(1 + percent_a_month / 100) / (365 / 12)


def snapshot(rows: int, percent_a_month: float, now: datetime) -> Snapshot:
    daily = daily_growth(percent_a_month)
    owners = max(rows // _ROWS_PER_OWNER, 10)
    steps = range(101)
    # With compound growth, the first i% of the rows had arrived this many days ago.
    created = [
        (now + timedelta(days=math.log(max(i, 0.5) / 100) / daily)).isoformat() for i in steps
    ]
    columns = [
        Column("id", "int8", 0, 8, -1, histogram=_ids(rows), correlation=1),
        Column(
            "owner_id", "int8", 0, 8, owners, ["1"], [BIG_CUSTOMER_SHARE], _ids(owners), 0,
            references="owners",
        ),
        Column("code", "text", 0, 9, -1, correlation=0),
        Column("amount", "numeric", 0, 6, -0.5, histogram=[str(i * 10) for i in steps],
               correlation=0),
        Column("created_at", "timestamptz", 0, 8, -1, histogram=created, correlation=1),
        Column("details", "text", 0, 80, -1, correlation=0),
    ]  # fmt: skip
    pages = _pages(rows, _ROW_BYTES)
    return Snapshot(
        now.isoformat(),
        180000,
        [
            Table(
                "owners", _pages(owners, 36), owners, _pages(owners, 36),
                [Column("id", "int8", 0, 8, -1, histogram=_ids(owners), correlation=1)],
                [Index("owners_pkey", 1 + _pages(owners, _KEY_BYTES), owners)],
            ),
            Table("records", pages, rows, pages, columns,
                  [Index("records_pkey", 1 + _pages(rows, _KEY_BYTES), rows)]),
        ],
    )  # fmt: skip


def _ids(count: int) -> list[str]:
    return [str(1 + round((count - 1) * i / 100)) for i in range(101)]


def _pages(rows: int, width: int) -> int:
    return math.ceil(rows * width / _PAGE)
