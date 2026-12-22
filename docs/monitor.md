# Monitoring one tomato pot

The local monitor checks a probe against the water balance and compares logged forecasts with later collector readings. Neither check establishes true root-zone storage. Independent calibration and inspection remain essential. These are pilot rules with no field performance claim.

## Probe checks

The filter supplies one standardized innovation for each transition in a settled measurement window. For a reading in mL, subtract the prior storage estimate and divide by the square root of prior variance plus probe noise variance. Use the prior **before** the measurement update. Raw ADC counts include the initial reading.

| Hold condition | Interpretation and next check |
| --- | --- |
| Absolute innovation at least 5 | Check the current reading, clock and any unrecorded watering. |
| Either cumulative sum reaches 5 with allowance 0.5 | Inspect sustained disagreement with the calibrated loss rates or a probe offset. |
| Ten consecutive identical 12-bit ADC counts | Inspect sensor contact, wiring and multiplexer selection. Stable conditions or coarse resolution can also cause repeats. |

For each standardized value `x`, update the positive sum to `max(0, up + x - allowance)` and the negative sum to `max(0, down - x - allowance)`. Both start at zero in each replay. This [two-sided cumulative sum check](https://www.itl.nist.gov/div898/handbook/pmc/section3/pmc323.htm) flags discrepancies without identifying their cause. A clean window cannot rule out slow drift.

## Running a local check

Follow the [local commissioning procedure](field.md), set `PATRA_DB` to the private ledger and leave the collector running. Use the IDs of commissioned pots. These commands are alternatives.

| Command | Use |
| --- | --- |
| `python -m patratwin.field watch P1 P2` | Check immediately, commit each pot separately and wait 60 seconds after the pass before repeating. |
| `python -m patratwin.field watch P1 P2 --once` | Perform a single pass. |
| `python -m patratwin.field inspect P1 --log` | Log an individual assessment. |

An interruption can leave one pot updated before the next one. Resume monitoring against the same ledger. Always reconcile physical watering records.

## Prospective scoring

Log decisions at issue time, including the original forecast interval. The private ledger stores each decision under a digest of its JSON body. Protect the database with host permissions and regular backups. A checksum cannot authenticate a writer.

1. Select logged `pt-engine/v2` forecasts for the current pot and profile. The issue anchor is the capture time of the referenced probe. That reading must be the latest one available when checked and be at most two minutes old.
2. Wait until strictly more than 32 minutes and 15 seconds after capture. This allows a 30-minute prediction horizon, 15 seconds of timestamp tolerance and two minutes to register a late watering start.
3. From the anchor through the measured endpoint, require collector provenance, valid identity, mapped channel, time, quality and calibration. Adjacent captures can be at most 90 seconds apart. The collector can store late events. As a pilot freshness rule each probe must arrive within two minutes of capture, even if the monitor restarts later. Exactly one reading must occur within 15 seconds either side of the target. A missing or ambiguous endpoint yields an exclusion. No interpolation or predicted observation is accepted.
4. Exclude watering from start through review, including unresolved actions, if it intersects the window from the anchor through the later of the target and actual endpoint. The software cannot detect an unrecorded intervention or water leaking from an adjacent pot.
5. Within each pot profile, model and input variant, retain anchors strictly more than 61 minutes after the last eligible anchor. This separates the 30-minute input histories and forecast horizons. It cannot ensure statistical independence.

The first completed check for each mature decision appends one row to `field_scores`. An eligible row carries the actual endpoint ID, signed error in mL (observed minus forecast), model release margin, originally issued half-width and scoring time. An excluded row carries a reason and no numeric error. Repeated checks leave these rows unchanged. A late receipt cannot turn a previously excluded forecast into a hit. Only scores already recorded by the decision cutoff enter the next assessment.

## Reading the model check

| Output | Meaning |
| --- | --- |
| `count` | All eligible scored decisions for this profile, release and input variant. |
| `coverage` | Fraction of the latest 20 or fewer errors within their **originally issued** half-widths, before any extra policy allowance. With no outcomes this is unknown. |
| `window_count`, `margin_ml` | Number of recent scores used for the next margin, capped at 60, and the resulting half-width. |
| `drift`, `reason`, `alarm_at` | Whether a hold has ever triggered, its first cause and the one-based eligible score number where it occurred. |

Before 19 eligible scores, keep the release margin. With 19 to 60 recent scores, sort their absolute errors and take one-based rank `ceil(0.90 × (n + 1))`. Use the larger of this value and the release margin for the next forecast. The rolling rule uses the [finite-sample conformal rank](https://arxiv.org/abs/2107.07511). Temporal dependence, changing crop conditions and selection of water-free windows mean 90% coverage is a target, never a guarantee.

Two checks can hold the model. For bias, divide each signed error by the original release margin and clip to the interval from −1 to 1. Apply the same two cumulative sums with allowance 0.25 and limit 6. Widening an interval cannot mask this signal. For undercoverage, hold when fewer than 15 of the latest 20 issued intervals cover their outcomes. Coverage below target can warrant review before this alarm fires.

The first breach persists on replay. A breach for either probe-only or robot-assisted inputs holds the entire model for that profile, including a later attempt to release the same model. Investigate calibration, exclusions, irrigation records and shifts in crop conditions before considering a separately reviewed model. Preserve the original ledger. No alarm retrains a model, releases a model, rolls back automatically or opens a valve.

After checking the previous model and recording the responsible reviewer, request a rollback for the specific pot with `python -m patratwin.field rollback P1 --reviewer "$REVIEWER"`. Treat a rejected rollback as a hold until an eligible model passes review.
