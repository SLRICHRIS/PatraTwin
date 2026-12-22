# Hybrid forecasts for one pot

The question is how much water will remain in this pot after 30 minutes if no water is added. The output is storage in mL on a reviewed pot calibration. A measurement of water delivered through a pipe answers a different question.

## Evidence and chronology

Use the local ledger to prepare each `patratwin.hybrid.Window`. The caller must check plant identity, calibration, the settled 30-minute history, receipt times, absence of watering or runoff, and the measured endpoint 30 minutes later. Inputs must be knowable at issue time. A delayed observation cannot be inserted retroactively as an input to that forecast. A physics forecast calculated using a later observed loss would leak the answer.

`fit(training, calibration, test)` rejects duplicate issue times and mixed pots. Choose the split boundaries in advance. Each successive partition starts on a later Indian calendar day with a gap of **more than 61 minutes** between issue times. This separates the last 30-minute outcome window from the next 30-minute history and reserves one minute for timestamp alignment. Record where the model was fitted and the limits of its calibration.

| Partition | Minimum retained windows | Role |
| --- | ---: | --- |
| Training | 30 | Fit the plant-specific correction and scaling |
| Calibration | 19 | Determine the prediction margin |
| Test | 20 | Compare forecasts and evaluate coverage |

Each partition must retain windows from at least two distinct IST issue days. These are pilot admission criteria. Larger datasets across weather and growth stages are needed to estimate generalisation. Training uses all eligible windows. Calibration and test keep the earliest eligible issue and the next issue more than 61 minutes after the last retained one. Repeat until the partition ends. This removes overlapping windows. Correlation between neighbouring hours or days can remain.

## Model and comparisons

The model learns the difference between the measured endpoint and the physical no-water prediction. It adds the learned correction to the next physical prediction. Only the training partition sets the feature means and scales. Ridge regression uses a unit penalty on the standardised slopes and an unpenalised intercept.

- **Probe model** uses the current index, changes over 15 and 30 minutes, cyclic hour, time since watering and last measured volume. Each pot has its own coefficients.
- **Robot model** adds air temperature, relative humidity, light, leaf minus air temperature and visit age. It requires a complete matching visit no more than ten minutes old. The matched subset is selected before thinning and must meet the same evidence minima.
- **Reference forecasts** hold the current storage constant, extend the 15-minute trend or use the physical prediction alone. All comparisons use the same measured endpoint in mL.

The absolute calibration errors are sorted. For `n` retained errors, the half-width is the value at one-based rank `ceil(0.90 × (n + 1))`. This split conformal calculation targets 90% coverage. Time dependence, measurement uncertainty and changes in growing conditions can alter actual coverage. Report measured coverage and margin together.

A zero-width margin fails the gate. Each candidate must cover at least 90% of its held-out endpoints and strictly improve mean absolute error over all three references. The robot candidate must also beat both the ordinary probe fit and a separate probe fit trained only on matched visits. Those two comparisons use exactly the same retained robot test windows. Compare the robot error with `matched_probe_mae_ml` to isolate the contribution of robot features. The general probe report covers a different population if visits are missing.

## Review and use

`model.report` records eligibility, retained and matched counts, issue bounds, errors, coverage and the decision for each candidate. `model.to_dict()` and `Model.from_dict()` exchange JSON-compatible coefficients and numeric evidence. The loader recomputes the gates from the recorded scores. Only use a trusted artifact bound to the original ledger and calibration. Schema validation alone cannot establish provenance.

Call `model.predict(features, physics_ml)` for that pot only after the last tested endpoint. Check **the returned prediction's** `validated` flag and the calibrated range every time. A validated robot model can be unavailable on a visit gap. The fallback has its own gate. A failed candidate is for diagnostic review only.

The release test influences model selection. Reserve later prospective measurements for independent reporting of the complete routing policy. A model selected after repeatedly inspecting its test results needs a fresh test period. This repository supplies no field rows, model weights or claims of accuracy.

## Explanations and follow-up

The v2 assessment records the climate ID, stage digest, per-pot update count, probe and visit identifiers, model ID and relevant storage limits. The physical balance in mL plus the regression intercept and each coefficient multiplied by its input sum to the unrounded forecast. The same computation is used during evaluation and operation. Signed contributions describe the fitted calculation. Correlated predictors can exchange importance, so these terms do not establish causes.

Use [prospective monitoring](monitor.md) to follow the released forecast against later probe outcomes. The private ledger keeps the issue-time model margin separate from the additional two-state-SD policy allowance. Independent scale results evaluate the probe conversion separately.
