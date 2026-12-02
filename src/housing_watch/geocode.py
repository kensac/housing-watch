"""Where a listing is, for the map: its address placed by NYC Planning's GeoSearch (free, New York City only, no key).

Each origin (commute.origin: the address with its borough) is looked up once and stored in `geocodes`. A lookup
that finds nothing precise is kept as a miss; a request that failed is retried after a backoff. Every listing in
NYC is looked up, removed ones too (one applied to still belongs on the map), those still listed first, so a
backlog of removed ones never holds up a new listing. queries/ attaches the point to listings at read time.

A listing whose source names no borough (and that is not outside NYC) has its bare address looked up instead
(`bare`): the borough is taken only when every building GeoSearch finds at that house number and street is in
the same one (`settle`), so "1595 Broadway", in Manhattan and in Brooklyn, stays unknown. queries/ fills the
listing's borough from it at read time, before the verdict.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from . import fetch
from .commute import origin
from .models import Borough, values
from .orm import GeocodeRow
from .parse import addr_keys

log = logging.getLogger("housing_watch")

URL = "https://geosearch.planninglabs.nyc/v2/search"
BATCH = 100  # lookups per refresh
RETRY = timedelta(hours=1)  # a failed lookup waits this, doubled per failure in a row (up to 2**6, ~2.7 days)
# Result layers precise enough to pin on a map. A street's centre or a whole neighbourhood is not: a pin there
# would claim a place the listing is not.
PLACED = frozenset({"address", "venue"})
CANDIDATES = 10  # results a bare-address lookup reads: same-named streets in other boroughs come back among them


# From the first house number on ("Landon | 520 West 43rd Street", "Logan Plaza/1425 Amsterdam"), up to a dash or
# bar that starts something else, or a trailing "Apartments ..." (Reside names buildings that way)
_FROM_NUMBER = re.compile(r"(?<![\w-])(\d+)(?:-(\d+))?([a-z]?\s+\S.*)", re.I)
_TAIL = re.compile(r"\s+(?:[–—|/]|-\s).*$|\s+(?:apartments?|apts?)\b.*$", re.I)


def bare(address: str | None, borough: str | None, outside_nyc: bool = False) -> str | None:
    """The key of a borough lookup: the street address alone, when the listing has no borough, is not outside NYC,
    does not name the city (that is an origin already) and has a house number and street to match; else None."""
    if borough or outside_nyc or origin(address, None):
        return None
    # U+0096 is an en dash decoded as Latin-1 (Reside's "701 Elton Avenue \x96 4B")
    m = _FROM_NUMBER.search(" ".join((address or "").replace("\x96", "–").split()))
    if not m:
        return None
    lo, hi, rest = m.groups()
    rest = _TAIL.sub("", rest).rstrip(" -–—,")
    if "," in rest:  # a place after the street that is no borough: maybe not in the city at all
        return None
    # "293-301 Hooper Street" is a range of buildings, the first number one of them; Queens' "45-57 Davis Street"
    # (its second part always two digits) is one building
    ranged = hi and len(hi) != 2 and int(hi) > int(lo)
    a = f"{lo}{'' if not hi or ranged else '-' + hi}{rest}"
    return a if addr_keys(a) else None


def _same_street(query: set[str], found: set[str]) -> bool:
    """A result at the query's house number and street; "40 Bruckner" also takes "40 Bruckner Blvd"."""
    return any(f == q or f.startswith(q + " ") for q in query for f in found)


def place(resp: dict) -> tuple[float, float, dict] | None:
    """(lat, lon, {"label", "layer"}) of the first precise result; None when there is none."""
    for f in resp.get("features") or []:
        props = f.get("properties") or {}
        coords = (f.get("geometry") or {}).get("coordinates") or []
        if props.get("layer") in PLACED and len(coords) == 2:
            lon, lat = coords
            return float(lat), float(lon), {"label": props.get("label"), "layer": props.get("layer")}
    return None


def settle(resp: dict, address: str) -> tuple[float, float, dict] | None:
    """(lat, lon, {"label", "layer", "borough"}) of the precise results at the address's house number and street,
    when they all lie in one borough; None when there is none or they disagree."""
    keys = addr_keys(address)
    hits = []
    for f in resp.get("features") or []:
        props = f.get("properties") or {}
        coords = (f.get("geometry") or {}).get("coordinates") or []
        if props.get("layer") in PLACED and len(coords) == 2 and _same_street(keys, addr_keys(props.get("name"))):
            hits.append((props, coords))
    boroughs = {p.get("borough") for p, _ in hits}
    if len(boroughs) != 1 or (b := boroughs.pop()) not in values(Borough):
        return None
    props, (lon, lat) = hits[0]
    return float(lat), float(lon), {"label": props.get("label"), "layer": props.get("layer"), "borough": b}


def _wanted(engine: Engine) -> tuple[set[str], set[str], set[str]]:
    """(origins, bare addresses, those of them a listing still listed has) of every listing not outside NYC."""
    from . import queries  # queries imports this module

    origins, bares, live = set(), set(), set()
    for x in queries.judged(engine):
        if x.outside_nyc:
            continue
        o, b = origin(x.address, x.borough), bare(x.address, x.borough)
        origins.update([o] if o else [])
        bares.update([b] if b else [])
        if not x.gone_since:
            live.update(k for k in (o, b) if k)
    return origins, bares, live


def wanted(engine: Engine) -> set[str]:
    """Origins and bare addresses of every listing not outside NYC, removed ones included."""
    origins, bares, _ = _wanted(engine)
    return origins | bares


def refresh(engine: Engine, now: datetime | None = None, limit: int = BATCH) -> int:
    """Look up the wanted origins not placed or missed yet; returns how many were sent to GeoSearch."""
    now = now or datetime.now(UTC)
    with Session(engine) as s:
        rows = s.execute(select(GeocodeRow.origin, GeocodeRow.status, GeocodeRow.detail, GeocodeRow.computed)).all()
    fails = {r.origin: (r.detail or {}).get("fails", 1) for r in rows if r.status == "failed"}
    done = {
        r.origin for r in rows if r.origin not in fails or r.computed > now - RETRY * 2 ** min(fails[r.origin] - 1, 6)
    }
    origins, bares, live = _wanted(engine)
    todo = sorted((origins | bares) - done, key=lambda o: (o not in live, o))[:limit]  # listed listings first
    found = []
    for src in todo:
        try:
            if src in bares:
                hit = settle(fetch.json(f"{URL}?{urlencode({'text': src, 'size': CANDIDATES})}"), src)
            else:
                hit = place(fetch.json(f"{URL}?{urlencode({'text': src, 'size': 1})}"))
            lat, lon, detail = hit if hit else (None, None, None)
            status = "ok" if hit else "miss"
        except fetch.FetchError as e:
            log.warning("geocode: %s: %s", src, e)
            lat, lon, detail, status = None, None, {"error": str(e)[:300], "fails": fails.get(src, 0) + 1}, "failed"
        found.append({"origin": src, "lat": lat, "lon": lon, "status": status, "detail": detail, "computed": now})
    if found:  # one write per run: each write moves the read model's version, and readers then re-judge everything
        stmt = pg_insert(GeocodeRow).values(found)
        stmt = stmt.on_conflict_do_update(
            index_elements=["origin"],
            set_={k: stmt.excluded[k] for k in ("lat", "lon", "status", "detail", "computed")},
        )
        with engine.begin() as c:
            c.execute(stmt)
    return len(todo)


def boroughs(engine: Engine) -> dict[str, Borough]:
    """bare address -> the borough its lookup settled on."""
    with Session(engine) as s:
        q = select(GeocodeRow.origin, GeocodeRow.detail).where(GeocodeRow.status == "ok")
        return {o: b for o, d in s.execute(q) if (b := (d or {}).get("borough")) in values(Borough)}


def table(engine: Engine) -> dict[str, tuple[float, float]]:
    """origin -> (lat, lon) for every placed origin."""
    with Session(engine) as s:
        q = select(GeocodeRow.origin, GeocodeRow.lat, GeocodeRow.lon).where(GeocodeRow.status == "ok")
        return {o: (lat, lon) for o, lat, lon in s.execute(q) if lat is not None and lon is not None}
