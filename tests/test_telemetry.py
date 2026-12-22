"""Telemetry contract, replay and transaction tests."""

import csv
import io
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest

from patratwin import telemetry as t

NOW = datetime(2025, 1, 1, 5, tzinfo=UTC)
_KEYS = {"schema": "pt/v1", "map_rev": 1, "plant_id": "P5", "captured_utc": "2025-01-01T04:29:00Z"}
FIRST = _KEYS | {
    "event_id": "boundary-0",
    "source_id": "F01",
    "topic": t.PROBE,
    "channel": "CH05",
    "calibration_id": "CAL-P5-1",
    "quality": "ok",
    "raw": 0,
    "unit": "%",
    "moisture": 0,
}
SECOND = FIRST | {
    "event_id": "boundary-1",
    "captured_utc": "2025-01-01T04:30:00Z",
    "raw": 4095,
    "moisture": 100,
}
VISIT = _KEYS | {
    "event_id": "boundary-2",
    "source_id": "R01",
    "topic": t.VISIT,
    "visit_id": "v1",
    "air_C": -40,
    "leaf_C": 85,
    "rh_pct": 100,
    "light_klx": 0,
    "image_id": "i1",
    "view_status": "ok",
}
MISSED = VISIT | {
    "event_id": "boundary-3",
    "plant_id": "P3",
    "visit_id": "v2",
    "view_status": "missed",
    **dict.fromkeys(("image_id", "air_C", "leaf_C", "rh_pct", "light_klx")),
}
BATCH = "".join(json.dumps(p) + "\n" for p in (FIRST, VISIT, SECOND, MISSED))


@pytest.fixture
def db():
    with closing(sqlite3.connect(":memory:")) as con:
        t.initialize(con)
        yield con


def test_replay_and_restart(tmp_path):
    path = tmp_path / "replay.db"
    with closing(sqlite3.connect(path)) as db:
        t.initialize(db)
        assert t.replay(db, BATCH, "jsonl", NOW) == {"accepted": 4}
    with closing(sqlite3.connect(path)) as db:
        t.initialize(db)
        assert t.replay(db, BATCH, "jsonl", NOW) == {"duplicate": 4}
        assert t.latest(db, "P5", "probe")["moisture"] == 100.0
        assert t.latest(db, "P3", "visit")["view_status"] == "missed"
        assert t.latest(db, "P5", "visit")["leaf_C"] == 85
        assert t.latest(db, "P6", "visit") is None
        assert db.execute("SELECT COUNT(*) FROM telemetry_events").fetchone()[0] == 4
        assert db.execute("SELECT COUNT(*) FROM telemetry_audit").fetchone()[0] == 8


def test_late_duplicate_and_conflict_do_not_change_head(db):
    assert t.ingest(db, SECOND, NOW) == "accepted"
    assert t.ingest(db, FIRST, NOW) == "late"
    same = SECOND | {"captured_utc": "2025-01-01T04:30:00.000+00:00", "moisture": 100.0}
    assert t.ingest(db, same, NOW) == "duplicate"
    assert t.ingest(db, SECOND | {"moisture": 45}, NOW) == "conflict"
    assert t.ingest(db, SECOND | {"event_id": "collision"}, NOW) == "conflict"
    assert t.latest(db, "P5", "probe")["event_id"] == SECOND["event_id"]
    assert t.ingest(db, VISIT, NOW) == "accepted"
    repeated = VISIT | {"event_id": "other", "plant_id": "P8"}
    assert t.ingest(db, repeated, NOW) == "conflict"
    assert t.latest(db, "P8", "visit") is None


def test_bad_reading_replaces_prior_good_reading(db):
    assert t.ingest(db, FIRST, NOW) == "accepted"
    bad = SECOND | {"quality": "invalid", "moisture": None}
    assert t.ingest(db, bad, NOW) == "accepted"
    assert t.latest(db, "P5", "probe")["quality"] == "invalid"
    assert t.latest(db, "P5", "probe")["moisture"] is None


@pytest.mark.parametrize(
    "changes",
    [
        {"schema": "pt/v2"},
        {"source_id": "R01"},
        {"raw": 4096},
        {"raw": True},
        {"plant_id": "P0"},
        {"plant_id": "P10"},
        {"event_id": "=A1"},
        {"channel": "CH04"},
        {"calibration_id": "CAL-P4-1"},
        {"map_rev": True},
        {"map_rev": 2},
        {"topic": "pt/v1/f01/dose/cmd"},
        {"valve_id": "V05"},
        {"unit": "mL"},
        {"quality": "bad"},
        {"moisture": -1},
        {"moisture": "0"},
        {"moisture": True},
        {"moisture": None},
        {"moisture": float("nan")},
        {"captured_utc": "2025-01-01T04:29:00"},
        {"captured_utc": "2025-01-01T04:29:00+01:00"},
        {"captured_utc": "2025-01-01T05:00:00.000001Z"},
        {"captured_utc": "2025-02-30T01:30:00Z"},
    ],
)
def test_reject_invalid_probe_without_projection(db, changes):
    assert t.ingest(db, FIRST | changes, NOW) == "rejected"
    assert t.latest(db, "P5", "probe") is None
    assert db.execute("SELECT status FROM telemetry_audit").fetchone()[0] == "rejected"


@pytest.mark.parametrize(
    "changes",
    [
        {"source_id": "F01"},
        {"air_C": float("inf")},
        {"rh_pct": 101},
        {"light_klx": -1},
        {"leaf_C": None},
        {"view_status": "missed"},
        {"image_id": "../path"},
        {"visit_id": None},
    ],
)
def test_reject_invalid_visit(db, changes):
    assert t.ingest(db, VISIT | changes, NOW) == "rejected"
    assert t.latest(db, "P5", "visit") is None


def test_snapshot_excludes_late_arrivals_and_future_capture(db):
    t.ingest(db, FIRST, NOW)
    t.ingest(db, SECOND, NOW + timedelta(minutes=1))
    assert t.latest(db, "P5", "probe", as_of=NOW - timedelta(seconds=1)) is None
    assert t.latest(db, "P5", "probe", as_of=NOW)["event_id"] == FIRST["event_id"]
    with pytest.raises(ValueError, match="aware"):
        t.ingest(db, VISIT, NOW.replace(tzinfo=None))


def test_mixed_csv_with_bom_and_blanks(db):
    data = io.StringIO()
    writer = csv.DictWriter(data, fieldnames=sorted(set(FIRST) | set(VISIT)))
    writer.writeheader()
    writer.writerows([FIRST, SECOND, VISIT, MISSED])
    assert t.replay(db, "\ufeff" + data.getvalue(), "csv", NOW) == {"accepted": 4}
    assert t.replay(db, BATCH, "jsonl", NOW) == {"duplicate": 4}


@pytest.mark.parametrize(
    ("text", "fmt"),
    [
        (BATCH + "{", "jsonl"),
        (BATCH + '{"e":1,"e":2}', "jsonl"),
        ("x,x\n1,2", "csv"),
        ("", "jsonl"),
        ("\x00", "jsonl"),
        ("", "txt"),
        ("x" * (t.MAX_BYTES + 1), "jsonl"),
        (("{}\n" * (t.MAX_ROWS + 1)), "jsonl"),
    ],
)
def test_bad_file_is_atomic(db, text, fmt):
    with pytest.raises(ValueError):
        t.replay(db, text, fmt, NOW)
    for table in ("telemetry_audit", "telemetry_events"):
        assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_explicit_parent_transaction_can_rollback(db):
    db.execute("BEGIN")
    t.initialize(db)
    t.replay(db, BATCH, "jsonl", NOW)
    db.rollback()
    assert t.latest(db, "P5", "probe") is None
