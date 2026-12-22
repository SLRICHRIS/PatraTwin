"""Read-only telemetry export. Serve on loopback behind a trusted HTTPS gateway."""

import json
import os
import re
import secrets
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from wsgiref.simple_server import WSGIRequestHandler, make_server

from patratwin import telemetry

HOST = "127.0.0.1"
PORT = 8765
WINDOW = timedelta(minutes=90)
PER_POT = 100

# The telemetry table already indexes (plant_id, kind, captured_utc).
_SELECT = """
    SELECT event_id, captured_utc, received_utc, visit_id, body
    FROM telemetry_events
    WHERE plant_id = ? AND kind = ? AND captured_utc BETWEEN ? AND ? AND received_utc <= ?
    ORDER BY captured_utc DESC LIMIT ?
"""


def _utc(clock: datetime) -> str:
    return clock.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def snapshot(database: Path, now: datetime) -> bytes:
    """Export one consistent window. Never expose raw receipts or audit rows."""
    if now.utcoffset() is None:
        raise ValueError("An aware clock is required")
    end, start = _utc(now), _utc(now - WINDOW)
    uri = database.resolve(strict=True).as_uri() + "?mode=ro"
    events = []
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 8192)
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        for index in range(1, 10):
            plant = f"P{index}"
            rows = []
            for kind, topic in (("probe", telemetry.PROBE), ("visit", telemetry.VISIT)):
                params = (plant, kind, start, end, end, PER_POT)
                for event_id, captured, received, visit_id, body in db.execute(_SELECT, params):
                    payload = json.loads(body)
                    if not isinstance(payload, dict):
                        raise ValueError("Invalid event")
                    # Fail closed if a row was inserted outside normal intake.
                    record = telemetry.normalize(payload, received)
                    if (
                        record["plant_id"] != plant
                        or record["topic"] != topic
                        or record["event_id"] != event_id
                        or record["captured_utc"] != captured
                        or record.get("visit_id") != visit_id
                    ):
                        raise ValueError("Mismatched event")
                    line = json.dumps(record, allow_nan=False, separators=(",", ":")) + "\n"
                    rows.append((captured, event_id, line))
            events.extend(sorted(rows)[-PER_POT:])
    content = "".join(line for _, _, line in sorted(events)).encode("utf-8")
    if len(content) > telemetry.MAX_BYTES:
        raise ValueError("Export exceeds intake limit")
    return content


def create_app():
    """Build the WSGI application from local service environment variables only."""
    path = os.environ.get("PATRA_DB")
    token = os.environ.get("PATRA_FEED_TOKEN", "")
    if not path or not re.fullmatch(r"[A-Za-z0-9._~+/\-]{32,}={0,2}", token):
        raise ValueError("Set PATRA_DB and a bearer token of at least 32 characters")
    database = Path(path).resolve()
    expected = ("Bearer " + token).encode("ascii")

    def serve(environ, start_response):
        headers = [
            ("Cache-Control", "private, no-store"),
            ("X-Content-Type-Options", "nosniff"),
        ]
        content = b""
        supplied = environ.get("HTTP_AUTHORIZATION", "").encode("latin-1", "replace")
        if environ.get("PATH_INFO") != "/v1/events" or environ.get("QUERY_STRING"):
            status = "404 Not Found"
        elif environ.get("REQUEST_METHOD") != "GET":
            status = "405 Method Not Allowed"
            headers.append(("Allow", "GET"))
        elif not secrets.compare_digest(supplied, expected):
            status = "401 Unauthorized"
            headers.append(("WWW-Authenticate", "Bearer"))
        else:
            try:
                content = snapshot(database, datetime.now(UTC))
            except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError, RecursionError):
                status = "503 Service Unavailable"
            else:
                status = "200 OK"
                headers.append(("Content-Type", "application/x-ndjson"))
        headers.append(("Content-Length", str(len(content))))
        start_response(status, headers)
        return [content]

    return serve


class _QuietHandler(WSGIRequestHandler):
    timeout = 5

    def log_message(self, *args):
        # Avoid logging request lines, including malformed query strings.
        pass


def main() -> None:
    try:
        app = create_app()
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    with make_server(HOST, PORT, app, handler_class=_QuietHandler) as server:
        print(f"Read-only feed listening on http://{HOST}:{PORT}/v1/events")
        server.serve_forever()


if __name__ == "__main__":
    main()
