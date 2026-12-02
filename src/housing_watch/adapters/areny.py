"""About Real Estate NY (ARENY): two Squarespace pages, the marketing page and the "Affordable Rentals" page it
links to.

The marketing page's "Looking for an affordable apartment?" block holds no listings: it says "Visit our
Affordable Rentals page for current availability" and links there (2026-12-01). The adapter follows that link
and parses the rentals page. With nothing to rent it says "We currently have no open vacancies. Complete our
Housing Interest Form ..." and the source lists nothing. Otherwise each text block whose first line is a street
address is one building: its sizes, rents and AMI per unit line (income bands when the line also prints
household sizes and an income range), its status, and its links (how to apply). A rentals page with neither
the no-vacancy sentence nor an address block raises: ARENY has never posted a vacancy there, so a new layout
must be read before it is trusted.

Both pages (main content only; the nav repeats three times) are snapshotted, so any change to them is a
page_changed event even when no listing parses. The rest of the marketing page is a grid of past projects
(image links), which are not listings. ?format=json is disallowed by robots.txt, so the HTML is parsed.
"""

from __future__ import annotations

import re
from urllib.parse import urljoin

from bs4 import Tag

from .. import fetch, parse
from ..models import Listing, PublishedStatus, Result, Unit
from ._page import PageAdapter
from ._pagekit import snapshot

URL = "https://www.aboutrealestateny.com/affordable-housing-marketing"
INTEREST_FORM = "https://airtable.com/appe3rWk63kuOODnt/pagagqn6gz04jzjAu/form"
_MARKER = re.compile(r"looking for an affordable apartment", re.I)
_RENTALS_LINK = re.compile(r"affordable rentals", re.I)
_RENTALS_HEAD = re.compile(r"affordable rentals in nyc", re.I)
_NONE = re.compile(
    r"no (open )?(vacancies|apartments available)|don.t have any (apartments|units|listings|vacancies) available",
    re.I,
)
_ADDRESS = re.compile(r"^\d+(?:-\d+)?\s+\S.*\b(street|st|avenue|ave|road|rd|place|pl|boulevard|blvd|drive|"
                      r"dr|parkway|pkwy|lane|ln|court|ct|terrace|ter|plaza|way|square|broadway)\b", re.I)  # fmt: skip
_RENT_LINE = re.compile(r"(studio|\d\s*-?\s*(?:br|bd|bed(?:room)?s?))\b.*?\$\s*([\d,]{3,})", re.I)
_HOUSEHOLD = re.compile(r"(\d\s*(?:-|–|to)\s*\d|\d)\s*(?:people|persons?)", re.I)
_INCOME = re.compile(r"\$\s*[\d,]{5,}(?:\.\d+)?\s*(?:-|–|—|to)\s*\$\s*[\d,]{5,}", re.I)
_STATUS: list[tuple[re.Pattern, PublishedStatus]] = [
    (re.compile(r"\b(leased|rented|closed|no longer accepting)\b", re.I), "closed"),
    (re.compile(r"\bwait\s*-?\s*list\b", re.I), "waitlist"),
    (re.compile(r"\bcoming soon\b", re.I), "upcoming"),
]


def rentals_url(html: str) -> str:
    """Where the marketing page's "Looking for an affordable apartment?" block sends you: the rentals page."""
    s = parse.soup(html)
    hit = s.find(string=_MARKER)
    if hit is None:
        raise RuntimeError(f"{URL}: 'Looking for an affordable apartment?' block not found (layout changed?)")
    sec = hit.find_parent("section")
    link = sec and sec.find("a", href=True, string=_RENTALS_LINK)
    if not isinstance(link, Tag):
        raise RuntimeError(f"{URL}: the availability block no longer links to an Affordable Rentals page")
    return urljoin(URL, str(link["href"]).strip())


def _units(lines: list[str]) -> list[Unit]:
    units = []
    for line in lines:
        hits = list(_RENT_LINE.finditer(line))
        for i, m in enumerate(hits):  # "Studio $2,100 (130% AMI), 1 Bedroom $2,450": AMI from each segment
            seg = line[m.start() : hits[i + 1].start() if i + 1 < len(hits) else len(line)]
            pct = parse.ami(seg)
            hh, inc = _HOUSEHOLD.search(seg), _INCOME.search(seg)  # "1-3 people, $95,452 - $198,510"
            bands = parse.bands_from_row(hh.group(1), inc.group(0), pct) if hh and inc else []
            units.append(Unit(size=parse.size(m.group(1)), rent=parse.money(m.group(2)), ami=pct, bands=bands))
    return units


def _status(text: str) -> PublishedStatus:
    return next((st for pat, st in _STATUS if pat.search(text)), "open")


def _listing(url: str, block: Tag, lines: list[str]) -> Listing:
    address, body = lines[0], lines[1:]
    units = _units(body)
    if not units:
        raise RuntimeError(f"{url}: {address!r} prints no unit line with a size and a rent (layout changed?)")
    links = sorted({urljoin(url, str(a["href"]).strip()) for a in block.find_all("a", href=True)})
    text = " / ".join(body)
    notes = text[:1200] + (f". Apply: {' '.join(links)}" if links else "")
    return Listing(
        source="areny",
        ext_id=parse.slug(address),
        title=f"ARENY: {address}",
        url=url,
        address=address,
        borough=parse.borough(address, text),
        outside_nyc=parse.outside_nyc(address),
        status=_status(text),
        kind="lottery" if re.search(r"\blottery\b|housing connect", text, re.I) else "re-rental",
        units=units,
        notes=notes,
    )


def parse_rentals(url: str, html: str) -> list[Listing]:
    """Every building the Affordable Rentals page lists; [] when it says there are no vacancies."""
    s = parse.soup(html)
    main = s.select_one("main")
    if main is None or main.find(string=_RENTALS_HEAD) is None:
        raise RuntimeError(f"{url}: 'Affordable Rentals in NYC' heading not found (layout changed?)")
    if _NONE.search(parse.text(str(main))):
        return []
    out = []
    for block in main.select("div.sqs-html-content"):
        lines = parse.text(str(block)).splitlines()
        if lines and _ADDRESS.match(lines[0]):
            out.append(_listing(url, block, lines))
    if not out:
        raise RuntimeError(f"{url}: neither 'no open vacancies' nor an address block (layout changed?)")
    return out


class ARENY(PageAdapter):
    name = "areny"
    title = "About Real Estate NY (ARENY)"
    url = URL
    pages = [URL]
    min_text = 150
    min_listings = 0  # usually no vacancies: the rentals page says so, and anything else unrecognised raises

    def fetch(self) -> Result:
        body = fetch.html(URL)  # fetch's default UA is a desktop Chrome
        rentals = rentals_url(body)
        page = fetch.html(rentals)
        return Result(
            listings=parse_rentals(rentals, page),
            snapshots=[snapshot(self, URL, body, root="main"), snapshot(self, rentals, page, root="main")],
        )
