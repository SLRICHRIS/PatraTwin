"""Verify the export boundary without generating any measurement data."""

import secrets
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from threading import Thread
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from wsgiref.simple_server import make_server

import pytest

from patratwin import feed_server, telemetry


@pytest.fixture
def settings(tmp_path, monkeypatch):
    database = tmp_path / "collection.db"
    token = secrets.token_urlsafe(32)
    monkeypatch.setenv("PATRA_DB", str(database))
    monkeypatch.setenv("PATRA_FEED_TOKEN", token)
    return database, token


@pytest.fixture
def endpoint(settings):
    database, token = settings
    with make_server("127.0.0.1", 0, feed_server.create_app()) as server:
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield database, token, f"http://127.0.0.1:{server.server_port}/v1/events"
        finally:
            server.shutdown()
            thread.join(timeout=2)


def request(url, token, method="GET"):
    headers = {} if token is None else {"Authorization": "Bearer " + token}
    req = Request(url, headers=headers, method=method)
    try:
        response = build_opener(ProxyHandler({})).open(req, timeout=3)
    except HTTPError as error:
        response = error
    with response:
        assert "no-store" in response.headers["Cache-Control"]
        return response.status, response.headers, response.read()


@pytest.mark.parametrize("token", ["", "short", "a" * 31, " " * 32])
def test_invalid_credentials_fail_closed(settings, monkeypatch, token):
    monkeypatch.setenv("PATRA_FEED_TOKEN", token)
    with pytest.raises(ValueError):
        feed_server.create_app()


def test_local_only(settings, monkeypatch):
    assert feed_server.HOST == "127.0.0.1"
    monkeypatch.delenv("PATRA_DB")
    with pytest.raises(ValueError):
        feed_server.create_app()


def test_no_access_without_token(endpoint):
    database, token, url = endpoint
    for supplied in (None, secrets.token_urlsafe(32)):
        status, headers, body = request(url, supplied)
        assert status == 401
        assert headers["WWW-Authenticate"] == "Bearer"
        assert body == b""
    assert request(url + "/extra", token)[0] == 404
    assert request(url + "?query=ignored", token)[0] == 404
    assert request(url, token, "POST")[0] == 405
    assert not database.exists()


def test_database_unavailable_never_creates_or_leaks(endpoint):
    database, token, url = endpoint
    status, _, body = request(url, token)
    assert status == 503 and body == b""
    assert not database.exists()
    database.write_bytes(b"invalid sqlite file")
    status, _, body = request(url, token)
    assert status == 503 and body == b""


def test_empty_collection_with_rejected_receipt_remains_empty(endpoint):
    database, token, url = endpoint
    with closing(sqlite3.connect(database)) as db:
        telemetry.initialize(db)
        assert telemetry.ingest(db, {"unexpected": "audit only"}, datetime.now(UTC)) == "rejected"
    before = database.read_bytes()
    status, headers, body = request(url, token)
    assert status == 200 and headers["Content-Type"] == "application/x-ndjson"
    assert body == b""
    assert database.read_bytes() == before


def test_unexpected_stored_fields_fail_closed(endpoint):
    database, token, url = endpoint
    with closing(sqlite3.connect(database)) as db, db:
        telemetry.initialize(db)
        now = datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
        db.execute(
            """INSERT INTO telemetry_events
                (plant_id, kind, event_id, captured_utc, received_utc, body)
                VALUES ('P1', 'probe', 'corrupt', ?, ?, '{"unexpected":"private"}')""",
            (now, now),
        )
    status, _, body = request(url, token)
    assert status == 503 and body == b""
