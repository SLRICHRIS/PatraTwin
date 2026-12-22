"""Versioned tomato stages, measured climate and independent weighing records.

Local instruments and reviewers use the same private transaction boundary as
the field CLI. No inputs come from the dashboard, simulations or the network.
"""

from __future__ import annotations

import hashlib
from bisect import bisect_right
from dataclasses import dataclass, field, fields
from datetime import datetime, timedelta
from math import fsum, isfinite
from operator import itemgetter
from statistics import mean

from . import evidence, telemetry, tomato
from .balance import _nonnegative
from .evidence import Profile, canonical, require, stamp

MAX_AGE = timedelta(minutes=10)
ALIGNMENT = timedelta(seconds=15)
MIN_CHECKS = 3

FORMS = evidence.CULTIVATION_FIELDS


def initialize(db):
    for sql in (
        """CREATE TABLE IF NOT EXISTS tomato_crops(
           profile TEXT PRIMARY KEY NOT NULL, plant TEXT NOT NULL, registered TEXT NOT NULL,
           body TEXT NOT NULL, UNIQUE(plant,registered))""",
        """CREATE TABLE IF NOT EXISTS tomato_climate(
           id TEXT PRIMARY KEY NOT NULL, profile TEXT NOT NULL, at TEXT NOT NULL,
           received TEXT NOT NULL, body TEXT NOT NULL, UNIQUE(profile,at), CHECK(at<=received))""",
        """CREATE TABLE IF NOT EXISTS tomato_weights(
           id TEXT PRIMARY KEY NOT NULL, profile TEXT NOT NULL, started TEXT NOT NULL,
           ended TEXT NOT NULL, reviewed TEXT NOT NULL, body TEXT NOT NULL,
           result TEXT NOT NULL, UNIQUE(profile,started), UNIQUE(profile,reviewed),
           CHECK(started<ended AND ended<reviewed))""",
    ):
        db.execute(sql)


@dataclass(frozen=True)
class Registration:
    crop: tomato.Crop
    since: datetime
    station: str
    minimum: float
    increment: float
    response_minutes: float
    tolerance: float
    digest: str


def _registration(p: Profile, data: dict, when: datetime) -> Registration:
    evidence.check_fields("crop", data)
    require(data["profile_id"] == p.id and data["plant_id"] == p.plant, "Wrong tomato profile.")
    crop = tomato.Crop(
        **{
            f.name: (stamp(data[f.name]) if f.name == "transplant_utc" else data[f.name])
            for f in fields(tomato.Crop)
        }
    )
    crop.days_after_transplant(when)
    minimum, increment, response, tolerance = (
        _nonnegative(data[k], k)
        for k in ("minimum_ml", "increment_ml", "response_upper_minutes", "max_reference_error_ml")
    )
    require(
        0 < increment <= minimum <= p.cap
        and 0 < tolerance < p.cal.storage_max_ml - p.cal.storage_min_ml,
        "Check metering limits and reference error tolerance.",
    )
    require(
        response > p.settle.total_seconds() / 60,
        "Include delivery and settling in the response bound.",
    )
    require(p.cal.storage_max_ml <= crop.root_zone_ml, "Storage exceeds root-zone volume.")
    digest = hashlib.sha256(canonical(data).encode()).hexdigest()
    return Registration(
        crop, when, data["station_id"], minimum, increment, response, tolerance, digest
    )


def registered(db, p: Profile, now: datetime) -> Registration:
    missing = "Register the observed tomato stage and calibrated climate response."
    require(
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tomato_crops'"
        ).fetchone(),
        missing,
    )
    row = db.execute(
        "SELECT body,registered FROM tomato_crops WHERE profile=? AND plant=?", (p.id, p.plant)
    ).fetchone()
    require(row and p.start <= stamp(row[1]) <= now and stamp(row[1]) < p.end, missing)
    data = telemetry.decode_json(row[0])
    require(canonical(data) == row[0], "Invalid crop audit trail.")
    return _registration(p, data, stamp(row[1]))


def _transition(db, p, reg, data):
    prev = db.execute(
        "SELECT body,registered FROM tomato_crops WHERE plant=? ORDER BY registered DESC LIMIT 1",
        (p.plant,),
    ).fetchone()
    if prev is None:
        return
    old = telemetry.decode_json(prev[0])
    evidence.check_fields("crop", old)
    require(stamp(prev[1]) < reg.since, "Check the crop clock.")
    if old["cycle_id"] == data["cycle_id"]:
        require(
            old["cultivar"] == reg.crop.cultivar
            and stamp(old["transplant_utc"]) == reg.crop.transplant_utc,
            "Cultivar and transplant time are fixed within a cycle.",
        )
        tomato.validate_transition(old["stage"], reg.crop.stage)
    else:
        require(stamp(prev[1]) < reg.crop.transplant_utc, "A new cycle needs a later transplant.")


def _climate(data, reg):
    evidence.check_fields("climate", data)
    require(
        (data["plant_id"], data["profile_id"], data["station_id"])
        == (reg.crop.plant_id, reg.crop.profile_id, reg.station),
        "Unknown climate source.",
    )
    return tomato.Climate(
        stamp(data["captured_utc"]), data["air_c"], data["rh_pct"], data["radiation_w_m2"]
    )


@dataclass(frozen=True)
class Weather:
    times: list[datetime]
    received: list[datetime]
    readings: list[tomato.Climate]
    ids: list[str]

    def index(self, at, cutoff):
        k = bisect_right(self.times, min(at, cutoff)) - 1
        while k >= 0 and self.received[k] > cutoff:
            k -= 1
        require(
            k >= 0 and at - self.times[k] <= MAX_AGE,
            "Missing or stale measured greenhouse climate.",
        )
        return k

    @classmethod
    def load(cls, db, reg, since, now, *, until=None):
        stop = now if until is None else min(until, now)
        rows = db.execute(
            """SELECT id,at,received,body FROM tomato_climate WHERE profile=?
                  AND at BETWEEN ? AND ? AND received<=? ORDER BY at""",
            (
                reg.crop.profile_id,
                telemetry._utc(max(since - MAX_AGE, reg.since)),
                telemetry._utc(stop),
                telemetry._utc(now),
            ),
        )
        out = cls([], [], [], [])
        for key, ts, receipt, body in rows:
            data = telemetry.decode_json(body)
            climate = _climate(data, reg)
            received = stamp(receipt)
            require(
                telemetry._utc(climate.at) == ts
                and telemetry._utc(received) == receipt
                and data["event_id"] == key
                and climate.at <= received <= now
                and received - climate.at <= MAX_AGE,
                "Invalid climate audit trail.",
            )
            out.times.append(climate.at)
            out.received.append(received)
            out.readings.append(climate)
            out.ids.append(key)
        return out

    def _segments(self, start, end, now):
        """Yield durations as fractions, considering only evidence available at review."""
        require(start < end <= now, "Require a completed, positive exposure interval.")
        k = self.index(start, now)
        cursor = start
        j = k + 1
        while cursor < end:
            while j < len(self.times) and self.times[j] < end and self.received[j] > now:
                j += 1
            stop = min(end, self.times[j]) if j < len(self.times) else end
            require(stop - self.times[k] <= MAX_AGE, "Incomplete measured climate history.")
            yield k, (stop - cursor) / (end - start)
            cursor, k, j = stop, j, j + 1

    def exposure(self, start, end, now):
        """Time-weighted interval VPD, irradiance and air temperature."""
        demand, light, temps = [], [], []
        for k, fraction in self._segments(start, end, now):
            climate = self.readings[k]
            if fraction == 1:
                return (
                    tomato.vpd_kpa(climate.air_c, climate.rh_pct),
                    climate.radiation_w_m2,
                    climate.air_c,
                )
            demand.append(tomato.vpd_kpa(climate.air_c, climate.rh_pct) * fraction)
            light.append(climate.radiation_w_m2 * fraction)
            temps.append(climate.air_c * fraction)
        return fsum(demand), fsum(light), fsum(temps)


def _overlaps(windows, start, end):
    """Look up the last potential conflict in ordered, disjoint intervals."""
    require(
        start.utcoffset() is not None and end.utcoffset() is not None and start <= end,
        "Missing timezone or reversed model interval.",
    )
    k = bisect_right(windows, end + ALIGNMENT, key=itemgetter(0)) - 1
    return k >= 0 and windows[k][1] >= start - ALIGNMENT


@dataclass(frozen=True)
class Site:
    reg: Registration
    weather: Weather
    reviewed: list[datetime]
    versions: list[tomato.Parameters]
    references: list[dict]
    windows: list[tuple[datetime, datetime]] = field(default_factory=list)

    def overlaps(self, start, end):
        """Exclude all independent scale intervals, including both alignment boundaries."""
        return _overlaps(self.windows, start, end)

    def parameters(self, at):
        return self.versions[bisect_right(self.reviewed, at)]

    def summary(self):
        errors = [v["probe_error_ml"] for v in self.references if v["purpose"] == "validate"]
        return reference_report(errors, self.reg.tolerance)

    @classmethod
    def load(cls, db, p, since, now):
        reg = registered(db, p, now)
        result = cls(reg, Weather.load(db, reg, since, now), [], [tomato.initial(reg.crop)], [])
        rows = db.execute(
            """SELECT id,started,ended,reviewed,body,result FROM tomato_weights
               WHERE profile=? ORDER BY reviewed""",
            (p.id,),
        )
        for key, first, last, when, body, stored in rows:
            reviewed = stamp(when)
            data = telemetry.decode_json(body)
            evidence.check_fields("weighing", data)
            start, end = _bounds(p, reg, data, reviewed)
            require(
                key == data["event_id"]
                and telemetry._utc(start) == first
                and telemetry._utc(end) == last
                and telemetry._utc(reviewed) == when
                and (not result.windows or start > result.windows[-1][1]),
                "Invalid weighing audit trail.",
            )
            # Reserve the full independent set even when a historical fit cutoff
            # predates a review. Only available results can influence predictions.
            result.windows.append((start, end))
            if reviewed > now:
                continue
            validation = _measure(
                db,
                p,
                reg,
                data,
                start,
                end,
                reviewed,
                result.references[-1] if result.references else None,
                result.weather if start >= since else None,
            )
            require(canonical(validation) == stored, "Inconsistent weighing result.")
            result.references.append(validation)
            if validation["purpose"] == "adapt":
                result.versions.append(_update(reg.crop, result.versions[-1], validation))
                result.reviewed.append(reviewed)
        return result


def reference_report(errors, tolerance):
    """Held-out scale comparisons only. Report all deviations, including failures."""
    tolerance = _nonnegative(tolerance, "reference error tolerance")
    require(
        tolerance > 0 and all(type(v) in (float, int) and isfinite(v) for v in errors),
        "Invalid reference error or tolerance.",
    )
    return dict(
        count=len(errors),
        mae_ml=mean(map(abs, errors)) if errors else None,
        bias_ml=mean(errors) if errors else None,
        worst_ml=max(map(abs, errors)) if errors else None,
        tolerance_ml=tolerance,
        passed=len(errors) >= MIN_CHECKS and all(abs(v) <= tolerance for v in errors),
    )


def _update(crop, params, result):
    return tomato.update_exposure(
        crop,
        params,
        stamp(result["end_utc"]),
        result["mean_vpd_kpa"],
        result["mean_radiation_w_m2"],
        result["et_ml_h"],
    )


def _bounds(p, reg, d, now):
    require(
        (d["profile_id"], d["plant_id"]) == (p.id, p.plant),
        "Wrong scale reference profile.",
    )
    start, end = stamp(d["start_utc"]), stamp(d["end_utc"])
    require(
        d["purpose"] in ("adapt", "validate")
        and d["no_water"] is True
        and d["undisturbed"] is True,
        "Require an undisturbed, identified no-water interval.",
    )
    require(reg.since <= start and now < p.end, "Weighing outside the registered profile.")
    _check_interval(start, end, now)
    return start, end


def _check_interval(start, end, now):
    require(
        now - end >= evidence.PROBE_LIMIT + ALIGNMENT
        and abs(end - start - timedelta(minutes=30)) <= ALIGNMENT,
        "Require a completed 30-minute weighing and allow for late action receipts.",
    )


def _check_fit(start, fitted):
    require(
        fitted is None or start - fitted > ALIGNMENT,
        "An independent interval must start after the latest model fit and alignment margin.",
    )


def _loss_rate(w0, w1, drain, hours, maximum):
    """Conserve measured mass and reject unsupported loss in both review modes."""
    require(hours > 0, "Invalid weighing duration.")
    rate = (w0 - w1 - drain) / hours
    require(0 <= rate <= maximum, "Measured water loss outside the reviewed range.")
    return rate


def _measure(db, p, reg, d, start, end, now, previous, weather):
    overlap = db.execute(
        """SELECT 1 FROM field_actions a LEFT JOIN field_outcomes o USING(command)
           WHERE profile=? AND started<=? AND (o.reviewed IS NULL OR o.reviewed>=? OR o.status!='verified')""",
        (p.id, telemetry._utc(end + ALIGNMENT), telemetry._utc(start - ALIGNMENT)),
    ).fetchone()
    require(not overlap, "Watering, settling or fault overlaps this reference.")
    t0, before = evidence._probe(db, p, d["before_id"], now)
    t1, after = evidence._probe(db, p, d["after_id"], now)
    require(
        abs(t0 - start) <= ALIGNMENT and abs(t1 - end) <= ALIGNMENT and t0 >= reg.since,
        "Scale and collector clocks do not align.",
    )
    if previous is not None:
        require(
            t0 > stamp(previous["probe_end_utc"]),
            "Weighing intervals must not reuse probe evidence.",
        )
    gross0, gross1, tare, density, drain = (
        _nonnegative(d[k], k)
        for k in ("start_g", "end_g", "nonwater_g", "density_g_ml", "drainage_ml")
    )
    require(min(gross0, gross1) > tare > 0 and density > 0, "Check corrected mass and density.")
    w0, w1 = (gross0 - tare) / density, (gross1 - tare) / density
    require(max(w0, w1) <= reg.crop.root_zone_ml, "Scale reference exceeds pot volume.")
    hours = (end - start).total_seconds() / 3600
    result = dict(
        start_utc=telemetry._utc(start),
        end_utc=telemetry._utc(end),
        purpose=d["purpose"],
        evidence_digest=hashlib.sha256(canonical(d).encode()).hexdigest(),
        probe_start_utc=telemetry._utc(t0),
        probe_end_utc=telemetry._utc(t1),
        reference_ml=w1,
        probe_error_ml=after - w1,
        delta_error_ml=(after - before) - (w1 - w0),
        et_ml_h=_loss_rate(w0, w1, drain, hours, reg.crop.max_et_ml_h),
    )
    if d["purpose"] == "adapt":
        if weather is None:
            weather = Weather.load(db, reg, start, now, until=end)
        vpd, light, _ = weather.exposure(start, end, now)
        result.update(mean_vpd_kpa=vpd, mean_radiation_w_m2=light)
    return result


def _weigh(db, p, reg, d, now):
    start, end = _bounds(p, reg, d, now)
    fitted = db.execute("SELECT MAX(fitted) FROM field_models WHERE profile=?", (p.id,)).fetchone()[
        0
    ]
    _check_fit(start, stamp(fitted) if fitted is not None else None)
    site = Site.load(db, p, now, now)
    previous = site.references[-1] if site.references else None
    require(
        previous is None or start > stamp(previous["end_utc"]),
        "Use distinct chronological weighing intervals.",
    )
    result = _measure(db, p, reg, d, start, end, now, previous, None)
    if d["purpose"] == "adapt":
        _update(reg.crop, site.versions[-1], result)
    return result


def record(db, kind, data, now):
    """Append the complete evidence with its local receipt in one write transaction."""
    require(isinstance(kind, str) and kind in FORMS, "Unknown cultivation form.")
    evidence.check_fields(kind, data)
    key = data["profile_id"] if kind == "crop" else data["event_id"]
    when, body = telemetry._utc(now), canonical(data)
    lookup = {
        "crop": "SELECT body FROM tomato_crops WHERE profile=?",
        "climate": "SELECT body FROM tomato_climate WHERE id=?",
        "weighing": "SELECT body FROM tomato_weights WHERE id=?",
    }
    stored = db.execute(lookup[kind], (key,)).fetchone()
    if stored:
        require(stored[0] == body, "Conflicting evidence under an existing ID.")
        return "duplicate"
    p = evidence.active(db, data["plant_id"], now)
    require(p.id == data["profile_id"], "Wrong active profile.")
    reviewed = db.execute(
        "SELECT MAX(reviewed) FROM tomato_weights WHERE profile=?", (p.id,)
    ).fetchone()[0]
    require(reviewed is None or reviewed < when, "Check the weighing review clock.")
    if kind == "crop":
        reg = _registration(p, data, now)
        _transition(db, p, reg, data)
        db.execute("INSERT INTO tomato_crops VALUES(?,?,?,?)", (p.id, p.plant, when, body))
    else:
        reg = registered(db, p, now)
        if kind == "climate":
            sample = _climate(data, reg)
            require(
                reg.since <= sample.at <= now and now - sample.at <= MAX_AGE,
                "Stale or future climate reading.",
            )
            db.execute(
                "INSERT INTO tomato_climate VALUES(?,?,?,?,?)",
                (key, p.id, telemetry._utc(sample.at), when, body),
            )
        else:
            result = _weigh(db, p, reg, data, now)
            db.execute(
                "INSERT INTO tomato_weights VALUES(?,?,?,?,?,?,?)",
                (key, p.id, result["start_utc"], result["end_utc"], when, body, canonical(result)),
            )
            return result
    return "recorded"
