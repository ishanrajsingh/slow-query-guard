import math
from datetime import datetime, timedelta

import pytest
from conftest import NOW, times

from slowguard.forecast import growth_for
from slowguard.growth import Growth, age, best_shape, infer
from slowguard.snapshot import Column, Snapshot, Table, link_ids


@pytest.mark.parametrize("shape", ["steady", "compound"])
def test_days_until_reverses_factor(shape):
    growth = Growth(0.01, shape)
    assert growth.days_until(growth.factor(123)) == pytest.approx(123)


def test_infers_steady_pace_from_one_snapshot(snapshot):
    assert infer(snapshot.table("users"), NOW, "steady").daily == pytest.approx(0.01)


def test_recognises_compound_history(snapshot):
    assert best_shape(snapshot) == "steady"
    rate = 0.02
    ages = [-math.log(max(i, 0.5) / 100) / rate for i in range(101)]
    snapshot.table("posts").columns[-1].histogram = times(ages)
    assert best_shape(snapshot) == "compound"
    assert infer(snapshot.table("posts"), NOW, "compound").daily == pytest.approx(rate, rel=0.02)


def test_old_date_columns_are_not_mistaken_for_creation_time(snapshot):
    column = snapshot.table("users").columns[-1]
    column.histogram = times([5000 - i for i in range(101)])  # for example a date of birth
    assert infer(snapshot.table("users"), NOW, "steady") is None


def test_child_table_grows_with_its_parent(snapshot):
    assert growth_for(snapshot, "steady")["votes"].daily == pytest.approx(0.01)


def test_override_wins(snapshot):
    assert growth_for(snapshot, "steady", {"votes": 0.5})["votes"].daily == 0.5


def test_age_doubles_sizes_but_not_the_index_header(snapshot):
    later = age(snapshot, growth_for(snapshot, "steady"), 100)
    users = later.table("users")
    assert (users.rows, users.pages) == (pytest.approx(2000), 202)
    assert users.indexes[0].pages == 21
    assert snapshot.table("users").rows == 1000  # the input is not modified


def test_age_moves_history_back_and_keeps_now(snapshot):
    later = age(snapshot, growth_for(snapshot, "steady"), 100)
    bounds = [datetime.fromisoformat(v) for v in later.table("users").columns[-1].histogram]
    assert bounds == sorted(bounds)
    assert NOW - bounds[0] == timedelta(days=200)
    assert abs(NOW - bounds[-1]) < timedelta(minutes=1)
    assert abs((NOW - bounds[50]) - timedelta(days=100)) < timedelta(minutes=1)


def test_foreign_keys_follow_the_parent_table(snapshot):
    later = age(snapshot, {"users": Growth(0.01, "steady")}, 100)
    column = later.table("posts").columns[1]
    assert column.n_distinct == pytest.approx(1000)
    assert column.histogram[-1] == "2000"
    assert column.common_freqs == [0.2]


def test_zero_days_changes_nothing(snapshot):
    assert age(snapshot, growth_for(snapshot, "steady"), 0).table("posts").pages == 1000


def test_snapshot_survives_a_round_trip(snapshot, tmp_path):
    snapshot.save(tmp_path / "s.json")
    assert Snapshot.load(tmp_path / "s.json") == snapshot


def test_ids_without_a_foreign_key_are_noticed():
    def whole(name, distinct, low, high):
        bounds = [str(low + (high - low) * i // 10) for i in range(11)]
        return Column(name, "int4", 0, 4, distinct, histogram=bounds)

    users = Table("users", 10, 2000, 0, [whole("id", -1, 1, 2000)])
    likes = Table("likes", 500, 70000, 0, [
        whole("id", -1, 1, 70000), whole("liker", 1990, 1, 2000),
        whole("score", 1000, 0, 999), whole("rating", 5, 1, 2000),
    ])  # fmt: skip
    link_ids([users, likes])
    assert [c.references for c in likes.columns] == [None, "users", None, None]
