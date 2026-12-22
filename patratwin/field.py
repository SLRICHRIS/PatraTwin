"""Private CLI for the local operator. No relay, pump or command interface."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from dataclasses import asdict
from datetime import UTC, date, datetime, time
from pathlib import Path
from time import sleep

from . import cultivation, engine, evidence, hybrid, surveillance, telemetry
from .evidence import active, canonical, identifier, ledger, require
from .twins import IST, PLANTS


def boundary(value: str) -> datetime:
    day = date.fromisoformat(value)
    require(day.isoformat() == value, "Use YYYY-MM-DD dates")
    return datetime.combine(day, time.min, IST).astimezone(UTC)


def _last_reference(db, profile):
    return db.execute(
        "SELECT MAX(reviewed) FROM tomato_weights WHERE profile=?", (profile,)
    ).fetchone()[0]


def fit(path, plant, calibration, test, until):
    """Read a consistent snapshot. Never hold a writer lock while fitting."""
    now = datetime.now(UTC)
    require(until <= now, "Only complete IST days can be evaluated.")
    with ledger(path) as db:
        p = active(db, plant, now)
        ctx = engine.Context.load(db, p, p.start, until)
        last_reference = _last_reference(db, p.id)
    parts, audit = engine.partition(ctx, calibration, test, until)
    audit.update(
        calibration=telemetry._utc(calibration),
        test=telemetry._utc(test),
        until_exclusive=telemetry._utc(until),
    )
    try:
        model = hybrid.fit(*parts)
    except ValueError as exc:
        raise ValueError(f"{exc}   {canonical(audit)}") from exc
    model_id, body = engine.artifact(p, model, audit)
    with ledger(path, write=True) as db:
        fitted = datetime.now(UTC)
        require(active(db, plant, fitted) == p, "Profile changed during fitting.")
        require(
            _last_reference(db, p.id) == last_reference
            and cultivation.registered(db, p, fitted).digest == ctx.site.reg.digest,
            "Tomato evidence changed during fitting. Repeat the evaluation.",
        )
        db.execute(
            "INSERT INTO field_models(id,profile,fitted,artifact) VALUES(?,?,?,?) "
            "ON CONFLICT(id) DO NOTHING",
            (model_id, p.id, telemetry._utc(fitted), body),
        )
    return dict(model_id=model_id, profile_id=p.id, audit=audit, report=model.report)


def review(db, plant, reviewer, model_id, now):
    p = active(db, plant, now)
    if model_id is not None:
        engine.load_model(db, p, model_id, now)
        surveillance.observe(db, p, now)
        require(
            not surveillance.blocked(db, p, model_id, now),
            "Drift alarm. Release a different reviewed model.",
        )
        evidence.history(db, p, now)
    when = telemetry._utc(now)
    prev = db.execute(
        "SELECT MAX(when_utc) FROM field_reviews WHERE profile=?", (p.id,)
    ).fetchone()[0]
    require(prev is None or prev < when, "Check the review clock.")
    db.execute(
        "INSERT INTO field_reviews VALUES(?,?,?,?)", (p.id, when, model_id, identifier(reviewer))
    )
    return {"plant": plant, "released_model": model_id, "reviewed_utc": when}


def rollback(db, plant, reviewer, now):
    """Append a new approval for a previously reviewed, compatible model."""
    p = active(db, plant, now)
    surveillance.observe(db, p, now)
    approvals = db.execute(
        "SELECT model,when_utc FROM field_reviews WHERE profile=? ORDER BY when_utc DESC", (p.id,)
    )
    latest = next(approvals, None)
    require(latest and latest[0], "No active release to roll back. Review an explicit release.")
    for model, when in approvals:
        if model is None:
            break  # Never cross a deliberate withdrawal.
        if model == latest[0]:
            continue
        try:
            engine.load_model(db, p, model, evidence.stamp(when))
        except ValueError:
            continue
        if not surveillance.blocked(db, p, model, now):
            return review(db, plant, reviewer, model, now)
    raise ValueError("No previous compatible release without an alarm. Review or withdraw.")


def inspect(db, plant, now, save):
    scores = {}
    if save:
        surveillance.initialize(db)
        try:
            p = active(db, plant, now)
        except ValueError:
            # An unconfigured pot can record a hold, never a score or a proposal.
            pass
        else:
            scores = surveillance.observe(db, p, now)
    report = dict(
        **asdict(engine.assess(db, plant, now, logging=save)),
        scoring=scores,
        checked_utc=telemetry._utc(now),
        engine=engine.VERSION,
    )
    if save:
        body = canonical(report)
        key = hashlib.sha256(body.encode()).hexdigest()
        db.execute(
            "INSERT INTO field_decisions VALUES(?,?,?,?) ON CONFLICT(id) DO NOTHING",
            (key, plant, report["checked_utc"], body),
        )
        report["decision_id"] = key
    return report


def watch_once(path, plants):
    """One short write transaction per plant. A failed read yields no stale result."""
    reports = []
    for plant in plants:
        try:
            with ledger(path, write=True) as db:
                assessment = inspect(db, plant, datetime.now(UTC), True)
            reports.append(
                {
                    key: assessment[key]
                    for key in (
                        "plant",
                        "checked_utc",
                        "decision_id",
                        "status",
                        "reason",
                        "scoring",
                    )
                }
            )
        except (
            ValueError,
            TypeError,
            KeyError,
            OverflowError,
            RecursionError,
            sqlite3.Error,
            OSError,
        ):
            reports.append(
                dict(
                    plant=plant,
                    status="error",
                    reason="Check private ledger access, schema and integrity.",
                )
            )
    return reports


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db", default=os.getenv("PATRA_DB"), help="Existing local collector ledger"
    )
    sub = parser.add_subparsers(dest="action", required=True)
    for name, help_text in (
        ("template", "Print a blank JSON form without sample values"),
        ("record", "Append one reviewed physical record"),
    ):
        command = sub.add_parser(name, help=help_text)
        command.add_argument("kind", choices=evidence.FIELDS)
        if name == "record":
            command.add_argument("file", help="Private UTF-8 JSON form or - for stdin")
    watch = sub.add_parser("watch", help="Log and score selected private twins every minute")
    watch.add_argument("plants", choices=PLANTS, nargs="+")
    watch.add_argument("--once", action="store_true", help="Complete a single pass")
    for name, help_text in (
        ("rollback", "Review the preceding eligible release for this tomato profile"),
        ("inspect", "Read a decision and its evidence status"),
        ("fit", "Evaluate a local model without releasing it"),
        ("release", "Record human review of a passing model"),
        ("withdraw", "Disable the active model for this pot"),
    ):
        command = sub.add_parser(name, help=help_text)
        command.add_argument("plant", choices=PLANTS)
        if name == "inspect":
            command.add_argument(
                "--log", action="store_true", help="Append the decision for follow-up"
            )
        if name == "fit":
            for flag in ("calibration", "test", "until"):
                command.add_argument(
                    "--" + flag,
                    required=True,
                    type=boundary,
                    metavar="YYYY-MM-DD",
                    help="Start of IST day. End date is exclusive.",
                )
        if name == "release":
            command.add_argument("model_id")
        if name in ("release", "withdraw", "rollback"):
            command.add_argument("--reviewer", required=True)
    return parser.parse_args(argv)


def run(args):
    if args.action == "template":
        return dict.fromkeys(evidence.FIELDS[args.kind])
    require(args.db, "Set PATRA_DB to the existing local collector ledger.")
    if args.action == "watch":
        require(len(args.plants) == len(set(args.plants)), "Choose each plant once.")
        while True:
            reports = watch_once(args.db, args.plants)
            if args.once:
                return reports
            print(json.dumps(reports, allow_nan=False), flush=True)
            sleep(60)
    if args.action == "fit":
        return fit(args.db, args.plant, args.calibration, args.test, args.until)
    if args.action == "record":
        if args.file == "-":
            raw = sys.stdin.buffer.read(8193)
        else:
            with Path(args.file).open("rb") as handle:
                raw = handle.read(8193)
        require(len(raw) <= 8192, "Evidence record too large.")
        data = telemetry.decode_json(raw.decode("utf-8"))
        with ledger(args.db, write=True) as db:
            evidence.initialize(db)
            cultivation.initialize(db)
            surveillance.initialize(db)
            require(
                db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='collector_events'"
                ).fetchone(),
                "Restart the updated MQTT collector before registering evidence.",
            )
            recorder = cultivation.record if args.kind in cultivation.FORMS else evidence.record
            result = recorder(db, args.kind, data, datetime.now(UTC))
        return {"kind": args.kind, "status": result}
    if args.action == "inspect":
        with ledger(args.db, write=args.log) as db:
            return inspect(db, args.plant, datetime.now(UTC), args.log)
    with ledger(args.db, write=True) as db:
        surveillance.initialize(db)
        if args.action == "rollback":
            return rollback(db, args.plant, args.reviewer, datetime.now(UTC))
        return review(
            db, args.plant, args.reviewer, getattr(args, "model_id", None), datetime.now(UTC)
        )


def main():
    try:
        result = run(parse_args())
        print(json.dumps(result, allow_nan=False, indent=2))
        if isinstance(result, list) and any(entry["status"] == "error" for entry in result):
            raise SystemExit(1)
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except ValueError as exc:
        raise SystemExit(f"Field operation withheld. {exc}") from None
    except (TypeError, KeyError, OverflowError, RecursionError, sqlite3.Error, OSError):
        raise SystemExit(
            "Field operation withheld. Check local files, ledger schema and data integrity."
        ) from None


if __name__ == "__main__":
    main()
