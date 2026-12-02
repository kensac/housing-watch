import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from housing_watch import fetch
from housing_watch import filters as F
from housing_watch import geocode as G
from housing_watch import queries as Q
from seed import L, Session, add_listing, seed

FS = F.listing_fields()


def hit(layer="venue", lon=-73.9, lat=40.7):
    return {
        "features": [{"geometry": {"coordinates": [lon, lat]}, "properties": {"layer": layer, "label": "1 MAIN ST"}}]
    }


def test_place_takes_only_a_precise_result():
    assert G.place(hit()) == (40.7, -73.9, {"label": "1 MAIN ST", "layer": "venue"})
    assert G.place(hit(layer="street")) is None  # the street's middle is not where the listing is
    assert G.place({"features": []}) is None and G.place({}) is None


def test_refresh_places_listings_once(pg, monkeypatch):
    seed(pg)
    sent = []
    monkeypatch.setattr(fetch, "json", lambda url, **kw: sent.append(url) or hit())
    n = G.refresh(pg)
    assert n == len(G.wanted(pg)) == len(sent) > 0
    assert G.refresh(pg) == 0  # placed: not looked up again
    placed = [x for x in Q.judged(pg) if x.lat is not None]
    assert placed and all((x.lat, x.lon) == (40.7, -73.9) for x in placed)


def test_removed_listings_are_placed_after_listed_ones(pg, monkeypatch):
    with Session(pg) as s, s.begin():
        add_listing(s, L("r", "applied", "Manhattan", address="1 Gone Street"), gone=True)  # sorts first by name
        add_listing(s, L("r", "listed", "Queens", address="9 Live Street"))
        add_listing(s, L("r", "bare", None, address="2 Gone Avenue"), gone=True)  # its borough is looked up too
        add_listing(s, L("w", "yonkers", None, address="5 Main Street, Yonkers, NY", outside_nyc=True), gone=True)
    want = {"1 Gone Street, Manhattan, NY", "9 Live Street, Queens, NY", "2 Gone Avenue"}
    assert G.wanted(pg) == want  # removed listings too, but never one outside NYC
    sent = []

    def fake(url, **kw):
        sent.append(parse_qs(urlsplit(url).query)["text"][0])
        return hit()

    monkeypatch.setattr(fetch, "json", fake)
    assert G.refresh(pg, limit=1) == 1 and sent == ["9 Live Street, Queens, NY"]  # the listed one goes first
    assert G.refresh(pg) == 2 and set(sent) == want
    x = Q.judged_by_key(pg)
    assert (x["r:applied"].lat, x["r:applied"].lon) == (40.7, -73.9) and x["w:yonkers"].lat is None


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


# GeoSearch's answers (size=10) for bare addresses, saved with the properties settle() reads
GS = Path(__file__).parent / "fixtures" / "geocode"


def answer(name: str) -> dict:
    return json.loads((GS / f"{name}.json").read_text())


def test_bare_is_the_address_of_a_listing_with_no_borough():
    assert G.bare("885 Rogers Avenue", None) == "885 Rogers Avenue"
    assert G.bare(" 885  Rogers Avenue, ", None) == "885 Rogers Avenue"
    assert G.bare("885 Rogers Avenue", "Brooklyn") is None  # its origin is looked up instead
    assert G.bare("885 Rogers Avenue", None, outside_nyc=True) is None
    assert G.bare("45 Main Street, Yonkers, NY 10701", None) is None  # names the state: an origin, not bare
    assert G.bare("The Biltmore", None) is None and G.bare(None, None) is None  # no house number and street
    # Reside's titles: the street address alone is looked up
    assert G.bare("Landon | 520 West 43rd Street", None) == "520 West 43rd Street"
    assert G.bare("Logan Plaza/1425 Amsterdam", None) == "1425 Amsterdam"
    assert G.bare("New Rerental Listing – 88-36 139 Street – 2I", None) == "88-36 139 Street"
    assert G.bare("282 Grand Street Apartments ML-302", None) == "282 Grand Street"
    assert G.bare("701 Elton Avenue \x96 4B", None) == "701 Elton Avenue"
    assert G.bare("293-301 Hooper Street", None) == "293 Hooper Street"  # a range: its first building
    assert G.bare("45-57 Davis Street", None) == "45-57 Davis Street"  # Queens: one building
    assert G.bare("782 New York Ave", None) == "782 New York Ave"  # Brooklyn's avenue, not the city
    assert G.bare("151 South Franklin Street, Hempstead", None) is None  # a place we cannot read


def test_settle_takes_the_borough_every_match_agrees_on():
    assert G.settle(answer("885-rogers-avenue"), "885 Rogers Avenue") == (
        40.648589,
        -73.951823,
        {"label": "885 ROGERS AVENUE, Brooklyn, NY, USA", "layer": "venue", "borough": "Brooklyn"},
    )
    assert G.settle(answer("461-dean-street"), "461 Dean Street")[2]["borough"] == "Brooklyn"
    assert G.settle(answer("947-sheridan-ave"), "947 Sheridan Ave")[2]["borough"] == "Bronx"
    # 2 Peck Slip and 2 Coenties Slip, in Manhattan, share the number but not the street
    assert G.settle(answer("2-blue-slip"), "2 Blue Slip")[2]["borough"] == "Brooklyn"
    assert G.settle(answer("40-bruckner"), "40 Bruckner")[2]["borough"] == "Bronx"  # 40 Bruckner Boulevard


def test_settle_refuses_an_address_in_two_boroughs():
    assert G.settle(answer("1595-broadway"), "1595 Broadway") is None  # Manhattan's and Brooklyn's Broadway
    assert G.settle(answer("885-rogers-avenue"), "886 Rogers Avenue") is None  # no building at that number
    assert G.settle({"features": []}, "885 Rogers Avenue") is None


def test_a_bare_lookup_fills_in_the_borough_before_the_verdict(pg, monkeypatch):
    with Session(pg) as s, s.begin():
        add_listing(s, L("r", "rogers", None, address="885 Rogers Avenue"))
        add_listing(s, L("r", "sheridan", None, address="947 Sheridan Ave"))
        add_listing(s, L("r", "broadway", None, address="1595 Broadway"))
        add_listing(s, L("w", "yonkers", None, address="45 Main Street, Yonkers, NY 10701", outside_nyc=True))
    before = Q.judged_by_key(pg)
    assert before["r:rogers"].reason == "eligible unit(s), borough unknown"
    assert G.wanted(pg) == {"885 Rogers Avenue", "947 Sheridan Ave", "1595 Broadway"}  # not the Yonkers one
    answers = {"885 Rogers Avenue": "885-rogers-avenue", "947 Sheridan Ave": "947-sheridan-ave",
               "1595 Broadway": "1595-broadway"}  # fmt: skip
    sent = []

    def fake(url, **kw):
        q = parse_qs(urlsplit(url).query)
        sent.append(q["size"])
        return answer(answers[q["text"][0]])

    monkeypatch.setattr(fetch, "json", fake)
    assert G.refresh(pg) == 3 and sent == [[str(G.CANDIDATES)]] * 3
    x = Q.judged_by_key(pg)
    assert (x["r:rogers"].borough, x["r:rogers"].verdict) == ("Brooklyn", "eligible")
    assert (x["r:rogers"].lat, x["r:rogers"].lon) == (40.648589, -73.951823)  # on the map at once
    assert (x["r:sheridan"].borough, x["r:sheridan"].reason) == ("Bronx", "in Bronx")  # the profile excludes it
    assert x["r:broadway"].borough is None and x["r:broadway"].reason == "eligible unit(s), borough unknown"
    assert (x["w:yonkers"].verdict, x["w:yonkers"].reason, x["w:yonkers"].lat) == ("excluded", "outside NYC", None)
    # the filled-in borough is the one filters see
    page = Q.search_listings(pg, Q.ListingQuery(filters=F.from_tree({"borough": {"in": ["Brooklyn"]}}, FS)))
    assert [r.key for r in page.items] == ["r:rogers"]
    # filled in, the listing's origin is wanted next (for its commute); the bare lookup is not asked again
    assert G.wanted(pg) - {"1595 Broadway"} == {"885 Rogers Avenue, Brooklyn, NY", "947 Sheridan Ave, Bronx, NY"}
