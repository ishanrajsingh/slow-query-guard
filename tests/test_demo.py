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


def test_faster_growth_means_an_earlier_date(client):
    days = [client.get(f"/api/forecast?months={m}").json()["likely_day"] for m in (6, 12)]
    assert 0 < days[0] < days[1]


def test_adding_the_index_helps(client):
    before = client.get("/api/forecast").json()
    after = client.get("/api/forecast?index=true").json()
    assert after["added"] == before["fix"]
    assert after["today_ms"] < before["today_ms"]
    assert after["likely_day"] is None or after["likely_day"] > before["likely_day"]


@pytest.mark.parametrize("bad", ["query=x;DROP TABLE orders", "months=1", "limit=0", "index=maybe"])
def test_only_listed_options_are_accepted(client, bad):
    assert client.get(f"/api/forecast?{bad}").status_code == 422


def test_page_is_complete_and_locked_down(client):
    response = client.get("/")
    assert not re.search(r"/\*CHART|<!--SOURCE", response.text)
    assert "default-src 'none'" in response.headers["content-security-policy"]
