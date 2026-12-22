"""Small, bounded, read-only adapters. No device or actuator access from the web app."""

from __future__ import annotations

import csv
import http.client
import io
import json
import sqlite3
import ssl
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from . import telemetry

COMMON = "schema,topic,source_id,event_id,captured_utc,plant_id,map_rev"
COLUMNS = {
    "probe": COMMON + ",channel,calibration_id,raw,moisture,unit,quality",
    "visit": COMMON + ",visit_id,air_C,leaf_C,rh_pct,light_klx,image_id,view_status",
}


class SourceError(Exception):
    """Public diagnostic with no payload, path, host or credential."""


@dataclass(frozen=True)
class Batch:
    name: str
    events: tuple[dict, ...] = field(default_factory=tuple, repr=False)
    counts: dict[str, int] = field(default_factory=dict)
    issues: tuple[str, ...] = ()
    error: str = ""


def parse(data: bytes, fmt: str, received_at: datetime, name: str = "File review") -> Batch:
    if len(data) > telemetry.MAX_BYTES:
        raise SourceError("The input is larger than 1 MiB.")
    try:
        with closing(sqlite3.connect(":memory:")) as db:
            telemetry.initialize(db)
            counts = telemetry.replay(db, data.decode("utf-8"), fmt, received_at)
            events = tuple(
                json.loads(row[0])
                for row in db.execute(
                    "SELECT body FROM telemetry_events ORDER BY captured_utc DESC, event_id"
                )
            )
            issues = tuple(
                f"Record {index} · {status} · {reason}"
                for index, status, reason in db.execute(
                    "SELECT receipt,status,detail FROM telemetry_audit WHERE status IN ('rejected','conflict') ORDER BY receipt LIMIT 10"
                )
            )
            return Batch(name, events, counts, issues)
    except (ValueError, OverflowError, sqlite3.Error, TypeError):
        raise SourceError(
            "Could not read the file. Check UTF-8 encoding, column names, record count and JSON syntax."
        ) from None


def fetch(url: str, token: str) -> bytes:
    """One validated HTTPS origin from operator settings. No redirects, cookies or proxies."""
    endpoint = urlsplit(url)
    if (
        endpoint.scheme != "https"
        or not endpoint.hostname
        or endpoint.username is not None
        or endpoint.password is not None
        or endpoint.query
        or endpoint.fragment
        or endpoint.path != "/v1/events"
        or not token.isascii()
        or not token.isprintable()
        or any(c.isspace() for c in token)
        or len(token) < 32
    ):
        raise SourceError("Check the server feed settings.")
    client = http.client.HTTPSConnection(
        endpoint.hostname, endpoint.port or 443, timeout=6, context=ssl.create_default_context()
    )
    with closing(client):
        client.request(
            "GET",
            endpoint.path,
            headers={"Authorization": "Bearer " + token, "Accept": "application/x-ndjson"},
        )
        response = client.getresponse()
        if response.status != 200 or response.headers.get_content_type() != "application/x-ndjson":
            raise SourceError("The feed did not return a valid event stream.")
        data = response.read(telemetry.MAX_BYTES + 1)
        if len(data) > telemetry.MAX_BYTES:
            raise SourceError("Feed too large. Check the gateway export window.")
        return data


def local_data(path: str) -> bytes:
    """Apply the same bounded read-only window as the local export service."""
    from .feed_server import snapshot

    return snapshot(Path(path), datetime.now(UTC))


def read_source(url: str = "", token: str = "", path: str = "") -> Batch:
    if not any((url, token, path)):
        return Batch("Unconnected")
    if (path and (url or token)) or bool(url) != bool(token):
        return Batch(
            "Configuration", error="Choose one input source and provide all required settings."
        )
    name = "Local ledger" if path else "HTTPS feed"
    try:
        raw = local_data(path) if path else fetch(url, token)
        if not raw.strip():
            return Batch(name)
        return parse(raw, "jsonl", datetime.now(UTC), name)
    except SourceError as exc:
        return Batch(name, error=str(exc))
    except (
        http.client.HTTPException,
        OSError,
        sqlite3.Error,
        ValueError,
        OverflowError,
        TypeError,
        RecursionError,
    ):
        return Batch(name, error="Source unavailable. Check the gateway and server settings.")


def csv_bytes(events: tuple[dict, ...], kind: str) -> bytes:
    fields = COLUMNS[kind].split(",")
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writeheader()
    topic = telemetry.PROBE if kind == "probe" else telemetry.VISIT
    for event in events:
        if event["topic"] == topic:
            writer.writerow(event)
    return output.getvalue().encode("utf-8")
