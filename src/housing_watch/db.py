"""Postgres store and change detection. Pure data: no eligibility logic lives here.

Every listing a source publishes is stored, normalized into listings -> units -> bands, whatever it
would be judged. Change events come only from the data:

  new | changed (detail.before/after/changes, noise) | closed | gone | reopened   listings
  watching (first sight) | page_changed (detail.added/removed/new_links)    snapshots
  source_failed (2nd and 10th consecutive failure) | source_recovered       sources

Events recorded by a source's first successful run carry detail.baseline=true: they describe what was
already there, not what changed, so the digest can collapse them.

Functions take a Session and never commit; callers own the transaction (one per recorded run).
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import Engine, create_engine, delete, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, selectinload

from . import ami, changes, overrides
from .mapping import apply_listing, listing_from_row
from .models import EventType, Listing, NotFound, Snapshot
from .orm import (
    AdapterCacheRow,
    ChunkResultRow,
    EventRow,
    ListingOverrideRow,
    ListingRow,
    RunRow,
    SnapshotRow,
    SourceStateRow,
    UnitRow,
)

DATABASE_URL = os.environ.get("HW_DATABASE_URL", "")
MIGRATE_LOCK = 0x68770001  # pg advisory lock id held while migrating
DUE_SLACK = timedelta(seconds=60)  # a run finishing a little late still counts as on schedule
BLOCK_BACKOFF_MAX = timedelta(hours=24)  # a source the site keeps refusing is retried at least daily
REPORT_FAILURE_AT = (2, 10)  # consecutive failures that emit source_failed; one transient failure is noise


def utcnow() -> datetime:
    return datetime.now(UTC)


def engine(url: str | None = None) -> Engine:
    url = url or DATABASE_URL
    if not url:
        raise RuntimeError("set HW_DATABASE_URL (postgresql+psycopg://user:pass@host:port/db)")
    return create_engine(url, pool_pre_ping=True)


def migrate(eng: Engine) -> None:
    """alembic upgrade head, under an advisory lock so workers starting together migrate once."""
    from alembic import command
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[2] / "alembic"))
    with eng.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": MIGRATE_LOCK})
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")


# ---- change detection ------------------------------------------------------------------------------


def _fp(lst: Listing) -> str:
    """Hash of everything that, if it moves, is a change in the listing itself."""
    units = sorted(
        (
            (u.key(), u.rent, u.available, tuple((b.household, b.income_min, b.income_max) for b in u.bands))
            for u in lst.units
        ),
        key=repr,  # fields can be None, which tuples won't compare
    )
    facts = [lst.status, lst.deadline, lst.borough, lst.senior_only, lst.kind, units]
    if lst.outside_nyc:  # only when set, so the hashes stored before the field existed still match
        facts.append("outside_nyc")
    return hashlib.sha256(json.dumps(facts, default=str).encode()).hexdigest()


def _brief(lst: Listing) -> dict:
    """What a `changed` event keeps of each side; changes.py reads it (units: size, no, rent, ami, available,
    set-aside, bands)."""
    return {
        "status": lst.status,
        "deadline": lst.deadline,
        "kind": lst.kind,
        "borough": lst.borough,
        "senior_only": lst.senior_only,
        "outside_nyc": lst.outside_nyc,
        "units": [
            [u.size, u.unit_no, u.rent, u.ami, u.available, u.set_aside,
             [[b.household, b.income_min, b.income_max] for b in u.bands]]
            for u in lst.units
        ],
    }  # fmt: skip


def _status_before_unknown(s: Session, key: str) -> str | None:
    """The status a listing had when it last went "unknown", from that event."""
    d = s.scalar(
        select(EventRow.detail)
        .where(EventRow.key == key, EventRow.type == "changed", EventRow.detail["after"]["status"].astext == "unknown")
        .order_by(EventRow.id.desc())
        .limit(1)
    )
    return (d or {}).get("before", {}).get("status")


def _event(s: Session, source, key, typ, summary, *, now, detail=None, baseline=False) -> None:
    if baseline:
        detail = {**(detail or {}), "baseline": True}
    s.add(EventRow(at=now, source=source, key=key, type=typ, summary=summary, detail=detail))


def _change_type(row: ListingRow, lst: Listing, fp: str) -> EventType | None:
    """The event a source's new version of a stored listing is, or None when nothing that matters moved."""
    if row.gone_since is not None:  # listed again: reopened, unless it comes back closed
        return "closed" if lst.status == "closed" else "reopened"
    if row.status == "closed" and lst.status != "closed":
        return "reopened"
    if row.fingerprint != fp:
        return "closed" if lst.status == "closed" and row.status != "closed" else "changed"
    return None


def _changed_detail(s: Session, key: str, stored: Listing, lst: Listing) -> dict:
    """A `changed` event's detail: both sides, the differences in words, and whether it is only noise."""
    before, after = _brief(stored), _brief(lst)
    prior = _status_before_unknown(s, key) if before["status"] == changes.UNKNOWN else None
    detail = {"before": before, "after": after, "changes": changes.describe(before, after)}
    if changes.is_noise(before, after, prior):
        detail["noise"] = True
    return detail


def is_baseline(s: Session, source: str) -> bool:
    """True until the source's first successful run is recorded."""
    return s.scalar(select(SourceStateRow.last_ok).where(SourceStateRow.source == source)) is None


def load_listing(s: Session, key: str) -> Listing | None:
    r = s.get(ListingRow, key)
    return listing_from_row(r) if r else None


def _upsert(s: Session, source: str, lst: Listing, row: ListingRow | None, now: datetime, baseline: bool,
            seen: bool = True, extra: dict | None = None) -> int:  # fmt: skip
    """Write one listing to its row (a new row when None) with its event; returns the events written (0 or 1).
    seen=False (an owner's override, not a scrape) leaves last_seen and gone_since alone."""
    key = lst.key()
    ami.stamp(lst.units)  # the chart year of printed caps, for adapters that do not set one
    fp = _fp(lst)
    if row is None:
        row = ListingRow(fingerprint=fp, first_seen=now, last_seen=now, last_changed=now, updated=now)
        row = apply_listing(lst, row)
        row.source = source  # the run's source owns the row, as gone detection assumes
        s.add(row)
        _event(s, source, key, "new", lst.title, now=now, baseline=baseline)
        return 1
    typ = _change_type(row, lst, fp)
    stored = listing_from_row(row)
    detail = _changed_detail(s, key, stored, lst) if typ == "changed" else None
    if detail is not None and extra:
        detail |= extra
    # chart_year is the one unit field outside the fingerprint: when only it moved, store it without an event
    years_moved = [(u.key(), u.chart_year) for u in stored.units] != [(u.key(), u.chart_year) for u in lst.units]
    apply_listing(lst, row, units=row.fingerprint != fp or years_moved)
    row.source, row.fingerprint = source, fp
    if seen:
        row.gone_since = None
    if s.is_modified(row):  # an event, a silent chart_year or title edit; not last_seen alone
        row.updated = now
    if seen:
        row.last_seen = now
    if typ:
        row.last_changed = now
        _event(s, source, key, typ, lst.title, detail=detail, now=now, baseline=baseline)
        return 1
    return 0


def record_listings(
    s: Session, source: str, listings: list[Listing], now: datetime | None = None, baseline: bool = False
) -> int:
    """Upsert a source's complete listing set; anything it no longer lists is marked gone. Returns events.

    A listing with an owner's override is stored with the patch applied; the override keeps the source's values."""
    now = now or utcnow()
    rows = {
        r.key: r
        for r in s.scalars(
            select(ListingRow)
            .where(ListingRow.source == source)
            .options(selectinload(ListingRow.units).selectinload(UnitRow.bands))
        )
    }
    ovs = {o.listing_key: o for o in s.scalars(select(ListingOverrideRow).where(ListingOverrideRow.source == source))}
    seen: set[str] = set()
    n = 0
    for lst in listings:
        key = lst.key()
        if key in seen:
            continue  # an adapter listing one thing twice must not flap
        seen.add(key)
        if (ov := ovs.get(key)) is not None:
            ami.stamp(lst.units)
            if ov.raw != (raw := overrides.to_json(lst)):
                ov.raw = raw
            lst = overrides.apply(lst, ov.patch)
        n += _upsert(s, source, lst, rows.get(key), now, baseline)
    for key, row in rows.items():
        if key not in seen and row.gone_since is None:
            row.gone_since = row.updated = now
            _event(s, source, key, "gone", row.title, now=now, baseline=baseline)
            n += 1
    return n


def _listing_row(s: Session, key: str) -> ListingRow:
    row = s.scalar(
        select(ListingRow)
        .where(ListingRow.key == key)
        .options(selectinload(ListingRow.units).selectinload(UnitRow.bands))
        .with_for_update(of=ListingRow)
    )
    if row is None:
        raise NotFound(f"No such listing: {key}")
    return row


def set_override(s: Session, key: str, patch: dict, reason: str | None = None) -> ListingOverrideRow:
    """Replace a listing's override with `patch` (overrides.validate's form) and store the listing with it now.
    A change to what the listing reads as is a `changed` event with detail.override."""
    row = _listing_row(s, key)
    now = utcnow()
    ov = s.get(ListingOverrideRow, key, with_for_update=True)
    if ov is None:  # the row is the source's own values until it is first overridden
        ov = ListingOverrideRow(listing_key=key, source=row.source, raw=overrides.to_json(listing_from_row(row)))
        s.add(ov)
    ov.patch, ov.reason, ov.updated = patch, reason, now
    lst = overrides.apply(overrides.from_json(ov.raw), patch)
    _upsert(s, row.source, lst, row, now, baseline=False, seen=False, extra={"override": True})
    return ov


def clear_override(s: Session, key: str) -> None:
    """Drop a listing's override and store the source's values again (a `changed` event when they differ)."""
    row = _listing_row(s, key)
    ov = s.get(ListingOverrideRow, key, with_for_update=True)
    if ov is None:
        raise NotFound(f"No override for {key}")
    _upsert(s, row.source, overrides.from_json(ov.raw), row, utcnow(), baseline=False, seen=False,
            extra={"override": "cleared"})  # fmt: skip
    s.delete(ov)


def record_snapshots(
    s: Session, source: str, snaps: list[Snapshot], now: datetime | None = None, baseline: bool = False
) -> int:
    now = now or utcnow()
    n = 0
    for sn in snaps:
        dg = hashlib.sha256((sn.text + "\n" + "\n".join(sorted(sn.links))).encode()).hexdigest()
        row = s.get(SnapshotRow, sn.key())
        if row is None:
            s.add(
                SnapshotRow(
                    key=sn.key(),
                    source=source,
                    url=sn.url,
                    digest=dg,
                    text=sn.text,
                    links=sorted(sn.links),
                    first_seen=now,
                    last_seen=now,
                )  # fmt: skip
            )
            _event(s, source, sn.key(), "watching", sn.url, now=now, baseline=baseline)
            n += 1
            continue
        row.last_seen = now
        if row.digest == dg:
            continue
        old, new = (row.text or "").splitlines(), sn.text.splitlines()
        old_set, new_set = set(old), set(new)
        detail = {
            "added": [x for x in new if x not in old_set][:40],
            "removed": [x for x in old if x not in new_set][:20],
            "new_links": sorted(set(sn.links) - set(row.links or [])),
        }
        row.url, row.digest, row.text, row.links, row.changed = sn.url, dg, sn.text, sorted(sn.links), now
        _event(s, source, sn.key(), "page_changed", sn.url, detail=detail, now=now, baseline=baseline)
        n += 1
    return n


# ---- runs and source state -------------------------------------------------------------------------


def start_run(s: Session, source: str, job_id: int | None = None, worker: str | None = None) -> int:
    run = RunRow(source=source, job_id=job_id, started=utcnow(), workers=[worker] if worker else [])
    s.add(run)
    s.flush()
    return run.id


def discard_run(s: Session, run_id: int) -> None:
    """Forget a run that never really happened (it was handed to another queue)."""
    run = s.get(RunRow, run_id)
    if run is not None:
        s.delete(run)


def source_state(s: Session, source: str) -> SourceStateRow:
    """The source's state row, locked for update; created when the source has none yet."""
    st = s.get(SourceStateRow, source, with_for_update=True)
    if st is None:
        st = SourceStateRow(source=source, consecutive_failures=0, paused=False)
        s.add(st)
    return st


def finish_run(
    s: Session,
    run_id: int,
    source: str,
    ok: bool,
    *,
    listings: int = 0,
    snapshots: int = 0,
    events: int = 0,
    error: str | None = None,
    every_hours: float | None = None,
    workers: list[str] | None = None,
) -> None:
    now = utcnow()
    run = s.get(RunRow, run_id)
    run.finished, run.ok, run.listings, run.snapshots, run.events, run.error = (
        now, ok, listings, snapshots, events, error,
    )  # fmt: skip
    if workers is not None:
        run.workers = sorted(set(workers))
    newer = select(RunRow.id).where(RunRow.source == source, RunRow.id > run_id, RunRow.finished.is_not(None))
    if s.scalar(newer.limit(1)) is not None:
        return  # e.g. abandoned after its retry succeeded: the newer run already set the source's state
    st = source_state(s, source)
    st.last_attempt = now
    if every_hours is not None:
        st.next_due = now + timedelta(hours=every_hours) - DUE_SLACK
    if ok:
        if st.consecutive_failures >= REPORT_FAILURE_AT[0]:  # only a failure that was reported recovers
            _event(s, source, None, "source_recovered", source, now=now)
        st.last_ok, st.failing_since, st.consecutive_failures = now, None, 0
        return
    st.consecutive_failures += 1
    st.failing_since = st.failing_since or now
    if every_hours is not None and error and "Blocked: " in error:
        # the site refused us: retrying hourly only keeps us blocked, so double the wait per refusal (1h, 2h, 4h, ...)
        wait = timedelta(hours=every_hours) * 2 ** min(st.consecutive_failures - 1, 10)
        st.next_due = now + min(wait, BLOCK_BACKOFF_MAX) - DUE_SLACK
    if st.consecutive_failures in REPORT_FAILURE_AT:
        detail = {"error": (error or "")[:500], "fails": st.consecutive_failures}
        _event(s, source, None, "source_failed", source, detail=detail, now=now)


def claim_due(s: Session, every: dict[str, float], now: datetime | None = None) -> list[tuple[str, str | None]]:
    """Sources whose next_due has passed, as (source, learned queue); each is pushed a full cycle ahead.

    Pushing next_due at claim time means a slow or lost run is not re-enqueued every tick; finish_run
    sets it again from the real finish time.
    """
    now = now or utcnow()
    known = {st.source: st for st in s.scalars(select(SourceStateRow).with_for_update(skip_locked=True))}
    out = []
    for source, hours in sorted(every.items()):
        st = known.get(source)
        if st is None:
            if s.get(SourceStateRow, source) is not None:
                continue  # locked by a run finishing right now
            st = SourceStateRow(source=source, consecutive_failures=0, paused=False)
            s.add(st)
        elif st.paused or (st.next_due is not None and st.next_due > now):
            continue
        st.next_due = now + timedelta(hours=hours)
        out.append((source, st.queue))
    return out


def set_queue(s: Session, source: str, queue: str | None) -> None:
    source_state(s, source).queue = queue


# ---- chunked runs ----------------------------------------------------------------------------------


def plan_run(s: Session, run_id: int, keys: list[str], cache: dict) -> None:
    run = s.get(RunRow, run_id)
    run.chunks, run.plan = len(keys), {"keys": keys, "cache": _jsonable(cache)}


def open_plan(s: Session, run_id: int) -> tuple[list[str], dict] | None:
    """(keys, cache) of an unfinished chunked run, or None when it is finished or gone."""
    run = s.get(RunRow, run_id)
    if run is None or run.finished is not None or run.plan is None:
        return None
    return run.plan["keys"], run.plan["cache"]


def save_chunk(
    s: Session,
    run_id: int,
    key: str,
    *,
    ok: bool,
    result: dict | None = None,
    cache: dict | None = None,
    worker: str | None = None,
    error: str | None = None,
) -> bool:
    """Store one chunk's outcome. True when every planned chunk of the run now has one."""
    run = s.get(RunRow, run_id, with_for_update=True)  # serializes the completion check across workers
    if run is None or run.finished is not None:
        return False
    assert run.plan is not None and run.chunks is not None, "record_chunk on a run plan_run never planned"
    vals = dict(
        pos=run.plan["keys"].index(key), ok=ok, result=result, cache=_jsonable(cache), worker=worker, error=error
    )
    s.execute(
        insert(ChunkResultRow)
        .values(run_id=run_id, key=key, **vals)
        .on_conflict_do_update(index_elements=["run_id", "key"], set_={**vals, "finished": func.now()})
    )
    done = s.scalar(select(func.count()).select_from(ChunkResultRow).where(ChunkResultRow.run_id == run_id)) or 0
    return done >= run.chunks


def chunk_results(s: Session, run_id: int) -> list[ChunkResultRow]:
    return list(s.scalars(select(ChunkResultRow).where(ChunkResultRow.run_id == run_id).order_by(ChunkResultRow.pos)))


def clear_chunks(s: Session, run_id: int) -> None:
    s.execute(delete(ChunkResultRow).where(ChunkResultRow.run_id == run_id))


def stale_runs(s: Session, older_than: timedelta) -> list[tuple[int, str]]:
    """Unfinished runs started before now - older_than (their jobs were lost)."""
    q = select(RunRow.id, RunRow.source).where(RunRow.finished.is_(None), RunRow.started < utcnow() - older_than)
    return [(r.id, r.source) for r in s.execute(q)]


def mergeable_runs(s: Session, older_than: timedelta) -> list[tuple[int, str]]:
    """Unfinished chunked runs with every chunk in, the last older than older_than (merge never queued)."""
    q = (
        select(RunRow.id, RunRow.source)
        .join(ChunkResultRow, ChunkResultRow.run_id == RunRow.id)
        .where(RunRow.finished.is_(None), RunRow.chunks.is_not(None))
        .group_by(RunRow.id)
        .having(func.count() >= RunRow.chunks, func.max(ChunkResultRow.finished) < utcnow() - older_than)
    )
    return [(r.id, r.source) for r in s.execute(q)]


# ---- adapter cache ---------------------------------------------------------------------------------


def _jsonable(v):
    return None if v is None else json.loads(json.dumps(v, default=str))


def load_cache(s: Session, source: str) -> dict:
    row = s.get(AdapterCacheRow, source)
    return dict(row.value) if row else {}


def save_cache(s: Session, source: str, value: dict) -> None:
    stored = _jsonable(value)
    s.execute(
        insert(AdapterCacheRow)
        .values(source=source, value=stored, updated=func.now())
        .on_conflict_do_update(index_elements=["source"], set_={"value": stored, "updated": func.now()})
    )


def source_states(s: Session) -> dict[str, SourceStateRow]:
    return {st.source: st for st in s.scalars(select(SourceStateRow))}
