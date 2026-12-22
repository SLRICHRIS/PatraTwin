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

from . import engine, evidence, hybrid, telemetry
from .evidence import active, canonical, identifier, ledger, require
from .twins import IST, PLANTS


def boundary(value: str) -> datetime:
    day = date.fromisoformat(value)
    require(day.isoformat() == value, "Use YYYY-MM-DD dates")
    return datetime.combine(day, time.min, IST).astimezone(UTC)


def fit(path, plant, calibration, test, until):
    """Read a consistent snapshot. Never hold a writer lock while fitting."""
    now = datetime.now(UTC)
    require(until <= now, "Only complete IST days can be evaluated.")
    with ledger(path) as db:
        p = active(db, plant, now)
        ctx = engine.Context.load(db, p, p.start, until)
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


def inspect(db, plant, now, save):
    report = dict(
        **asdict(engine.assess(db, plant, now)),
        checked_utc=telemetry._utc(now),
        engine=engine.VERSION,
    )
    if save:
        body = canonical(report)
        key = hashlib.sha256(body.encode()).hexdigest()
        db.execute("""CREATE TABLE IF NOT EXISTS field_decisions (
            id TEXT PRIMARY KEY NOT NULL, plant TEXT NOT NULL, assessed TEXT NOT NULL, body TEXT NOT NULL)""")
        db.execute(
            "INSERT INTO field_decisions VALUES(?,?,?,?) ON CONFLICT(id) DO NOTHING",
            (key, plant, report["checked_utc"], body),
        )
        report["decision_id"] = key
    return report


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
    for name, help_text in (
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
        if name in ("release", "withdraw"):
            command.add_argument("--reviewer", required=True)
    return parser.parse_args(argv)


def run(args):
    if args.action == "template":
        return dict.fromkeys(evidence.FIELDS[args.kind])
    require(args.db, "Set PATRA_DB to the existing local collector ledger.")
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
            require(
                db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='collector_events'"
                ).fetchone(),
                "Restart the updated MQTT collector before registering evidence.",
            )
            result = evidence.record(db, args.kind, data, datetime.now(UTC))
        return {"kind": args.kind, "status": result}
    if args.action == "inspect":
        with ledger(args.db, write=args.log) as db:
            return inspect(db, args.plant, datetime.now(UTC), args.log)
    with ledger(args.db, write=True) as db:
        return review(
            db, args.plant, args.reviewer, getattr(args, "model_id", None), datetime.now(UTC)
        )


def main():
    try:
        print(json.dumps(run(parse_args()), allow_nan=False, indent=2))
    except ValueError as exc:
        raise SystemExit(f"Field operation withheld. {exc}") from None
    except (TypeError, KeyError, OverflowError, RecursionError, sqlite3.Error, OSError):
        raise SystemExit(
            "Field operation withheld. Check local files, ledger schema and data integrity."
        ) from None


if __name__ == "__main__":
    main()
