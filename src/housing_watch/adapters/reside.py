"""Reside New York: ~2,100 WordPress property pages, listed with lastmod in Yoast sitemaps of 200 each.

Only pages whose lastmod moved (or parsed by an older PARSER) are re-fetched, spread over chunks on different
workers (cache: one top-level key per page url -> {lastmod, v, listing}, so chunks' deltas never overlap).
Status and city come from the WordPress terms on the page's <article>, else the label right before the title.
Units come from the page's table; without one, from the header (household range, required income, rent) every
page prints, with sizes taken from the copy and floor-plan images, else from the household range when only one
unit type takes it (parse.OCCUPANCY; 1-3 only on a one-unit page). A unit still of unknown size takes the size
another page of the same building gives a unit at the same rent (with_siblings, from the cached pages; a page
first fetched in another chunk counts from the next run). Applying is one shared Airtable form.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import asdict, replace

from .. import ami, fetch, parse
from ..models import Band, Listing, Result, Unit
from . import PLAN, Adapter, cached_listing, spread

log = logging.getLogger("housing_watch")

INDEX = "https://residenewyork.com/sitemap_index.xml"  # Yoast: property-sitemap1.xml ... one per 200 pages
APPLY = "https://airtable.com/appsseXTOVx59HC0W/pagcVengefPFQvMZC/form"
FORM = "_form"  # cache: {"at": epoch s, "units": [picker labels]}: the units Reside's form accepts
FORM_MAX_AGE = 12 * 3600  # an older list is not used to judge status
SITEMAPS = "_sitemaps"  # cache: {sitemap url: [[page url, lastmod], ...]}: each property sitemap's last good read
MAX_FAILED = 20  # more page failures than this in one run = something is wrong with the site
PARSER = 9  # bump when parse_page changes, so cached listings are re-parsed rather than kept until lastmod moves


_W = "one two three four five six seven eight".split()
_HHW = r"\b([1-8]|" + "|".join(_W) + r")\b[\s-]*(?:persons?|people)"
_NUM = r"\$?\s*(\d[\d,]*(?:\.\d+)?)"
_RANGE = re.compile(_NUM + r"\s*\.?\s*[-–—]+\s*" + _NUM)
_SIZES = re.compile(
    r"\b((?:studio|one|two|three|four|[0-4])(?:[\s-]*(?:,|&|and|or|/)[\s-]*(?:studio|one|two|three|four|[0-4]))*)"
    r"[\s-]*(?:bed(?:room)?s?|bdr|br|bd)\b|(?<!yoga )(?<!fitness )(?<!dance )(?<!art )\bstudios?\b",
    re.I,
)
_ASIDE = re.compile(r"\b(mi|mobility|hearing|visual|h/v|senior|62\+)\b", re.I)
_STATUS = {  # WordPress terms on the property's <article>
    "property-status-open-market": "open",
    "property-status-open-to-applications": "open",
    "property-status-upcoming-project": "upcoming",
    "property-status-closed-project": "closed",
}
_LABEL = {"Open Market": "open", "Upcoming Project": "upcoming", "Closed Project": "closed"}


def _n(x: str) -> int:
    return int(float(x.replace(",", "")))


def _persons(word: str) -> int:
    """'3' / 'three' -> 3."""
    return int(word) if word.isdigit() else _W.index(word.lower()) + 1


def _hh(text: str | None) -> list[int]:
    """'1 person' / '1-3' / '1-Persons 2-Persons' / 'Two People' -> household sizes."""
    t = text or ""
    if re.search(r"\d\s*[-–—]\s*\d", t):
        return parse.household_range(t)
    found = re.findall(_HHW, t, re.I)
    return [_persons(w) for w in found] or parse.household_range(t)


def _bands(hh_text: str | None, inc: str, a: int | None, lo_col: str | None = None) -> tuple[list[Band], int | None]:
    """One table row (or the page header) -> (Bands, chart year). lo_col is a separate 'Minimum Income' column."""
    lab = re.findall(_HHW + r"\W*?(\d[\d,]{3,})", inc, re.I)  # 'One Person $147,420 Two Person ...'
    if lo_col is not None:
        lo = parse.whole(lo_col)
        caps = [(lo, _n(c)) for c in ([c for _, c in lab] or re.findall(r"\d[\d,]{3,}(?:\.\d+)?", inc)) if _n(c) != lo]
    else:
        caps = [(_n(x), _n(y)) for x, y in _RANGE.findall(inc)]
        if len(caps) == 1 and len(_hh(hh_text)) > 1:  # one range over several household sizes
            hhs = _hh(hh_text)  # headers round caps by up to $60, so only the printed households are tried
            return ami.bands(hhs, *caps[0], a, sizes=hhs[::-1], tol=60)
    hhs = [_persons(w) for w, _ in lab] or _hh(hh_text)
    if len(hhs) != len(caps):  # unlabeled 'Maximum Income' list: the first cap names its household
        m = ami.match(caps[0][1], ami=a) if a and caps else None
        start = m[1] if m and m[2] == a else 1
        hhs = list(range(start, start + len(caps)))
    bands = [Band(h, lo, hi) for h, (lo, hi) in zip(hhs, caps, strict=True)]
    return bands, ami.year_of(bands, a)


def _table_units(s) -> list[Unit]:
    """'Unit Size | Rent | AMI | Household Size | Income' tables; rows under a unit carry its other household sizes."""
    units: list[Unit] = []
    for t in s.find_all("table"):
        rows = [
            [re.sub(r"\s+", " ", c.get_text(" ")).strip() for c in tr.find_all(["td", "th"])] for tr in t.find_all("tr")
        ]
        rows = [r for r in rows if any(r)]
        if not rows:
            continue
        head = [h.lower() for h in rows[0]]
        col = lambda pat, hs=head: next((i for i, h in enumerate(hs) if re.search(pat, h)), None)  # noqa: E731
        c_hh, c_lo = col(r"household|hh|composition"), col(r"^min(imum)?( income)?$")
        c_inc = next((i for i in range(len(head) - 1, -1, -1) if re.search(r"income|max", head[i])), len(head) - 1)
        mine: list[Unit] = []
        for cells in rows[1:]:
            if len(cells) == len(head) and re.search(r"studio|bed|br\b|sro", cells[0], re.I):
                a = next((parse.ami(c) for c in cells if parse.ami(c)), None)
                rent = next((parse.money(c) for c in cells[1:] if "$" in c), None)
                rent = rent if rent and rent >= 100 else None  # "$1" and the like: a broken cell, not a rent
                hh = (
                    cells[c_hh]
                    if c_hh is not None
                    else next((c for c in cells if re.search(r"person|people", c, re.I)), None)
                )
                lo = cells[c_lo] if c_lo is not None else None
                aside = "disability/senior" if _ASIDE.search(" ".join(cells)) else None
                bands, year = _bands(hh, cells[c_inc], a, lo)
                size = parse.size(cells[0])
                mine.append(Unit(size=size, rent=rent, ami=a, bands=bands, set_aside=aside, chart_year=year))
            elif mine and 2 <= len(cells) < len(head) and re.search(r"person|people|\d", cells[0], re.I):
                # rowspan continuation: the trailing columns (household size, income) for the unit above
                cols = head[len(head) - len(cells) :]
                hh = next(
                    (c for c, h in zip(cells, cols, strict=True) if re.search(r"household|hh|composition", h)), cells[0]
                )
                bands, year = _bands(hh, cells[-1], mine[-1].ami)
                mine[-1].bands += bands
                mine[-1].chart_year = mine[-1].chart_year or year
        units += mine
    return units


def _sizes(s, about: str, title: str) -> list[str]:
    """Unit sizes the page mentions: title, 'About this home' copy, floor-plan image names/alt text."""
    imgs = " ".join(
        f"{re.sub(r'[-_]+', ' ', (i.get('data-src') or i.get('src') or '').rsplit('/', 1)[-1])} {i.get('alt') or ''}"
        for i in s.select(
            ".reside-gallery img, .elementor-widget-theme-post-content img, .elementor-widget-text-editor img"
        )
    )
    # rendering file names credit an architect ('...-StudiosSC.jpg'): 'studio' counts only on floor plans
    imgs = (
        " ".join(w for w in imgs.split() if not re.fullmatch(r"studios?\w*", w, re.I))
        if not re.search(r"plan|layout|unit", imgs, re.I)
        else imgs
    )
    out: list[str] = []
    for m in _SIZES.finditer(f"{title} . {about} . {imgs}"):
        words = re.findall(r"studio|one|two|three|four|[0-4]", m.group(1), re.I) if m.group(1) else ["studio"]
        for w in words:
            sz = "studio" if w.lower() == "studio" else parse.size(f"{w} bedroom")
            if sz != "unknown" and sz not in out:
                out.append(sz)
    return out


def _grab(pat: str, text: str) -> str:
    m = re.search(pat, text)
    return m.group(1) if m else ""


def _unmangle(html: str) -> str:
    """Word-pasted tables arrive with curly quotes closing their attributes (wptexturize), which swallows every
    cell into an attribute value; straighten those quotes so the cells parse again."""
    if not re.search(r"&#82(?:20|21|43);>", html):
        return html
    html = re.sub(r"=&#82(?:20|21|43);", '="', html)
    return re.sub(r"&#82(?:20|21|43);(?=[\s>])", '"', html)


def _status(terms: list[str], title: str, flat: str) -> str:
    """The page's property-status-* term, else the label it prints right before its title."""
    if status := next((_STATUS[t] for t in terms if t in _STATUS), None):
        return status
    # the site menu also lists two of the labels, hence the title after it
    lab = re.search("(" + "|".join(_LABEL) + r")\s+" + re.escape(title[:25]), flat)
    # no term and no label: Reside has stopped marketing the unit (its application form drops it too)
    return _LABEL[lab.group(1)] if lab else "unknown"


def _zips(text: str) -> str:
    return " ".join(re.findall(r"\b1[01]\d{3}\b", text))


def _borough(terms: list[str], addr: str, title: str) -> str | None:
    """The address's zip, then the title's, then the property-city-* terms (only if they name one borough), then
    the names in the address or title."""
    cities = {
        parse.borough(t.removeprefix("property-city-").replace("-", " "))
        for t in terms
        if t.startswith("property-city-")
    }
    cities -= {None}
    return (
        parse.borough(_zips(addr))
        or parse.borough(_zips(title))
        or (cities.pop() if len(cities) == 1 else None)
        or parse.borough(addr)
        or parse.borough(title)
    )


def parse_page(url: str, html: str) -> Listing:
    s = parse.soup(_unmangle(html))
    title = (s.find("meta", property="og:title") or {}).get("content") or (s.title.string if s.title else url)
    title = re.sub(r"\s*[-|–]\s*Reside New York.*$", "", title or "").strip()
    flat = re.sub(r"\s+", " ", parse.text(s))
    # WordPress terms on the property's <article>: property-status-*, property-city-* (borough or neighborhood)
    art = s.find(class_=re.compile(r"^property-(status|city)-"))
    terms = art.get_attribute_list("class") if art else []
    # header facts every page prints: Rent/ Month, Available Units, Household Size, Required Income
    box = {}
    for b in s.select(".elementor-icon-box-content"):
        k, v = b.select_one(".elementor-icon-box-title"), b.select_one(".elementor-icon-box-description")
        if k and v:
            box[re.sub(r"\s+", " ", k.get_text()).strip()] = re.sub(r"\s+", " ", v.get_text(" ")).strip()
    about = _grab(r"About this home(.*?)(?:Features & Amenities|Would you like to find out more)", flat)
    sizes = _sizes(s, about, title)
    units = _table_units(s)
    # the slug names the unit: '...-unit-4h', '...-apt-2a', '...-apartment-3b' (not '...-apartment-112023-ml-4b',
    # nor '...-one-1-bedroom-unit-2', where "-2" is WordPress telling two pages of one title apart)
    slug = url.rstrip("/").split("/")[-1]
    m = re.search(
        r"(?<!bedroom-)(?<!studio-)(?:unit|apt|apartment)[-\s]*(?:apt[-\s]*)?([0-9]{1,4}[a-z]?|[a-z][0-9]+)\b",
        slug,
        re.I,
    )
    if m and len(units) == 1:
        units[0].unit_no = m.group(1).upper()
    rents = [_n(x) for x in re.findall(r"\d[\d,]*(?:\.\d+)?", box.get("Rent/ Month", "")) if _n(x) >= 100]
    hh, inc, avail = box.get("Household Size"), box.get("Required Income", ""), box.get("Available Units")
    notes = []
    if not units:
        # no table: the header's household/income range is the page's whole eligibility ad (its own checker uses it)
        bands, year = _bands(hh, inc, None) if hh else ([], None)
        if bands or rents:
            rent = rents[0] if rents else None
            if not sizes:  # the household range names the size when only one unit type takes it (parse.OCCUPANCY)
                one = bool(
                    m or re.search(r"\bml\b", slug.replace("-", " "), re.I) or re.match(r"1 unit\b", avail or "", re.I)
                )
                sz = parse.occupancy_size(_hh(hh))
                sizes = [sz] if sz != "unknown" and (sz != "1br" or one) else []
            units = [Unit(size=sz, rent=rent, bands=list(bands), chart_year=year) for sz in sizes or ["unknown"]]
            notes.append("no unit table: header range for the whole building" if bands else "page publishes only rent")
        else:
            notes.append("page publishes no unit sizes, rent or income ('Contact us for price')")
        if inc and not bands:
            notes.append(f"required income {inc}")
    if len(rents) > 1:
        notes.append(f"rent ${min(rents):,}-${max(rents):,}")
    if avail:
        notes.append(avail.lower() if "unit" in avail.lower() else f"{avail} units available")
    notes.append(f"Apply: Airtable form {APPLY} (one unit per submission)")
    addr = _grab(r"Property Address (.*?)(?:\[reside_auto|Three Simple Steps)", flat)
    return Listing(
        source="reside",
        ext_id=slug,
        title=title,
        url=url,
        address=re.sub(r"\s*[,–—-]?\s*(Apartment|Apt\.?|Units?)\b.*$", "", title, flags=re.I),
        borough=_borough(terms, addr, title),
        status=_status(terms, title, flat),
        senior_only=bool(re.search(r"\bsenior\b|62 (years|and older)", flat[:4000], re.I)),
        units=units,
        notes="; ".join(notes),
    )


def read_form() -> list[str]:
    """Every unit Reside's application form accepts: its "Add unit" picker options, e.g.
    "2 Blue Slip - Apt 9D - $2589.74 -" (a virtualized list, so it is scrolled to the end). Needs a browser."""
    seen: set[str] = set()
    with fetch.browser() as p:
        p.goto(APPLY, wait_until="load")
        p.wait_for_timeout(3000)
        reject = p.get_by_role("button", name="Reject All, Except Strictly Necessary")
        if reject.count():
            reject.first.click()
        p.get_by_text("Add unit").first.click()
        p.wait_for_timeout(1500)
        still = 0
        for _ in range(200):
            before = len(seen)
            seen.update(t.strip() for t in p.locator('[role="option"], li').all_inner_texts() if " - Apt " in t)
            p.mouse.wheel(0, 400)
            p.wait_for_timeout(250)
            last = p.locator('[role="option"]').last
            if last.count():
                last.scroll_into_view_if_needed()
            still = still + 1 if len(seen) == before else 0
            if still >= 8:
                break
    if len(seen) < 10:
        raise fetch.FetchError(f"Reside's form listed only {len(seen)} units")
    return sorted(seen)


Option = tuple[set[str], set[str], float | None]  # a form label's (address keys, unit numbers, rent)


def form_option(label: str) -> Option:
    """(address keys, unit numbers, rent) of a picker label like "2180 Walton Avenue - Apt. 10D - Apt 10B - $3128 -"
    or "36-10 31st Street - Unit 3A - Apt 3A - $3308.31 -" (the street part sometimes repeats the unit)."""
    addr = re.split(r"\s*-\s+|\s+Apt\.?\s|\s+Unit\s", label, maxsplit=1)[0]
    addr = re.sub(r"^(\d+(?:-\d+)?)(?=[a-z]{3})", r"\1 ", addr, flags=re.I)  # "2061Crotona"
    rent = parse.money(label.split(" - $", 1)[1]) if " - $" in label else None
    return parse.addr_keys(addr), parse.units(label.split(" - $")[0]), rent


def _same(a: float | None, b: float | None) -> bool:
    return bool(a and b and abs(a - b) < 1)


def offered(lst: Listing, options: list[Option]) -> list[float | None]:
    """Rents of the form's options for this listing: same address (a street suffix on one side only still counts)
    and unit number, or, on a page naming no unit,
    same rent (some labels name a size, not a unit: "28-08 38th Avenue - Apt 1 BR - $3661 -")."""
    keys = _keys(lst.address) | _keys(lst.title)
    nums = {u.unit_no.upper() for u in lst.units if u.unit_no} or parse.units(lst.title)

    def same(u: set[str], r: float | None) -> bool:
        return bool(nums & u) if nums else any(_same(r, x.rent) for x in lst.units)

    return [r for a, u, r in options if parse.same_street(keys, a) and same(u, r)]


def _keys(text: str | None) -> set[str]:
    """Address keys of a page's title or address, also of the part before a dash: "1975 Madison – OM" -> "1975 madison"
    (the form says "1975 Madison Ave"; parse.same_street lets the suffix go)."""
    return parse.addr_keys(text) | parse.addr_keys(re.split(r"\s[–—]\s", text or "", maxsplit=1)[0])


def with_form(lst: Listing, options: list[Option]) -> Listing:
    """Status from the form, which is what decides whether you can apply: a unit it offers is open whatever
    its page says; a unit it does not offer is closed, since it takes no application today. Upcoming stays upcoming.
    On a multi-unit page whose units the form's rents pair off one to one, the units it no longer lists are taken."""
    if rents := offered(lst, options):
        note = "" if lst.status == "open" else f"page says {lst.status}, but Reside's application form offers this unit"
        units = lst.units
        hit = [any(_same(r, u.rent) for r in rents) for u in units]
        if len(units) > 1 and 0 < sum(hit) == len(rents) < len(units):
            units = [u if h else replace(u, available=False) for u, h in zip(units, hit, strict=True)]
            gone = ", ".join(u.size for u, h in zip(units, hit, strict=True) if not h)
            note = "; ".join(x for x in (note, f"Reside's application form no longer offers the {gone} unit(s)") if x)
        return replace(lst, status="open", units=units, notes="; ".join(x for x in (lst.notes, note) if x))
    if lst.status in ("open", "unknown"):
        note = "Reside's application form does not offer this unit, so it cannot be applied for now"
        return replace(lst, status="closed", notes="; ".join(x for x in (lst.notes, note) if x))
    return lst


_DIR = {"east": "e", "west": "w", "north": "n", "south": "s"}


def building(text: str | None) -> str | None:
    """House number and first street word, loose enough for Reside's own titles of one building:
    "1975 MADISON AVENUE APARTMENTS" and "1975 Madison - OM Apartment" -> "1975 madison"."""
    m = re.search(r"\b(\d+(?:-\d+)?)\s+(?:(east|west|north|south|[nsew])\.?\s+)?([a-z]+|\d+)", (text or "").lower())
    if not m:
        return None
    d = _DIR.get(m.group(2) or "", m.group(2) or "")
    return " ".join(x for x in (m.group(1), d, m.group(3)) if x)


Sizes = dict[str, list[tuple[float, str, str]]]  # building -> (rent, size, page) of every sized unit with a rent


def sized_units(pages: list[dict]) -> Sizes:
    """Index the sized units of Reside's pages (cached listings, as JSON) by building."""
    out: Sizes = {}
    for p in pages:
        b = building(p.get("title"))
        for u in p.get("units") or []:
            if b and u.get("rent") and u.get("size") not in (None, "unknown"):
                out.setdefault(b, []).append((u["rent"], u["size"], p["ext_id"]))
    return out


def with_siblings(lst: Listing, sized: Sizes) -> Listing:
    """A unit of unknown size takes the size another Reside page of the same building gives a unit at the same rent,
    when the pages agree on one: a building's "units still available" page prints a rent and a household range, and
    each unit's own page its size ("1975 Madison - OM Apartment - One 1-Bedroom Unit", $3,300)."""
    near = [x for x in sized.get(building(lst.title) or "", []) if x[2] != lst.ext_id]
    units, told = [], []
    for u in lst.units:
        found = {sz for r, sz, _ in near if u.size == "unknown" and _same(r, u.rent)}
        if len(found) == 1:
            sz = found.pop()
            u = replace(u, size=sz)
            told.append(f"{sz} at ${u.rent:,.0f} per Reside's page for that unit")
        units.append(u)
    if not told:
        return lst
    return replace(lst, units=units, notes="; ".join([lst.notes or "", *told]).lstrip("; "))


def property_sitemaps(index: str) -> list[str]:
    """The property sitemaps a Yoast sitemap index lists."""
    return re.findall(r"<loc>\s*(https://residenewyork\.com/property-sitemap\d*\.xml)\s*</loc>", index)


def property_entries(xml: str) -> list[tuple[str, str]]:
    """(url, lastmod) of a sitemap's property pages; the /property-listings/ archive Yoast puts first is not one."""
    found = re.findall(r"<loc>([^<]+)</loc>\s*(?:<lastmod>([^<]+)</lastmod>)?", xml)
    return [(u, lm) for u, lm in found if "/property/" in u]


def sitemap_entries(cache: dict | None = None) -> list[tuple[str, str]]:
    """(url, lastmod) of every property page, once each: Yoast repeats some pages across its sitemaps.

    Yoast builds each sitemap on request, and its origin sometimes stalls past the read timeout for hours, one
    sitemap at a time. With a cache, a sitemap that cannot be read is taken from its last good read (its pages
    keep their old lastmod, so a page it moved is fetched a run later), as long as no more than a quarter of the
    sitemaps need it; the index itself, and a sitemap never read before, must be read live."""
    sitemaps = property_sitemaps(fetch.html(INDEX))
    if not sitemaps:
        raise RuntimeError("sitemap index lists no property sitemaps")
    last = cache.get(SITEMAPS, {}) if cache is not None else {}
    read: dict[str, list[tuple[str, str]]] = {}
    stale = 0
    for sm in sitemaps:
        try:
            read[sm] = property_entries(fetch.html(sm))
        except fetch.FetchError as e:
            if sm not in last or stale >= len(sitemaps) // 4:
                raise
            log.warning("reside: %s; using its last good read", e)
            stale += 1
            read[sm] = [(u, lm) for u, lm in last[sm]]
    if cache is not None:
        cache[SITEMAPS] = {sm: [list(e) for e in entries] for sm, entries in read.items()}
    return list(dict(e for entries in read.values() for e in entries).items())


class Reside(Adapter):
    name = "reside"
    title = "Reside New York"
    url = "https://residenewyork.com/property-status/open-market/"
    min_listings = 1000

    parallel = 4

    def chunks(self) -> list[str]:
        """Read the sitemaps and plan: pages new, with a moved lastmod or an older PARSER are spread over chunks."""
        entries = sitemap_entries(self.cache)
        if len(entries) < self.min_listings:
            raise RuntimeError(f"sitemaps list only {len(entries)} properties")
        c = self.cache
        for u, e in c.pop("pages", {}).items():  # older layout: every page under one key
            c.setdefault(u, e)
        live = {u for u, _ in entries}
        for u in [u for u in c if u.startswith("http") and u not in live]:
            del c[u]

        def fresh(u: str, lastmod: str) -> bool:
            hit = c.get(u)
            return bool(hit and lastmod and hit.get("lastmod") == lastmod and hit.get("v") == PARSER)

        todo = [[u, lm] for u, lm in entries if not fresh(u, lm)]
        c[PLAN] = spread(todo, [u for u, lm in entries if fresh(u, lm)], self.parallel)
        try:  # the form decides open/not open; without a fresh list, statuses come from the pages' labels
            c[FORM] = {"at": time.time(), "units": read_form()}
        except fetch.NeedsByparr:
            raise  # the fleet moves this run to the worker that has a browser
        except Exception as e:  # noqa: BLE001 - a broken form page (Airtable, Playwright) must not stop the crawl
            log.warning("reside: application form not read (%s); using the last list if it is fresh", e)
        return list(c[PLAN])

    def _form_options(self) -> list[Option] | None:
        f = self.cache.get(FORM) or {}
        if not f.get("units") or time.time() - f.get("at", 0) > FORM_MAX_AGE:
            return None
        return [form_option(x) for x in f["units"]]

    def fetch_chunk(self, key: str) -> Result:
        """Cached listings for the chunk's unchanged pages; its changed pages fetched, each cached under its url."""
        part = self.cache[PLAN][key]
        out = [cached_listing(self.cache[u]["listing"]) for u in part["keep"] if self.cache[u].get("listing")]
        failed = []
        for url, lastmod in part["fetch"]:
            try:
                lst = parse_page(url, fetch.html(url))
            except fetch.NotFound:  # deleted, though the sitemap still lists it: no listing, and not asked
                self.cache[url] = {"lastmod": lastmod, "v": PARSER, "listing": None}  # again until lastmod moves
                continue
            except fetch.FetchError as e:
                log.warning("reside: %s", e)
                failed.append(url)
                if (hit := self.cache.get(url)) and hit.get("listing"):  # keep the last good copy; its old
                    out.append(cached_listing(hit["listing"]))  # lastmod makes the next run fetch it again
                continue  # a new page waits for the next run
            self.cache[url] = {"lastmod": lastmod, "v": PARSER, "listing": asdict(lst)}
            out.append(lst)
        if len(failed) > MAX_FAILED // int(key.split("/")[1]):  # the run's allowance, shared by its chunks
            raise RuntimeError(f"{len(failed)} Reside pages failed to fetch, e.g. {failed[:3]}")
        sized = sized_units([e["listing"] for u, e in self.cache.items() if u.startswith("http") and e.get("listing")])
        out = [with_siblings(x, sized) for x in out]
        if (options := self._form_options()) is not None:
            out = [with_form(x, options) for x in out]
        return Result(listings=out)

    def fetch(self) -> Result:
        return self.fetch_serial()
