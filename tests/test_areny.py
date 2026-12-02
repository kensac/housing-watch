from pathlib import Path

import pytest

from housing_watch.adapters import areny
from housing_watch.adapters.areny import ARENY, parse_rentals, rentals_url
from housing_watch.eligibility import listing_verdict

FIX = Path(__file__).parent / "fixtures" / "areny"
MARKETING = (FIX / "affordable-housing-marketing.html").read_text()
RENTALS = (FIX / "affordable-rentals.html").read_text()
RENTALS_URL = "https://www.aboutrealestateny.com/affordable-rentals"
NONE = (
    "We currently have no open vacancies. Complete our Housing Interest Form to receive information about future "
    "opportunities."
)
# The page has never listed a vacancy, so a posting is the no-vacancy paragraph replaced by Squarespace text blocks.
POSTED = (
    "Now leasing.</p></div>"
    '<div class="sqs-html-content"><h4>12 Example Street, Brooklyn, NY 11201</h4>'
    "<p>Studio $2,100 (130% AMI), 1 Bedroom $2,450 (130% AMI)</p>"
    "<p>2 Bedroom $3,050 (130% AMI), 2-3 people, $104,572 - $199,940</p>"
    '<p>Apply by email: <a href="mailto:leasing@example.com">leasing@example.com</a></p></div>'
    '<div class="sqs-html-content"><h4>45-10 Example Avenue, Queens</h4>'
    "<p>1 Bedroom $1,900 (80% AMI)</p><p>Waitlist only</p></div>"
    '<div class="sqs-html-content"><p>'
)


def test_marketing_page_links_to_rentals():
    assert rentals_url(MARKETING) == RENTALS_URL


def test_marketing_page_without_the_link_is_loud():
    with pytest.raises(RuntimeError, match="no longer links"):
        rentals_url(MARKETING.replace("View Affordable Rentals", "Contact us"))
    with pytest.raises(RuntimeError, match="not found"):
        rentals_url(MARKETING.replace("Looking for an affordable apartment?", "Hello"))


def test_no_vacancies_lists_nothing():
    assert NONE in RENTALS
    assert parse_rentals(RENTALS_URL, RENTALS) == []


def test_posted_buildings_become_listings():
    a, b = parse_rentals(RENTALS_URL, RENTALS.replace(NONE, POSTED))
    assert (a.ext_id, a.address, a.borough, a.status, a.kind) == (
        "12-example-street-brooklyn-ny-11201", "12 Example Street, Brooklyn, NY 11201", "Brooklyn", "open", "re-rental",
    )  # fmt: skip
    assert [(u.size, u.rent, u.ami) for u in a.units] == [("studio", 2100, 130), ("1br", 2450, 130), ("2br", 3050, 130)]
    assert a.notes is not None and a.notes.endswith("Apply: mailto:leasing@example.com")
    assert [(x.household, x.income_min, x.income_max) for x in a.units[2].bands] == [
        (2, 104572, 176410), (3, 104572, 199940),
    ]  # fmt: skip
    assert listing_verdict(a).verdict == "possible"  # no income table for the studio and 1BR
    assert (b.ext_id, b.borough, b.status) == ("45-10-example-avenue-queens", "Queens", "waitlist")
    assert [(u.size, u.rent, u.ami) for u in b.units] == [("1br", 1900, 80)]
    assert listing_verdict(b).verdict == "excluded"  # 150k is over 80% AMI


def test_unrecognised_rentals_page_is_loud():
    with pytest.raises(RuntimeError, match="neither"):
        parse_rentals(RENTALS_URL, RENTALS.replace(NONE, "Check back soon."))
    with pytest.raises(RuntimeError, match="no unit line"):
        parse_rentals(RENTALS_URL, RENTALS.replace(NONE, 'x</p></div><div class="sqs-html-content"><p>9 Main St'))
    with pytest.raises(RuntimeError, match="heading not found"):
        parse_rentals(RENTALS_URL, RENTALS.replace("Affordable Rentals in NYC", "Hello"))


def test_fetch_follows_the_link_and_snapshots_both_pages(monkeypatch):
    pages = {areny.URL: MARKETING, RENTALS_URL: RENTALS}
    monkeypatch.setattr(areny.fetch, "html", lambda url: pages[url])
    res = ARENY({}).fetch()
    assert res.listings == []  # the runner records [] -> the old "availability" listing goes gone
    assert [s.ext_id for s in res.snapshots] == [areny.URL, RENTALS_URL]
    assert res.snapshots[1].links == [areny.INTEREST_FORM]
    assert res.snapshots[1].text.startswith("Affordable Rentals in NYC")
    pages[RENTALS_URL] = RENTALS.replace(NONE, POSTED)
    assert [x.ext_id for x in ARENY({}).fetch().listings] == [
        "12-example-street-brooklyn-ny-11201", "45-10-example-avenue-queens",
    ]  # fmt: skip
