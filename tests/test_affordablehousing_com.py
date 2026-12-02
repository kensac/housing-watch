from pathlib import Path

import pytest

from housing_watch.adapters import affordablehousing_com as ah
from housing_watch.eligibility import Profile, listing_verdict, unit_verdict

F = Path(__file__).parent / "fixtures" / "affordablehousing_com"
COUNTIES = ("kings-county-ny", "queens-county-ny", "bronx-county-ny")
NO_BRONX = Profile(household=1, income=150000, sizes=frozenset({"studio", "1br"}), excluded_boroughs=frozenset())


def cards():
    out = {}
    for county in COUNTIES:
        _, cs = ah.parse_search((F / f"{county}.html").read_text())
        out.update({c["id"]: c for c in cs})
    return out


def detail(cid):
    return ah.parse_detail(cards()[cid], (F / f"{cid}.html").read_text())


def test_search_page_cards():
    total, cs = ah.parse_search((F / "kings-county-ny.html").read_text())
    assert total == 24 and len(cs) == 24
    c = next(c for c in cs if c["id"] == "800990")
    assert c["url"] == "https://www.affordablehousing.com/brooklyn-ny/280-e-21st-st-800990/"
    assert (c["price"], c["avail"], c["address"]) == (
        "$1,835",
        "Available Now",
        "280 E 21st St, 6F, Brooklyn, NY 11226",
    )
    sea = next(c for c in cs if c["id"] == "980978")
    assert sea["price"] == "$1,714 - $2,867" and sea["comment"].startswith("Sea Park Affordable Housing")


def test_unfiltered_page_is_refused():
    with pytest.raises(RuntimeError, match="filter not applied"):
        ah.parse_search('<h1 id="MainContentPlaceHolder_lblHeading">Rental Properties in Kings County, NY</h1>')


def test_building_with_per_household_caps():
    lst = detail("980978")
    assert lst.title == "Sea Park (2930 W 30th St, Brooklyn, NY 11224)" and lst.borough == "Brooklyn"
    assert [(u.size, u.rent, u.ami) for u in lst.units] == [
        ("1br", 1714.0, 60),
        ("2br", 2045.0, 60),
        ("3br", 2351.0, 60),
        ("4br", 2610.0, 60),
        ("5br", 2867.0, 60),
    ]
    assert [(b.household, b.income_min, b.income_max) for b in lst.units[0].bands] == [
        (1, None, 68040),
        (2, None, 77760),
        (3, None, 87480),
    ]
    v = listing_verdict(lst)
    assert v.verdict == "excluded" and v.units[0][2] == "over income (max $68,040)"


def test_single_unit_ami_range():
    lst = detail("1084028")
    assert lst.borough == "Bronx" and lst.status == "open" and not lst.senior_only
    (u,) = lst.units
    assert (u.size, u.rent, u.ami, u.unit_no) == ("studio", 786.0, 130, "12E")
    # "130% AMI Income Min-Max: $26,944.80 - $176,410": the top is a 2-person cap; 1 person gets 130% of AMI100[1]
    assert [(b.household, b.income_min, b.income_max) for b in u.bands] == [(1, 26944, 154440)]
    assert listing_verdict(lst).verdict == "excluded"  # Bronx
    assert listing_verdict(lst, NO_BRONX).verdict == "eligible"


def test_range_without_ami_bounds_one_person():
    (u,) = detail("1013542").units
    assert (u.size, u.rent, u.ami) == ("1br", 1822.0, None)
    assert [(b.household, b.income_min, b.income_max) for b in u.bands] == [(1, 62454, 114525)]
    assert unit_verdict(u, NO_BRONX) == ("excluded", "over income (max $114,525)")


def test_age_flag_alone_is_not_senior():
    # Same owner, same rent-stabilized building: 6F has the Age Restrictions toggle on, 5F off, and neither names an
    # age limit. The toggle alone does not make a listing senior only; it is noted instead.
    six, five = detail("800990"), detail("800992")
    assert (six.units[0].rent, six.units[0].unit_no, five.units[0].rent, five.units[0].unit_no) == (
        1835.0,
        "6F",
        2227.0,
        "5F",
    )
    assert not six.senior_only and not five.senior_only
    assert listing_verdict(six).reason == listing_verdict(five).reason == "no income table"
    assert "The Age Restrictions flag is set, but the listing names no age limit." in six.notes
    assert "Age Restrictions" not in five.notes


def test_senior_text_is_senior():
    card = {k: "" for k in ("id", "url", "price", "avail", "details", "address", "comment")}
    card |= {"id": "1", "address": "2550 Webb Ave, Bronx, NY 10468", "details": "Studio", "price": "$2,167"}
    html = (F / "800990.html").read_text().replace("Parment Rent Restricted", "Independent Senior Housing")
    lst = ah.parse_detail(card, html)
    assert lst.senior_only and "Age Restrictions" not in lst.notes


def test_size_first_household_caps():
    # "1 person income limit $35,700 2 person $40,800 3 person $45,900": read forwards this pairs $35,700 with 2
    lst = detail("1092982")
    assert lst.borough == "Queens" and lst.title == "SACL Farmers LLC (11835 Farmers Blvd, Saint Albans, NY 11412)"
    (u,) = lst.units
    assert (u.size, u.rent, u.ami) == ("1br", 1459.0, None)
    assert [(b.household, b.income_min, b.income_max) for b in u.bands] == [
        (1, None, 35700),
        (2, None, 40800),
        (3, None, 45900),
    ]
    assert unit_verdict(u, NO_BRONX) == ("excluded", "over income (max $35,700)")


@pytest.mark.parametrize("cid", ["1116646", "1116661"])
def test_nycha_voucher_required_is_voucher_only(cid):
    # "Applicants must have a valid NYCHA voucher" (and on 1116646 "NYCHA Residents Only")
    lst = detail(cid)
    assert [(u.size, u.rent, u.set_aside) for u in lst.units] == [("1br", 2734.0, "voucher only")]
    assert listing_verdict(lst).reason == "set aside (voucher only)"


def test_spring_creek_publishes_no_income_data():
    # Spring Creek Towers' listings carry an empty description and no models' text: nothing to derive limits from
    lst = detail("1062025")
    assert lst.status == "open" and lst.address == "1201 Pennsylvania Ave, 12F, Brooklyn, NY 11239"
    assert [(u.size, u.rent, u.ami, u.unit_no, u.bands) for u in lst.units] == [("1br", 3150.0, None, "12F", [])]
    assert lst.notes == "The listing publishes no income limits or AMI."
    assert listing_verdict(lst).reason == "no income table"


def test_disability_set_aside():
    (u,) = detail("1074392").units
    assert (u.size, u.set_aside) == ("2br", "disability")


def test_studio_without_income_data_is_possible():
    lst = detail("709906")
    (u,) = lst.units
    assert (u.size, u.rent, u.unit_no, u.bands) == ("studio", 2624.0, "902-217", [])
    assert listing_verdict(lst).verdict == "possible"
    assert lst.notes.endswith("The listing publishes no income limits or AMI.")
    assert "no income limits" not in detail("980978").notes


def test_waiting_list_takes_rent_from_card():
    lst = detail("1051684")
    assert lst.status == "waitlist" and lst.kind == "waitlist"
    assert [(u.size, u.rent, u.unit_no) for u in lst.units] == [("1br", 3150.0, "17F")]
    assert listing_verdict(lst).verdict == "possible"


def test_fetch_paginates_caches_and_drops_unrestricted(monkeypatch):
    calls = []

    def fake_html(url, **kw):
        calls.append(url)
        for county in COUNTIES:
            if url == f"{ah.BASE}/{county}/income-restricted/":
                return (F / f"{county}.html").read_text()
        if "/income-restricted/" in url:
            return '<h1 id="MainContentPlaceHolder_lblHeading">Income Restricted Rental Properties</h1>0 Rentals'
        cid = url.rstrip("/").rsplit("-", 1)[-1]
        p = F / f"{cid}.html"
        return (
            p.read_text() if p.exists() else "<script>propertyDetailsModel.domain.isIncomeRestricted(false);</script>"
        )

    monkeypatch.setattr(ah.fetch, "html", fake_html)
    a = ah.AffordableHousingCom()
    res = a.fetch()
    got = {lst.ext_id for lst in res.listings}
    assert got == {
        "980978",
        "1084028",
        "800990",
        "800992",
        "1013542",
        "1074392",
        "709906",
        "1051684",
        "1062025",
        "1092982",
        "1116646",
        "1116661",
    }
    assert len(a.cache["detail"]) == 36  # every card cached, unrestricted ones as None
    first = len(calls)
    assert first == 5 + 36

    calls.clear()
    again = ah.AffordableHousingCom(a.cache).fetch()
    assert len(calls) == 5  # search pages only: details come from the cache
    assert {lst.ext_id for lst in again.listings} == got
    sea = next(x for x in again.listings if x.ext_id == "980978")
    assert sea.units[0].bands[0].income_max == 68040


def _site(calls, refuse=()):
    def fake_html(url, **kw):
        calls.append(url)
        for county in COUNTIES:
            if url == f"{ah.BASE}/{county}/income-restricted/":
                return (F / f"{county}.html").read_text()
        if "/income-restricted/" in url:
            return '<h1 id="MainContentPlaceHolder_lblHeading">Income Restricted Rental Properties</h1>0 Rentals'
        cid = url.rstrip("/").rsplit("-", 1)[-1]
        if cid in refuse or "*" in refuse:
            raise ah.fetch.Blocked(f"GET {url}: Client error '403 Forbidden'")
        p = F / f"{cid}.html"
        return (
            p.read_text() if p.exists() else "<script>propertyDetailsModel.domain.isIncomeRestricted(false);</script>"
        )

    return fake_html


def _aged(cache, days):
    for hit in cache["detail"].values():
        hit["fetched"] = (ah.datetime.now(ah.UTC) - ah.timedelta(days=days)).isoformat()


def test_refreshes_are_spread_over_runs(monkeypatch):
    calls = []
    monkeypatch.setattr(ah.fetch, "html", _site(calls))
    a = ah.AffordableHousingCom()
    got = {lst.ext_id for lst in a.fetch().listings}
    _aged(a.cache, 11)  # past MAX_AGE plus any spread: every copy is due
    calls.clear()
    again = ah.AffordableHousingCom(a.cache).fetch()
    assert len(calls) == 5 + ah.REFRESH_PER_RUN  # no burst of 30 detail pages
    assert {lst.ext_id for lst in again.listings} == got


def test_a_refused_refresh_serves_the_cache(monkeypatch):
    calls = []
    monkeypatch.setattr(ah.fetch, "html", _site(calls))
    a = ah.AffordableHousingCom()
    got = {lst.ext_id for lst in a.fetch().listings}
    _aged(a.cache, 11)
    calls.clear()
    monkeypatch.setattr(ah.fetch, "html", _site(calls, refuse={"*"}))
    again = ah.AffordableHousingCom(a.cache).fetch()
    assert len(calls) == 5 + 1  # stops refreshing at the first refusal
    assert {lst.ext_id for lst in again.listings} == got

    _aged(a.cache, 30)  # past STALE_LIMIT: too old to serve, so the refusal fails the run
    with pytest.raises(ah.fetch.Blocked):
        ah.AffordableHousingCom(a.cache).fetch()


def test_a_refused_new_listing_fails_the_run(monkeypatch):
    monkeypatch.setattr(ah.fetch, "html", _site([], refuse={"980978"}))
    with pytest.raises(ah.fetch.Blocked):
        ah.AffordableHousingCom().fetch()
