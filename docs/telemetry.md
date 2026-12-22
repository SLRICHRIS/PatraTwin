# Replaying observations

For live data, use the [MQTT collector](collector.md). The offline importer checks existing device records and writes the event and receipt tables. It has no network client, command queue or path to the pump. Device IDs in files are assertions, not proof of device identity. Authenticate publishers before connecting real equipment.

The [local field engine](field.md) accepts only records marked by the updated MQTT collector. A CLI import does not get a live marker. Use a separate database for imports.

## Import a local recording

Use Python 3.12 from the repository root. Point `RECORDING` at a trusted device capture and `PATRA_DB` at the local SQLite database. The import preserves device timestamps and records the import instant separately.

```bash
python -m patratwin.telemetry "$RECORDING" --db "$PATRA_DB"
```

Check the receipt history in the SQLite shell or Python's SQLite module.

```sql
SELECT received_utc, event_id, status, detail
FROM telemetry_audit
ORDER BY receipt;
```

## Device record format

Supply one JSON object per line or a CSV with a header. The keys are case-sensitive. Each row needs every common key and every key for its topic. A mixed CSV uses both sets of columns, leaving unrelated cells empty. Empty CSV cells represent JSON null. Numeric cells use decimal numbers without a unit suffix.

| Common field | Rule |
| --- | --- |
| `schema` | `pt/v1` |
| `topic`, `source_id` | `pt/v1/f01/probe` from `F01` or `pt/v1/r01/visit` from `R01` |
| `event_id` | Globally unique in the database |
| `captured_utc` | UTC, `YYYY-MM-DDTHH:MM:SSZ`. Include seconds and up to six fractional digits. The offset `+00:00` is also accepted. |
| `plant_id`, `map_rev` | `P1` through `P9`, integer revision `1` |

Event, visit and image identifiers start with an ASCII letter or digit. They may contain letters, digits, periods, underscores, colons and hyphens, up to 64 total characters. Image IDs never open files or URLs. Remapping a channel or recalibrating a probe requires a reviewed update to the mapping contract.

### Fixed probe

| Field | Rule |
| --- | --- |
| `channel`, `calibration_id` | P1 uses `CH01` and `CAL-P1-1`. P9 uses `CH09` and `CAL-P9-1`. |
| `raw` | Integer ADC count from 0 to 4095 |
| `unit`, `moisture` | `%` and a number from 0 to 100. Treat this as a moisture index until volumetric calibration has been verified. |
| `quality` | `ok` or `invalid`. Invalid readings may use null moisture. |

### Observer visit

| Field | Rule |
| --- | --- |
| `visit_id` | Unique ID per plant stop |
| `view_status` | `ok` or `missed` |
| `air_C`, `leaf_C` | Temperatures in °C from −40 to 85 |
| `rh_pct`, `light_klx` | Relative humidity from 0 to 100%, illuminance from 0 to 200 klx |
| `image_id` | Identifier of the separately stored image |

For `missed`, set all four measurements and `image_id` to null. These limits check the wire format and screen gross errors. Confirm actual sensor ranges and uncertainty before trials.

## State and audit semantics

- `accepted` records a new head for one plant and observation kind. A missed view or invalid reading supersedes older data. Consumers must check both quality and age before use.
- `late` preserves an older observation for audit without replacing the newest state.
- `duplicate` means a canonical event already exists. The same event ID with changed fields, a reused visit ID or a second ID at the same plant, kind and instant returns `conflict`. The first record stands.
- `rejected` records a contract violation, including an unknown field, out-of-range value or capture after receipt. A rejection does not reserve an event ID.
- `telemetry_events` holds normalized accepted and late observations. `telemetry_audit` retains each receipt and reason, with a payload copy when it is serializable and within the size limit. Treat audit content as untrusted input.

Use `initialize(db)` once per SQLite database. Pass an aware receipt clock to `ingest(db, payload, received_at)` or `replay(db, text, fmt, received_at)`. Query `latest(db, "P5", "probe", as_of=cutoff)` with an aware cutoff, defaulting to current UTC. The result is a normalized dictionary or `None`. Both capture and receipt must be at or before the cutoff. Replay assigns the import instant to every receipt. To reproduce historical arrival delays, call `ingest` in original arrival order with each original trusted receipt time.

## File limits and failure handling

Use UTF-8, at most 1 MiB and 2,000 records. The importer limits each serialized object to 4,096 characters. Malformed file structure, duplicate keys, invalid CSV columns and batch size violations roll back the batch. Individual contract failures receive audit entries alongside valid observations. The CLI prints counts by status. Check for rejected and conflicting rows before relying on the resulting state.
