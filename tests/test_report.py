import json
import re

from slowguard.forecast import Result
from slowguard.report import html, markdown
from slowguard.snapshot import Column, scrub

TAKEN = "2026-01-01T00:00:00+00:00"


def result(**changes):
    base = dict(
        query="q", variant="largest", params={"who": "7"}, today_ms=5, limit_ms=50, likely_day=31,
        earliest_day=10, latest_day=None, reason="r", fix="CREATE INDEX CONCURRENTLY ON t (a);",
        fix_lasts_days=730, points=[(0, 5, 5, 5), (730, 90, 70, 120)],
    )  # fmt: skip
    return Result(**(base | changes))


def test_markdown_names_the_date_customer_and_fix():
    text = markdown([result()], TAKEN, 90)
    assert "1 query likely too slow within 90 days" in text
    assert "1 Feb 2026" in text
    assert "who = 7" in text
    assert "11 Jan 2026 to after 2 years" in text
    assert "should last over 2 years" in text


def test_risk_is_shown_even_when_not_likely():
    text = markdown([result(likely_day=None)], TAKEN, 90)
    assert "No query is likely" in text
    assert "11 Jan 2026" in text


def test_html_cannot_be_broken_by_query_text():
    page = html([result(query="</script><script>alert(1)</script>")], TAKEN, {})
    assert page.count("</script>") == 1
    data = json.loads(re.search(r"const data = (.*);\n", page)[1])
    assert data["results"][0]["query"] == "</script><script>alert(1)</script>"


def test_personal_text_is_removed_and_labels_are_kept():
    emails = Column("email", "text", 0, 20, 5, ["a@b.com", "c@d.com"], [0.1, 0.1])
    names = Column("name", "text", 0, 20, -0.9, None, None, ["Ann", "Bob"])
    status = Column("status", "text", 0, 5, 2, ["paid", "open"], [0.9, 0.1])
    blob = Column("data", "jsonb", 0, 5, 2, ['{"ssn": 1}'], [0.9])
    for column in (emails, names, status, blob):
        scrub(column)
    assert emails.common_values == ["redacted_0000", "redacted_0001"]
    assert emails.common_freqs == [0.1, 0.1]
    assert names.histogram == ["redacted_h0000", "redacted_h0001"]
    assert status.common_values == ["paid", "open"]
    assert blob.common_values is None
