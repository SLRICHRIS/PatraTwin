"""CLI and orchestration checks on empty ledgers, contracts and timestamp algebra."""

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest

from patratwin import engine, evidence, field, telemetry
from patratwin.twins import PLANTS


@pytest.fixture
def path(tmp_path):
    path = tmp_path / "field.sqlite"
    with closing(sqlite3.connect(path)) as db:
        telemetry.initialize(db)
    return path


def run(path, *args):
    return field.run(field.parse_args(["--db", str(path), *args]))


@pytest.mark.parametrize("kind", evidence.FIELDS)
def test_forms_are_blank_and_rejected_on_import(kind, path, tmp_path):
    form = field.run(field.parse_args(["template", kind]))
    assert set(form) == set(evidence.FIELDS[kind]) and set(form.values()) == {None}
    blank = tmp_path / "blank.json"
    blank.write_text(json.dumps(form))
    with pytest.raises(ValueError):
        run(path, "record", kind, str(blank))
    with evidence.ledger(path) as db:
        assert db.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name LIKE 'field_%'"
        ).fetchone() == (0,)


@pytest.mark.parametrize("pot", PLANTS)
def test_missing_evidence_never_generates_a_forecast_or_a_dose(path, pot):
    before = path.read_bytes()
    result = run(path, "inspect", pot)
    assert result["status"] == "hold"
    assert result["plant"] == pot
    assert result["dose_ml"] is result["forecast_ml"] is result["estimate_ml"] is None
    assert before == path.read_bytes()


def test_explicit_logging_writes_only_the_withheld_decision(path):
    report = run(path, "inspect", "P1", "--log")
    with evidence.ledger(path) as db:
        obj = telemetry.decode_json(
            db.execute(
                "SELECT body FROM field_decisions WHERE id=?", (report.pop("decision_id"),)
            ).fetchone()[0]
        )
        assert obj == report and obj["status"] == "hold"
        for table in ("telemetry_events", "telemetry_audit", "collector_events"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone() == (0,)


@pytest.mark.parametrize(
    "args",
    [
        [
            "fit",
            "P1",
            "--calibration",
            "2001-01-01",
            "--test",
            "2001-01-02",
            "--until",
            "2001-01-03",
        ],
        ["release", "P1", "untrusted", "--reviewer", "review"],
        ["withdraw", "P1", "--reviewer", "review"],
    ],
)
def test_no_profile_no_model_lifecycle(path, args):
    with evidence.ledger(path, write=True) as db:
        evidence.initialize(db)
    with pytest.raises(ValueError, match="calibration"):
        run(path, *args)
    with evidence.ledger(path) as db:
        for table in ("field_models", "field_reviews"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone() == (0,)


def test_missing_path_is_never_created(tmp_path):
    path = tmp_path / "absent.sqlite"
    with pytest.raises(FileNotFoundError):
        run(path, "inspect", "P1")
    assert not path.exists()


def test_day_boundaries_are_indian_midnights():
    assert field.boundary("2001-01-01") == datetime(2000, 12, 31, 18, 30, tzinfo=UTC)
    with pytest.raises(ValueError):
        field.boundary("20010101")


def test_clock_matching_rejects_ambiguity_on_either_side():
    t = datetime(2000, 1, 1, tzinfo=UTC)
    for side in (-1, 1):
        boundary = t + side * engine.JITTER
        assert engine.Series([], [], [boundary], []).nearest(t) == 0
        duplicate = t + side * timedelta(seconds=1)
        with pytest.raises(ValueError):
            engine.Series([], [], sorted([boundary, duplicate]), []).nearest(t)
        with pytest.raises(ValueError):
            engine.Series([], [], [boundary + side * timedelta(microseconds=1)], []).nearest(t)


def test_no_implicit_remote_or_cli_data_source(monkeypatch):
    monkeypatch.delenv("PATRA_DB", raising=False)
    with pytest.raises(ValueError, match="PATRA_DB"):
        field.run(field.parse_args(["inspect", "P1"]))


def test_monitor_all_pots_is_idempotent_for_measurements_and_no_scores(path):
    for _ in range(2):
        reports = run(path, "watch", *PLANTS, "--once")
        assert [row["plant"] for row in reports] == list(PLANTS)
        assert all(row["status"] == "hold" and not row["scoring"] for row in reports)
    with evidence.ledger(path) as db:
        for table in ("telemetry_events", "collector_events", "field_scores"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone() == (0,)
        records = db.execute("SELECT id,body FROM field_decisions").fetchall()
        assert len(records) == 2 * len(PLANTS)
        for key, body in records:
            report = telemetry.decode_json(body)
            assert hashlib.sha256(body.encode()).hexdigest() == key
            assert report["engine"] == engine.VERSION == "pt-engine/v2"
            assert all(
                report[k] is None
                for k in ("dose_ml", "forecast_ml", "plan", "margin_ml", "monitoring", "reference")
            )
            assert not engine._reviewed_snapshot(
                db, report["plant"], evidence.stamp(report["checked_utc"]), {}, None
            )


def test_watch_missing_ledger_never_creates_a_file_or_leaks_a_path(tmp_path):
    missing = tmp_path / "absent.sqlite"
    results = run(missing, "watch", *PLANTS, "--once")
    assert len(results) == len(PLANTS) and all(row["status"] == "error" for row in results)
    assert not missing.exists() and str(missing) not in str(results)


def test_watch_rejects_repeated_plants_before_writing(path):
    before = path.read_bytes()
    with pytest.raises(ValueError, match="once"):
        run(path, "watch", "P1", "P1", "--once")
    assert path.read_bytes() == before


def test_unreviewed_model_cannot_be_rolled_back_or_released(path):
    run(path, "watch", "P1", "--once")
    before = path.read_bytes()
    with pytest.raises(ValueError, match="calibration"):
        run(path, "rollback", "P1", "--reviewer", "review")
    assert path.read_bytes() == before


def test_approval_requires_reviewer():
    with pytest.raises(SystemExit):
        field.parse_args(["rollback", "P1"])


def test_form_contracts_have_no_fallback_for_lux_or_inferred_stage():
    climate = run("", "template", "climate")
    assert set(climate) == {
        "plant_id",
        "profile_id",
        "event_id",
        "station_id",
        "captured_utc",
        "air_c",
        "rh_pct",
        "radiation_w_m2",
    }
    assert {"stage", "cultivar", "cycle_id", "evidence_id", "reviewer"} <= run(
        "", "template", "crop"
    ).keys()
    assert {"scale_id", "purpose", "before_id", "after_id", "no_water"} <= run(
        "", "template", "weighing"
    ).keys()


def test_live_surveillance_cannot_rewind_a_real_logged_hold(path):
    from types import SimpleNamespace

    from patratwin import surveillance

    report = run(path, "inspect", "P1", "--log")
    p = SimpleNamespace(plant=report["plant"], id="missing")
    checked = evidence.stamp(report["checked_utc"])
    with evidence.ledger(path) as db:
        assert not surveillance.blocked(db, p, "missing", checked)
        with pytest.raises(ValueError, match="clock"):
            surveillance.blocked(db, p, "missing", checked - timedelta(microseconds=1))
