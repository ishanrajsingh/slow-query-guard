import os
from datetime import UTC, datetime, timedelta

import pytest

from slowguard.snapshot import Column, Index, Snapshot, Table

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def times(ages: list[float]) -> list[str]:
    return [(NOW - timedelta(days=a)).isoformat() for a in ages]


@pytest.fixture
def snapshot() -> Snapshot:
    """100 days of steady history: 1% of today's rows arrive each day."""
    created = Column(
        "created_at", "timestamptz", 0, 8, -1, histogram=times(list(range(100, -1, -1)))
    )
    users = Table("users", 101, 1000, 100, [
        Column("id", "int4", 0, 4, -1, histogram=[str(i * 10) for i in range(101)]),
        created,
    ], [Index("users_pkey", 11, 1000)])  # fmt: skip
    posts = Table("posts", 1000, 50000, 1000, [
        Column("id", "int4", 0, 4, -1, histogram=[str(i * 500) for i in range(101)]),
        Column("user_id", "int4", 0, 4, 500, common_values=["7"], common_freqs=[0.2],
               histogram=[str(i * 10) for i in range(101)], references="users"),
        Column("status", "text", 0, 5, 2, common_values=["live", "draft"], common_freqs=[0.9, 0.1]),
        Column("created_at", "timestamptz", 0, 8, -1, histogram=created.histogram),
    ])  # fmt: skip
    votes = Table("votes", 100, 10000, 100, [
        Column("post_id", "int4", 0, 4, -0.5, histogram=[str(i * 500) for i in range(101)],
               references="posts"),
    ])  # fmt: skip
    return Snapshot(NOW.isoformat(), 180000, [users, posts, votes])


@pytest.fixture(scope="session")
def server() -> str:
    dsn = os.environ.get("SLOWGUARD_SANDBOX")
    if not dsn:
        pytest.skip("set SLOWGUARD_SANDBOX to an empty PostgreSQL 18 server")
    return dsn
