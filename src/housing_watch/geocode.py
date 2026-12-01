"""Where a listing is, for the map: its address placed by NYC Planning's GeoSearch (free, New York City only, no key).

Each origin (commute.origin: the address with its borough) is looked up once and stored in `geocodes`. A lookup
that finds nothing precise is kept as a miss; a request that failed is retried after a backoff. Only listed
listings are looked up. queries/ attaches the point to listings at read time.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from . import fetch
from .commute import origin
from .orm import GeocodeRow

log = logging.getLogger("housing_watch")

URL = "https://geosearch.planninglabs.nyc/v2/search"
BATCH = 100  # lookups per refresh
RETRY = timedelta(hours=1)  # a failed lookup waits this, doubled per failure in a row (up to 2**6, ~2.7 days)
# Result layers precise enough to pin on a map. A street's centre or a whole neighbourhood is not: a pin there
# would claim a place the listing is not.
PLACED = frozenset({"address", "venue"})


def place(resp: dict) -> tuple[float, float, dict] | None:
    """(lat, lon, {"label", "layer"}) of the first precise result; None when there is none."""
    for f in resp.get("features") or []:
        props = f.get("properties") or {}
        coords = (f.get("geometry") or {}).get("coordinates") or []
        if props.get("layer") in PLACED and len(coords) == 2:
            lon, lat = coords
            return float(lat), float(lon), {"label": props.get("label"), "layer": props.get("layer")}
    return None


def wanted(engine: Engine) -> set[str]:
    """Origins of the listings still listed."""
    from . import queries  # queries imports this module

    return {o for x in queries.judged(engine) if not x.gone_since if (o := origin(x.address, x.borough))}


def refresh(engine: Engine, now: datetime | None = None, limit: int = BATCH) -> int:
    """Look up the wanted origins not placed or missed yet; returns how many were sent to GeoSearch."""
    now = now or datetime.now(UTC)
    with Session(engine) as s:
        rows = s.execute(select(GeocodeRow.origin, GeocodeRow.status, GeocodeRow.detail, GeocodeRow.computed)).all()
    fails = {r.origin: (r.detail or {}).get("fails", 1) for r in rows if r.status == "failed"}
    done = {
        r.origin for r in rows if r.origin not in fails or r.computed > now - RETRY * 2 ** min(fails[r.origin] - 1, 6)
    }
    todo = sorted(wanted(engine) - done)[:limit]
    found = []
    for src in todo:
        try:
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


def table(engine: Engine) -> dict[str, tuple[float, float]]:
    """origin -> (lat, lon) for every placed origin."""
    with Session(engine) as s:
        q = select(GeocodeRow.origin, GeocodeRow.lat, GeocodeRow.lon).where(GeocodeRow.status == "ok")
        return {o: (lat, lon) for o, lat, lon in s.execute(q) if lat is not None and lon is not None}
