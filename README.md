# PatraTwin

**Nine greenhouse tomato twins with local field analysis and a read-only Streamlit dashboard.**

Each pot has a fixed identifier, a root-zone probe, a mapped outlet and an independent record of observer-robot visits. On first launch the dashboard shows nine mapped pots and zero observations. A dash means the measurement is unavailable. The application never fills in a missing observation.

## Local field engine

Start by commissioning one pot. The private engine needs real measurements from a calibrated probe, a greenhouse station with irradiance in W/m², a scale and an isolated, metered outlet. The robot can add matched visits. The BH1750 measures illuminance in lux and cannot supply the irradiance input.

| Step | What the local tomato twin does |
| --- | --- |
| 1. [Stage](docs/tomato.md) | Binds a manually confirmed tomato stage to the cultivar, cycle, transplant date and its own calibration. |
| 2. [Water loss](docs/tomato.md) | Uses measured vapour pressure deficit, irradiance and canopy area to estimate evapotranspiration. |
| 3. [Per-pot learning](docs/tomato.md) | Updates the loss coefficients with bounded recursive least squares using reviewed weighing intervals. |
| 4. [Probe checks](docs/monitor.md) | Tests Kalman innovations, cumulative deviations and repeated ADC counts. |
| 5. [Independent checks](docs/field.md) | Compares calibrated storage to held-out pot weighings. A failed reference blocks volume review. |
| 6. [Alternatives](docs/planning.md) | Compares no water, one immediate pulse and a possible delayed pulse where feasible. |
| 7. [Planning](docs/planning.md) | Recomputes a constrained, metered first step on each qualified reading. |
| 8. [Uncertainty](docs/monitor.md) | Recalculates forecast margins from measured outcomes, with the validated release margin as a floor. |
| 9. [Explanation](docs/hybrid.md) | Shows the physical balance, signed model contributions, limits and evidence behind a decision. |
| 10. [Model monitoring](docs/monitor.md) | Scores future endpoints, holds on drift and supports a reviewed rollback. |

The local engine uses `pt-engine/v2`. Version 1 observations and reviews remain in the private ledger. Register the tomato profile and refit before reviewing new volumes. The implementation has no claim of measured forecasting accuracy, water savings or agronomic benefit until the field trial is complete.

Start with the [commissioning guide](docs/field.md), [forecast validation](docs/hybrid.md) and [watering review rules](docs/advice.md). No sample farm, model weights, default crop thresholds or simulated readings are included. All field functions require real, locally recorded evidence. No part of the dashboard controls hardware.

## First run

Use Python 3.12. From the repository root, run the following commands in a terminal.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m streamlit run streamlit_app.py --server.address=127.0.0.1
```

Open the URL Streamlit prints. For Windows, verification commands and public hosting, see the [deployment guide](docs/deployment.md).

| View | What it shows |
| --- | --- |
| Greenhouse | Nine mapped pots, current root-zone moisture when fresh, recent robot coverage and source status |
| Record | Channel, calibration, outlet, robot visits and local field assessment with its evidence status |
| History | Filtered measurements and separate probe and visit CSV exports |
| Pipeline | Source, validation status, hardware assignments, blank CSV headers and recording review |

## Connecting physical observations

```mermaid
flowchart TD
    F["F01 · nine probes"] --> M["MQTT broker"]
    R["R01 · observer visits"] --> M
    M --> C["Collector and validation"]
    C --> D["SQLite event ledger"]
    D --> E["Per-pot field engine"]
    W["Crop, climate, weighings and deliveries"] --> D
    E --> S["Logged decisions and later outcomes"]
    S --> E
    E --> L["Local Streamlit"]
    D --> L
    D --> G["Read-only export service"]
    G --> H["HTTPS gateway"]
    H --> A["Public Streamlit"]
    U["Uploaded recording"] --> V["Session-only validation"]
    V --> A
```

1. Agree on the [wire format and calibration identifiers](docs/telemetry.md) before flashing either ESP32. Confirm the physical channel assignment for each pot.
2. Run the [MQTT collector](docs/collector.md) on the project computer. Test one real probe first. Compare capture and receipt times, raw ADC count, calibrated index and sensor quality with the original device log.
3. Open the local app with `PATRA_DB` set to the ledger path. The local and hosted views use the same read-only 90-minute window, capped at 100 events per pot. The local ledger retains the full history.
4. Configure the [read-only export service](docs/feed.md) behind a team-operated HTTPS gateway. Only enable the [public feed](docs/deployment.md) when the team approves public visibility of the included measurements and identifiers.

A field recording can be reviewed in **Pipeline** without a running gateway. The file temporarily replaces the source for that session. Clearing the recording restores the configured source. Uploads never write to the team ledger. Check data provenance separately before using a file in research.

## What the software will and will not infer

- A valid probe observation remains fresh for two minutes and a valid visit for ten minutes. These are first-pilot limits. All device times are UTC. Display times use Indian Standard Time.
- An invalid sensor reading or a missed visit remains visible. No previous value silently replaces it. Out-of-order observations enter history without displacing newer readings.
- The moisture percentage is a probe index. Storage estimates require a separate reviewed per-pot conversion. An operator records the observed tomato stage. The engine never infers a stage or diagnoses a disease.
- The public feed and uploaded files support observation only. Local forecasts require a validated model released against the current profile. The original [offline baseline module](docs/forecasts.md) remains available for separate comparisons.
- A local volume requires a logged, validated forecast, explicit limits, independent scale checks, verified responses and a unique feasible immediate choice. Watering, pump interlocks and robot navigation remain external to this software.

## Engineering checks

Install `dev/requirements.txt` and run the same gates as the [verification workflow](.github/workflows/ci.yml).

```sh
python -m pip install -r dev/requirements.txt
python -m pip check
python -m ruff check .
python -m ruff format --check .
python -m pytest -q
python dev/smoke.py
```

The tests exercise bounds and failure handling in isolated test processes. Their protocol constants are never loaded by the app or used for training. No sensor recordings, working databases, training data or credentials are part of the repository.

Use a short-lived branch and review changes through a pull request. Include the test result, affected device contract, behaviour with missing observations, and any database migration or rollback steps. Review changes that can access Streamlit secrets before merging into the deployed branch.
