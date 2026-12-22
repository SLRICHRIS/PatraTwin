"""Offline policy checks on the network boundary. No broker or physical equipment."""

import json
import sqlite3
import ssl
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock

import paho.mqtt.client as mqtt
import pytest

from patratwin import collector as c
from patratwin import telemetry as t


def _packet(**overrides):
    body = dict(
        schema="pt/v1",
        topic=t.PROBE,
        event_id="contract-check",
        source_id="F01",
        plant_id="P1",
        map_rev=1,
        captured_utc="2000-01-01T00:00:00Z",
        channel="CH01",
        raw=0,
        moisture=None,
        unit="%",
        quality="invalid",
        calibration_id="CAL-P1-1",
    )
    data = dict(qos=1, retain=False, mid=1, topic=t.PROBE, payload=json.dumps(body).encode())
    return SimpleNamespace(**(data | overrides))


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "events.sqlite3"
    with closing(sqlite3.connect(path)) as con:
        t.initialize(con)
    return path


@pytest.fixture
def config(db_path, monkeypatch):
    for key, value in {
        "USER": "observer",
        "PASSWORD": "test-only",
        "HOST": "localhost",
        "CLIENT_ID": "unit",
        "CA": str(db_path.parent / "ca.pem"),
    }.items():
        monkeypatch.setenv("PATRA_MQTT_" + key, value)
    monkeypatch.delenv("PATRA_MQTT_PORT", raising=False)
    monkeypatch.setenv("PATRA_DB", str(db_path))
    return c.Settings.from_env()


def _receipts(path):
    with closing(sqlite3.connect(path)) as con:
        return [
            row[0] for row in con.execute("SELECT status FROM telemetry_audit ORDER BY receipt")
        ]


def test_ack_follows_commit_and_redelivery_has_no_second_effect(db_path):
    verified = []

    def ack(_mid, _qos):
        verified.append(_receipts(db_path))
        return mqtt.MQTT_ERR_SUCCESS

    with ThreadPoolExecutor(max_workers=1) as worker:
        for _ in range(2):
            worker.submit(c.on_message, SimpleNamespace(ack=ack), db_path, _packet()).result()
    assert verified == [["accepted"], ["accepted", "duplicate"]]
    with closing(sqlite3.connect(db_path)) as con:
        assert con.execute("SELECT count(*) FROM telemetry_events").fetchone() == (1,)
        assert con.execute("SELECT count(*) FROM collector_events").fetchone() == (1,)


@pytest.mark.parametrize(
    "changes",
    [
        {"retain": True},
        {"qos": 0},
        {"qos": 2},
        {"topic": t.VISIT},
        {"topic": "pt/v1/f01/dose/cmd"},
        {"payload": b'{"topic":"pt/v1/f01/probe","source_id":"R01"}'},
        {"payload": b"\xff"},
        {"payload": b"{}" + b" " * c.MAX_PAYLOAD},
        {"payload": b'{"k":0,"k":1}'},
        {"payload": b"[" * 1500 + b"]" * 1500},
        {"payload": b'{"n":NaN}'},
        {"payload": b'{"n":1e999}'},
        {"payload": b"[]"},
    ],
)
def test_reject_malformed_or_non_sensor_receipts(db_path, changes):
    client = Mock()
    client.ack.return_value = mqtt.MQTT_ERR_SUCCESS
    message = _packet(**changes)
    c.on_message(client, db_path, message)
    assert _receipts(db_path) == ["rejected"]
    with closing(sqlite3.connect(db_path)) as con:
        assert con.execute("SELECT body FROM telemetry_audit").fetchone() == (None,)
        assert con.execute("SELECT count(*) FROM telemetry_events").fetchone() == (0,)
    if message.qos:
        client.ack.assert_called_once_with(message.mid, message.qos)
    else:
        client.ack.assert_not_called()


def test_invalid_mapping_goes_through_contract_validation(db_path):
    client = Mock()
    client.ack.return_value = mqtt.MQTT_ERR_SUCCESS
    packet = _packet()
    packet.payload = packet.payload.replace(b"CH01", b"CH02")
    c.on_message(client, db_path, packet)
    client.ack.assert_called_once_with(1, 1)
    with closing(sqlite3.connect(db_path)) as con:
        status, detail = con.execute("SELECT status, detail FROM telemetry_audit").fetchone()
        assert status == "rejected"
        assert "channel" in detail


def test_storage_failure_is_not_acknowledged(tmp_path):
    client = Mock()
    with pytest.raises(sqlite3.Error):
        c.on_message(client, tmp_path / "uninitialized.db", _packet())
    client.ack.assert_not_called()


def test_ack_failure_surfaces_after_commit(db_path):
    client = Mock()
    client.ack.return_value = mqtt.MQTT_ERR_NO_CONN
    with pytest.raises(ConnectionError):
        c.on_message(client, db_path, _packet())
    assert _receipts(db_path) == ["accepted"]


def test_connect_subscribes_only_two_exact_topics():
    client = Mock()
    client.subscribe.return_value = (mqtt.MQTT_ERR_SUCCESS, 1)
    c.on_connect(client, None, None, SimpleNamespace(is_failure=False), None)
    subscriptions = client.subscribe.call_args.args[0]
    assert [s[0] for s in subscriptions] == [t.PROBE, t.VISIT]
    for _, options in subscriptions:
        assert options.QoS == 1
        assert options.retainAsPublished
        assert options.retainHandling == 2
    client.publish.assert_not_called()


def test_rejected_connection_and_suback_fail_closed():
    client = Mock()
    with pytest.raises(ConnectionError):
        c.on_connect(client, None, None, SimpleNamespace(is_failure=True), None)
    client.subscribe.assert_not_called()
    for codes in ([1, 0], [1], [128, 1]):
        with pytest.raises(ConnectionError):
            c.on_subscribe(client, None, 1, [SimpleNamespace(value=v) for v in codes], None)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("PATRA_MQTT_HOST", "tcp://localhost"),
        ("PATRA_MQTT_USER", ""),
        ("PATRA_MQTT_PASSWORD", ""),
        ("PATRA_MQTT_CLIENT_ID", " "),
        ("PATRA_MQTT_PORT", "0"),
        ("PATRA_MQTT_CA", ""),
        ("PATRA_DB", ":memory:"),
        ("PATRA_DB", "file:nonpersistent"),
    ],
)
def test_environment_fails_closed(config, monkeypatch, key, value):
    assert config.port == 8883 and config.password not in repr(config)
    monkeypatch.setenv(key, value)
    with pytest.raises(ValueError):
        c.Settings.from_env()


def test_missing_trust_store_cannot_fall_back(config):
    with pytest.raises(OSError):
        c.build_client(config)


def test_verified_tls_and_persistent_client(config, monkeypatch):
    factory = Mock()
    client = factory.return_value
    client.connect.return_value = client.loop_forever.return_value = mqtt.MQTT_ERR_SUCCESS
    monkeypatch.setattr(c.mqtt, "Client", factory)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    trust = Mock(return_value=context)
    monkeypatch.setattr(c.ssl, "create_default_context", trust)
    c.run(config)
    trust.assert_called_once_with(ssl.Purpose.SERVER_AUTH, cafile=config.ca)
    assert context.minimum_version >= ssl.TLSVersion.TLSv1_2
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    client.tls_set_context.assert_called_once_with(context)
    client.tls_insecure_set.assert_not_called()
    assert factory.call_args.kwargs["manual_ack"]
    assert factory.call_args.kwargs["protocol"] == mqtt.MQTTv5
    kwargs = client.connect.call_args.kwargs
    assert kwargs["clean_start"] is False
    assert kwargs["properties"].SessionExpiryInterval == 86400
    assert kwargs["properties"].MaximumPacketSize == 8192
    client.disconnect.assert_called_once()


def test_existing_import_cannot_gain_collector_provenance_on_replay(db_path):
    from datetime import UTC, datetime

    message = _packet()
    with closing(sqlite3.connect(db_path)) as con:
        assert t.ingest(con, c._decode(message), datetime.now(UTC)) == "accepted"
    client = Mock()
    client.ack.return_value = mqtt.MQTT_ERR_SUCCESS
    c.on_message(client, db_path, message)
    with closing(sqlite3.connect(db_path)) as con:
        assert con.execute("SELECT count(*) FROM collector_events").fetchone() == (0,)


def test_missing_provenance_table_rolls_back_entire_receipt(db_path):
    with closing(sqlite3.connect(db_path)) as con:
        con.execute("DROP TABLE collector_events")
    client = Mock()
    with pytest.raises(sqlite3.Error):
        c.on_message(client, db_path, _packet())
    client.ack.assert_not_called()
    assert not _receipts(db_path)
