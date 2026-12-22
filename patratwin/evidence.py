"""Private field evidence linked to existing telemetry. No network or actuator access."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass, fields, replace
from datetime import datetime, timedelta
from pathlib import Path

from . import balance, telemetry, tomato
from .advice import Response
from .twins import PLANTS, PROBE_LIMIT, captured

# Only the local operator process can import reviewed evidence. There are
# deliberately no default crop thresholds, calibration curves or loss rates.
CULTIVATION_FIELDS = {
    "crop": [f.name for f in fields(tomato.Crop)]
    + (
        "cycle_id reviewer evidence_id station_id minimum_ml increment_ml "
        "response_upper_minutes max_reference_error_ml"
    ).split(),
    "climate": (
        "plant_id profile_id event_id station_id captured_utc air_c rh_pct radiation_w_m2"
    ).split(),
    "weighing": (
        "plant_id profile_id event_id scale_id evidence_id reviewer purpose before_id after_id "
        "start_utc end_utc start_g end_g nonwater_g density_g_ml drainage_ml undisturbed no_water"
    ).split(),
}

FIELDS = {
    **CULTIVATION_FIELDS,
    "profile": (
        "profile_id plant_id calibration_id map_rev reviewer evidence_id valid_from valid_until "
        "index_min index_max storage_min_ml storage_max_ml probe_sd_ml process_sd_ml_sqrt_h "
        "et_ml_h drainage_ml_h lower_ml target_ml upper_ml cap_ml settle_minutes"
    ).split(),
    "start": "profile_id plant_id command_id valve_id before_id started_utc operator".split(),
    "verified": (
        "profile_id plant_id command_id stopped_utc delivered_ml drainage_ml after_id "
        "isolated settled meter_id reviewer"
    ).split(),
    "fault": "profile_id plant_id command_id reason_code reviewer".split(),
}


@contextmanager
def ledger(path: str | Path, *, write: bool = False):
    """Use an existing collector ledger and a consistent, short transaction."""
    uri = Path(path).resolve(strict=True).as_uri() + ("?mode=rw" if write else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, timeout=3)) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA foreign_keys=ON")
        if not write:
            db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        db.execute("SELECT event_id, received_utc FROM telemetry_events LIMIT 0")
        yield db


def initialize(db: sqlite3.Connection):
    for sql in (
        """CREATE TABLE IF NOT EXISTS field_profiles (
        id TEXT PRIMARY KEY NOT NULL, plant TEXT NOT NULL, registered TEXT NOT NULL,
        body TEXT NOT NULL, UNIQUE(plant,registered))""",
        """CREATE TABLE IF NOT EXISTS field_actions (
        command TEXT PRIMARY KEY NOT NULL, profile TEXT NOT NULL, started TEXT NOT NULL,
        recorded TEXT NOT NULL, body TEXT NOT NULL, UNIQUE(started), CHECK(started<=recorded))""",
        """CREATE TABLE IF NOT EXISTS field_outcomes (
        command TEXT PRIMARY KEY NOT NULL, reviewed TEXT NOT NULL, status TEXT NOT NULL,
        body TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS field_models (
        id TEXT PRIMARY KEY NOT NULL, profile TEXT NOT NULL, fitted TEXT NOT NULL,
        artifact TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS field_reviews (
        profile TEXT NOT NULL, when_utc TEXT NOT NULL, model TEXT, reviewer TEXT NOT NULL,
        PRIMARY KEY(profile,when_utc))""",
    ):
        db.execute(sql)


def require(ok: bool, reason: str):
    if not ok:
        raise ValueError(reason)


def stamp(value: str) -> datetime:
    require(isinstance(value, str) and telemetry._TIME.fullmatch(value), "Use ISO UTC timestamps")
    return datetime.fromisoformat(value)


def identifier(value):
    require(telemetry._identifier(value), "Invalid evidence identifier")
    return value


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, allow_nan=False, separators=(",", ":"))


def check_fields(kind: str, data: dict):
    require(
        isinstance(kind, str)
        and kind in FIELDS
        and isinstance(data, dict)
        and set(data) == set(FIELDS[kind]),
        "Missing or unexpected fields",
    )
    require(data["plant_id"] in PLANTS, "Unknown pot")
    for name in data:
        if name.endswith("_id") or name in ("operator", "reviewer", "reason_code"):
            identifier(data[name])


@dataclass(frozen=True)
class Profile:
    plant: str
    id: str
    start: datetime
    end: datetime
    cal: balance.Calibration
    et_rate: float
    drain_rate: float
    lower: float
    target: float
    upper: float
    cap: float
    settle: timedelta

    @classmethod
    def parse(cls, data: dict) -> Profile:
        check_fields("profile", data)
        plant = data["plant_id"]
        require(type(data["map_rev"]) is int and data["map_rev"] == 1, "Check pot mapping")
        require(data["calibration_id"] == f"CAL-{plant}-1", "Check probe calibration")
        cal = balance.Calibration(**{k: data[k] for k in balance.Calibration.__dataclass_fields__})
        start, end = stamp(data["valid_from"]), stamp(data["valid_until"])
        require(start < end, "Invalid profile validity period")
        et, drain, low, target, upper, cap, minutes = (
            balance._nonnegative(data[key], key)
            for key in (
                "et_ml_h",
                "drainage_ml_h",
                "lower_ml",
                "target_ml",
                "upper_ml",
                "cap_ml",
                "settle_minutes",
            )
        )
        require(
            cal.storage_min_ml <= low < target < upper <= cal.storage_max_ml,
            "Check the reviewed storage bounds",
        )
        require(0 < cap <= cal.storage_max_ml and minutes > 0, "Invalid cap or settling time")
        require(minutes < (end - start).total_seconds() / 60, "Invalid settling time")
        settle = timedelta(minutes=minutes)
        require(settle > timedelta(0) and settle < end - start, "Invalid settling time")
        return cls(
            plant, data["profile_id"], start, end, cal, et, drain, low, target, upper, cap, settle
        )


def active(db, plant: str, now: datetime) -> Profile:
    require(plant in PLANTS, "Unknown pot")
    require(
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='field_profiles'"
        ).fetchone(),
        "Register a reviewed field calibration on the local ledger.",
    )
    row = db.execute(
        "SELECT body, registered, id FROM field_profiles WHERE plant=? "
        "ORDER BY registered DESC LIMIT 1",
        (plant,),
    ).fetchone()
    require(row, "No field calibration for this pot.")
    p = Profile.parse(telemetry.decode_json(row[0]))
    registered = stamp(row[1])
    require(
        p.id == row[2] and p.plant == plant and p.start <= registered <= now < p.end,
        "Review the calibration validity period.",
    )
    # The declaration can precede registration by one probe freshness interval.
    # Never carry observations across a profile change or fault inspection.
    return replace(p, start=registered)


def _probe(db, p, event_id, now):
    row = db.execute(
        "SELECT body, received_utc, captured_utc FROM telemetry_events "
        "JOIN collector_events USING(event_id) "
        "WHERE event_id=? AND plant_id=? AND kind='probe' AND received_utc<=?",
        (event_id, p.plant, telemetry._utc(now)),
    ).fetchone()
    require(row, "Missing live collector probe evidence")
    e = telemetry.normalize(telemetry.decode_json(row[0]), row[1])
    require(
        e["event_id"] == event_id
        and e["topic"] == telemetry.PROBE
        and e["plant_id"] == p.plant
        and e["captured_utc"] == row[2]
        and e["quality"] == "ok"
        and p.start <= captured(e) < p.end,
        "Unusable or mismatched probe evidence",
    )
    return captured(e), p.cal.to_ml(e["moisture"])


def response(db, p: Profile, start: dict, end: dict, now: datetime) -> Response:
    """Verify the dose against two actual probes and an independent meter."""
    check_fields("start", start)
    check_fields("verified", end)
    require(
        start["plant_id"] == end["plant_id"] == p.plant
        and start["profile_id"] == end["profile_id"] == p.id
        and start["command_id"] == end["command_id"]
        and start["valve_id"] == "V0" + p.plant[1],
        "Mismatched dose evidence",
    )
    require(end["isolated"] is True and end["settled"] is True, "Unverified delivery")
    began, stopped = stamp(start["started_utc"]), stamp(end["stopped_utc"])
    t0, before = _probe(db, p, start["before_id"], began)
    t1, after = _probe(db, p, end["after_id"], now)
    require(
        t0 <= began < stopped < t1 <= now
        and began - t0 <= PROBE_LIMIT
        and p.settle <= t1 - stopped <= p.settle + 2 * PROBE_LIMIT,
        "Dose timing or settling check failed",
    )
    # The operator must identify the second post-soak observation. Never
    # skip an earlier invalid or unstable reading to select a favourable pair.
    pair = db.execute(
        "SELECT event_id FROM telemetry_events JOIN collector_events USING(event_id) "
        "WHERE plant_id=? AND kind='probe' "
        "AND captured_utc BETWEEN ? AND ? AND received_utc<=? ORDER BY captured_utc LIMIT 2",
        (p.plant, telemetry._utc(stopped + p.settle), telemetry._utc(t1), telemetry._utc(now)),
    ).fetchall()
    require(
        len(pair) == 2 and pair[1][0] == end["after_id"],
        "Use the second post-soak reading within the verification window",
    )
    t, previous = _probe(db, p, pair[0][0], now)
    require(
        t >= stopped + p.settle
        and t1 - t <= PROBE_LIMIT
        and abs(previous - after) <= 2 * p.cal.probe_sd_ml,
        "Post-dose probe has not settled",
    )
    quantity = balance._nonnegative(end["delivered_ml"], "delivered_ml")
    drainage = balance._nonnegative(end["drainage_ml"], "drainage_ml")
    require(0 < quantity <= p.cap and drainage <= quantity, "Inspect delivery or drainage")
    hours = (t1 - t0).total_seconds() / 3600
    prior = balance.advance(
        balance.State(before, p.cal.probe_sd_ml**2),
        p.cal,
        hours=hours,
        inflow_ml=quantity,
        drainage_ml=drainage,
        et_ml=p.et_rate * hours,
    )
    # A gross mass discrepancy cannot be promoted as a verified response.
    require(
        abs(prior.ml - after) <= 3 * (prior.variance + p.cal.probe_sd_ml**2) ** 0.5,
        "Meter and probe disagree. Inspect the water path.",
    )
    require(
        2 * 2**0.5 * p.cal.probe_sd_ml < after - before <= quantity,
        "Unresolved or nonphysical response. Inspect before continuing.",
    )
    return Response(p.plant, start["command_id"], began, t1, before, after, quantity)


def require_clear_line(db, began: datetime):
    """Reserve the shared meter through review, across all pots and profiles.

    A fault has no verified stop. A subsequent profile registration for the
    affected pot is the operator's post-inspection recovery boundary.
    """
    cutoff = telemetry._utc(began)
    blocked = db.execute(
        """SELECT 1 FROM field_actions a
           LEFT JOIN field_outcomes o USING(command)
           WHERE o.command IS NULL OR o.reviewed >= ?
              OR (o.status != 'verified' AND NOT EXISTS (
                  SELECT 1 FROM field_profiles old JOIN field_profiles new USING(plant)
                  WHERE old.id = a.profile AND new.registered > o.reviewed
                    AND new.registered <= ?
              )) LIMIT 1""",
        (cutoff, cutoff),
    ).fetchone()
    require(not blocked, "Shared meter pending review, fault inspection or clock correction")


def record(db, kind: str, data: dict, now: datetime) -> str:
    """Append exactly once under the caller's IMMEDIATE transaction."""
    check_fields(kind, data)
    require(kind not in CULTIVATION_FIELDS, "Use the cultivation evidence recorder.")
    when, plant, body = telemetry._utc(now), data["plant_id"], canonical(data)
    if kind == "profile":
        prof = Profile.parse(data)
        table, key, val = "field_profiles", "id", prof.id
    else:
        table = "field_actions" if kind == "start" else "field_outcomes"
        key, val = "command", data["command_id"]
    existing = db.execute(f"SELECT body FROM {table} WHERE {key}=?", (val,)).fetchone()
    if existing:
        require(existing[0] == body, "Conflicting immutable record")
        return "duplicate"
    if kind == "profile":
        require(
            prof.start <= now < prof.end
            and now - prof.start <= PROBE_LIMIT
            and prof.end - now > prof.settle,
            "Register a current profile within two minutes of its validity start",
        )
        prev = db.execute(
            "SELECT MAX(registered) FROM field_profiles WHERE plant=?", (plant,)
        ).fetchone()[0]
        declared = telemetry._utc(prof.start)
        require(prev is None or prev < declared, "Check the ledger clock")
        pending = db.execute(
            "SELECT 1 FROM field_actions a JOIN field_profiles p ON a.profile=p.id "
            "LEFT JOIN field_outcomes o USING(command) WHERE p.plant=? "
            "AND (o.command IS NULL OR o.reviewed>=?)",
            (plant, declared),
        ).fetchone()
        require(not pending, "Reconcile pending delivery before changing profile")
        db.execute("INSERT INTO field_profiles VALUES(?,?,?,?)", (val, plant, when, body))
    elif kind == "fault":
        action = db.execute(
            "SELECT a.profile,p.plant FROM field_actions a JOIN field_profiles p ON a.profile=p.id "
            "WHERE a.command=? AND a.recorded<=?",
            (val, when),
        ).fetchone()
        require(action == (data["profile_id"], plant), "Unknown or mismatched action")
        db.execute("INSERT INTO field_outcomes VALUES(?,?,?,?)", (val, when, kind, body))
    else:
        p = active(db, plant, now)
        require(p.id == data["profile_id"], "Inactive profile")
        if kind == "start":
            began = stamp(data["started_utc"])
            require(data["valve_id"] == "V0" + plant[1], "Wrong valve")
            require(
                p.start <= began <= now and now - began <= PROBE_LIMIT,
                "Register the start within two minutes under the current profile",
            )
            require_clear_line(db, began)
            t, _ = _probe(db, p, data["before_id"], began)
            require(t <= began and began - t <= PROBE_LIMIT, "Stale pre-dose evidence")
            cutoff = telemetry._utc(began)
            latest = db.execute(
                "SELECT event_id FROM telemetry_events JOIN collector_events USING(event_id) "
                "WHERE plant_id=? AND kind='probe' AND captured_utc<=? AND received_utc<=? "
                "ORDER BY captured_utc DESC LIMIT 1",
                (plant, cutoff, cutoff),
            ).fetchone()
            require(
                latest and latest[0] == data["before_id"],
                "Require latest pre-dose reading",
            )
            db.execute(
                "INSERT INTO field_actions(command,profile,started,recorded,body) VALUES(?,?,?,?,?)",
                (val, p.id, cutoff, when, body),
            )
        else:
            action = db.execute(
                "SELECT body FROM field_actions WHERE command=? AND recorded<=?", (val, when)
            ).fetchone()
            require(action, "Missing delivery start")
            response(db, p, telemetry.decode_json(action[0]), data, now)
            db.execute("INSERT INTO field_outcomes VALUES(?,?,?,?)", (val, when, kind, body))
    return "recorded"


@dataclass(frozen=True)
class Delivery:
    result: Response
    reviewed: datetime
    stopped: datetime


def history(db, p: Profile, now: datetime) -> list[Delivery]:
    """Return only evidence known at the cutoff, holding on unresolved actions."""
    cutoff = telemetry._utc(now)
    rows = db.execute(
        "SELECT a.body,o.body,o.status,o.reviewed FROM field_actions a "
        "LEFT JOIN field_outcomes o ON a.command=o.command AND o.reviewed<=? "
        "WHERE a.profile=? AND a.recorded<=? ORDER BY a.started",
        (cutoff, p.id, cutoff),
    )
    result = []
    for start, end, status, when in rows:
        require(
            status == "verified",
            "Watering is pending or faulted. Reconcile the local record.",
        )
        evidence = telemetry.decode_json(end)
        verified = stamp(when)
        event = response(db, p, telemetry.decode_json(start), evidence, verified)
        require(not result or result[-1].reviewed < event.started_at, "Overlapping water records")
        result.append(Delivery(event, verified, stamp(evidence["stopped_utc"])))
    return result
