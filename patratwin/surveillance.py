"""Score logged forecasts exactly once, using only private collector evidence."""

import hashlib
from datetime import datetime, timedelta
from sqlite3 import Connection

from . import monitor, telemetry
from .evidence import Profile, identifier, require, stamp
from .forecast import HORIZON
from .hybrid import WINDOW_GAP
from .telemetry import _utc
from .twins import PROBE_LIMIT

ENGINE = "pt-engine/v2"
JITTER = timedelta(seconds=15)
MAX_GAP = timedelta(seconds=90)


def initialize(db: Connection) -> None:
    """Called inside the local operator transaction, including on a fresh ledger."""
    db.execute("""CREATE TABLE IF NOT EXISTS field_decisions (
        id TEXT PRIMARY KEY NOT NULL, plant TEXT NOT NULL, assessed TEXT NOT NULL,
        body TEXT NOT NULL)""")
    db.execute("""CREATE INDEX IF NOT EXISTS decisions_by_plant
        ON field_decisions(plant,assessed)""")
    db.execute("""CREATE TABLE IF NOT EXISTS field_scores (
        decision_id TEXT PRIMARY KEY NOT NULL REFERENCES field_decisions(id),
        profile TEXT NOT NULL, model TEXT NOT NULL, variant TEXT NOT NULL,
        anchor TEXT NOT NULL, scored TEXT NOT NULL, base_margin_ml REAL NOT NULL,
        issued_margin_ml REAL NOT NULL, endpoint_id TEXT, error_ml REAL, reason TEXT,
        CHECK(variant IN ('probe','robot')),
        CHECK(base_margin_ml>0 AND issued_margin_ml>=base_margin_ml),
        CHECK((reason IS NULL AND error_ml IS NOT NULL AND endpoint_id IS NOT NULL)
           OR (reason IS NOT NULL AND error_ml IS NULL AND endpoint_id IS NULL)))""")
    db.execute("CREATE INDEX IF NOT EXISTS score_clock ON field_scores(profile,scored)")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS eligible_anchor
        ON field_scores(profile,model,variant,anchor) WHERE reason IS NULL""")


def _ready(db: Connection) -> None:
    require(
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='field_scores'"
        ).fetchone(),
        "Initialise field surveillance on the private ledger.",
    )


def _live_clock(db, p, now):
    """A live gate must never skip an alarm or reuse a decision from the future."""
    last_score, last_decision = db.execute(
        """SELECT (SELECT MAX(scored) FROM field_scores WHERE profile=?),
           (SELECT MAX(assessed) FROM field_decisions WHERE plant=?)""",
        (p.id, p.plant),
    ).fetchone()
    cutoff = _utc(now)
    require(
        all(last is None or last <= cutoff for last in (last_score, last_decision)),
        "Correct the ledger clock before monitoring or releasing a model.",
    )


def _check_receipt(at: datetime, received: datetime, checked: datetime, *, issue: bool):
    # The collector can store late events. A delayed watch run must not convert
    # an arbitrarily old backfill into a live series.
    require(at <= received <= at + PROBE_LIMIT, "Probe outside the receipt tolerance.")
    require((received <= checked) == issue, "Issue probe was not the latest known reading.")


def _endpoint(db, p, anchor, checked, probe_id, now) -> tuple[str, float]:
    target = anchor + HORIZON
    require(p.start <= anchor and target < p.end, "Outside calibration validity.")
    require(anchor <= checked <= anchor + PROBE_LIMIT, "Stale or future issue probe.")
    rows = db.execute(
        """SELECT event_id,captured_utc,received_utc,body FROM telemetry_events
           INNER JOIN collector_events USING(event_id)
           WHERE plant_id=? AND kind='probe' AND captured_utc BETWEEN ? AND ?
           AND received_utc<=? ORDER BY captured_utc""",
        (p.plant, _utc(anchor), _utc(target + JITTER), _utc(now)),
    )
    previous = endpoint = None
    for key, captured, received, body in rows:
        event = telemetry.normalize(telemetry.decode_json(body), received)
        require(
            (event["event_id"], event["plant_id"], event["topic"], event["captured_utc"])
            == (key, p.plant, telemetry.PROBE, captured)
            and event["quality"] == "ok",
            "Invalid or mismatched collector evidence.",
        )
        at = stamp(captured)
        _check_receipt(at, stamp(received), checked, issue=previous is None)
        if previous is None:
            require(at == anchor and key == probe_id, "No matching probe known at issue.")
        else:
            require(timedelta(0) < at - previous <= MAX_GAP, "Probe continuity lost.")
        ml = p.cal.to_ml(event["moisture"])
        if abs(at - target) <= JITTER:
            require(endpoint is None, "Ambiguous forecast endpoint.")
            require(at < p.end, "Endpoint outside calibration validity.")
            endpoint = key, ml
        previous = at
    require(endpoint is not None, "Missing collector endpoint.")
    # An unresolved action, or a review during the window, also invalidates dry-down.
    water = db.execute(
        """SELECT 1 FROM field_actions a LEFT JOIN field_outcomes o USING(command)
           WHERE a.profile=? AND a.recorded<=? AND a.started<=?
           AND (o.reviewed IS NULL OR o.reviewed>=?) LIMIT 1""",
        (p.id, _utc(now), _utc(max(target, previous)), _utc(anchor)),
    ).fetchone()
    require(not water, "Watering or its review overlaps the forecast.")
    return endpoint


def mature(target: datetime, now: datetime) -> bool:
    # A late water start is still legal exactly at the registration limit.
    return target + JITTER + PROBE_LIMIT < now


def _separated(previous: str | None, anchor: datetime) -> bool:
    return previous is None or anchor - stamp(previous) > WINDOW_GAP


def _independent(db, scope, anchor):
    previous = db.execute(
        """SELECT MAX(anchor) FROM field_scores
           WHERE profile=? AND model=? AND variant=? AND reason IS NULL""",
        scope,
    ).fetchone()[0]
    return _separated(previous, anchor)


def observe(db: Connection, p: Profile, now: datetime) -> dict:
    """Append first-look scores or explicit exclusions in an IMMEDIATE transaction."""
    _ready(db)
    _live_clock(db, p, now)
    # checked can lag capture by PROBE_LIMIT. Test exact maturity below.
    rows = db.execute(
        """SELECT d.id,d.assessed,d.body FROM field_decisions d
           LEFT JOIN field_scores s ON d.id=s.decision_id
           WHERE d.plant=? AND d.assessed BETWEEN ? AND ? AND s.decision_id IS NULL
           AND json_extract(d.body,'$.engine')=? AND json_extract(d.body,'$.profile_id')=?
           AND json_extract(d.body,'$.forecast_ml') IS NOT NULL
           ORDER BY json_extract(d.body,'$.forecast_for'), d.assessed, d.id""",
        (p.plant, _utc(p.start), _utc(now - HORIZON - JITTER), ENGINE, p.id),
    )
    counts = {"scored": 0, "excluded": 0}
    for key, assessed, body in rows:
        d = telemetry.decode_json(body)
        require(
            hashlib.sha256(body.encode()).hexdigest() == key
            and (d.get("plant"), d.get("checked_utc")) == (p.plant, assessed),
            "Corrupt forecast decision.",
        )
        target = stamp(d.get("forecast_for"))
        if not mature(target, now):
            continue
        anchor = target - HORIZON
        scope = p.id, identifier(d.get("model_id")), d.get("variant")
        base = monitor._real(d.get("base_margin_ml"))
        issued = monitor._real(d.get("margin_ml"))
        require(scope[2] in ("probe", "robot") and issued >= base > 0, "Invalid forecast metadata.")
        estimate = monitor._real(d.get("forecast_ml"))
        try:
            require(_independent(db, scope, anchor), "Overlapping evidence window.")
            probe = identifier(d.get("probe_id"))
            endpoint, observed = _endpoint(db, p, anchor, stamp(assessed), probe, now)
            error = monitor._real(observed - estimate)
            reason = None
        except ValueError as exc:
            endpoint = error = None
            reason = str(exc)
        db.execute(
            "INSERT INTO field_scores VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (key, *scope, _utc(anchor), _utc(now), base, issued, endpoint, error, reason),
        )
        counts["scored" if reason is None else "excluded"] += 1
    return counts


def monitoring(
    db: Connection, p: Profile, model_id: str, variant: str, base_margin_ml: float, now: datetime
) -> monitor.Monitoring:
    """Replay only scores available by the supplied receipt cutoff."""
    _ready(db)
    require(variant in ("probe", "robot"), "Unknown forecast variant.")
    rows = db.execute(
        """SELECT error_ml,issued_margin_ml,base_margin_ml FROM field_scores
           WHERE profile=? AND model=? AND variant=? AND reason IS NULL AND scored<=?
           ORDER BY anchor""",
        (p.id, identifier(model_id), variant, _utc(now)),
    )
    errors, widths = [], []
    for error, issued, base in rows:
        require(base == base_margin_ml, "Release margin changed. Review the model.")
        errors.append(error)
        widths.append(issued)
    return monitor.model_check(
        errors_ml=errors, issued_margins_ml=widths, base_margin_ml=base_margin_ml
    )


def blocked(db: Connection, p: Profile, model_id: str, now: datetime) -> bool:
    """A breach on either input variant holds this model across subsequent reviews."""
    _ready(db)
    _live_clock(db, p, now)
    variants = db.execute(
        """SELECT DISTINCT variant,base_margin_ml FROM field_scores
           WHERE profile=? AND model=? AND reason IS NULL AND scored<=?""",
        (p.id, identifier(model_id), _utc(now)),
    )
    return any(monitoring(db, p, model_id, v, base, now).drift for v, base in variants)
