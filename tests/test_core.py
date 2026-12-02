import hashlib
import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from helpers import T
from housing_watch import db, parse
from housing_watch.eligibility import ELIGIBLE, EXCLUDED, POSSIBLE, listing_verdict, unit_verdict
from housing_watch.models import Band, Listing, Snapshot, Unit
from housing_watch.orm import EventRow


def L(units, **kw):
    return Listing(source=kw.pop("source", "t"), ext_id=kw.pop("ext_id", "a"), title="T", url="u", units=units, **kw)


def test_unit_verdicts():
    assert unit_verdict(Unit("studio", 2400, 130, bands=[Band(1, 82557, 154440)]))[0] == ELIGIBLE
    assert unit_verdict(Unit("1br", 2200, 125, bands=[Band(1, 82115, 147420)]))[0] == EXCLUDED  # over income
    assert unit_verdict(Unit("1br", 3982, 130, bands=[Band(1, 146126, 154440)]))[0] == ELIGIBLE
    assert unit_verdict(Unit("2br", 4300, 130, bands=[Band(2, 1, 2)]))[0] == EXCLUDED
    assert unit_verdict(Unit("1br", 3000, 130, bands=[Band(1, 160000, 196020)]))[0] == EXCLUDED  # under min
    assert unit_verdict(Unit("studio", 1500, 60))[0] == EXCLUDED  # AMI alone rules it out
    assert unit_verdict(Unit("studio", 2600, 130))[0] == POSSIBLE  # no table: keep
    assert unit_verdict(Unit("unknown"))[0] == POSSIBLE
    assert unit_verdict(Unit("1br", 3478, 165, set_aside="mobility", bands=[Band(1, 1, 196020)]))[0] == EXCLUDED


def test_unknown_size_read_from_household_range():
    # the conftest profile takes studios and 1BRs; HPD occupancy: studio 1-2, 1BR 1-3, 2BR 2-5, 3BR 3-7
    def unsized(*hh, lo=80000, **kw):
        return Unit("unknown", None, 130, bands=[Band(h, lo, 154440 + 20000 * (h - 1)) for h in hh], **kw)

    # 1-2 people (also a lone 1, and a building's 1-3: studios with 1BRs) is a studio or a 1BR: both wanted
    assert unit_verdict(unsized(1, 2)) == (ELIGIBLE, "$80,000-$154,440 for 1, studio or 1BR (from household 1–2)")
    assert unit_verdict(unsized(1)) == (ELIGIBLE, "$80,000-$154,440 for 1, studio or 1BR (from household 1)")
    assert unit_verdict(unsized(1, 2, 3))[1] == "$80,000-$154,440 for 1, studio or 1BR (from household 1–3)"
    # none wanted: excluded on size, before income is read
    assert unit_verdict(unsized(2, 3, 4, 5)) == (EXCLUDED, "2BR (from household 2–5) not wanted")
    assert unit_verdict(unsized(3, 4, lo=1)) == (EXCLUDED, "2BR or 3BR (from household 3–4) not wanted")
    # some wanted: still possible
    assert unit_verdict(unsized(1, 2, 3, 4, 5)) == (POSSIBLE, "income fits, size unknown")
    # the other checks keep their place: rented, set aside, income, then the inferred size
    assert unit_verdict(unsized(1, 2, available=False)) == (EXCLUDED, "unit marked rented/closed")
    assert unit_verdict(unsized(2, 3, 4, 5, set_aside="senior")) == (EXCLUDED, "set aside (senior)")
    assert unit_verdict(unsized(1, 2, lo=160000)) == (EXCLUDED, "under income (min $160,000)")
    assert unit_verdict(Unit("unknown", None, 130, bands=[Band(1, None, 154440), Band(2, None, 176410)]))[0] == POSSIBLE
    # an upcoming listing whose only unit reads as a wanted size is plainly eligible; a Bronx one is still excluded
    assert listing_verdict(L([unsized(1, 2)], borough="Queens", status="upcoming")).verdict == ELIGIBLE
    assert listing_verdict(L([unsized(1, 2)], borough="Bronx")).reason == "in Bronx"
    assert listing_verdict(L([unsized(1, 2)])).verdict == POSSIBLE  # borough unknown


def test_unpublished_minimum():
    hp = "housing_partnership"
    cap = Unit("studio", None, 130, bands=[Band(1, None, 154440)])
    # the max is exactly the 130% cap for 1 person: only the minimum is unknown, and $150,000 is under the cap
    assert unit_verdict(cap, source=hp) == (ELIGIBLE, "under max $154,440, no minimum published")
    # elsewhere a lone max may be an upper bound across tiers (Sanel): still incomplete
    assert unit_verdict(cap) == (POSSIBLE, "income range incomplete")
    assert unit_verdict(cap, source="sanel")[0] == POSSIBLE
    assert listing_verdict(L([cap], source="rockrose", borough="Queens")).verdict == ELIGIBLE
    # a 2025-chart cap: the 2026 cap at the same AMI % decides
    assert unit_verdict(Unit("studio", None, 130, bands=[Band(1, None, 147420)], chart_year=2025), source=hp) == (
        ELIGIBLE,
        "eligible on 2026 limits (ad prints 2025 limits: max $147,420), no minimum published",
    )
    # no AMI %, or a max that is not the tier's cap: no proof the max is a cap
    assert unit_verdict(Unit("studio", None, None, bands=[Band(1, None, 154440)]), source=hp)[0] == POSSIBLE
    assert unit_verdict(Unit("studio", None, 130, bands=[Band(1, None, 160000)]), source=hp)[0] == POSSIBLE
    # a lone maximum still cannot rescue an income over it
    assert unit_verdict(Unit("studio", None, 120, bands=[Band(1, None, 142560)]), source=hp)[0] == EXCLUDED


def test_listing_verdicts():
    good = Unit("studio", 2400, 130, bands=[Band(1, 82557, 154440)])
    assert listing_verdict(L([good], borough="Queens")).verdict == ELIGIBLE
    assert listing_verdict(L([good])).verdict == POSSIBLE  # borough unknown: could be the Bronx
    assert listing_verdict(L([good], borough="Bronx")).verdict == EXCLUDED
    assert listing_verdict(L([good], status="closed")).verdict == EXCLUDED
    assert listing_verdict(L([good], senior_only=True)).verdict == EXCLUDED
    assert (listing_verdict(L([good], outside_nyc=True)).verdict, listing_verdict(L([], outside_nyc=True)).reason) == (
        EXCLUDED,
        "outside NYC",
    )
    assert listing_verdict(L([])).verdict == POSSIBLE
    # not applicable yet (upcoming) or now (no status): excluded unless plainly eligible
    unsized = Unit("unknown", 2400, 130)
    assert listing_verdict(L([unsized], borough="Queens", status="upcoming")).verdict == EXCLUDED
    assert listing_verdict(L([], borough="Queens", status="upcoming")).verdict == EXCLUDED
    assert listing_verdict(L([good], borough="Queens", status="upcoming")).verdict == ELIGIBLE
    assert listing_verdict(L([good], borough="Queens", status="unknown")).verdict == EXCLUDED
    assert listing_verdict(L([unsized], borough="Queens", status="waitlist")).verdict == POSSIBLE


def test_parse_helpers():
    assert parse.size("1 Bedroom") == "1br" and parse.size("Studio") == "studio" and parse.size("2-Bedroom") == "2br"
    assert parse.money_range("$80,511.- $154,440") == (80511, 154440)
    assert parse.household_range("1-3 people") == [1, 2, 3]
    assert parse.size("1 BDR") == "1br" and parse.sizes_named("Studio and 2 BR homes") == ["studio", "2br"]
    # HPD occupancy names a size only when one unit type takes every household size given
    occ = {
        hh: parse.occupancy_size(list(range(hh[0], hh[1] + 1)))
        for hh in [(1, 3), (2, 5), (2, 4), (3, 7), (1, 2), (3, 4), (1, 5)]
    }
    assert occ == {
        (1, 3): "1br",
        (2, 5): "2br",
        (2, 4): "2br",
        (3, 7): "3br",
        (1, 2): "unknown",
        (3, 4): "unknown",
        (1, 5): "unknown",
    }
    assert parse.occupancy_fits("studio", [1, 2]) and not parse.occupancy_fits("studio", [1, 3])
    # the sizes a range may be: one type taking it all, or several types inside it
    ranges = [(1, 1), (1, 2), (1, 3), (2, 5), (1, 5)]
    sizes = {hh: parse.occupancy_sizes(list(range(hh[0], hh[1] + 1))) for hh in ranges}
    assert sizes == {
        (1, 1): ["studio", "1br"],
        (1, 2): ["studio", "1br"],
        (1, 3): ["studio", "1br"],
        (2, 5): ["2br"],
        (1, 5): ["studio", "1br", "2br"],
    }
    assert parse.occupancy_sizes([]) == []
    b = parse.bands_from_row("1-3 people", "$95,452 – $198,510", 130)
    assert b[0] == Band(1, 95452, 154440) and b[-1] == Band(3, 95452, 198510)
    assert parse.borough("Long Island City, NY 11101") == "Queens"
    assert parse.borough("Brooklyn") == "Brooklyn" and parse.borough("2401 Third Ave, Bronx, NY 10451") == "Bronx"
    # Nassau's zips sit between Queens' (Hempstead 11550, Great Neck 11021); the Rockaways' are Queens again
    assert parse.borough("151 South Franklin Street, NY 11550") is None and parse.borough("NY 11021") is None
    assert parse.borough("Far Rockaway, NY 11691") == "Queens" and parse.borough("Glen Oaks, NY 11004") == "Queens"


def test_outside_nyc():
    assert parse.outside_nyc("45 Main Street, Yonkers, NY 10701")
    assert parse.outside_nyc("151 South Franklin Street, Hempstead, NY 11550")
    assert parse.outside_nyc("30 Montgomery Street, Jersey City, NJ 07302")
    assert not parse.outside_nyc("2401 Third Ave, Bronx, NY 10451") and not parse.outside_nyc("New York, NY 10001")
    assert not parse.outside_nyc("885 Rogers Avenue") and not parse.outside_nyc(None)  # no zip: not judged


def test_change_detection(pg):
    good = Unit("studio", 2400, 130, unit_no="2A", bands=[Band(1, 82557, 154440)])
    with Session(pg) as s, s.begin():
        assert db.record_listings(s, "t", [L([good])], now=T(1)) == 1
        assert db.record_listings(s, "t", [L([good])], now=T(2)) == 0  # unchanged
        good.rent = 2500
        assert db.record_listings(s, "t", [L([good])], now=T(3)) == 1  # changed
        assert db.record_listings(s, "t", [], now=T(4)) == 1  # gone
        assert db.record_listings(s, "t", [L([good])], now=T(5)) == 1  # reopened
        types = s.scalars(select(EventRow.type).order_by(EventRow.id)).all()
    assert types == ["new", "changed", "gone", "reopened"]


def test_outside_nyc_is_a_change_and_old_fingerprints_hold(pg):
    good = Unit("studio", 2400, 130, unit_no="2A", bands=[Band(1, 82557, 154440)])
    # a listing inside NYC hashes as it did before the field existed, so adding it moves no stored fingerprint
    old = [None, None, None, False, "re-rental", [(good.key(), 2400, None, ((1, 82557, 154440),))]]
    assert db._fp(L([good], status=None)) == hashlib.sha256(json.dumps(old, default=str).encode()).hexdigest()
    with Session(pg) as s, s.begin():
        db.record_listings(s, "t", [L([good])], now=T(1))
        assert db.record_listings(s, "t", [L([good], outside_nyc=True)], now=T(2)) == 1
        detail = s.scalars(select(EventRow.detail).where(EventRow.type == "changed")).one()
    assert detail["changes"] == ["Outside NYC: False → True"]


def test_snapshot_changes(pg):
    sn = Snapshot("p", "url", "url", "No vacancies", [])
    with Session(pg) as s, s.begin():
        assert db.record_snapshots(s, "p", [sn], now=T(1)) == 1
        assert db.record_snapshots(s, "p", [sn], now=T(2)) == 0
        s2 = Snapshot("p", "url", "url", "No vacancies\n123 Main St Unit 4B Studio $2,400", ["https://x/ad.pdf"])
        assert db.record_snapshots(s, "p", [s2], now=T(3)) == 1
        ev = s.scalars(select(EventRow).where(EventRow.type == "page_changed")).one()
        assert ev.detail["added"] == ["123 Main St Unit 4B Studio $2,400"] and ev.detail["new_links"] == [
            "https://x/ad.pdf"
        ]


def test_digest_builds(pg):
    from housing_watch.notify import digest

    with Session(pg) as s, s.begin():
        db.record_listings(s, "t", [L([Unit("studio", 2400, 130, bands=[Band(1, 82557, 154440)])], borough="Queens")])
    subject, plain, _, ids = digest.build(pg)
    assert "1 eligible" in subject and "ELIGIBLE" in plain and ids
    assert digest.urgent(pg)
    assert "ELIGIBLE" in digest.send(pg, dry_run=True)
    assert digest.urgent(pg)  # a dry run marks nothing


def test_fingerprint_with_missing_rent(pg):
    lst = L([Unit("studio", 2000.0), Unit("studio", None)], borough="Queens")
    with Session(pg) as s, s.begin():
        assert db.record_listings(s, "t", [lst]) == 1


def test_every_source_runs_at_least_hourly():
    from housing_watch.adapters import load_all

    slow = {name: cls.every_hours for name, cls in load_all().items() if cls.every_hours > 1}
    assert not slow, slow


def test_money_repairs():
    assert parse.money("$ 1,5 47.67") == 1547.67  # a thousands group split by a space
    assert parse.money("$2.468") == 2468 and parse.money("$2.46") == 2.46  # dot as thousands separator
    assert parse.money("$1,500 2BR") == 1500 and parse.money("$12,345.50") == 12345.5
