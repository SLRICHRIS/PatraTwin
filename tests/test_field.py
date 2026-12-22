"""CLI and orchestration checks on empty ledgers, contracts and timestamp algebra."""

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
