"""Empty ledger, clock boundaries and rejection paths. No measured outcomes."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from patratwin import evidence, surveillance, telemetry
from patratwin.telemetry import _utc


@pytest.fixture
def ledger():
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA foreign_keys=ON")
        telemetry.initialize(db)
        evidence.initialize(db)
        yield db


def test_missing_surveillance_is_not_permission_to_release(ledger):
    with pytest.raises(ValueError, match="surveillance"):
        surveillance.blocked(ledger, None, "missing", datetime.now(UTC))


def test_empty_migration_is_idempotent_and_records_no_performance(ledger):
    now = datetime.now(UTC)
    scope = SimpleNamespace(id="missing", plant="P1", start=now - timedelta(days=1))
    for _ in range(2):
        surveillance.initialize(ledger)
        assert surveillance.observe(ledger, scope, now) == {"scored": 0, "excluded": 0}
    assert not surveillance.blocked(ledger, scope, "missing", now)
    for variant in ("probe", "robot"):
        status = surveillance.monitoring(ledger, scope, "missing", variant, 1.0, now)
        assert status.count == 0 and status.coverage is None
    with pytest.raises(ValueError, match="variant"):
        surveillance.monitoring(ledger, scope, "missing", "unknown", 1, now)
    with pytest.raises(ValueError, match="aware"):
        surveillance.observe(ledger, scope, now.replace(tzinfo=None))
    assert ledger.total_changes == 0


def test_without_collector_evidence_there_can_be_no_endpoint(ledger):
    now = datetime.now(UTC)
    anchor = now - timedelta(hours=1)
    scope = SimpleNamespace(id="missing", plant="P1", start=anchor, end=now)
    with pytest.raises(ValueError, match="Missing collector endpoint"):
        surveillance._endpoint(ledger, scope, anchor, anchor, "unknown", now)
    with pytest.raises(ValueError, match="Stale"):
        surveillance._endpoint(ledger, scope, anchor, now, "unknown", now)
    assert ledger.total_changes == 0


def test_waits_past_inclusive_jitter_and_late_registration():
    target = datetime.now(UTC)
    last_start = target + timedelta(seconds=15, minutes=2)
    assert not surveillance.mature(target, target)
    assert not surveillance.mature(target, last_start)
    assert surveillance.mature(target, last_start + timedelta(microseconds=1))


def test_same_overlapping_and_out_of_order_anchors_are_ineligible():
    at = datetime.now(UTC)
    assert surveillance._separated(None, at)
    for delta in (-1, 0, 30, 60, 61):
        assert not surveillance._separated(_utc(at), at + timedelta(minutes=delta))
    assert surveillance._separated(_utc(at), at + timedelta(minutes=61, microseconds=1))


def test_out_of_order_receipts_cannot_change_the_issue_cutoff():
    at = datetime.now(UTC)
    limit = at + timedelta(minutes=2)
    tick = timedelta(microseconds=1)
    surveillance._check_receipt(at, limit, limit, issue=True)
    surveillance._check_receipt(at, limit, limit - tick, issue=False)
    with pytest.raises(ValueError, match="latest"):
        surveillance._check_receipt(at, limit, limit - tick, issue=True)
    with pytest.raises(ValueError, match="latest"):
        surveillance._check_receipt(at, limit, limit, issue=False)
    for invalid in (at - tick, limit + tick):
        with pytest.raises(ValueError, match="receipt tolerance"):
            surveillance._check_receipt(at, invalid, limit, issue=True)
