import re
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def client(server) -> Iterator[TestClient]:
    from demo import app

    app.SERVER = server
    with TestClient(app.app) as client:
        yield client


def ask(client, **options):
    response = client.get("/api/check", params=options)
    assert response.status_code == 200, response.text
    return response.json()


def test_faster_growth_means_an_earlier_date(client):
    assert 0 < ask(client, growth=20)["likely_day"] < ask(client, growth=10)["likely_day"]


@pytest.mark.parametrize("page", ["owner", "search", "newest", "week"])
def test_an_index_keeps_these_pages_fast(client, page):
    answer = ask(client, page=page)
    assert answer["likely_day"] is not None
    assert answer["fix"]["points"][-1][1] < answer["points"][-1][1] / 10


def test_big_customers_do_not_hide_the_fix(client):
    fix = ask(client, page="owner", rows=5_000_000, growth=15, now_ms=250, limit_ms=1000)["fix"]
    assert fix["likely_day"] is None
    assert fix["big_customer"]["likely_day"] is not None


def test_adding_everything_up_has_no_index_fix(client):
    answer = ask(client, page="total")
    assert answer["likely_day"] is not None
    assert answer["fix"] is None


def test_opening_one_record_stays_fast(client):
    answer = ask(client, page="open")
    assert answer["likely_day"] is None
    assert answer["fix"] is None


def test_the_biggest_customer_is_hit_first(client):
    answer = ask(client, page="owner", indexed=True, now_ms=5)
    assert answer["likely_day"] is None
    assert answer["big_customer"]["likely_day"] is not None


def test_a_page_over_its_limit_is_slow_now(client):
    assert ask(client, now_ms=1500, limit_ms=1000)["likely_day"] == 0


def test_largest_allowed_numbers_work(client):
    assert ask(client, page="owner", rows=50_000_000, growth=20)["likely_day"] > 0


@pytest.mark.parametrize(
    "bad",
    ["page=x;DROP TABLE records", "rows=1", "rows=1e12", "growth=0", "now_ms=nan", "limit_ms=inf"],
)
def test_only_sensible_answers_are_accepted(client, bad):
    assert client.get(f"/api/check?{bad}").status_code == 422


@pytest.mark.parametrize("path", ["/", "/explore"])
def test_pages_are_complete_and_locked_down(client, path):
    response = client.get(path)
    assert not re.search(r"/\*(CHART|DEMO)|SOURCE_URL", response.text)
    assert "default-src 'none'" in response.headers["content-security-policy"]
