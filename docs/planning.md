# One-pulse receding-horizon review

The tomato twin compares three conditional alternatives for a single pot. Only a
unique **immediate** optimum can leave the planner as a volume for local review.
No branch schedules an action. All intervals describe mathematical assumptions
and must stay out of the observation ledger, training data and field scores.

## When to run it

The caller first checks pot identity, calibration revision, freshness, hardware,
delivery history, forecast eligibility and [watering review](advice.md). Call
`patratwin.planning.plan` only after a `review` decision. Supply that candidate
as `ceiling_ml`, both no-water forecast bounds and the same state, thresholds
and verified per-pot retention estimate. The planner can reduce the volume or
withhold it. On any error or hold, clear the old candidate.

The planner's `settle_minutes` includes `response_upper_minutes` plus the age of the anchor probe at assessment. The response bound covers **start of delivery through settled response** for the permitted volumes. The extra time prevents a late reading from receiving premature credit for a pulse. Check it against the profile's minimum soak time and
observed response times. A minimum soak alone cannot bound the response lag.

| Alternative | Assessment at 15 minutes | Assessment at 30 minutes |
| --- | --- | --- |
| `none` | No water | No water |
| `now` | One immediate pulse, possibly still settling | Settled pulse required |
| `later` | Assess first, then consider a single pulse | Settled pulse required |

A lag above 15 minutes rules out `later`. A lag above 30 minutes rules out both
pulses. A delayed winner means **hold and recompute** on new evidence. After any
delivery, wait for verification and settled measurements before a fresh review.
The [field guide](field.md) describes the evidence workflow.

## Conditional bounds

Start with estimated storage plus or minus two state standard deviations. Use
the 30-minute no-water forecast interval from the upstream review, including
the state allowance and model margin. For the midpoint only, average the two
lower endpoints and the two upper endpoints separately. This assumes linear
interpolation of the no-water bounds. It provides no coverage guarantee between
measurements.

For a pulse of volume `d`, reserve the entire volume in the upper bound as soon
as delivery starts. Credit zero gain in the lower bound until the reviewed lag
elapses, then add `g_low × d` using the lowest noise-adjusted recent retention.
This assumes the observed net response remains applicable to the candidate
volumes and persists through the horizon. Natural drying during response
measurement may already be included in the net gain, so adding that response
to the no-water forecast can count some drying twice. Audit these assumptions
on separate metered field outcomes before relying on them.

## Meter limits and objective

Require ordered thresholds within the calibrated storage domain. Both input
intervals must stay within that domain and entirely below target. At least one
must lie entirely below the lower threshold. A positive pulse must satisfy
all four inequalities below, with `d = k × increment_ml` for an integer `k`.

- `d ≥ minimum_ml`
- `d ≤ ceiling_ml`
- `g_low × d > 2 × sd_ml`
- `d + max(current_high, forecast_high) < upper_ml`

The last check protects both endpoints and their linear interpolation even at
full retention. It also prevents rounding up to the upper limit. Account for
meter error when approving the hardware limits.

At each evaluation point with interval `[a, b]`, lower threshold `L` and
target `T`, score the largest distance to the target plus the possible
shortfall below the lower threshold.

```text
E(a, b) = max(T − a, b − T) + max(0, L − a)
J = E(midpoint) + E(endpoint) + (1 − median_gain) × d
```

The action term penalises estimated unretained water. All three terms are in
mL, with equal weights as a review policy. The score has no interpretation as
a probability of plant stress or a validated cost of yield loss.

For each timing the feasible meter ticks form a contiguous integer interval.
The score is a sum of maxima of affine terms and a linear penalty, so its
forward differences are nondecreasing. Bisection finds the same minimum as
exhaustive enumeration in `O(log N)` score evaluations for `N` feasible ticks.
Rational arithmetic preserves the input decimal grid. Adjacent minima or
competing timing scores equal at output precision trigger a hold when they
share the best score.

`Plan.as_dict()` reports the best feasible conditional comparison per timing.
Only the top-level `dose_ml` can be reviewed. A null value always means no
proposed volume, even if a comparison row contains a positive quantity.
