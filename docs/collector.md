# Local MQTT collector

Run this process on the greenhouse computer beside the broker and the SQLite ledger. Keep its credentials on that computer. The [Streamlit application](deployment.md) reads the ledger locally or uses the separate [HTTPS feed](feed.md). The collector subscribes to observations only. It cannot issue pump, valve or drive commands.

Restarting this collector adds the `collector_events` origin table to an existing ledger. Only new broker observations obtain an entry. See [local field setup](field.md) for the separate calibration and response workflow.

## Broker and device setup

1. Configure a dedicated MQTT 5 broker listener on the private network with a server certificate matching its DNS hostname, TLS 1.2 or newer, password authentication and anonymous access disabled. Restrict access to the greenhouse network. Disable retained publications on this broker and set the message payload limit to 4,096 bytes. The collector also advertises an 8,192-byte MQTT packet limit including protocol overhead.
2. Create separate credentials for the fixed ESP32, the observer and the collector. Restrict each account to its own role. The following [Mosquitto ACL](https://mosquitto.org/man/mosquitto-conf-5.html) entries use the account names `F01`, `R01` and `patratwin-collector`. Apply them through the broker's ACL backend. Remove broader default permissions and verify that the broker denies cross-device publishing.
3. Configure each ESP32 to verify the broker certificate with the correct CA, synchronise its clock to UTC and use its own credentials and client ID. Publish UTF-8 JSON to its exact topic with QoS 1 and retain disabled. Use the [device record format](telemetry.md#device-record-format), including the topic in the body. Retry with the same event ID and unchanged payload until the broker acknowledges. Send an image identifier separately from the image bytes.
4. Enable broker persistence for recovery across restarts. Reserve a stable client ID exclusively for the collector. An MQTT session can queue only after its subscriptions have been established. Check the broker's queue limits and storage retention before collecting data.

```text
user F01
topic write pt/v1/f01/probe

user R01
topic write pt/v1/r01/visit

user patratwin-collector
topic read pt/v1/f01/probe
topic read pt/v1/r01/visit
```

## Collector settings

Install the pinned Python requirements. Supply settings to the collector's environment using a local service manager or a private credential store. Keep them outside the repository and out of logs.

| Variable | Required value |
| --- | --- |
| `PATRA_DB` | Writable, persistent SQLite file on local disk. Create its parent directory with access limited to the team. |
| `PATRA_MQTT_HOST` | Broker host matching its server certificate. Omit the URL scheme and port. |
| `PATRA_MQTT_PORT` | Optional TCP port, default 8883 |
| `PATRA_MQTT_CA` | Path to a PEM file containing trusted broker CA certificates |
| `PATRA_MQTT_USER` | Read-only broker account, `patratwin-collector` for the ACL above |
| `PATRA_MQTT_PASSWORD` | Password for that account |
| `PATRA_MQTT_CLIENT_ID` | Stable 1–64 character ID using ASCII letters, digits, hyphen or underscore |

Start the process in the repository root.

```bash
python -m patratwin.collector
```

A successful subscription logs `Subscribed to the two observation topics`. Confirm an actual device transmission appears in the [receipt history](telemetry.md#import-a-local-recording). A connected broker alone cannot establish that any plant data has arrived.

## Receipt and recovery rules

The collector requests QoS 1 on exactly the two ACL topics and fails if either subscription is refused or downgraded. It suppresses retained history and asks the broker to preserve the retain flag on live messages. Retained, wrong-QoS, oversized, malformed and mismatched envelopes receive a rejection record. The service logs status only.

Each callback opens its own SQLite connection, timestamps arrival in UTC and commits the observation or rejection before [manually acknowledging the delivery](https://eclipse.dev/paho/files/paho.mqtt.python/html/client.html). A QoS 0 packet has no acknowledgement. QoS 1 can redeliver. The event ID prevents a retry from changing state twice. An ESP32's broker acknowledgement alone cannot establish that the collector has stored its observation.

If writing fails, the callback exits without acknowledging the message. The client requests a persistent session with a one-day expiry. Use a supervised service with restart backoff. Resolve certificate, credential, subscription or disk errors before restoring service. Preserve the client ID and database on restart. Check gaps against the original device records, since broker retention limits can expire queued observations.
