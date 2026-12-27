import pytest

from slowguard.queries import QueryError, load, parse, variants

HEAD = "-- slowguard: today_ms=5"


def test_parameters_become_placeholders():
    query = parse(
        "q", f"{HEAD} limit_ms=9 who=posts.user_id\nSELECT 1 FROM posts WHERE user_id = :who;"
    )
    assert query.sql == "SELECT 1 FROM posts WHERE user_id = %(who)s"
    assert (query.today_ms, query.limit_ms) == (5, 9)


def test_strings_casts_and_percent_signs_are_left_alone():
    query = parse("q", f"{HEAD}\nSELECT ':no', x::int, 'it''s :no' FROM t WHERE y LIKE 'a%' -- :no")
    assert query.sql == "SELECT ':no', x::int, 'it''s :no' FROM t WHERE y LIKE 'a%%' -- :no"
    assert query.bindings == {}


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("SELECT 1", "today_ms"),
        ("-- slowguard: today_ms=fast\nSELECT 1", "numbers"),
        ("-- slowguard: today_ms=0\nSELECT 1", "above zero"),
        ("-- slowguard: today_ms\nSELECT 1", "key=value"),
        (f"{HEAD}\nSELECT :who", "who"),
        (f"{HEAD} who=posts.user_id\nSELECT 1", "who"),
    ],
)
def test_mistakes_are_explained(text, message):
    with pytest.raises(QueryError, match=message):
        parse("q", text)


def test_empty_folder_is_an_error(tmp_path):
    with pytest.raises(QueryError, match=r"no \.sql files"):
        load(tmp_path)


def test_uneven_column_checks_the_largest_customer(snapshot):
    query = parse("q", f"{HEAD} who=posts.user_id\nSELECT :who")
    assert variants(query, snapshot) == {"typical": {"who": "500"}, "largest": {"who": "7"}}


def test_even_column_is_checked_once(snapshot):
    snapshot.table("posts").columns[1].common_freqs = [0.003]
    query = parse("q", f"{HEAD} who=posts.user_id\nSELECT :who")
    assert list(variants(query, snapshot)) == ["typical"]


def test_literal_value(snapshot):
    query = parse("q", f"{HEAD} n=20\nSELECT 1 LIMIT :n")
    assert variants(query, snapshot) == {"typical": {"n": "20"}}
