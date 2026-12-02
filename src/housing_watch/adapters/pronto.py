"""Pronto Housing: open re-rental units and general building waitlists, from Pronto's public JSON API.

The search endpoint lists ~3,200 properties nationwide (mostly PadSplit); only `source == "pronto"` in NYC
counts. Each building's detail gives named units (rent, AMI, availability) and, for waitlists, income
bands per household size with no rent or size ("unit information subject to change"). Rows that all
repeat the unit's top cap (SVEN: $168,480 on every household = 2025, 2 people) are re-derived per
household by ami.rows. A tier's size is taken from a named unit with the same minimum income, else from
a household range only one HPD unit type allows (parse.OCCUPANCY; 1-2 fits a studio or a 1BR), else from
the one size the building's description names, if its rows fit it (House39: "Studio apartments").
8 Court Square and Caesura publish 1-2 person rows, no units and no description: their size stays
"unknown". Some waitlists carry placeholder bands ("$100-$150"), dropped; some publish no tiers at all
(said in notes). Details are re-read only when the building's search record changes, or once a day.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import asdict

from .. import fetch, parse
from ..eligibility import ami
from ..models import Band, Listing, Result, Unit
from . import Adapter, cached_listing, prune

SEARCH = "https://prontohousing.io/api/listings/search/?searchType=property"
DETAIL = "https://prontohousing.io/api/listings/properties/{}/"
PAGE = "https://prontohousingrentals.com/listings/property/{}"
MAX_AGE = 24 * 3600
_VOLATILE = {"image", "images", "imageUrl", "imageUrls", "createdAt"}  # signed S3 urls change every day


def _pct(v) -> int | None:
    """0.6 / 1.3 (fraction) or 60 / 130 (percent) -> 60 / 130."""
    if v in (None, ""):
        return None
    v = float(v)
    return int(round(v * 100)) if v < 5 else int(round(v))


def _bands(ranges: list[dict], a: int | None) -> tuple[list[Band], int | None]:
    """Income rows -> (Bands, chart year). Pronto often stamps the unit's top cap on every household row."""
    out = {}
    for r in ranges:
        hh = int(r.get("household_size") or r.get("householdSize") or 0)
        lo = parse.whole(r.get("min_income", r.get("minIncome")))
        hi = parse.whole(r.get("max_income", r.get("maxIncome")))
        if hh and hh not in out:
            out[hh] = Band(hh, lo, hi)
    return ami.rows([out[h] for h in sorted(out)], a)


def _real(r: dict) -> bool:
    hi = r.get("max_income", r.get("maxIncome")) or 0
    return float(hi) >= 10_000  # Aura / 8 Court Square carry "$100-$150" placeholder rows


def _waitlist_tiers(ranges: list[dict], named: list[Unit] = (), copy: str = "") -> list[Unit]:
    """Waitlist bands -> one Unit per (AMI, min income) tier, sized by a named unit, the household range, or the
    one size the building's copy names ("Studio apartments at 60% AMI")."""
    tiers: dict[tuple, list[dict]] = {}
    for r in ranges:
        if _real(r):
            tiers.setdefault((_pct(r.get("ami_percentage")), parse.whole(r.get("min_income"))), []).append(r)
    by_min = {(u.ami, b.income_min): u.size for u in named for b in u.bands if b.income_min}
    told = parse.sizes_named(copy)
    out = []
    for (a, lo), rs in tiers.items():
        bands, year = _bands(rs, a)
        hh = [b.household for b in bands]
        size = by_min.get((a, lo)) or parse.occupancy_size(hh)
        if size == "unknown" and len(told) == 1 and parse.occupancy_fits(told[0], hh):
            size = told[0]
        out.append(Unit(size=size, ami=a, bands=bands, chart_year=year))
    return out


def parse_property(detail: dict) -> Listing | None:
    """One `/properties/<id>/` response -> Listing, or None when the building is outside NYC."""
    p = detail["property"]
    addr = p.get("address") or ""
    boro = parse.borough(addr)
    if boro is None:  # Westchester (Yonkers, New Rochelle, Tarrytown) is also state NY
        return None
    offerings = p.get("available_offerings") or []
    units: list[Unit] = []
    seen: set[str] = set()
    for u in detail.get("units") or []:
        size = parse.size(str(u.get("bedrooms")))
        a = _pct(u.get("ami_percentage"))
        rent = parse.money(u.get("rent"))
        off = next(
            (
                o
                for o in offerings
                if o.get("bedrooms") == u.get("bedrooms")
                and _pct(o.get("ami_pct")) == a
                and (rent is None or (o.get("rent_min") or 0) <= rent <= (o.get("rent_max") or rent))
            ),
            None,
        )
        if off and off.get("income_ranges"):
            bands, year = _bands(off["income_ranges"], a)
        else:
            lo_hh, hi_hh = u.get("min_household_size"), u.get("max_household_size")
            hh = range(lo_hh, (hi_hh or lo_hh) + 1) if lo_hh else []
            bands, year = ami.bands(hh, parse.whole(u.get("min_income")), parse.whole(u.get("max_income")), a)
        unit = Unit(
            size=size,
            rent=rent,
            ami=a,
            unit_no=(u.get("name") or "").strip() or None,
            bands=bands,
            set_aside="disability" if u.get("accessibility_features") else None,
            available=bool(u.get("is_available", True)),
            chart_year=year,
        )
        if unit.key() not in seen:  # Eastchester lists the same unit number twice in one tier
            seen.add(unit.key())
            units.append(unit)
    if not units:  # offerings without named units: one Unit per tier
        for o in offerings:
            a = _pct(o.get("ami_pct"))
            bands, year = _bands(o.get("income_ranges") or [], a)
            size, rent = parse.size(str(o.get("bedrooms"))), parse.money(o.get("rent_min"))
            units.append(Unit(size=size, rent=rent, ami=a, bands=bands, chart_year=year))
    waitlist = bool(p.get("is_waitlist") or p.get("waitlist_only"))
    if waitlist:
        units += _waitlist_tiers(p.get("property_income_ranges") or [], units, p.get("description") or "")
    open_units = int(p.get("available_units") or 0) > 0
    status = "open" if open_units else ("waitlist" if waitlist else "closed")
    link = p.get("application_link") or p.get("waitlist_link") or ""
    how = []
    if link:
        how.append(f"Apply online ({'join waitlist' if status == 'waitlist' else 'apply'}): {link} (Pronto account)")
    if p.get("paper_application_url"):
        how.append(f"paper application: {p['paper_application_url']}")
    if p.get("contact_email"):
        how.append(f"questions: {p['contact_email']}")
    if not units:
        how.append("Pronto publishes no unit sizes, rents or income limits for this building")
    blob = f"{p.get('name')} {p.get('description') or ''} {p.get('disclaimer') or ''}"
    return Listing(
        source="pronto",
        ext_id=str(p["id"]),
        title=p.get("name") or addr,
        url=PAGE.format(p["id"]),
        address=addr,
        borough=boro,
        status=status,
        kind="waitlist" if p.get("waitlist_only") else "re-rental",
        units=units,
        deadline=(p.get("application_deadline") or None),
        senior_only=bool(re.search(r"\bsenior|62\s*(\+|years|and older)", blob, re.I)),
        notes="; ".join(how) or None,
    )


def _fingerprint(rec: dict) -> str:
    stable = {k: v for k, v in rec.items() if k not in _VOLATILE}
    return hashlib.sha256(json.dumps(stable, sort_keys=True, default=str).encode()).hexdigest()


def ny_records(search: dict) -> list[dict]:
    return [x for x in search.get("listings") or [] if x.get("source") == "pronto" and x.get("state") == "NY"]


class Pronto(Adapter):
    name = "pronto"
    title = "Pronto Housing"
    url = "https://prontohousingrentals.com/listings"
    min_listings = 10  # ~24 NYC buildings on 2026-10-19

    def fetch(self) -> Result:
        recs = ny_records(fetch.json(SEARCH))
        if len(recs) < self.min_listings:
            raise RuntimeError(f"search lists only {len(recs)} Pronto NY properties")
        cache: dict = self.cache.setdefault("props", {})
        now = time.time()
        out = []
        for rec in recs:
            pid = str(rec["id"])
            fp = _fingerprint(rec)
            hit = cache.get(pid)
            if hit and hit.get("fp") == fp and now - hit.get("at", 0) < MAX_AGE:
                if hit["listing"]:
                    out.append(cached_listing(hit["listing"]))
                continue
            lst = parse_property(fetch.json(DETAIL.format(pid)))
            cache[pid] = {"fp": fp, "at": now, "listing": asdict(lst) if lst else None}
            if lst:
                out.append(lst)
        live = {str(r["id"]) for r in recs}
        prune(cache, live)
        return Result(listings=out)
