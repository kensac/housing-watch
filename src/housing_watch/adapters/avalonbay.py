"""AvalonBay: affordable-program pages of its New York City buildings.

The community list (/affordable-housing/community-list/) links every program page; the NYC ones live
under /new-york/<city>-apartments/<building>-affordable-program (six in Manhattan on 2026-10-19). A page
has one block per AMI tier (section.marketing-home-page-side-by-side-blocks, heading "40% PROGRAM"):

    STUDIO: $1,038 PER MONTH*
    1 person household $45,360              <- max income only (low tiers)
    1 person household $109,269 - $147,420  <- min - max (130% tiers)
    [Waitlist Closed]                       <- button: the tier's status

One Listing per building with one Unit per (tier, size); a closed tier's units are available=False and
the building is open/waitlist/closed from its best tier. The address comes from the page's JSON-LD.

The site is built on Arc XP Fusion and since 2026-12-10 some pages (Avalon West Chelsea) arrive unrendered:
no tier sections and no JSON-LD, only the page's data in a script (Fusion.tree, Fusion.globalContent). The
tiers are then read from the tree's MSHP_Features/SideBySideBlocks features (title "50% PROGRAM",
description the same HTML as the rendered block) and the address from globalContent. A page whose data is
there but lists no program block is skipped (the building has no program now); one without either shape
still raises.
"""

from __future__ import annotations

import json
import re
from urllib.parse import urljoin

from .. import fetch, parse
from ..models import Band, Listing, Result, Unit
from . import Adapter

BASE = "https://www.avaloncommunities.com"
LIST = f"{BASE}/affordable-housing/community-list/"
_NYC = re.compile(
    r"/new-york/(new-york-city|brooklyn|queens|long-island-city|bronx|staten-island)-apartments/"
    r"([a-z0-9-]+)-affordable-program/?$"
)
_CITY_BOROUGH = {
    "new-york-city": "Manhattan",
    "brooklyn": "Brooklyn",
    "queens": "Queens",
    "long-island-city": "Queens",
    "bronx": "Bronx",
    "staten-island": "Staten Island",
}
_SIZE_LINE = re.compile(r"^([A-Z][A-Z -]+?):\s*\$([\d,]+(?:\.\d+)?)\s*PER MONTH", re.I)
_HH_LINE = re.compile(r"^(\d+)\s+persona?l?\s+household\s+(.+)$", re.I)  # "2 personal household" typo seen


_ANY_URL = re.compile(
    r"(?:https://www\.avaloncommunities\.com)?/new-york/[a-z-]+-apartments/[a-z0-9-]+-affordable-program/?"
)


def parse_list(html: str) -> list[str]:
    """NYC program URLs, read from the raw HTML: the list is also embedded as an escaped JSON string, and
    some links are commented out there (Avalon Morningside Park on 2026-10-19) while the page is live."""
    urls = {}
    for m in _ANY_URL.finditer(html.replace("\\/", "/")):
        href = urljoin(BASE, m.group(0))
        if _NYC.search(href):
            urls[href.rstrip("/") + "/"] = None
    return list(urls)


def tier_status(text: str) -> str:
    t = text.lower()
    if "closed" in t:
        return "closed"
    if re.search(r"wait\s*-?\s*list|waiting list", t):
        return "waitlist"
    return "open"


class NoPrograms(RuntimeError):
    """The page's data is there and lists no '<n>% PROGRAM' block."""


def parse_tier(sec) -> tuple[int | None, str, list[Unit], str]:
    """(ami, status, units, status text) for one rendered tier block."""
    h3 = sec.find("h3")
    return _tier(h3.get_text(" ", strip=True) if h3 else "", sec.select_one("#mkhp-sbsb-content-data-desc") or sec)


def _tier(title: str, desc) -> tuple[int | None, str, list[Unit], str]:
    ami = parse.ami(title)
    buttons = [b.get_text(" ", strip=True) for b in desc.find_all("button")]
    label = " ".join(buttons[0].split()) if buttons else ""
    status = tier_status(label) if label else "open"
    units: list[Unit] = []
    for line in parse.text(str(desc)).splitlines():
        line = line.strip()
        m = _SIZE_LINE.match(line)
        if m:
            units.append(
                Unit(
                    size=parse.size(m.group(1).replace("-", " ")),
                    rent=parse.money(m.group(2)),
                    ami=ami,
                    available=False if status == "closed" else None,
                )
            )
            continue
        m = _HH_LINE.match(line)
        if m and units:
            lo, hi = parse.money_range(m.group(2))
            if hi is None:  # a single figure is the maximum
                lo, hi = None, lo
            units[-1].bands.append(Band(int(m.group(1)), lo, hi))
    return ami, status, units, label


def _address(s) -> str | None:
    for tag in s.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "")
        except ValueError:
            continue
        for d in data if isinstance(data, list) else [data]:
            a = d.get("address") if isinstance(d, dict) else None
            if isinstance(a, dict) and a.get("streetAddress"):
                parts = [a.get("streetAddress"), a.get("addressLocality"), a.get("addressRegion")]
                return ", ".join(p for p in parts if p) + (f" {a['postalCode']}" if a.get("postalCode") else "")
    return None


def _fusion(html: str, name: str):
    """The JSON value of `Fusion.<name>=` in the page's fusion-metadata script, or None."""
    key = f"Fusion.{name}="
    i = html.find(key)
    if i < 0:
        return None
    try:
        return json.JSONDecoder().raw_decode(html, i + len(key))[0]
    except ValueError:
        return None


def _fusion_blocks(tree) -> list[dict]:
    """customFields of every SideBySideBlocks feature in a Fusion tree, in page order."""
    out: list[dict] = []
    stack = [tree]
    while stack:
        n = stack.pop()
        if isinstance(n, dict):
            if n.get("type") == "MSHP_Features/SideBySideBlocks" and isinstance(n.get("customFields"), dict):
                out.append(n["customFields"])
            stack.extend(reversed(list(n.values())))
        elif isinstance(n, list):
            stack.extend(reversed(n))
    return out


def _fusion_address(content) -> str | None:
    a = content.get("address") if isinstance(content, dict) else None
    if not isinstance(a, dict) or not a.get("addressLine1"):
        return None
    parts = [a.get("addressLine1"), a.get("city"), a.get("state")]
    return ", ".join(p for p in parts if p) + (f" {a['zip']}" if a.get("zip") else "")


def parse_page(url: str, html: str) -> Listing:
    s = parse.soup(html)
    m = _NYC.search(url)
    if not m:
        raise ValueError(f"not an NYC program url: {url}")
    city, slug = m.groups()
    raw_title = s.title.get_text(strip=True) if s.title else ""
    name = re.sub(r"^Affordable Housing Program at\s+", "", raw_title.split("|")[0].strip(), flags=re.I)
    if not name or name.lower() == "affordable housing program":
        name = slug.replace("-", " ").title().replace("Ava ", "AVA ")
    units: list[Unit] = []
    statuses: list[str] = []
    labels: list[str] = []
    tiers = []
    for sec in s.select("section.marketing-home-page-side-by-side-blocks"):
        h3 = sec.find("h3")
        if h3 and "program" in h3.get_text().lower():
            tiers.append(parse_tier(sec))
    tree = _fusion(html, "tree")
    if not tiers and tree is not None:  # served unrendered: the same blocks, from the page's data
        for f in _fusion_blocks(tree):
            title = str(f.get("title") or "")
            if "program" in title.lower():
                tiers.append(_tier(title, parse.soup(str(f.get("description") or ""))))
    for ami, status, tier_units, label in tiers:
        units += tier_units
        statuses.append(status)
        labels.append(f"{ami}%: {label or 'no status shown'}")
    if not statuses:
        if tree is not None:
            raise NoPrograms(f"{url}: no '<n>% PROGRAM' blocks in the page's data")
        raise RuntimeError(f"{url}: no '<n>% PROGRAM' blocks (layout changed?)")
    status = "open" if "open" in statuses else "waitlist" if "waitlist" in statuses else "closed"
    addr = _address(s) or _fusion_address(_fusion(html, "globalContent"))
    return Listing(
        source="avalonbay",
        ext_id=slug,
        title=name,
        url=url,
        address=addr,
        borough=parse.borough(addr) or _CITY_BOROUGH[city],
        status=status,
        kind="waitlist",
        units=units,
        notes="Tiers: " + "; ".join(labels) + ". Apply through the program page when a waitlist opens.",
    )


class AvalonBay(Adapter):
    name = "avalonbay"
    title = "AvalonBay NYC affordable programs"
    url = LIST
    min_listings = 4  # 6 Manhattan buildings on 2026-10-19

    def fetch(self) -> Result:
        urls = parse_list(fetch.html(LIST))
        if len(urls) < self.min_listings:
            raise RuntimeError(f"{LIST}: only {len(urls)} NYC program links (layout changed?)")
        listings = [lst for u in urls if (lst := _page(u)) is not None]
        if len(listings) < self.min_listings:
            raise RuntimeError(f"only {len(listings)} of {len(urls)} NYC program pages list a program")
        return Result(listings=listings)


def _page(url: str) -> Listing | None:
    """parse_page, reading the page once more when the tiers are missing: the site now and then serves a page
    without them (Avalon West Chelsea, 2026-11-05) that is whole again on the next request. None when the
    page's data lists no program twice running."""
    try:
        return parse_page(url, fetch.html(url))
    except RuntimeError as e:
        if "PROGRAM' blocks" not in str(e):
            raise
    try:
        return parse_page(url, fetch.html(url))
    except NoPrograms:
        return None
