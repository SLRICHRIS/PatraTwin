# Offline moisture-index baselines

This page describes the original comparison functions in `patratwin.forecast`. For the operational storage model, use the [local field guide](field.md) and [hybrid evaluation](hybrid.md). The field engine uses its own per-pot residual fit and release checks.

The forecast asks what the same pot's probe would read in 30 minutes if no water were added. Measurements must share the same calibrated scale. The repository ships without training records, pretrained models or accuracy estimates. No forecast authorises watering.

## Baselines

| Function | Calculation | Required evidence |
| --- | --- | --- |
| `m0(moisture)` | Hold the current value constant | A fresh, valid probe observation |
| `m1(moisture, ago15)` | Current value plus twice the change over 15 minutes, bounded to 0–100 | A complete, settled 15-minute window with no watering or runoff |

`baselines(moisture, ago15=None)` preserves M0 and explicitly returns a missing M1 when a clean history is unavailable. The functions check numerical ranges. The caller must check timestamps, identity, mapping, calibration, freshness and data quality before supplying measurements. These are comparison baselines.

## Requirements for field training

**M2 and M3 remain unavailable in the application until measured data have been collected, the models fitted and evaluated, and a reviewed version connected to the application.** The offline `train` function returns an in-memory model pair. It neither saves a model nor enables it in the interface.

1. Record one row per plant and issue time. Use timezone-aware timestamps and local fractional hours. Require a fresh, settled probe and uninterrupted history covering the last 30 minutes. Record the time and volume of the last measured dose.
2. Match each robot visit to that plant using the active mapping. Require air and leaf temperature in °C, relative humidity in percent and illuminance in kilolux. Reject future and incomplete observations. The initial visit-age limit is ten minutes.
3. Obtain the measured endpoint exactly 30 minutes later. Exclude watering, runoff, settling, missing endpoints and changes in calibration or mapping. Verify these conditions against the event log before constructing each `Example`. Record exclusions by reason. Never delay necessary care to collect a label.
4. Separate earlier training days, later calibration days and independent test days. Allow more than 60 minutes between the final training issue and the first calibration issue so the input and outcome windows do not overlap. Cover the expected pots, conditions and growth stages.
5. Fit both models on the same eligible windows with `train(training_rows, calibration_rows)`. Version the dataset, split, model coefficients, calibration IDs and code. Review held-out performance and failure modes before any application integration.

## Offline model comparison

M2 estimates the moisture change with ridge regression using current moisture, changes over 15 and 30 minutes, cyclic hour of day, pot ID, hours since watering and last delivered volume. M3 fits a separate ridge model with those inputs plus air temperature, relative humidity, illuminance, leaf minus air temperature and visit age.

The models standardise inputs on training rows only. Both use an unpenalised intercept. The default penalty is 1 on the sum of squared errors. The error margin is the 90th percentile of absolute error on later calibration windows. It cannot guarantee coverage for a new reading.

For offline inference, call `models.predict(features)` on verified observations. Missing robot information or a visit older than ten minutes leaves M3 and its margin unavailable. M2 keeps its original coefficients. Save predictions before intervening. Compare M2 and M3 against both baselines on identical eligible test windows and report missing visits separately.
