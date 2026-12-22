"""Advisory-only root-zone twin built from the local field ledger."""

from __future__ import annotations

import hashlib
from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from sqlite3 import Connection

from . import advice, balance, forecast, hybrid, telemetry
from .evidence import (
    Delivery,
    Profile,
    active,
    canonical,
    history,
    identifier,
    require,
    require_clear_line,
    stamp,
)
from .twins import IST, PROBE_LIMIT, VISIT_LIMIT

# Explicit protocol tolerances for a one-minute sampling schedule.
JITTER = timedelta(seconds=15)
MAX_GAP = timedelta(seconds=90)
HORIZON = forecast.HORIZON
VERSION = "pt-engine/v1"


@dataclass(frozen=True, slots=True)
class Sample:
    at: datetime
    received: datetime
    event: dict


@dataclass(frozen=True)
class Series:
    probes: list[Sample]
    visits: list[Sample]
    probe_times: list[datetime]
    visit_times: list[datetime]

    def nearest(self, at: datetime) -> int:
        lo = bisect_left(self.probe_times, at - JITTER)
        hi = bisect_right(self.probe_times, at + JITTER)
        require(hi - lo == 1, "Missing or ambiguous time match.")
        return lo

    def visit(self, at: datetime, issued: datetime) -> Sample | None:
        i = bisect_right(self.visit_times, at)
        for j in range(i - 1, -1, -1):
            v = self.visits[j]
            if issued - v.at > VISIT_LIMIT:
                break
            if v.received <= issued:
                return v if v.event["view_status"] == "ok" else None
        return None


def read_series(db: Connection, p: Profile, since: datetime, until: datetime) -> Series:
    """Keep actual local receipt clocks. A public feed or upload cannot substitute."""
    data = {"probe": [], "visit": []}
    for kind, topic in (("probe", telemetry.PROBE), ("visit", telemetry.VISIT)):
        rows = db.execute(
            """SELECT captured_utc,received_utc,event_id,body
                      FROM telemetry_events INNER JOIN collector_events USING(event_id) WHERE plant_id=? AND kind=?
                      AND captured_utc BETWEEN ? AND ? AND received_utc<=?
                      ORDER BY captured_utc""",
            (
                p.plant,
                kind,
                telemetry._utc(max(since, p.start)),
                telemetry._utc(until),
                telemetry._utc(until),
            ),
        )
        for at, received, event_id, body in rows:
            e = telemetry.normalize(telemetry.decode_json(body), received)
            require(
                (e["plant_id"], e["topic"], e["captured_utc"], e["event_id"])
                == (p.plant, topic, at, event_id),
                "Check ledger integrity.",
            )
            data[kind].append(Sample(stamp(at), stamp(received), e))
    probes, visits = data["probe"], data["visit"]
    return Series(probes, visits, [v.at for v in probes], [v.at for v in visits])


@dataclass(frozen=True)
class Context:
    profile: Profile
    series: Series
    doses: list[Delivery]
    starts: list[datetime]

    @classmethod
    def load(cls, db, p, since, now):
        doses = history(db, p, now)
        return cls(p, read_series(db, p, since, now), doses, [v.result.started_at for v in doses])


@dataclass(frozen=True)
class Estimate:
    features: forecast.Features
    filtered: balance.State
    physics: balance.State
    visit_id: str | None


def dry_step(p: Profile, state: balance.State, dt: timedelta) -> balance.State:
    """Only after the caller excludes all recorded watering and soak intervals."""
    hours = dt.total_seconds() / 3600
    return balance.advance(
        state,
        p.cal,
        hours=hours,
        inflow_ml=0,
        drainage_ml=p.drain_rate * hours,
        et_ml=p.et_rate * hours,
    )


def _check_segment(samples: list[Sample], cutoff: datetime):
    require(all(x.event["quality"] == "ok" for x in samples), "Invalid probe in the interval.")
    require(all(x.received <= cutoff for x in samples), "Delayed evidence in the interval.")
    require(
        all(b.at - a.at <= MAX_GAP for a, b in zip(samples, samples[1:])), "Gap in probe history."
    )


def estimate(
    ctx: Context, k: int, issued: datetime, *, live_at: datetime | None = None
) -> Estimate:
    """Same causal feature construction for prospective and retrospective use."""
    p, s = ctx.profile, ctx.series
    current = s.probes[k]
    at = current.at
    require(at <= issued <= at + PROBE_LIMIT, "Stale probe.")
    require(current.event["quality"] == "ok", "Latest probe is invalid.")
    # The first post-action estimate needs a complete settled half-hour of observations.
    j = bisect_right(ctx.starts, at)
    require(j > 0, "Record a measured watering and its settled response first.")
    last = ctx.doses[j - 1]
    left = s.nearest(at - HORIZON)
    mid = s.nearest(at - HORIZON / 2)
    require(last.reviewed < s.probes[left].at, "Wait for 30 minutes of settled history.")
    require(at + HORIZON < p.end, "Profile expires before the forecast horizon.")
    samples = s.probes[left : k + 1]
    _check_segment(samples, issued)
    state = balance.initial(p.cal, samples[0].event["moisture"])
    for a, b in zip(samples, samples[1:]):
        state = balance.observe(dry_step(p, state, b.at - a.at), p.cal, b.event["moisture"])
    view = s.visit(at, issued)
    if live_at is not None and view and s.visit(live_at, live_at) is not view:
        # Do not silently reuse a superseded or aged visit after the anchor.
        view = None
    v = view.event if view else {}
    clock = at.astimezone(IST)
    f = forecast.Features(
        plant_id=p.plant,
        moisture=current.event["moisture"],
        ago15=s.probes[mid].event["moisture"],
        ago30=s.probes[left].event["moisture"],
        hour=clock.hour + clock.minute / 60 + clock.second / 3600,
        hours_since_water=(at - last.stopped).total_seconds() / 3600,
        last_ml=last.result.delivered_ml,
        air_c=v.get("air_C"),
        rh_pct=v.get("rh_pct"),
        light_klx=v.get("light_klx"),
        leaf_c=v.get("leaf_C"),
        visit_age_min=(at - view.at).total_seconds() / 60 if view else None,
    )
    return Estimate(f, state, dry_step(p, state, HORIZON), v.get("visit_id"))


def measured_window(ctx: Context, k: int, split_end: datetime) -> hybrid.Window:
    """Pair a decision with a physical endpoint. Do not interpolate or impute."""
    p, s = ctx.profile, ctx.series
    issue = s.probes[k]
    at = issue.at
    last = s.nearest(at + HORIZON)
    outcome = s.probes[last]
    require(outcome.received < split_end, "Endpoint arrived after the split.")
    require(
        bisect_right(ctx.starts, max(at + HORIZON, outcome.at)) == bisect_right(ctx.starts, at),
        "Water added during forecast.",
    )
    _check_segment(s.probes[k : last + 1], outcome.received)
    # A packet arriving after a more recent probe was known was never a decision point.
    if k + 1 < len(s.probes):
        require(s.probes[k + 1].at > issue.received, "Late issue.")
    est = estimate(ctx, k, issue.received)
    f = est.features
    trend = max(p.cal.index_min, min(p.cal.index_max, forecast.m1(f.moisture, f.ago15)))
    return hybrid.Window(
        at,
        f,
        est.physics.ml,
        p.cal.to_ml(outcome.event["moisture"]),
        p.cal.to_ml(f.moisture),
        p.cal.to_ml(trend),
    )


def partition(ctx: Context, calibration: datetime, test: datetime, until: datetime):
    """Withhold boundary windows so features and outcomes stay in their own split."""
    require(
        ctx.profile.start < calibration < test < until <= ctx.profile.end,
        "Invalid validation periods.",
    )
    parts = ([], [], [])
    excluded = Counter()
    digest = hashlib.sha256()
    for i, point in enumerate(ctx.series.probes):
        part = bisect_right((calibration, test), point.at)
        start = (ctx.profile.start, calibration, test)[part]
        end = (calibration, test, until)[part]
        if min(point.at - start, end - point.at) <= HORIZON + timedelta(minutes=1):
            excluded["Period boundary."] += 1
            continue
        try:
            w = measured_window(ctx, i, end)
        except ValueError as exc:
            excluded[str(exc)] += 1
            continue
        parts[part].append(w)
        body = {
            **asdict(w),
            "issued_at": telemetry._utc(w.issued_at),
            "id": point.event["event_id"],
        }
        digest.update((canonical(body) + "\n").encode())
    return parts, {
        "eligible": list(map(len, parts)),
        "exclusions": dict(excluded),
        "input_sha256": digest.hexdigest(),
    }


def _fingerprint(p: Profile) -> str:
    return hashlib.sha256(
        canonical(
            {
                **asdict(p),
                "start": telemetry._utc(p.start),
                "end": telemetry._utc(p.end),
                "settle": p.settle.total_seconds(),
            }
        ).encode()
    ).hexdigest()


def artifact(p: Profile, model: hybrid.Model, audit: dict) -> tuple[str, str]:
    require(model.plant_id == p.plant, "Wrong model plant.")
    body = canonical(
        dict(engine=VERSION, profile=_fingerprint(p), model=model.to_dict(), audit=audit)
    )
    return hashlib.sha256(body.encode()).hexdigest(), body


def load_model(db: Connection, p: Profile, model_id: str, when: datetime) -> hybrid.Model:
    row = db.execute(
        "SELECT artifact,fitted FROM field_models WHERE id=? AND profile=?",
        (identifier(model_id), p.id),
    ).fetchone()
    require(
        row and hashlib.sha256(row[0].encode()).hexdigest() == model_id,
        "Unknown or modified model.",
    )
    data = telemetry.decode_json(row[0])
    require(
        data.get("engine") == VERSION and data.get("profile") == _fingerprint(p),
        "Model belongs to a different calibration or engine.",
    )
    model = hybrid.Model.from_dict(data["model"])
    require(model.plant_id == p.plant and model.validated, "Model failed independent validation.")
    require(model.test_end + HORIZON < stamp(row[1]) <= when, "Check model chronology.")
    return model


@dataclass(frozen=True)
class Assessment:
    plant: str
    reason: str
    status: str = "hold"
    probe_id: str | None = None
    visit_id: str | None = None
    model_id: str | None = None
    profile_id: str | None = None
    forecast_for: str | None = None
    estimate_ml: float | None = None
    sd_ml: float | None = None
    count: int | None = None
    gain: float | None = None
    variant: str | None = None
    forecast_ml: float | None = None
    low_ml: float | None = None
    high_ml: float | None = None
    dose_ml: float | None = None


def assess(
    db: Connection, plant: str, now: datetime, *, expected_probe: str | None = None
) -> Assessment:
    """Never issue an action. Preserve independently useful state on abstention."""
    info = {}
    try:
        p = active(db, plant, now)
        info["profile_id"] = p.id
        ctx = Context.load(db, p, now - HORIZON - PROBE_LIMIT - JITTER, now)
        require(ctx.series.probes, "Waiting for the first local probe.")
        sample = ctx.series.probes[-1]
        probe_id = sample.event["event_id"]
        require(
            expected_probe is None or expected_probe == probe_id, "Probe changed. Refresh the view."
        )
        info["probe_id"] = probe_id
        learned = advice.learn(plant, [d.result for d in ctx.doses], p.cal.probe_sd_ml)
        info.update(count=learned.count, gain=learned.gain)
        require(
            not ctx.doses or ctx.doses[-1].reviewed < sample.at,
            "Wait for a new post-review sample.",
        )
        require(now - sample.at <= PROBE_LIMIT, "Stale probe.")
        require(sample.event["quality"] == "ok", "Latest probe is invalid.")
        # Even without a prior dose or a trained model, a calibrated fresh
        # observation can initialise the state. It cannot authorise a proposal.
        initial = balance.initial(p.cal, sample.event["moisture"])
        info.update(estimate_ml=initial.ml, sd_ml=initial.sd)
        est = estimate(ctx, len(ctx.series.probes) - 1, sample.received, live_at=now)
        state = est.filtered
        info.update(estimate_ml=state.ml, sd_ml=state.sd, visit_id=est.visit_id)
        review = db.execute(
            "SELECT model,when_utc FROM field_reviews WHERE profile=? "
            "ORDER BY when_utc DESC LIMIT 1",
            (p.id,),
        ).fetchone()
        require(review and review[0], "No released field model for this calibration.")
        require(stamp(review[1]) <= now, "Check release clock.")
        model = load_model(db, p, review[0], stamp(review[1]))
        require(
            sample.at - model.test_end > hybrid.WINDOW_GAP,
            "Wait for a decision window independent of testing.",
        )
        pred = model.predict(est.features, est.physics.ml)
        require(pred.validated, "No validated model for the available inputs.")
        p.cal.to_index(pred.ml)
        decision = advice.advise(
            current_ml=state.ml,
            sd_ml=state.sd,
            forecast_ml=pred.ml,
            margin_ml=pred.margin_ml,
            lower_ml=p.lower,
            target_ml=p.target,
            upper_ml=p.upper,
            cap_ml=p.cap,
            adaptation=learned,
        )
        require(
            min(decision.low_ml, state.ml - 2 * state.sd) >= p.cal.storage_min_ml
            and max(decision.high_ml, state.ml + 2 * state.sd) <= p.cal.storage_max_ml,
            "Uncertainty extends outside the calibrated range.",
        )
        info.update(
            model_id=review[0],
            variant=pred.variant,
            forecast_ml=pred.ml,
            low_ml=decision.low_ml,
            high_ml=decision.high_ml,
            forecast_for=telemetry._utc(sample.at + HORIZON),
        )
        if decision.status == "review":
            require_clear_line(db, now)
        return Assessment(
            plant, decision.reason, status=decision.status, dose_ml=decision.dose_ml, **info
        )
    except ValueError as exc:
        return Assessment(plant, str(exc), **info)
