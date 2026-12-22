"""Observation-only, audited replay for the F01 probe and R01 observer."""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

MAX_BYTES = 1_048_576
MAX_ROWS = 2_000
PROBE = "pt/v1/f01/probe"
VISIT = "pt/v1/r01/visit"
_COMMON = {
    "schema",
    "topic",
    "source_id",
    "event_id",
    "captured_utc",
    "plant_id",
    "map_rev",
}
_FIELDS = {
    PROBE: {"channel", "calibration_id", "raw", "moisture", "unit", "quality"},
    VISIT: {
        "visit_id",
        "image_id",
        "view_status",
        "air_C",
        "leaf_C",
        "rh_pct",
        "light_klx",
    },
}
_NUMERIC = {"map_rev", "raw", "moisture", "air_C", "leaf_C", "rh_pct", "light_klx"}
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}")
_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)", re.ASCII)


@contextmanager
def _transaction(db: sqlite3.Connection):
    """A nested call leaves commit/rollback control with its caller."""
    db.execute("SAVEPOINT pt_telemetry")
    try:
        yield
    except BaseException:
        db.execute("ROLLBACK TO pt_telemetry")
        raise
    finally:
        db.execute("RELEASE pt_telemetry")


def initialize(db: sqlite3.Connection) -> None:
    """Create the observation and provenance tables, preserving unrelated transactions."""
    with _transaction(db):
        db.execute("""
            CREATE TABLE IF NOT EXISTS telemetry_events (
                event_id TEXT PRIMARY KEY NOT NULL, kind TEXT NOT NULL,
                plant_id TEXT NOT NULL, captured_utc TEXT NOT NULL,
                received_utc TEXT NOT NULL, visit_id TEXT UNIQUE, body TEXT NOT NULL,
                UNIQUE (plant_id, kind, captured_utc)
            )""")
        # Only a newly committed collector receipt can earn this marker.
        db.execute("""CREATE TABLE IF NOT EXISTS collector_events (
                    event_id TEXT PRIMARY KEY NOT NULL)""")
        db.execute("""
            CREATE TABLE IF NOT EXISTS telemetry_audit (
                receipt INTEGER PRIMARY KEY, received_utc TEXT NOT NULL,
                event_id TEXT, status TEXT NOT NULL, detail TEXT NOT NULL,
                body TEXT
            )""")


def _utc(when: datetime) -> str:
    if not isinstance(when, datetime) or when.utcoffset() is None:
        raise ValueError("An aware clock time is required")
    return when.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _identifier(value: object) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _number(value: object, key: str, lo: float, hi: float) -> float:
    # A bool is an int subclass. Numeric strings, NaN and infinities also fail.
    if type(value) not in (float, int) or not lo <= value <= hi:
        raise ValueError(f"Invalid {key}")
    return float(value)


def normalize(data: dict, receipt: str) -> dict:
    """Validate a device record against a canonical UTC receipt timestamp."""
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    if not isinstance(receipt, str) or not _TIME.fullmatch(receipt):
        raise ValueError("Invalid receipt time")
    receipt = _utc(datetime.fromisoformat(receipt))
    p = data.copy()
    topic = p.get("topic")
    if topic not in (PROBE, VISIT) or p.get("schema") != "pt/v1":
        raise ValueError("Unknown topic or schema")
    if set(p) != _COMMON | _FIELDS[topic]:
        raise ValueError("Missing or unexpected fields")
    plant = p["plant_id"]
    if not isinstance(plant, str) or not re.fullmatch("P[1-9]", plant):
        raise ValueError("Unknown pot")
    if not _identifier(p["event_id"]) or type(p["map_rev"]) is not int or p["map_rev"] != 1:
        raise ValueError("Invalid event ID or map revision")
    ts = p["captured_utc"]
    if not isinstance(ts, str) or not _TIME.fullmatch(ts):
        raise ValueError("Use ISO UTC with seconds")
    p["captured_utc"] = _utc(datetime.fromisoformat(ts))
    if p["captured_utc"] > receipt:
        raise ValueError("Capture time is in the future")

    if topic == PROBE:
        if (
            p["source_id"] != "F01"
            or p["channel"] != f"CH0{plant[1]}"
            or p["calibration_id"] != f"CAL-{plant}-1"
        ):
            raise ValueError("Probe source, channel or calibration mismatch")
        if p["unit"] != "%" or p["quality"] not in ("ok", "invalid"):
            raise ValueError("Invalid unit or quality")
        if type(p["raw"]) is not int or not 0 <= p["raw"] <= 4095:
            raise ValueError("Invalid 12-bit raw value")
        if p["quality"] == "ok" or p["moisture"] is not None:
            p["moisture"] = _number(p["moisture"], "moisture", 0, 100)
    else:
        if p["source_id"] != "R01" or not _identifier(p["visit_id"]):
            raise ValueError("Invalid robot or visit ID")
        if p["view_status"] == "missed":
            if any(
                p[k] is not None for k in ("image_id", "air_C", "leaf_C", "rh_pct", "light_klx")
            ):
                raise ValueError("A missed view must have null measurements and image")
        elif p["view_status"] == "ok" and _identifier(p["image_id"]):
            for k, lo, hi in (
                ("air_C", -40, 85),
                ("leaf_C", -40, 85),
                ("rh_pct", 0, 100),
                ("light_klx", 0, 200),
            ):
                p[k] = _number(p[k], k, lo, hi)
        else:
            raise ValueError("Invalid view or image ID")
    return p


def _record(db: sqlite3.Connection, p: dict, received: str) -> tuple[str, str]:
    body = json.dumps(p, sort_keys=True, allow_nan=False)
    kind = "probe" if p["topic"] == PROBE else "visit"
    # Claim the event and time slot atomically. Readers never observe an
    # intermediate projection, including when two writers claim the same ID.
    cursor = db.execute(
        """INSERT INTO telemetry_events
           (event_id, kind, plant_id, captured_utc, received_utc, visit_id, body)
           VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING""",
        (
            p["event_id"],
            kind,
            p["plant_id"],
            p["captured_utc"],
            received,
            p.get("visit_id"),
            body,
        ),
    )
    if not cursor.rowcount:
        old = db.execute(
            "SELECT body FROM telemetry_events WHERE event_id = ?", (p["event_id"],)
        ).fetchone()
        if old and old[0] == body:
            return "duplicate", "Same canonical payload"
        return "conflict", "Event ID, visit ID or capture slot already claimed"
    newer = db.execute(
        """SELECT 1 FROM telemetry_events
           WHERE plant_id = ? AND kind = ? AND captured_utc > ? LIMIT 1""",
        (p["plant_id"], kind, p["captured_utc"]),
    ).fetchone()
    return ("late", "History only") if newer else ("accepted", "New head")


def ingest(db: sqlite3.Connection, payload: dict, received_at: datetime) -> str:
    """Record a receipt, including rejections, without altering the input."""
    received = _utc(received_at)
    event_id = payload.get("event_id") if isinstance(payload, dict) else None
    body = None
    with _transaction(db):
        try:
            if not isinstance(payload, dict):
                raise TypeError("Expected one object")
            wire = json.dumps(payload, allow_nan=False)
            if len(wire) > 4096:
                raise ValueError("Event too large")
            body = wire
            normalized = normalize(payload, received)
        except (ValueError, TypeError, RecursionError, OverflowError) as exc:
            status, detail = "rejected", str(exc)[:160]
        else:
            status, detail = _record(db, normalized, received)
        db.execute(
            """INSERT INTO telemetry_audit (received_utc, event_id, status, detail, body)
               VALUES (?, ?, ?, ?, ?)""",
            (
                received,
                event_id if _identifier(event_id) else None,
                status,
                detail,
                body,
            ),
        )
    return status


def latest(
    db: sqlite3.Connection, plant_id: str, kind: str, *, as_of: datetime | None = None
) -> dict | None:
    """Return the latest known state, including bad quality and missed visits."""
    if kind not in ("probe", "visit") or not re.fullmatch("P[1-9]", plant_id):
        raise ValueError("Unknown plant or kind")
    cutoff = _utc(as_of if as_of is not None else datetime.now(UTC))
    row = db.execute(
        """SELECT body FROM telemetry_events
           WHERE plant_id = ? AND kind = ? AND captured_utc <= ? AND received_utc <= ?
           ORDER BY captured_utc DESC LIMIT 1""",
        (plant_id, kind, cutoff, cutoff),
    ).fetchone()
    return json.loads(row[0]) if row else None


def _unique_object(pairs: list[tuple]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON keys")
    return obj


def decode_json(text: str) -> dict:
    """Decode one JSON object with unique keys and finite numbers."""

    def reject_constant(_name: str):
        raise ValueError("Non-standard JSON number")

    try:
        obj = json.loads(text, object_pairs_hook=_unique_object, parse_constant=reject_constant)
        if not isinstance(obj, dict):
            raise ValueError("Expected a JSON object")
        # Overflowing numeric exponents can produce infinities without parse_constant.
        json.dumps(obj, allow_nan=False)
        return obj
    except (RecursionError, ValueError) as exc:
        raise ValueError("Invalid JSON object") from exc


def reject_transport(db: sqlite3.Connection, received_at: datetime, reason: str) -> str:
    """Keep a bounded failure reason without storing malformed network data."""
    with _transaction(db):
        db.execute(
            """INSERT INTO telemetry_audit (received_utc, status, detail)
               VALUES (?, 'rejected', ?)""",
            (_utc(received_at), reason[:160]),
        )
    return "rejected"


def _csv_record(row: dict) -> dict:
    if None in row or None in row.values():
        raise ValueError("CSV row has the wrong number of fields")
    allowed = _COMMON | _FIELDS.get(row.get("topic"), set())
    result = {}
    for k, v in row.items():
        if not v and k not in allowed:
            continue
        if k in _NUMERIC and re.fullmatch(r"-?(0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?", v):
            result[k] = json.loads(v)
        else:
            result[k] = v or None
    return result


def replay(db: sqlite3.Connection, text: str, fmt: str, received_at: datetime) -> dict[str, int]:
    """Import one bounded UTF-8 batch. Syntax errors roll back the whole file."""
    if len(text) > MAX_BYTES or len(text.encode("utf-8")) > MAX_BYTES or "\x00" in text:
        raise ValueError("Invalid or oversized file")
    stream = io.StringIO(text.removeprefix("\ufeff"), newline="")
    counts = Counter()
    try:
        if fmt == "jsonl":
            records = (decode_json(line) for line in stream if line.strip())
        elif fmt == "csv":
            reader = csv.DictReader(stream, strict=True)
            headers = reader.fieldnames or []
            allowed = _COMMON | _FIELDS[PROBE] | _FIELDS[VISIT]
            if not _COMMON <= set(headers) <= allowed or len(set(headers)) != len(headers):
                raise ValueError("Invalid CSV header")
            records = (_csv_record(row) for row in reader)
        else:
            raise ValueError("Use jsonl or csv")
        with _transaction(db):
            for n, record in enumerate(records, 1):
                if n > MAX_ROWS:
                    raise ValueError("Too many records")
                counts[ingest(db, record, received_at)] += 1
            if not counts:
                raise ValueError("No records found")
    except (csv.Error, RecursionError, json.JSONDecodeError) as exc:
        raise ValueError("Malformed telemetry file") from exc
    return dict(counts)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path, help="UTF-8 .jsonl or .csv input")
    parser.add_argument("--db", type=Path, required=True, help="Local SQLite telemetry database")
    args = parser.parse_args()
    try:
        with args.file.open("rb") as f:
            raw = f.read(MAX_BYTES + 1)
        with closing(sqlite3.connect(args.db)) as db:
            initialize(db)
            print(
                json.dumps(
                    replay(
                        db,
                        raw.decode("utf-8"),
                        args.file.suffix[1:].lower(),
                        datetime.now(UTC),
                    ),
                    sort_keys=True,
                )
            )
    except (ValueError, OSError, sqlite3.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
