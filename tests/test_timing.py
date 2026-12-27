import pytest

from slowguard.timing import UNITS, Plan, estimate, mix, server_error


def plan(node="Seq Scan", workers=0, pages=0, **amounts):
    tree = {"Node Type": node, "Relation Name": "t", "Parallel Aware": workers > 0}
    if workers:
        tree = {"Node Type": "Gather", "Workers Planned": workers, "Plans": [tree]}
    return Plan(tree, dict.fromkeys(UNITS, 0.0) | amounts, {"t": pages})


FULL = plan(seq_page_cost=5000, cpu_tuple_cost=500_000)
INDEX = plan("Index Scan", random_page_cost=4, cpu_index_tuple_cost=20)


def test_same_work_uses_the_querys_own_speed():
    bigger = plan(seq_page_cost=20_000, cpu_tuple_cost=2_000_000)
    guess = estimate(100, FULL, bigger, server=5.0)
    assert guess.ms == pytest.approx(400, rel=0.01)
    assert guess.low < guess.ms < guess.high


def test_no_growth_changes_nothing():
    guess = estimate(10, FULL, FULL, server=1.0)
    assert guess.low == pytest.approx(10) == guess.high


def test_different_work_uses_the_servers_speed():
    """This query looks 100 times slower than its plan, which says nothing about a full scan."""
    odd_ms = sum(mix(INDEX)) * 100
    guess = estimate(odd_ms, INDEX, FULL, server=0.0)
    assert guess.ms == pytest.approx(sum(mix(FULL)), rel=0.1)
    assert guess.high / guess.low > 2


def test_server_error_ignores_one_odd_query():
    normal = [(sum(mix(p)) * 2, p) for p in (FULL, INDEX)]
    assert server_error([*normal, (500, INDEX)]) == pytest.approx(0.693, abs=0.001)


def test_parallel_workers_share_the_page_reads():
    alone = plan(pages=5000, seq_page_cost=5000)
    shared = plan(workers=2, pages=5000, seq_page_cost=5000)
    assert sum(mix(alone)) / sum(mix(shared)) == pytest.approx(2.4, rel=0.03)
