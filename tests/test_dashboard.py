"""Exercise real Streamlit widgets and the empty, disconnected state."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from patratwin import sources, telemetry
from patratwin.twins import PLANTS, project

APP = Path(__file__).resolve().parents[1] / "streamlit_app.py"


@pytest.fixture
def ui(monkeypatch):
    for key in ("PATRA_FEED_URL", "PATRA_FEED_TOKEN", "PATRA_DB"):
        monkeypatch.setenv(key, "")
    app = AppTest.from_file(str(APP), default_timeout=8).run()
    assert not app.exception
    return app


def test_cold_start_and_navigation(ui):
    assert all(ui.button(key="select_" + plant) for plant in PLANTS)
    body = " ".join(item.proto.body for item in ui.get("html"))
    assert "Awaiting data" in body
    assert "No source connected" in body
    assert "P5 overview" in body
    assert not ui.get("arrow_vega_lite_chart")
    ui.button(key="select_P7").click().run()
    assert ui.session_state.selected == "P7"
    ui.button[-1].click().run()
    assert not ui.exception
    assert ui.get("segmented_control")[0].value == "Pipeline"
    assert len(ui.get("file_uploader")) == 1
    assert len(ui.get("download_button")) == 2
    for name in ("History", "Record", "Greenhouse"):
        ui.get("segmented_control")[0].set_value(name).run()
        assert not ui.exception


def test_empty_local_file_readonly(tmp_path):
    missing = tmp_path / "missing.db"
    result = sources.read_source(path=str(missing))
    assert result.error and not result.events and not missing.exists()
    assert str(missing) not in result.error
    with closing(sqlite3.connect(missing)) as db:
        telemetry.initialize(db)
    before = missing.read_bytes()
    result = sources.read_source(path=str(missing))
    assert not result.error and not result.events
    assert before == missing.read_bytes()
    twins = project(result, datetime.now(UTC))
    assert len(twins) == 9 and all(p.moisture is None and not p.visits for p in twins)
    assert twins[4].valve == "V05" and twins[4].channel == "CH05"


@pytest.mark.parametrize("kind", ["probe", "visit"])
def test_templates_are_headers_only(kind):
    content = sources.csv_bytes((), kind)
    assert content.decode().splitlines() == [sources.COLUMNS[kind]]
    with pytest.raises(sources.SourceError):
        sources.parse(content, "csv", datetime.now(UTC))


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/v1/events",
        "https://a/b",
        "https://a/v1/events?q=1",
        "https://x@a/v1/events",
        "https://a:bad/v1/events",
    ],
)
def test_bad_endpoint_is_not_contacted(url):
    token = "x" * 32
    batch = sources.read_source(url, token)
    assert batch.error and token not in batch.error and not batch.events


def test_no_readout_for_invalid_and_old_observations():
    # Test the age boundaries without generating a series or fitting a model.
    now = datetime.now(UTC)
    event = dict(
        topic=telemetry.PROBE, plant_id="P1", quality="invalid", captured_utc=now.isoformat()
    )
    assert project(sources.Batch("Boundary", (event,)), now)[0].status == "Invalid probe"
    event["quality"] = "ok"
    assert (
        project(sources.Batch("Boundary", (event,)), now + timedelta(minutes=2))[0].status
        == "Fresh probe"
    )
    assert (
        project(sources.Batch("Boundary", (event,)), now + timedelta(seconds=121))[0].moisture
        is None
    )


def test_file_too_large():
    with pytest.raises(sources.SourceError):
        sources.parse(bytes(telemetry.MAX_BYTES + 1), "jsonl", datetime.now(UTC))


def test_upload_cannot_change_other_session(ui):
    ui.session_state.upload_batch = sources.Batch("File review")
    ui.run()
    assert "File review" in " ".join(item.proto.body for item in ui.get("html"))
    second = AppTest.from_file(str(APP)).run()
    assert "upload_batch" not in second.session_state
    assert not second.exception
