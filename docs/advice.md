# Pot-specific response and watering review

`patratwin.advice` has no network, database, approval or output controls. Its only numerical recommendation is a candidate volume for manual review. A hold is a request to inspect the evidence. It makes no claim about whether the plant needs immediate care.

In the v2 field engine this candidate is an **upper limit**. The [planner](planning.md) must also pass independent scale, metering, lag and response checks. Only a fresh logged assessment can supply a volume for an operator.

## Before using a response

Use only verified physical deliveries for the same pot, probe calibration, outlet mapping and growing medium. Use the actual measured volume and the storage readings before delivery and after the medium has settled. Keep the command ID, event IDs, original timestamps, calibration revision and measurement checks in the local ledger.

The calling service must establish these conditions before invoking the pure functions.

- The decision uses evidence available at that instant. No unresolved delivery, fault or settling period is outstanding.
- The same pot received the measured water. Reject uncertain flow, leakage, overlap between outlets, unstable post-dose readings or another intervention in the measurement window.
- Storage and its thresholds are in calibrated millilitres. The medium, stage and operating limits match those reviewed by the team. Rebuild the history after a material change.
- A fresh probe and a validated no-water forecast are available. The current estimate and forecast come from the same plant as the response history.

Check every field before commissioning. No limits for tomato care or sensor calibration are built into this module.

## How the estimate changes

`learn` rebuilds a pot's estimate from the reviewed history in chronological order. It rejects duplicate commands, unknown pots, overlapping delivery and settlement intervals, missing time zones and invalid volumes. Recomputing from the same evidence gives the same result. There is no persistent counter to update twice.

The estimator considers the five most recent reviewed responses. For each, let `D` be the metered volume, `ΔW` the settled storage rise and `s` the probe standard deviation in mL. Its noise allowance `e = 2 × √2 × s` assumes two independent readings of similar precision. A response contributes only if `e < ΔW ≤ D`. An unresolved latest response suspends the estimate even if earlier deliveries were usable.

At least three usable responses are required. The estimated gain is the median of `ΔW / D`. The lower bound is the smallest `(ΔW − e) / D`, and the upper bound is the largest `(ΔW + e) / D` capped at one. The bounds describe recent net retention and probe noise. They are empirical limits without guaranteed statistical coverage. Changes in drainage, evaporation, probe placement or flow-meter bias can change the estimate. Review those effects during trials.

## How the decision is bounded

The current interval spans two state standard deviations either side of the estimate. The 30-minute interval adds that same allowance to the model's calibrated error margin. This conservative addition can count shared errors twice. The resulting envelope has no fixed confidence level.

| Status | Meaning |
| --- | --- |
| `monitor` | Both intervals stay at or above the lower threshold and below the upper limit. |
| `hold` | Unresolved risk, incomplete learning, an ambiguous low, an interval reaching the upper limit, or a change too small to distinguish from uncertainty. No volume is supplied. |
| `review` | At least one range is entirely below the lower threshold, both are below the target and a bounded candidate exists. A local operator must recheck the evidence. |

An invalid argument raises `ValueError`. Suppress any previous recommendation on error. A zero forecast margin or negative lower storage bound also prevents a proposal.

The volume calculation uses the gap between target storage and the **upper end of the current interval**. The forecast determines urgency and limits headroom. It cannot increase the measured deficit. Divide this gap by the larger of the median gain and the midpoint of the gain bounds. That chooses the smaller of the median-based volume and the volume that equalises absolute target errors at the two gain extremes.

Limit the result by the approved dose cap and by the remaining room below the upper storage limit at both time points, even under full retention. Withhold the result if the lower gain bound times the proposed volume fails to exceed two state standard deviations. Never round a candidate upwards to meet a dispenser's minimum. Recheck the current probe, limits and delivery feasibility before any separate operator decision.

The sample counts and noise multipliers are initial engineering choices. Confirm them against recorded outcomes before operational use. No module output authorises a valve or a pump.
