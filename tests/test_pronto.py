import json
from pathlib import Path

from housing_watch.adapters import pronto
from housing_watch.adapters.pronto import Pronto, ny_records, parse_property
from housing_watch.eligibility import listing_verdict
from housing_watch.models import Band

F = Path(__file__).parent / "fixtures" / "pronto"


def load(name):
    return json.loads((F / f"{name}.json").read_text())


def prop(pid):
    return parse_property(load(pid))


def test_search_filters_pronto_ny():
    assert sorted(r["id"] for r in ny_records(load("search"))) == [4934, 7409, 10145, 12030]


def test_open_units_with_per_household_bands():
    lst = prop(7409)  # Waterside Plaza
    assert (lst.borough, lst.status, lst.kind, lst.deadline) == ("Manhattan", "open", "re-rental", "2027-08-10")
    assert lst.url == "https://prontohousingrentals.com/listings/property/7409"
    one = next(u for u in lst.units if u.unit_no == "10-18K")
    assert (one.size, one.rent, one.ami, one.available) == ("1br", 3094.0, 160, True)
    assert one.bands[0] == Band(1, 112046, 190080) and one.bands[1] == Band(2, 112046, 217120)
    two = next(u for u in lst.units if u.unit_no == "20-17A")
    assert two.size == "2br" and min(b.household for b in two.bands) == 2
    assert "waterside@prontohousing.io" in lst.notes and "registration" in lst.notes
    assert listing_verdict(lst).verdict == "eligible"


def test_open_units_plus_waitlist_tiers():
    lst = prop(4934)  # SVEN: 2 open units and a waitlist
    assert lst.borough == "Queens" and lst.status == "open"
    named = {u.unit_no: u for u in lst.units if u.unit_no}
    # Pronto stamps the 2-person 2025 cap ($168,480) on both rows: 1 person is $147,420 on that chart
    assert (named["21N"].size, named["21N"].rent, named["21N"].chart_year) == ("studio", 2189.0, 2025)
    assert named["21N"].bands == [Band(1, 77303, 147420), Band(2, 77303, 168480)]
    assert named["55L"].size == "1br"
    tiers = [(u.size, u.bands[0].income_min) for u in lst.units if u.unit_no is None]
    # waitlist tiers are sized by the named unit sharing their minimum; the 1-4 person tier stays unknown
    assert tiers == [("unknown", 117526), ("1br", 85089), ("studio", 77303)]
    v = listing_verdict(lst)  # over 2025's $147,420, within 2026's $154,440: same verdict as SANEL's copy
    assert v.verdict == "eligible" and v.units[0][2] == "eligible on 2026 limits (ad prints 2025 limits: max $147,420)"


def test_waitlist_tiers_sized_by_household_range_and_junk_rows_dropped():
    lst = prop(12030)  # Aura
    assert (lst.status, lst.kind, lst.borough) == ("waitlist", "waitlist", "Queens")
    assert len(lst.units) == 2  # two real tiers; the "$100-$150" placeholder rows are gone
    # 1-3 people is a 1BR and 2-5 a 2BR under HPD occupancy
    assert [(u.size, u.rent, u.ami, u.bands[0]) for u in lst.units] == [
        ("1br", None, 130, Band(1, 125966, 154440)),
        ("2br", None, 130, Band(2, 150035, 176410)),
    ]
    assert all(b.income_max > 1000 for u in lst.units for b in u.bands)
    assert listing_verdict(lst).verdict == "eligible"
    caesura = prop(9672)  # 1-2 people fits a studio or a 1BR: size stays unknown, but both are wanted
    assert [u.size for u in caesura.units] == ["unknown"]
    v = listing_verdict(caesura)
    assert (v.verdict, v.units[0][2]) == ("eligible", "$36,514-$154,440 for 1, studio or 1BR (from household 1–2)")


def test_waitlist_sized_by_the_one_size_its_description_names():
    house39 = prop(9678)  # "Studio apartments at 60% AMI. Income limits for household sizes 1 and 2 are shown below."
    assert [(u.size, u.ami, [b.household for b in u.bands]) for u in house39.units] == [("studio", 60, [1, 2])]
    copy = "Studio apartments at 60% AMI."
    rows = [{"household_size": h, "min_income": 50000, "max_income": 90000 + h, "ami_percentage": 60} for h in (3, 4)]
    assert [u.size for u in pronto._waitlist_tiers(rows, copy=copy)] == ["unknown"]  # 3-4 people is no studio
    two = "Studio and one-bedroom apartments."
    assert [u.size for u in pronto._waitlist_tiers(rows[:1], copy=two)] == ["unknown"]


def test_waitlist_without_units_or_description_stays_unknown():
    # 8 Court Square (2026-12-01): no units, no offerings, no description, and rows for 1-2 people only, which a
    # studio or a 1BR takes; Pronto's self-registration config names no unit either
    lst = prop(12031)
    assert (lst.title, lst.status, lst.borough) == ("8 Court Square", "waitlist", "Queens")
    assert [(u.size, u.ami, u.bands) for u in lst.units] == [
        ("unknown", 130, [Band(1, 102035, 154440), Band(2, 102035, 176410)])
    ]
    v = listing_verdict(lst)  # stored size unknown, but a studio and a 1BR are both wanted
    assert (v.verdict, v.units[0][2]) == ("eligible", "$102,035-$154,440 for 1, studio or 1BR (from household 1–2)")


def test_waitlists_ruled_out_and_no_bands():
    assert listing_verdict(prop(9678)).reason == "over income (max $71,280)"  # House39 60% AMI
    assert listing_verdict(prop(10389)).reason == "2br not wanted"  # Victoria Tower: 2-5 people
    north5 = prop(10912)
    assert north5.units == [] and listing_verdict(north5).verdict == "possible"
    assert "publishes no unit sizes, rents or income limits" in north5.notes


def test_bronx_and_outside_nyc():
    east = prop(12788)
    assert east.borough == "Bronx" and listing_verdict(east).verdict == "excluded"
    assert prop(10145) is None  # Sawyer Place, Yonkers


def test_fetch_uses_cache(monkeypatch):
    calls = []

    def fake_json(url, **kw):
        calls.append(url)
        if "search" in url:
            return load("search")
        return load(url.rstrip("/").split("/")[-1])

    monkeypatch.setattr(pronto.fetch, "json", fake_json)
    monkeypatch.setattr(Pronto, "min_listings", 1)
    a = Pronto()
    first = a.fetch().listings
    assert sorted(x.ext_id for x in first) == ["12030", "4934", "7409"]
    n = len(calls)
    second = Pronto(a.cache).fetch().listings
    assert len(calls) == n + 1  # only the search was refetched
    assert [x.key() for x in second] == [x.key() for x in first]
