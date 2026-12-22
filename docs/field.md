# Commission the local field twin

The local computer owns each plant’s calibration, live probe observations, watering records, model versions and review decisions. The public application stays read-only. The field CLI never publishes an MQTT message or opens a valve.

## Start with one real pot

Use the [collector setup](collector.md) on the project computer. Back up the ledger using a consistent SQLite backup before upgrading. Restart the collector with this release. Keep the broker identity rules, equipment log and device clock checks in place. Set `PATRA_DB` to its existing file. Never point the field CLI at an offline recording database.

```sh
python -m patratwin.field inspect P1
python -m patratwin.field template profile
python -m patratwin.field template start
python -m patratwin.field template verified
python -m patratwin.field template fault
```

The command prints blank JSON forms. Fill only from reviewed measurements and real records. Keep the files in a private directory outside Git, such as `.local/`. The CLI reads one UTF-8 JSON object up to 8 KiB from the supplied path or standard input (`-`). Unknown fields, repeated keys, non-finite numbers and conflicting replacements fail. Use UTC timestamps with seconds ending in Z. Identifiers follow the [device rules](telemetry.md). Operator and reviewer IDs record attribution. Access control comes from the host account and file permissions. These labels do not authenticate a person.

### 1. Register the calibrated storage scale

| Profile fields | Required evidence |
| --- | --- |
| `profile_id`, `plant_id`, `map_rev`, `calibration_id` | New unique version for that pot. Use the existing v1 channel mapping and probe calibration ID. |
| `reviewer`, `evidence_id`, `valid_from`, `valid_until` | Reviewer, private calibration report reference, effective start and expiry. Register within two minutes of the effective start. History begins at registration. |
| `index_min`, `index_max`, `storage_min_ml`, `storage_max_ml` | Increasing endpoints of a verified linear interval for the same pot, medium, root-zone volume and probe. Check multiple independent reference measurements across the range. Withhold the profile if this approximation fails. |
| `probe_sd_ml`, `process_sd_ml_sqrt_h` | Positive measurement SD in mL from repeated reference checks and process noise in mL per square root hour from independent water-balance discrepancies. |
| `et_ml_h`, `drainage_ml_h` | Reviewed loss rates for settled periods, in mL per hour. Measure dry-down and drainage independently. A zero needs field evidence. Do not infer water storage from a percentage alone. |
| `lower_ml`, `target_ml`, `upper_ml`, `cap_ml`, `settle_minutes` | Reviewed operating band, single-dose limit and measured settling interval. Recommission after a change of medium, stage, sensor, outlet or relevant operating conditions. |

```sh
python -m patratwin.field record profile .local/profile.json
```

The calibration is per pot. Its linear storage conversion is independent of how many millilitres reach or remain in that pot after a watering. A replaced profile automatically stops using earlier models and response estimates. The original records remain available. Existing map and calibration identifiers are fixed by the wire contract. A physical remap requires a reviewed contract change.

### 2. Record physical watering, including manual care

Before relying on the shared meter, compare it with collected water at each outlet and check adjacent pots. If one branch cannot isolate one pot, keep plant-level advice disabled. During the pilot keep an independent log of every watering and exclude any period with missing interventions. Do not defer necessary care to preserve a forecast label.

1. At actual delivery start, record the pot, profile, unique operation (`command_id`), mapped `valve_id`, operator, `started_utc` and `before_id`. The latter must be the latest live probe already available at start, valid and at most two minutes old. Record the start immediately, within two minutes. This records an action performed outside the software.
2. Record the real stop time, meter identifier and measured delivery. Collect drainage over the verification interval. Check isolation and settling. Use the second of the first two live probes after the reviewed soak time for `after_id`. Both must be valid, at most two minutes apart, with the second within four minutes of the minimum soak time. Their storage difference must be within two probe SDs.
3. Only a reviewed, isolated delivery with a resolvable rise can enter learning. The gain must be positive beyond twice the difference noise and no greater than full retention. The measured storage must also agree with the balance within three combined standard deviations. If the check fails or the outcome is unknown, keep the operation pending while investigating. Record a fault if it cannot be verified. Inspect the line and register a new reviewed profile for that pot before resuming.
4. Keep a single branch in the supervised trial through review. Every recorded start shares this restriction. The software blocks conflicting records and advice. A separate physical interlock is still required. If a watering was missed entirely, withdraw the model, reconcile the independent log and restart with a new profile. The engine cannot detect an unreported intervention.

Use the matching command when the associated evidence exists. A fault is an alternative terminal outcome for a pending operation.

```sh
python -m patratwin.field record start .local/start.json
python -m patratwin.field record verified .local/verified.json
python -m patratwin.field record fault .local/fault.json
```

### 3. Understand the estimate

The physical prediction is previous storage plus pot inflow minus drainage and evapotranspiration. Verification uses measured delivery and collected drainage. For a settled no-water interval the inflow is zero. Losses scale with elapsed time using the reviewed rates. These are local approximations. They do not establish transpiration from light or humidity.

The first usable sample initializes storage and variance. For a complete settled 30-minute history the engine recomputes a scalar Kalman filter in capture order. At each interval it adds process variance times hours, then combines the prior with the calibrated probe according to their relative variances. Only the current window is replayed, so refreshing or restarting cannot double-count an observation. The filter assumes independent, approximately unbiased errors. Drift or correlated noise can make the uncertainty too small.

The latest probe must be valid and no older than two minutes. No interval may have a gap over 90 seconds. The 15- and 30-minute reference readings and measured future endpoint each require one unambiguous match within 15 seconds of the target. No interpolation is used. Anchor time is the probe capture time. Its original receipt is the information cutoff. An R01 visit must be available by that cutoff, fresh within ten minutes and unsuperseded at live review. The first complete model input needs a verified prior delivery and settled history.

### 4. Fit, check and release a model

Select the split days before examining outcomes. The three environment variables below are ISO calendar dates in Indian Standard Time. Training starts at profile registration. Calibration and test start at their respective midnights. The final midnight is exclusive and must have passed.

```sh
python -m patratwin.field fit P1 --calibration "$CALIBRATION_DAY" --test "$TEST_DAY" --until "$END_DAY"
```

Only collector-marked records for the current profile enter the engine. The local database holds the model and a digest of eligible windows. The report includes exclusions, split counts, prediction error, coverage and the matched robot comparison. Review the [hybrid model gates](hybrid.md). Model fitting alone cannot activate a candidate. A passing result permits separate human review. Only after that review use the returned model ID and the responsible reviewer’s ID.

```sh
python -m patratwin.field release P1 "$MODEL_ID" --reviewer "$REVIEWER"
python -m patratwin.field inspect P1 --log
python -m streamlit run streamlit_app.py --server.address=127.0.0.1
```

The local **Record** view shows the estimate, uncertainty, forecast, retained fraction and review status. A candidate volume is displayed only for a qualified review. See [response learning and decision rules](advice.md). The output is a 30-minute no-water projection. A proposed volume uses current storage and measured response. The system does not predict a causal effect for arbitrary future watering schedules.

To disable the released model, append a withdrawal. The previous version and its evaluation remain in the ledger.

```sh
python -m patratwin.field withdraw P1 --reviewer "$REVIEWER"
```

## Audit, failure handling and rollback

- The collector commits the event, audit receipt and `collector_events` provenance marker atomically. Imports and pre-upgrade events stay in observation history. They cannot acquire a marker on replay. The marker identifies the intake path. It cannot verify hardware honesty or detect a mislabelled device. Use a dedicated device broker and keep development traffic separate.
- `field_profiles`, `field_actions`, `field_outcomes`, `field_models` and `field_reviews` are added by the private record command. Only explicit `inspect --log` creates and appends to `field_decisions`. The dashboard opens its database in read-only mode.
- Keep the calibration records, Git revision and as-collected database with the research report. Model JSON is bound to the active profile, implementation version and recorded input digest. Integrity checks detect accidental changes. Protect the ledger against untrusted writers.
- Stop the upgraded collector before rolling back software. The earlier application can ignore the additional tables. Keep a backup and preserve newer records. Periods collected with the older release will lack live provenance. Do not backfill it manually.
- Assess forecast accuracy and interval coverage prospectively on later eligible days. Audit each hold and missed visit. There are no bundled field histories or measured performance results.
