"""Small deterministic helpers shared by adapters: sizes, money, boroughs, html text."""

from __future__ import annotations

import html as _html
import re
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from .eligibility import ami as _ami

_SIZE_PATTERNS = [
    (r"\b(sro|single room)\b", "sro"),
    (r"\bstudio|\b0\s*-?\s*(br|bdr|bd|bed|bedroom)s?\b|efficiency", "studio"),
    (r"\b(1|one)\s*-?\s*(br|bdr|bd|bed|bedroom)s?\b|\b1\s*bed", "1br"),
    (r"\b(2|two)\s*-?\s*(br|bdr|bd|bed|bedroom)s?\b", "2br"),
    (r"\b(3|three)\s*-?\s*(br|bdr|bd|bed|bedroom)s?\b", "3br"),
    (r"\b(4|four)\s*-?\s*(br|bdr|bd|bed|bedroom)s?\b", "4br"),
    (r"\b(5|five)\s*-?\s*(br|bdr|bd|bed|bedroom)s?\b", "5br"),
    (r"\b(6|six)\s*-?\s*(br|bdr|bd|bed|bedroom)s?\b", "6br"),
]


def sizes_named(text: str | None) -> list[str]:
    """Every unit size the text names, in _SIZE_PATTERNS order: 'Studio and 1 BR apartments' -> [studio, 1br]."""
    t = (text or "").lower()
    return [name for pat, name in _SIZE_PATTERNS if re.search(pat, t)]


# HPD occupancy: the household sizes each unit type takes. A household range only one type takes names it: 1-3 is
# a 1BR, 2-5 a 2BR, 3-7 a 3BR; 1-2 fits a studio or a 1BR. 2-5 and 3-7 are no union of other types, but 1-3 is
# also studios with 1BRs, so a range that may cover several units (a building's header) names a 1BR only when it
# is one unit's.
OCCUPANCY = {"studio": (1, 2), "1br": (1, 3), "2br": (2, 5), "3br": (3, 7), "4br": (4, 9)}


def occupancy_fits(size: str, households: list[int]) -> bool:
    """Whether HPD occupancy lets a unit of this size take every household size given."""
    lo, hi = OCCUPANCY.get(size, (0, 0))
    return bool(households) and lo <= min(households) and max(households) <= hi


def occupancy_sizes(households: list[int]) -> list[str]:
    """Every unit size a unit whose income rows name these household sizes may be: a type taking all of them (the
    rows are one unit's), or a type taking only sizes among them (a range over several types). 1-2 -> studio, 1BR;
    1-3 -> studio, 1BR; 2-5 -> 2BR."""
    if not households:
        return []
    lo, hi = min(households), max(households)
    return [sz for sz, (a, b) in OCCUPANCY.items() if occupancy_fits(sz, households) or lo <= a and b <= hi]


def occupancy_size(households: list[int]) -> str:
    """The one unit size HPD occupancy lets take every household size given, else "unknown"."""
    fits = [sz for sz in OCCUPANCY if occupancy_fits(sz, households)]
    return fits[0] if len(fits) == 1 else "unknown"


def size(text: str | None) -> str:
    t = (text or "").lower().strip()
    if t in {"0", "0br"}:
        return "studio"
    if re.fullmatch(r"[1-6]", t):
        return f"{t}br"
    for pat, name in _SIZE_PATTERNS:
        if re.search(pat, t):
            return name
    return "unknown"


def money(text: str | float | int | None) -> float | None:
    if text is None:
        return None
    if isinstance(text, int | float):
        return float(text)
    t = str(text).replace("$", "")
    m = re.search(r"\d[\d,]*(?:\.\d+)?", t)
    if not m:
        return None
    num = m.group(0)
    if re.search(r",\d{1,2}$", num) and (more := re.match(r" (\d[\d,]*(?:\.\d+)?)", t[m.end() :])):
        num += more.group(1)  # a thousands group split by a stray space: "1,5 47.67"
    if re.fullmatch(r"\d{1,3}\.\d{3}", num):
        num = num.replace(".", ",")  # a dot as the thousands separator: "2.468"
    return float(num.replace(",", ""))


def whole(text: str | float | int | None) -> int | None:
    v = money(text)
    return int(round(v)) if v is not None else None


def money_range(text: str) -> tuple[int | None, int | None]:
    """'$82,557 – $154,440' / '$107,479-$154,440' / '$80,511.- $154,440' -> (82557, 154440)."""
    nums = [int(float(x.replace(",", ""))) for x in re.findall(r"\d[\d,]{3,}(?:\.\d+)?", text or "")]
    if not nums:
        return None, None
    if len(nums) == 1:
        return nums[0], None
    return nums[0], nums[1]


def household_range(text: str) -> list[int]:
    """'1 person' -> [1]; '1-3 people' / '1–3' -> [1,2,3]."""
    nums = [int(x) for x in re.findall(r"\d+", text or "")]
    if not nums:
        return []
    if len(nums) >= 2 and re.search(r"\d\s*(-|–|—|to)\s*\d", text):
        return list(range(nums[0], nums[1] + 1))
    return [nums[0]]


def ami(text: str | None) -> int | None:
    m = re.search(r"(\d{2,3})\s*%", text or "")
    return int(m.group(1)) if m else None


BOROUGHS = {
    "manhattan": "Manhattan",
    "new york, ny": "Manhattan",
    "brooklyn": "Brooklyn",
    "queens": "Queens",
    "long island city": "Queens",
    "astoria": "Queens",
    "jamaica": "Queens",
    "flushing": "Queens",
    "forest hills": "Queens",
    "ridgewood": "Queens",
    "bronx": "Bronx",
    "staten island": "Staten Island",
}

# 5-digit zip prefixes -> borough (USPS). Checked before names, which are ambiguous ("New York").
_ZIP = [
    (range(10001, 10283), "Manhattan"),
    (range(10451, 10476), "Bronx"),
    (range(10301, 10315), "Staten Island"),
    (range(11201, 11257), "Brooklyn"),
    (range(11004, 11006), "Queens"),  # Glen Oaks, Floral Park; 11010-11096 is Nassau
    (range(11101, 11110), "Queens"),
    (range(11351, 11437), "Queens"),  # 11437-11690 is Nassau and Suffolk (Hempstead is 11550)
    (range(11691, 11698), "Queens"),  # the Rockaways
]
# A state and zip as an address ends: "Yonkers, NY 10701", "Jersey City, NJ 07302".
_STATE_ZIP = re.compile(r"\b(NY|N\.Y\.|New York|NJ|CT|PA)\.?,?\s+(\d{5})(?:-\d{4})?\b")


def borough(*texts: str | None) -> str | None:
    blob = " ".join(t for t in texts if t)
    for z in re.findall(r"\b(1[01]\d{3})\b", blob):
        zi = int(z)
        for rng, name in _ZIP:
            if zi in rng:
                return name
    low = blob.lower()
    for k, v in BOROUGHS.items():
        if k in low:
            return v
    return None


def outside_nyc(*texts: str | None) -> bool:
    """True when an address's state and zip put it outside the five boroughs: another state, or a New York zip
    that is none of the city's. An address without a zip is not judged."""
    for state, z in _STATE_ZIP.findall(" ".join(t for t in texts if t)):
        if state in ("NJ", "CT", "PA") or not any(int(z) in rng for rng, _ in _ZIP):
            return True
    return False


def slug(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")


def text(html_or_soup) -> str:
    """Visible text of a page, scripts/styles dropped, whitespace collapsed one line per block."""
    soup = html_or_soup if isinstance(html_or_soup, BeautifulSoup) else BeautifulSoup(html_or_soup, "lxml")
    for t in soup(["script", "style", "noscript", "svg", "template"]):
        t.decompose()
    raw = soup.get_text("\n")
    lines = [re.sub(r"\s+", " ", _html.unescape(x)).strip() for x in raw.splitlines()]
    return "\n".join(x for x in lines if x)


def soup(html: str) -> BeautifulSoup:
    try:
        return BeautifulSoup(html, "lxml")
    except ValueError:
        # bs4's lxml builder chokes on some malformed namespaced attributes (_getNsTag)
        return BeautifulSoup(html, "html.parser")


def table_rows(soup_or_html) -> list[list[str]]:
    s = soup_or_html if isinstance(soup_or_html, BeautifulSoup) else soup(soup_or_html)
    out = []
    for tr in s.find_all("tr"):
        cells = [re.sub(r"\s+", " ", c.get_text(" ")).strip() for c in tr.find_all(["td", "th"])]
        if any(cells):
            out.append(cells)
    return out


def infer_ami(bands) -> int | None:
    """AMI % from a per-household cap when none is printed: only an exact HUD cap (any chart year) counts."""
    for b in bands:
        if b.income_max and (m := _ami.match(b.income_max, b.household, sizes=[b.household])):
            return m[2]
    return None


def bands_from_row(hh_text: str, income_text: str, ami_pct: int | None):
    """One ad row ('1-3 people', '$95,452 - $198,510') -> per-household Bands (ami.bands does the caps)."""
    lo, hi = money_range(income_text)
    sizes = household_range(hh_text)
    return _ami.bands(sizes, lo, hi, ami_pct)[0] if sizes else []


# --- matching the same building or unit across sources (tracker rows, Reside's application form) ----------------

_STREET = {
    "street": "st", "avenue": "ave", "av": "ave", "boulevard": "blvd", "road": "rd", "place": "pl",
    "drive": "dr", "parkway": "pkwy", "lane": "ln", "court": "ct", "terrace": "ter", "plaza": "plz",
    "west": "w", "east": "e", "north": "n", "south": "s", "of": "", "the": "",
}  # fmt: skip
_SUFFIX = {"st", "ave", "blvd", "rd", "pl", "dr", "pkwy", "ln", "ct", "ter", "plz", "way", "sq", "cir", "hwy"}
_UNIT = re.compile(
    r"(?:\bunits?\s+|#|\bapt\.?\s+)((?:[a-z]*\d[\w-]*)(?:\s*(?:,\s*and|,|/|&|and)\s*#?[a-z]*\d[\w-]*)*)", re.I
)
_ADDR = re.compile(
    r"\b(\d+(?:-\d+)?)\s+((?:[a-z0-9.']+\s?){1,5}?)(?=$|,|\(|\)|\s(?:apt|unit|#|aka|apartments?)\b|\s#)", re.I
)


def url_key(u: str | None) -> str | None:
    if not u:
        return None
    p = urlsplit(u.strip().lower())
    host = p.netloc.removeprefix("www.")
    return (host + p.path.rstrip("/")) if host else None


def addr_keys(text: str | None) -> set[str]:
    """'42-10 27th St' / '241 West 28th Street' -> {'42-10 27 st'} / {'241 w 28 st'}: house number + street."""
    out = set()
    for num, street in _ADDR.findall((text or "").lower()):
        words = [_STREET.get(w, w) for w in re.sub(r"[.']", "", street).split()]
        words = [re.sub(r"^(\d+)(st|nd|rd|th)$", r"\1", w) for w in words if w]
        cut = next((i for i, w in enumerate(words) if w in _SUFFIX and i > 0), None)
        words = words[: cut + 1] if cut is not None else words  # "69 amboy st 4b" -> "69 amboy st"
        if words and not all(w.isdigit() for w in words):
            out.add(f"{num} {' '.join(words)}")
    return out


def _stem(key: str) -> tuple[str, str | None]:
    """'1975 madison ave' -> ('1975 madison', 'ave'); a key without a street suffix is its own stem."""
    words = key.split()
    return (" ".join(words[:-1]), words[-1]) if len(words) > 2 and words[-1] in _SUFFIX else (key, None)


def same_street(a: set[str], b: set[str]) -> bool:
    """Two sets of addr_keys share a building, allowing one side to leave out the street suffix:
    '1975 madison' is '1975 madison ave', but '1975 madison ave' is not '1975 madison st'."""
    for x in a:
        sx, fx = _stem(x)
        for y in b:
            sy, fy = _stem(y)
            if sx == sy and (fx == fy or fx is None or fy is None):
                return True
    return False


def units(text: str | None) -> set[str]:
    """Unit numbers a row or listing names: 'Unit 218', 'Units 12N / 14N', '#13D', or a trailing '4B' / 'PH2'
    after the street ('69 Amboy St 4B')."""
    t = text or ""
    out = {u.upper().lstrip("#") for m in _UNIT.findall(t) for u in re.split(r"\s*(?:,|/|&|and)\s*", m) if u}
    tail = re.search(
        r"\b(?:" + "|".join(_SUFFIX) + r"|street|avenue)\.?\s+((?:ph)?\d+[a-z]{1,2}|ph\d*|[a-z]\d+)\s*$", t, re.I
    )
    if tail:
        out.add(tail.group(1).upper())
    return {u for u in out if re.search(r"\d", u) or u.startswith("PH")}


_GENERIC = {"apartments", "apartment", "apts", "the", "residences", "multiple", "units", "unit", "available"}


def name_key(text: str | None) -> str | None:
    """The building name before any '(address)', '#unit' or '|': 'The Cove (43-12 ...)' -> 'cove'."""
    base = re.split(r"[(|#–—]", (text or "").lower())[0]
    words = [w for w in re.findall(r"[a-z0-9]+", base) if w not in _GENERIC]
    key = " ".join(words)
    return key if len(key) >= 4 and not key.isdigit() else None
