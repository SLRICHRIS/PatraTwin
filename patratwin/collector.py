"""Read two sensor topics over MQTT 5/TLS and commit receipts before PUBACK."""

from __future__ import annotations

import logging
import os
import re
import sqlite3
import ssl
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import paho.mqtt.client as mqtt

from patratwin import telemetry

MAX_PAYLOAD = 4096
SOURCES = {telemetry.PROBE: "F01", telemetry.VISIT: "R01"}
LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    user: str
    password: str = field(repr=False)
    client_id: str
    ca: Path
    database: Path

    @classmethod
    def from_env(cls) -> Settings:
        def required(name: str) -> str:
            value = os.environ.get(name, "")
            if not value.strip():
                raise ValueError(f"Missing {name}")
            return value

        host = required("PATRA_MQTT_HOST")
        if any(c.isspace() or c in "/@?#" for c in host):
            raise ValueError("Use a broker hostname without a URL or credentials")
        port = int(os.environ.get("PATRA_MQTT_PORT", "8883"))
        if not 1 <= port <= 65535:
            raise ValueError("Invalid PATRA_MQTT_PORT")
        client_id = required("PATRA_MQTT_CLIENT_ID")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", client_id):
            raise ValueError("Invalid PATRA_MQTT_CLIENT_ID")
        database = required("PATRA_DB")
        if database == ":memory:" or database.startswith("file:"):
            raise ValueError("PATRA_DB must be a persistent local file path")
        return cls(
            host,
            port,
            required("PATRA_MQTT_USER"),
            required("PATRA_MQTT_PASSWORD"),
            client_id,
            Path(required("PATRA_MQTT_CA")),
            Path(database),
        )


def _decode(message: mqtt.MQTTMessage) -> dict:
    if message.qos != 1 or message.retain:
        raise ValueError("Require non-retained QoS 1")
    if len(message.payload) > MAX_PAYLOAD:
        raise ValueError("Payload exceeds limit")
    try:
        topic = message.topic
        payload = telemetry.decode_json(message.payload.decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise ValueError("Malformed UTF-8 or JSON object") from exc
    if (
        topic not in SOURCES
        or payload.get("topic") != topic
        or payload.get("source_id") != SOURCES[topic]
    ):
        raise ValueError("Unexpected broker topic or source")
    return payload


def on_message(client: mqtt.Client, database: Path, message: mqtt.MQTTMessage) -> None:
    received = datetime.now(UTC)
    # A short-lived connection stays on the callback's thread. Never ACK a
    # storage failure. A redelivery after commit is handled by the event ID.
    with closing(sqlite3.connect(database, timeout=5)) as db:
        db.execute("PRAGMA synchronous=FULL")
        try:
            payload = _decode(message)
        except ValueError as exc:
            status = telemetry.reject_transport(db, received, str(exc))
        else:
            # Atomically distinguish authenticated broker intake from file imports.
            # A replay cannot upgrade an earlier import into field evidence.
            with telemetry._transaction(db):
                status = telemetry.ingest(db, payload, received)
                if status in ("accepted", "late"):
                    db.execute("INSERT INTO collector_events VALUES (?)", (payload["event_id"],))
    if message.qos in (1, 2) and client.ack(message.mid, message.qos) != mqtt.MQTT_ERR_SUCCESS:
        raise ConnectionError("Broker acknowledgment failed")
    LOG.info("Receipt %s", status)


def on_connect(client, _database, _flags, reason_code, _properties):
    if reason_code.is_failure:
        raise ConnectionError("Broker refused the connection")
    # Preserve the origin's retained flag on live deliveries. Never request
    # historical retained records on subscription or reconnection.
    options = mqtt.SubscribeOptions(qos=1, retainAsPublished=True, retainHandling=2)
    result, _ = client.subscribe([(topic, options) for topic in SOURCES])
    if result != mqtt.MQTT_ERR_SUCCESS:
        raise ConnectionError("Failed to request subscriptions")


def on_subscribe(_client, _database, _mid, reason_codes, _properties):
    if len(reason_codes) != len(SOURCES) or any(code.value != 1 for code in reason_codes):
        raise ConnectionError("Broker must grant both subscriptions at QoS 1")
    LOG.info("Subscribed to the two observation topics")


def build_client(config: Settings) -> mqtt.Client:
    context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=config.ca)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=config.client_id,
        protocol=mqtt.MQTTv5,
        userdata=config.database,
        manual_ack=True,
    )
    client.tls_set_context(context)
    client.username_pw_set(config.user, config.password)
    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_message = on_message
    client.reconnect_delay_set(min_delay=1, max_delay=60)
    return client


def run(config: Settings) -> None:
    client = build_client(config)
    with closing(sqlite3.connect(config.database)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        telemetry.initialize(db)

    properties = mqtt.Properties(mqtt.PacketTypes.CONNECT)
    properties.SessionExpiryInterval = 86400
    properties.MaximumPacketSize = 8192
    try:
        result = client.connect(
            config.host, port=config.port, keepalive=60, clean_start=False, properties=properties
        )
        if result != mqtt.MQTT_ERR_SUCCESS:
            raise ConnectionError("Connection failed")
        if client.loop_forever() != mqtt.MQTT_ERR_SUCCESS:
            raise ConnectionError("MQTT network loop failed")
    finally:
        client.disconnect()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        run(Settings.from_env())
    except KeyboardInterrupt:
        LOG.info("Stopped")
    except (ValueError, OSError, sqlite3.Error) as exc:
        raise SystemExit(f"Collector stopped. {exc}") from None


if __name__ == "__main__":
    main()
