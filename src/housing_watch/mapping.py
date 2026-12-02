"""The only translation between domain dataclasses (models.py) and ORM rows (orm.py)."""

from __future__ import annotations

from .models import Band, Borough, Kind, Listing, PublishedStatus, Size, Unit, values
from .orm import BandRow, ListingRow, UnitRow


def _check(lst: Listing) -> None:
    """The closed value sets hold: the API serves them as enums, so a stray value is an adapter bug, caught here."""
    checks = [("status", lst.status, PublishedStatus), ("kind", lst.kind, Kind), ("borough", lst.borough, Borough)]
    checks += [("size", u.size, Size) for u in lst.units]
    bad = [f"{name} {v!r} is not one of {values(alias)}" for name, v, alias in checks
           if v is not None and v not in values(alias)]  # fmt: skip
    if bad:
        raise ValueError(f"{lst.key()}: " + "; ".join(bad))


def listing_from_row(r: ListingRow) -> Listing:
    return Listing(
        source=r.source,
        ext_id=r.ext_id,
        title=r.title or "",
        url=r.url or "",
        address=r.address,
        borough=r.borough,
        status=r.status,
        kind=r.kind,
        deadline=r.deadline,
        senior_only=r.senior_only,
        outside_nyc=r.outside_nyc,
        notes=r.notes,
        official_url=r.official_url,
        units=[
            Unit(
                size=u.size,
                rent=u.rent,
                ami=u.ami,
                unit_no=u.unit_no,
                set_aside=u.set_aside,
                available=u.available,
                chart_year=u.chart_year,
                bands=[Band(b.household, b.income_min, b.income_max) for b in u.bands],
            )
            for u in r.units
        ],
    )


def apply_listing(lst: Listing, r: ListingRow, units: bool = True) -> ListingRow:
    """Copy a Listing's published fields (not timestamps or fingerprint) onto a row; units=True replaces its units."""
    _check(lst)
    r.key, r.source, r.ext_id = lst.key(), lst.source, lst.ext_id
    r.title, r.url, r.address, r.borough = lst.title, lst.url, lst.address, lst.borough
    r.status, r.kind, r.deadline = lst.status, lst.kind, lst.deadline
    r.senior_only, r.notes, r.official_url = lst.senior_only, lst.notes, lst.official_url
    r.outside_nyc = lst.outside_nyc
    if not units:
        return r
    r.units = [
        UnitRow(
            pos=i,
            size=u.size,
            rent=u.rent,
            ami=u.ami,
            unit_no=u.unit_no,
            set_aside=u.set_aside,
            available=u.available,
            chart_year=u.chart_year,
            bands=[BandRow(household=b.household, income_min=b.income_min, income_max=b.income_max) for b in u.bands],
        )
        for i, u in enumerate(lst.units)
    ]
    return r
