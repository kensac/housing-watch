import re
from dataclasses import asdict
from pathlib import Path

import pytest

from helpers import bands
from housing_watch import adapters, geocode
from housing_watch.adapters import PLAN, reside
from housing_watch.adapters.reside import Reside, parse_page
from housing_watch.eligibility import listing_verdict, unit_verdict
from housing_watch.fleet import runner

F = Path(__file__).parent / "fixtures" / "reside"


def page(name):
    return parse_page(f"https://residenewyork.com/property/{name}/", (F / f"{name}.html").read_text())


def test_open_studio_unit():
    lst = page("115-stanwix-st-apartment-unit-218")
    assert lst.status == "open" and lst.borough == "Brooklyn"
    (u,) = lst.units
    assert (u.size, u.unit_no, u.rent, u.ami) == ("studio", "218", 2407.89, 130)
    assert (u.bands[0].household, u.bands[0].income_min, u.bands[0].income_max) == (1, 82557, 154440)
    assert listing_verdict(lst).verdict == "eligible"


def test_unit_number_from_apt_slug():
    # '...-apt-2a' names the unit as surely as '...-unit-2a' (40 of Reside's ~2,180 slugs use apt or apartment)
    (u,) = page("1988-anthony-avenue-apt-2a").units
    assert (u.size, u.unit_no, u.rent, u.ami) == ("studio", "2A", 2798.41, 130)


def test_multi_unit_page():
    lst = page("25-01-queens-plaza-north-units-619-325-and-503")
    assert lst.borough == "Queens"
    assert [u.size for u in lst.units] == ["studio", "1br", "2br"]
    assert listing_verdict(lst).verdict == "eligible"


def test_closed_project():
    lst = page("closed")
    assert lst.status == "closed" and listing_verdict(lst).verdict == "excluded"


def test_page_without_status_label_is_unknown_not_open():
    # 24 Wilson Ave 3D (2026-10-19): no property-status term and no label; Reside's form no longer offers it
    lst = page("no-status-label")
    assert lst.status == "unknown" and [u.size for u in lst.units] == ["1br"]
    v = listing_verdict(lst)
    assert v.verdict == "excluded" and "no status" in v.reason


def test_upcoming_project():
    lst = page("1-9-putnam-avenue")
    assert lst.status == "upcoming" and lst.borough == "Brooklyn"


def test_lxml_namespace_crash_falls_back():
    # this page makes bs4's lxml builder raise ValueError in _getNsTag
    assert page("100-freedom-place-apartment-unit-4p").title.startswith("100 Freedom Place")


def test_word_pasted_table_and_continuation_rows():
    # curly quotes close the cells' attributes; the rows under the unit carry its 2- and 3-person caps
    lst = page("210-w-150-street-apartment-unit-1e")
    (u,) = lst.units
    assert (u.size, u.unit_no, u.rent, u.ami) == ("1br", "1E", 2370.74, 150)
    assert bands(u) == [(1, 86152, 170100), (2, 86152, 194400), (3, 86152, 218700)]
    # the page carries no status label, and Reside's form does not offer #1E: not marketed, so not open
    assert lst.borough == "Manhattan" and lst.status == "unknown" and listing_verdict(lst).verdict == "excluded"


def test_multi_value_cells():
    (u,) = page("2-blue-slip-apartment-unit-7n").units
    assert u.size == "studio" and bands(u) == [(1, 83492, 147420), (2, 83492, 168480)]


def test_min_and_labeled_max_columns():
    (u,) = page("dutch-house-37-05-30th-street-apartment-unit-205").units
    assert bands(u) == [(1, 104442, 147420), (2, 104442, 168480), (3, 104442, 189540)]


def test_unlabeled_max_column_starts_at_the_matching_household():
    # $136,080 is 105% of the 2-person limit; the address zip beats the page's wrong "bronx" city term
    lst = page("dunbar-apartments-246-west-150th-street-apartment-unit-1e")
    assert lst.borough == "Manhattan"
    assert [b.household for b in lst.units[0].bands] == [2, 3, 4, 5]
    assert listing_verdict(lst).verdict == "excluded"


def test_header_range_without_table():
    # $189,540 is 130% of the 2025 3-person limit, so 1 person caps at 130% of the 2025 1-person limit
    lst = page("183-03-hillside-avenue-apartments")
    (u,) = lst.units
    assert lst.status == "upcoming" and lst.borough == "Queens"
    assert (u.size, u.rent) == ("unknown", 2722) and bands(u)[0] == (1, 99738, 147420)
    assert "rent $2,722-$2,823" in lst.notes and u.chart_year == 2025
    # a building's 1-3 people is studios and 1BRs, both wanted: plainly eligible, so upcoming does not exclude it
    assert listing_verdict(lst).verdict == "eligible"
    assert unit_verdict(u)[1] == (
        "eligible on 2026 limits (ad prints 2025 limits: max $147,420), studio or 1BR (from household 1–3)"
    )


def test_header_range_with_floor_plan_sizes():
    lst = page("101-macombs-place-apartments")
    assert [u.size for u in lst.units] == ["1br", "2br"] and bands(lst.units[0])[0] == (1, 32868, 119030)


def test_rent_only_page():
    lst = page("1692-pacific-street-apartment")
    (u,) = lst.units
    assert (u.size, u.rent, u.bands) == ("unknown", 2406, []) and "only rent" in lst.notes


def test_size_from_abbreviated_copy():
    # 146 Linden Blvd 7A (2026-12-01) has no <table>: its copy reads "Unit Size Rent AMI ... 1 BDR $2,188.83 130%"
    (u,) = page("146-linden-blvd-apartment-unit-7a").units
    assert (u.size, u.rent, bands(u)[0]) == ("1br", 2188, (1, 84646, 154440))


def test_household_range_names_the_size_only_one_unit_type_takes():
    # HPD occupancy: 2-5 people is only a 2BR, whatever the page covers
    belmont = page("726-belmont-avenue-apartments")  # "2 Units Available", "2-5 people"
    assert [(u.size, u.rent) for u in belmont.units] == [("2br", 2452)]
    # 1-3 people is a 1BR on a one-unit page; across a building it can also be studios with 1BRs
    (one,) = page("88-29-138-street").units  # "1 Unit Available", "1-3 people"
    assert (one.size, one.rent, [b.household for b in one.bands]) == ("1br", 2117, [1, 2, 3])
    (many,) = page("21-27-30th-drive-apartments").units  # "1-3", no unit count, no unit in the title
    assert (many.size, many.rent) == ("unknown", 2600)


def test_a_unit_page_that_prints_only_its_rent_stays_unknown():
    # 885 Rogers Avenue 407 (2026-12-01): rent $2,590.63, no household range, income, copy or floor plan, and no
    # other Reside page of the building lists a unit at that rent
    lst = page("885-rogers-avenue-apartment-unit-407")
    (u,) = lst.units
    assert (u.size, u.rent, u.unit_no, u.bands) == ("unknown", 2590, None, []) and "only rent" in lst.notes


def test_a_building_page_takes_the_size_its_unit_page_gives_the_same_rent():
    # "1975 MADISON AVENUE APARTMENTS" (2026-12-01) prints $3300 - 4250 and 1-5 people; the building's own page
    # "1975 Madison - OM Apartment - One 1-Bedroom Unit" is the $3,300 unit
    madison, om = page("1975-madison-avenue-apartments"), page("1975-madison-om-apartment-one-1-bedroom-unit")
    assert [(u.size, u.rent) for u in madison.units] == [("unknown", 3300)]
    assert reside.building(madison.title) == reside.building(om.title) == "1975 madison"
    plaza, units = (
        page("25-01-queens-plaza-north-units-still-available"),
        page("25-01-queens-plaza-north-units-619-325-and-503"),
    )
    sized = reside.sized_units([asdict(x) for x in (madison, om, plaza, units)])
    got = reside.with_siblings(madison, sized)
    assert [(u.size, u.rent) for u in got.units] == [("1br", 3300)] and "1br at $3,300 per Reside's page" in got.notes
    assert unit_verdict(got.units[0])[0] == "eligible"
    assert [(u.size, u.rent) for u in reside.with_siblings(plaza, sized).units] == [("studio", 3299)]
    assert reside.with_siblings(om, sized) is om  # its size is its own
    # two pages that disagree at the rent settle nothing
    sized["1975 madison"].append((3300.0, "studio", "other-page"))
    assert reside.with_siblings(madison, sized) is madison


def test_placeholder_page_says_so():
    lst = page("2512-newkirk-ave-unit-4b")
    assert lst.units == [] and "publishes no unit sizes, rent or income" in lst.notes
    assert lst.status == "unknown" and "no status" in listing_verdict(lst).reason


def test_bronx_by_address_zip_over_wrong_city_term():
    lst = page("781-elsemere-place-ml-6a")
    assert lst.borough == "Bronx" and listing_verdict(lst).verdict == "excluded"


def test_status_from_article_terms():
    # no visible label; the property-status-closed-project term on the <article> decides
    assert page("379-harman-street-apartment-unit-4h").status == "closed"


FIX = sorted(p.stem for p in F.glob("*.html"))
SITEMAPS = [f"https://residenewyork.com/property-sitemap{i}.xml" for i in (1, 2)]


def test_sitemap_index_lists_every_property_sitemap():
    sms = reside.property_sitemaps((F / "sitemap_index.xml").read_text())
    assert len(sms) >= 12 and all(re.fullmatch(r"https://residenewyork\.com/property-sitemap\d+\.xml", u) for u in sms)


def test_sitemap_entries_once_each(monkeypatch):
    xml = (F / "property-sitemap1.xml").read_text()
    index = "".join(f"<loc>{u}</loc>" for u in SITEMAPS)
    monkeypatch.setattr(reside.fetch, "html", lambda u, **kw: index if u == reside.INDEX else xml)
    assert len(reside.sitemap_entries()) == 3  # both sitemaps list the same three pages


def test_sitemap_entries_skip_the_listings_archive():
    entries = reside.property_entries((F / "property-sitemap1.xml").read_text())
    assert len(entries) == 3 and all("/property/" in u and lm.startswith("20") for u, lm in entries)


@pytest.fixture
def site(monkeypatch):
    """A fake Reside of 40 pages (the fixtures, repeated) over two sitemaps: (url -> lastmod, fetched urls)."""
    pages = {f"https://residenewyork.com/property/p{i}-{FIX[i % len(FIX)]}/": "2026-10-01" for i in range(40)}
    calls: list[str] = []

    def html(u, **kw):
        if u == reside.INDEX:
            return "".join(f"<sitemap><loc>{x}</loc></sitemap>" for x in SITEMAPS)
        if u in SITEMAPS:
            items = list(pages.items())[::2] if u == SITEMAPS[0] else list(pages.items())[1::2]
            return "".join(f"<url><loc>{x}</loc><lastmod>{lm}</lastmod></url>" for x, lm in items)
        calls.append(u)
        return (F / f"{u.rstrip('/').rsplit('/', 1)[-1].split('-', 1)[1]}.html").read_text()

    monkeypatch.setattr(reside.fetch, "html", html)

    def no_form():
        raise reside.fetch.FetchError("form not available in tests")

    monkeypatch.setattr(reside, "read_form", no_form)  # statuses from the page labels unless a test sets a form
    monkeypatch.setattr(Reside, "min_listings", 1)
    monkeypatch.setattr(adapters, "CHUNK_LEAST", 5)
    return pages, calls


def test_cold_run_spreads_every_page_over_parallel_chunks(site):
    pages, _ = site
    a = Reside()
    assert a.chunks() == ["1/4", "2/4", "3/4", "4/4"]
    plan = a.cache[PLAN]
    assert [len(p["fetch"]) for p in plan.values()] == [10, 10, 10, 10]
    assert sorted(u for p in plan.values() for u, _ in p["fetch"]) == sorted(pages)


def test_a_run_sizes_building_pages_from_their_unit_pages(site):
    res = Reside().fetch()
    madison = {x.ext_id.split("-", 1)[1]: x for x in res.listings if "1975-madison" in x.ext_id}
    assert [u.size for u in madison["1975-madison-avenue-apartments"].units] == ["1br"]
    assert [u.size for u in madison["1975-madison-om-apartment-one-1-bedroom-unit"].units] == ["1br"]


def test_warm_run_fetches_only_changed_pages_and_keeps_the_rest(site):
    pages, calls = site
    a = Reside()
    assert len(a.fetch().listings) == 40 and len(calls) == 40
    calls.clear()
    b = Reside(dict(a.cache))
    assert b.chunks() == ["1/1"] and b.cache[PLAN]["1/1"]["fetch"] == []  # nothing changed: cached listings only
    assert len(b.fetch_chunk("1/1").listings) == 40 and calls == []
    moved, gone = list(pages)[:2], list(pages)[-1]
    for u in moved:
        pages[u] = "2026-10-02"
    del pages[gone]
    c = Reside(dict(a.cache))
    assert c.chunks() == ["1/1"]  # 2 pages are below CHUNK_LEAST: one chunk
    res = c.fetch_chunk("1/1")
    assert sorted(calls) == sorted(moved) and gone not in c.cache  # gone from the sitemap: dropped
    assert len(res.listings) == 39 and gone.rstrip("/").rsplit("/", 1)[-1] not in {x.ext_id for x in res.listings}


def test_parser_bump_and_old_layout(site, monkeypatch):
    pages, calls = site
    a = Reside()
    a.fetch()
    calls.clear()
    old = {"pages": {u: a.cache[u] for u in pages}}  # the layout before chunking: one key for every page
    b = Reside(old)
    assert b.chunks() == ["1/1"] and "pages" not in b.cache and len(b.fetch_chunk("1/1").listings) == 40
    assert calls == []
    monkeypatch.setattr(reside, "PARSER", reside.PARSER + 1)
    assert len(Reside(dict(a.cache)).chunks()) == 4  # every page re-parsed


def test_chunks_merged_from_separate_workers_match_one_process(site):
    pages, _ = site
    serial = Reside()
    want = serial.fetch()
    res, cache = runner.fetch_all(Reside())  # each chunk on its own copy of the cache, then merge_cache()
    assert sorted(x.ext_id for x in res.listings) == sorted(x.ext_id for x in want.listings)
    assert {k: v for k, v in cache.items() if k != PLAN} == {k: v for k, v in serial.cache.items() if k != PLAN}
    assert set(cache) - {PLAN, reside.SITEMAPS} == set(pages)


def test_a_failed_page_keeps_its_last_copy_and_is_retried(site, monkeypatch):
    pages, calls = site
    a = Reside()
    a.fetch()
    flaky, new = list(pages)[0], "https://residenewyork.com/property/p99-" + FIX[0] + "/"
    pages[flaky], pages[new] = "2026-10-02", "2026-10-02"
    ok = reside.fetch.html

    def html(u, **kw):
        if u in (flaky, new):
            raise reside.fetch.FetchError(f"GET {u}: The read operation timed out")
        return ok(u, **kw)

    monkeypatch.setattr(reside.fetch, "html", html)
    b = Reside(dict(a.cache))
    res = b.fetch_chunk(b.chunks()[0])
    assert len(res.listings) == 40  # the flaky page's old listing kept, the new one not yet
    assert b.cache[flaky]["lastmod"] == "2026-10-01" and new not in b.cache  # both fetched again next run
    monkeypatch.setattr(reside, "MAX_FAILED", 1)
    c = Reside(dict(a.cache))
    with pytest.raises(RuntimeError, match="2 Reside pages failed"):
        c.fetch_chunk(c.chunks()[0])


def test_a_sitemap_that_times_out_is_read_from_its_last_good_copy(site, monkeypatch):
    pages, calls = site
    a = Reside()
    a.fetch()
    moved = list(pages)[0]  # listed in SITEMAPS[0], the one that stalls
    pages[moved] = "2026-10-02"
    ok, empty = reside.fetch.html, [f"https://residenewyork.com/property-sitemap{i}.xml" for i in (3, 4)]

    def html(u, **kw):
        if u == SITEMAPS[0]:
            raise reside.fetch.FetchError(f"GET {u}: The read operation timed out")
        return "" if u in empty else ok(u, **kw)

    monkeypatch.setattr(reside.fetch, "html", html)
    monkeypatch.setattr(reside, "property_sitemaps", lambda index: SITEMAPS + empty)  # 4 sitemaps: one may be stale
    calls.clear()
    b = Reside(dict(a.cache))
    assert b.chunks() == ["1/1"] and b.cache[PLAN]["1/1"]["fetch"] == []  # its old lastmod: fetched next run
    assert len(b.fetch_chunk("1/1").listings) == 40 and calls == []
    assert b.cache[reside.SITEMAPS] == a.cache[reside.SITEMAPS] | {u: [] for u in empty}


def test_a_sitemap_never_read_or_too_many_stale_fail_the_run(site, monkeypatch):
    ok = reside.fetch.html

    def html(u, **kw):
        if u == SITEMAPS[0]:
            raise reside.fetch.FetchError(f"GET {u}: The read operation timed out")
        return ok(u, **kw)

    a = Reside()
    a.fetch()
    monkeypatch.setattr(reside.fetch, "html", html)
    with pytest.raises(reside.fetch.FetchError, match="timed out"):
        Reside().chunks()  # no last good read to fall back on
    with pytest.raises(reside.fetch.FetchError, match="timed out"):
        Reside(dict(a.cache)).chunks()  # 1 of 2 sitemaps is more than a quarter


def test_a_deleted_page_the_sitemap_still_lists_is_dropped_not_failed(site, monkeypatch):
    pages, calls = site
    a = Reside()
    a.fetch()
    dead = list(pages)[:3]
    for u in dead:
        pages[u] = "2026-10-02"
    ok = reside.fetch.html

    def html(u, **kw):
        if u in dead:
            raise reside.fetch.NotFound(f"GET {u}: 404 Not Found")
        return ok(u, **kw)

    monkeypatch.setattr(reside.fetch, "html", html)
    monkeypatch.setattr(reside, "MAX_FAILED", 0)  # a 404 is not a failure, so none of the allowance is used
    b = Reside(dict(a.cache))
    res = b.fetch_chunk(b.chunks()[0])
    ids = {x.ext_id for x in res.listings}
    assert len(res.listings) == 37 and not ids & {u.rstrip("/").rsplit("/", 1)[-1] for u in dead}
    calls.clear()
    c = Reside(dict(b.cache))
    assert c.cache[dead[0]]["listing"] is None
    assert c.chunks() == ["1/1"] and c.cache[PLAN]["1/1"]["fetch"] == []  # not asked again until lastmod moves
    assert len(c.fetch_chunk("1/1").listings) == 37 and calls == []


FORM_UNITS = (F / "form_units.txt").read_text().splitlines()  # Reside's form picker on 2026-10-19, 23:40 ET


def test_form_option_labels():
    assert reside.form_option("2 Blue Slip - Apt 9D - $2589.74 -") == ({"2 blue slip"}, {"9D"}, 2589.74)
    assert reside.form_option("2180 Walton Avenue - Apt. 10D - Apt 10B - $3128 -")[1] == {"10D", "10B"}
    assert reside.form_option("36-10 31st Street - Unit 3A - Apt 3A - $3308.31 -")[:2] == ({"36-10 31 st"}, {"3A"})
    assert reside.form_option("3317 Parkside PL Apt 3B - Apt 3B - $1857.63 -")[:2] == ({"3317 parkside pl"}, {"3B"})
    assert reside.form_option("647 Sheffield Ave- Apt. 1A - Apt 1A - $2800.41 -")[:2] == ({"647 sheffield ave"}, {"1A"})
    assert reside.form_option("2061Crotona - Apt 4B - $3787.95 -")[:2] == ({"2061 crotona"}, {"4B"})
    assert reside.form_option("1281 Hoe Ave - Apt 7E - $1601.25 - Senior Preferece 60+")[2] == 1601.25
    assert all(reside.form_option(x)[0] and reside.form_option(x)[1] for x in FORM_UNITS), "every label parses"


def test_the_form_decides_open():
    options = [reside.form_option(x) for x in FORM_UNITS]
    offered = reside.with_form(page("115-stanwix-st-apartment-unit-218"), options)  # in the form
    assert offered.status == "open" and listing_verdict(offered).verdict == "eligible"
    gone = reside.with_form(page("210-w-150-street-apartment-unit-1e"), options)  # not in the form
    assert gone.status == "closed" and "does not offer" in gone.notes
    up = page("1-9-putnam-avenue")
    assert reside.with_form(up, options).status == "upcoming"  # upcoming projects are never in the form


def test_a_chunked_run_applies_the_form(site, monkeypatch):
    pages, _ = site
    monkeypatch.setattr(reside, "read_form", lambda: FORM_UNITS)
    a = Reside()
    res = a.fetch()
    by = {x.ext_id: x for x in res.listings}
    assert reside.FORM in a.cache and a.cache[reside.FORM]["units"] == FORM_UNITS
    stanwix = [x for k, x in by.items() if k.endswith("115-stanwix-st-apartment-unit-218")]
    assert stanwix and all(x.status == "open" for x in stanwix)
    w150 = [x for k, x in by.items() if k.endswith("210-w-150-street-apartment-unit-1e")]
    assert w150 and all(x.status == "closed" for x in w150)
    b = Reside(dict(a.cache))  # a warm run keeps judging cached listings against the form
    monkeypatch.setattr(reside, "read_form", lambda: [x for x in FORM_UNITS if "Stanwix" not in x])
    again = {x.ext_id: x for x in b.fetch().listings}
    assert all(x.status == "closed" for k, x in again.items() if k.endswith("115-stanwix-st-apartment-unit-218"))


def test_a_stale_form_is_not_used(site, monkeypatch):
    a = Reside()
    a.cache[reside.FORM] = {"at": 0, "units": FORM_UNITS}  # 1970: far older than FORM_MAX_AGE
    assert a._form_options() is None


def test_multi_unit_page_takes_the_units_the_form_dropped():
    # "Units 619, 325, and 503": the form (2026-10-22) offers 325 ($3,299, the studio) and 503 ($4,316, the 2BR)
    lst = page("25-01-queens-plaza-north-units-619-325-and-503")
    assert lst.address == "25-01 Queens Plaza North" and reside.parse.units(lst.title) == {"619", "325", "503"}
    labels = [f"25-01 Queens Plaza North - Apt {n} - ${r} -" for n, r in (("325", 3299), ("503", 4316), ("905", 3653))]
    got = reside.with_form(lst, [reside.form_option(x) for x in labels])
    assert got.status == "open" and [u.available for u in got.units] == [None, False, None]
    assert "no longer offers the 1br unit(s)" in got.notes
    v = listing_verdict(got)
    assert v.verdict == "eligible" and [r for _, _, r in v.units][1] == "unit marked rented/closed"
    labels[0] = "25-01 Queens Plaza North - Apt 325 - $3310 -"  # a rent the page does not print: no pairing
    got = reside.with_form(lst, [reside.form_option(x) for x in labels])
    assert got.status == "open" and all(u.available is None for u in got.units)


def test_size_labels_match_a_page_without_unit_numbers_by_rent():
    # the form names 28-08 38th Avenue's units "Apt 1 BR" / "Apt 2 BR"; the page names none, so rents pair them
    lst = page("28-08-38th-avenue-apartment-om")
    assert [(u.size, u.rent, u.unit_no) for u in lst.units] == [
        ("studio", 3423, None),
        ("1br", 3661, None),
        ("2br", 4376, None),
    ]
    options = [reside.form_option(x) for x in FORM_UNITS]  # 2026-10-19: also "Apt 2F - $3423", the studio
    assert all(u.available is None for u in reside.with_form(lst, options).units)
    options = [o for o in options if o[2] != 3423]  # 2026-10-22: the studio is gone
    got = reside.with_form(lst, options)
    assert got.status == "open" and [u.available for u in got.units] == [False, None, None]
    assert listing_verdict(got).verdict == "eligible"


def test_rent_alone_never_matches_a_page_that_names_its_unit():
    lst = page("2-blue-slip-apartment-unit-7n")
    (u,) = lst.units
    assert reside.with_form(lst, [reside.form_option(f"2 Blue Slip - Apt 9D - ${u.rent} -")]).status == "closed"


def test_page_without_city_leaves_the_borough_to_geocode():
    # no property-city term, zip or borough name anywhere on the page: geocode.py's bare-address lookup decides
    lst = page("885-rogers-avenue-apartment-unit-407")
    assert (lst.address, lst.borough) == ("885 Rogers Avenue", None)
    assert geocode.bare(lst.address, lst.borough, lst.outside_nyc) == "885 Rogers Avenue"


# 1975 Madison (2026-12-01): the form lists "1975 Madison Ave" units 309 ($3,300, a 1BR) and 704 and 706 ($3,995,
# 2BRs); the unit pages' titles say only "1975 Madison – OM Apartment – ..."
MADISON = [f"1975 Madison Ave - Apt {n} - ${r} -" for n, r in (("309", 3300), ("704", 3995), ("706", 3995))]
MADISON_PAGES = [
    "1975-madison-avenue-apartments",
    "1975-madison-om-apartment-one-1-bedroom-unit",
    "1975-madison-om-apartment-one-1-bedroom-unit-2",
    "1975-madison-om-apartment-two-2-bedroom-units-704-706",
]


def test_a_title_without_its_street_suffix_matches_the_form():
    options = [reside.form_option(x) for x in MADISON]
    for name in MADISON_PAGES:
        got = reside.with_form(page(name), options)
        assert got.status == "open", name
    two = reside.with_form(page("1975-madison-om-apartment-two-2-bedroom-units-704-706"), options)
    assert [(u.size, u.rent, u.available) for u in two.units] == [("2br", 3995, None), ("2br", 4230, None)]


def test_wordpress_duplicate_suffix_is_not_a_unit_number():
    # "...-one-1-bedroom-unit-2" is the second page titled "One 1-Bedroom Unit", not unit 2
    (u,) = page("1975-madison-om-apartment-one-1-bedroom-unit-2").units
    assert (u.unit_no, u.size, u.rent) == (None, "1br", 3300)


def test_another_street_or_suffix_does_not_match():
    avenue = page("1975-madison-avenue-apartments")  # "1975 MADISON AVENUE": a suffix of its own
    assert reside.with_form(avenue, [reside.form_option("1975 Madison St - Apt 309 - $3300 -")]).status == "upcoming"
    om = page("1975-madison-om-apartment-one-1-bedroom-unit")  # no suffix: another house number still differs
    assert reside.with_form(om, [reside.form_option("1977 Madison Ave - Apt 309 - $3300 -")]).status == "closed"
    assert reside.parse.same_street({"180 w 166 st"}, {"180 w 166"})  # the form's "180 W 166"
    assert reside.parse.same_street({"2061 crotona ave"}, {"2061 crotona"})  # and its "2061Crotona"
    assert not reside.parse.same_street({"217 9 st"}, {"217 9 ave"})
    assert not reside.parse.same_street({"984 madison st"}, {"1975 madison ave"})


def test_dashes_in_a_title_end_its_address():
    assert reside._keys("1975 Madison – OM") == {"1975 madison"}
    assert reside._keys("366 East 184th Street – ML 3A") == {"366 e 184 st"}
    assert reside._keys("346 Rutland Road – ML 3A") == {"346 rutland rd"}
    assert "1601 dekalb" in reside._keys("1601 DeKalb – 3 Bedrooms, Brooklyn")
