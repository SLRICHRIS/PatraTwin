"""Empty ledger and malformed input checks. No field readings or dosing records."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime

import pytest

from patratwin import evidence, telemetry


def test_missing_profile_never_enables_a_twin(tmp_path):
    path = tmp_path / "empty.sqlite"
    with closing(sqlite3.connect(path)) as db:
        telemetry.initialize(db)
    with evidence.ledger(path, write=True) as db:
        evidence.initialize(db)
        evidence.initialize(db)
        evidence.require_clear_line(db, datetime.now(UTC))
    with evidence.ledger(path) as db:
        with pytest.raises(ValueError, match="No field calibration"):
            evidence.active(db, "P1", datetime.now(UTC))
        with pytest.raises(sqlite3.OperationalError):
            db.execute("DELETE FROM field_actions")


@pytest.mark.parametrize("kind", [*evidence.FIELDS, "unknown"])
def test_incomplete_input_writes_nothing(kind):
    with closing(sqlite3.connect(":memory:")) as db:
        evidence.initialize(db)
        with pytest.raises(ValueError, match="Missing or unexpected"):
            evidence.record(db, kind, {}, datetime.now(UTC))
        assert db.total_changes == 0


@pytest.mark.parametrize("value", [None, True, "2000-01-01T00:00:00", "2000-01-01T00:00:00+05:30"])
def test_timezone_is_explicit_utc(value):
    with pytest.raises(ValueError):
        evidence.stamp(value)
