from datetime import timedelta
from unittest import mock

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from housing_watch.models import Band, Unit
from housing_watch.notify import push
from housing_watch.orm import EventRow
from seed import NOW, L, add_listing, event

ONE = Unit("1br", 2700.0, 130, "7D", [Band(1, 82557, 154440)])
STUDIO = Unit("studio", 2400.0, 130, "4B", [Band(1, 82557, 154440)])


@pytest.fixture
def ntfy(monkeypatch):
    monkeypatch.setenv("HW_NTFY_URL", "https://ntfy.example/topic")
    monkeypatch.setenv("HW_NTFY_BOROUGHS", "Manhattan")
    monkeypatch.setenv("HW_NTFY_SIZES", "1br")
    with mock.patch("httpx.Client") as m:
        yield m.return_value.__enter__.return_value.post


def unpushed(eng) -> int:
    with Session(eng) as s:
        return s.scalar(select(func.count()).where(EventRow.pushed.is_(None))) or 0


def test_pushes_a_new_manhattan_1br_once(pg, ntfy):
    with Session(pg) as s, s.begin():
        add_listing(s, L("a", "1", "Manhattan", units=[ONE, STUDIO], deadline="2026-12-30"))
        add_listing(s, L("a", "2", "Brooklyn", units=[ONE]))  # wrong borough
        add_listing(s, L("a", "3", "Manhattan", units=[STUDIO]))  # wrong size
        add_listing(s, L("a", "4", "Manhattan", status="waitlist", units=[ONE]))  # not open
        add_listing(s, L("a", "5", "Manhattan", units=[Unit("1br", 4000, 165, bands=[Band(1, 1, 100000)])]))  # over
        add_listing(s, L("b", "1", "Manhattan", units=[ONE]))
        for k in ("a:1", "a:2", "a:3", "a:4", "a:5"):
            event(s, k, "new")
        event(s, "b:1", "new", detail={"baseline": True})  # a first run is not news
    assert push.send(pg) == "1 pushed"
    body = ntfy.call_args.kwargs["json"]
    assert ntfy.call_args.args == ("https://ntfy.example",) and body["topic"] == "topic"
    assert body["title"] == "New: a 1" and body["click"] == "https://a.example/1"
    assert body["message"].startswith("1BR #7D $2,700 130% AMI\nManhattan") and "Deadline 2026-12-30" in body["message"]
    assert unpushed(pg) == 0
    assert push.send(pg) == "0 pushed" and ntfy.call_count == 1


def test_changed_pushes_only_an_added_unit(pg, ntfy):
    brief = ["1br", "7D", 2700.0, 130, None, None, []]
    with Session(pg) as s, s.begin():
        add_listing(s, L("a", "1", "Manhattan", units=[ONE]))
        add_listing(s, L("a", "2", "Manhattan", units=[ONE, Unit("1br", 2800.0, 130, "9A", ONE.bands)]))
        event(s, "a:1", "changed", detail={"before": {"units": [brief]}, "after": {}})  # rent only, say
        event(s, "a:2", "changed", detail={"before": {"units": [brief]}, "after": {}})
    assert push.send(pg) == "1 pushed"
    assert ntfy.call_args.kwargs["json"]["message"].startswith("1BR #9A $2,800")


def test_read_events_and_no_url_push_nothing(pg, ntfy, monkeypatch):
    with Session(pg) as s, s.begin():
        add_listing(s, L("a", "1", "Manhattan", units=[ONE]))
        event(s, "a:1", "new", notified=NOW, age=timedelta(days=2))  # history before this shipped
    assert push.send(pg) == "0 pushed"
    monkeypatch.delenv("HW_NTFY_URL")
    assert push.send(pg) == "ntfy off"
    ntfy.assert_not_called()


def test_a_failed_post_marks_nothing(pg, ntfy):
    with Session(pg) as s, s.begin():
        add_listing(s, L("a", "1", "Manhattan", units=[ONE]))
        event(s, "a:1", "new")
    ntfy.return_value.raise_for_status.side_effect = RuntimeError("down")
    with pytest.raises(RuntimeError):
        push.send(pg)
    assert unpushed(pg) == 1
