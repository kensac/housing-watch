"""A phone push (ntfy) the moment a wanted unit appears: an open listing in HW_NTFY_BOROUGHS gains an eligible unit
of a size in HW_NTFY_SIZES.

The digest worker calls it before the digest marks events read, so it sees every event once while it is pending.
"Gains" means a new or reopened listing, or a `changed` one whose unit was not in `detail.before`. A source's
first run is its starting inventory, not news, and is never pushed. Unset HW_NTFY_URL turns it off.
"""

from __future__ import annotations

import logging
import os

import httpx
from sqlalchemy import func, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from .. import queries
from ..eligibility import ELIGIBLE, PROFILE, Profile, unit_verdict
from ..eligibility.criteria import env_set
from ..models import Borough, Listing, Size, Unit
from ..orm import EventRow
from . import changes

log = logging.getLogger(__name__)
SIZE_NAMES = {"studio": "Studio", "sro": "SRO"}


def _wanted(lst: Listing, p: Profile, sizes: frozenset[str]) -> list[Unit]:
    """The listing's eligible units of a wanted size, as stated by the source (not inferred)."""
    return [u for u in lst.units if u.size in sizes and unit_verdict(u, p, lst.source)[0] == ELIGIBLE]


def _gained(r: EventRow, units: list[Unit]) -> list[Unit]:
    """Of `units`, the ones this event brought: all of them for new/reopened, the added ones for changed."""
    if r.type in ("new", "reopened"):
        return units
    before = {changes._ukey(u) for u in (r.detail or {}).get("before", {}).get("units") or []}
    return [u for u in units if (u.size, u.unit_no, u.ami) not in before]


def _unit(u: Unit) -> str:
    size = SIZE_NAMES.get(u.size, u.size.upper())
    rent = f"${u.rent:,.0f}" if u.rent else "rent ?"
    return " ".join(
        x for x in (size, f"#{u.unit_no}" if u.unit_no else "", rent, f"{u.ami}% AMI" if u.ami else "") if x
    )


def messages(engine: Engine, p: Profile = PROFILE) -> tuple[list[dict], list[int]]:
    """(one ntfy message per listing, the pending event ids they cover) for events not yet pushed."""
    boroughs: frozenset[str] = env_set("HW_NTFY_BOROUGHS", Borough)
    sizes: frozenset[str] = env_set("HW_NTFY_SIZES", Size)
    with Session(engine) as s:
        rows = list(s.scalars(
            select(EventRow)
            .where(EventRow.notified.is_(None), EventRow.pushed.is_(None))
            .order_by(EventRow.at, EventRow.id)
        ))  # fmt: skip
        listings = queries.load_listings(s, (r.key for r in rows if r.type in ("new", "reopened", "changed")))
    judged = queries.judged_by_key(engine, p) if listings else {}
    out: dict[str, dict] = {}
    for r in rows:
        lst = listings.get(r.key or "")
        if (lst is None or r.type not in ("new", "reopened", "changed") or queries.is_baseline(r.detail)
                or lst.status != "open" or (boroughs and lst.borough not in boroughs)
                or (r.key in judged and judged[r.key].copy_of)):  # fmt: skip
            continue
        got = _gained(r, _wanted(lst, p, sizes or p.sizes))
        if not got or r.key in out:
            continue
        commute = judged[r.key].commute if r.key in judged else None
        body = [", ".join(_unit(u) for u in got)]
        body.append(" · ".join(x for x in (lst.borough, f"{commute} min commute" if commute else "", lst.kind) if x))
        if lst.deadline:
            body.append(f"Deadline {lst.deadline}")
        out[r.key or ""] = {
            "title": f"{'Reopened' if r.type == 'reopened' else 'New'}: {lst.title}",
            "message": "\n".join(body),
            "click": lst.url,
            "tags": ["house"],
            "priority": 4,
        }
    return list(out.values()), [r.id for r in rows]


def send(engine: Engine, p: Profile = PROFILE) -> str:
    """Push each new wanted unit to HW_NTFY_URL, then mark the pending events pushed so none is sent twice."""
    url = os.environ.get("HW_NTFY_URL")
    if not url:
        return "ntfy off"
    msgs, ids = messages(engine, p)
    base, _, topic = url.rstrip("/").rpartition("/")
    token = os.environ.get("HW_NTFY_TOKEN")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    with httpx.Client(timeout=30, headers=headers) as c:
        for m in msgs:  # a failure raises before anything is marked: the task retries, nothing is lost
            c.post(base, json={"topic": topic, **m}).raise_for_status()
    if ids:
        with Session(engine) as s, s.begin():
            s.execute(update(EventRow).where(EventRow.id.in_(ids)).values(pushed=func.now()))
    return f"{len(msgs)} pushed"
