from datetime import UTC, datetime, timedelta

from housing_watch import fetch
from housing_watch import geocode as G
from housing_watch import queries as Q
from seed import seed


def hit(layer="venue", lon=-73.9, lat=40.7):
    return {
        "features": [{"geometry": {"coordinates": [lon, lat]}, "properties": {"layer": layer, "label": "1 MAIN ST"}}]
    }


def test_place_takes_only_a_precise_result():
    assert G.place(hit()) == (40.7, -73.9, {"label": "1 MAIN ST", "layer": "venue"})
    assert G.place(hit(layer="street")) is None  # the street's middle is not where the listing is
    assert G.place({"features": []}) is None and G.place({}) is None


def test_refresh_places_listed_listings_once(pg, monkeypatch):
    seed(pg)
    sent = []
    monkeypatch.setattr(fetch, "json", lambda url, **kw: sent.append(url) or hit())
    n = G.refresh(pg)
    assert n == len(G.wanted(pg)) == len(sent) > 0
    assert G.refresh(pg) == 0  # placed: not looked up again
    placed = [x for x in Q.judged(pg) if x.lat is not None]
    assert placed and all((x.lat, x.lon) == (40.7, -73.9) for x in placed)
    assert all(x.lat is None for x in Q.judged(pg) if x.gone_since)


def test_a_miss_is_kept_and_a_failure_backs_off(pg, monkeypatch):
    seed(pg)
    monkeypatch.setattr(fetch, "json", lambda url, **kw: {"features": []})
    G.refresh(pg)
    assert G.refresh(pg) == 0 and G.table(pg) == {}  # a miss is not asked again

    def fail(url, **kw):
        raise fetch.FetchError("down")

    start = datetime.now(UTC)
    with pg.begin() as c:
        c.exec_driver_sql("DELETE FROM geocodes")
    monkeypatch.setattr(fetch, "json", fail)
    n = G.refresh(pg, now=start)
    assert n > 0 and G.refresh(pg, now=start + G.RETRY / 2) == 0  # waiting out the backoff
    monkeypatch.setattr(fetch, "json", lambda url, **kw: hit())
    assert G.refresh(pg, now=start + G.RETRY + timedelta(seconds=1)) == n  # then tried again, and placed
