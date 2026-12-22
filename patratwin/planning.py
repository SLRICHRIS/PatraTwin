"""One-pulse, receding-horizon review. Conditional bounds never become observations."""

from collections.abc import Callable
from dataclasses import asdict, dataclass
from fractions import Fraction
from math import ceil, floor, ulp
from typing import Literal

from .advice import SD_MULTIPLIER, Adaptation
from .balance import _nonnegative
from .forecast import HORIZON

Timing = Literal["none", "now", "later"]
END = Fraction(HORIZON.total_seconds()) / 60
MID = END / 2


@dataclass(frozen=True, slots=True)
class Scenario:
    """Best feasible conditional alternative for one timing, in storage mL."""

    timing: Timing
    dose_ml: float
    mid_low_ml: float
    mid_high_ml: float
    end_low_ml: float
    end_high_ml: float
    cost_ml: float
    tied: bool


@dataclass(frozen=True, slots=True)
class Plan:
    """Only dose_ml can be considered for review. Nothing is scheduled."""

    dose_ml: float | None
    reason: str
    scenarios: tuple[Scenario, ...] = ()

    def as_dict(self) -> dict:
        return {
            "dose_ml": self.dose_ml,
            "reason": self.reason,
            "scenarios": [asdict(s) for s in self.scenarios],
        }


def _q(value: float, name: str) -> Fraction:
    """Decimal instrument increments must stay on their grid across comparisons."""
    return Fraction(str(_nonnegative(value, name)))


@dataclass(frozen=True, slots=True)
class _Bounds:
    low: Fraction
    high: Fraction

    def after(self, dose: Fraction, credit: Fraction) -> "_Bounds":
        # Reserve even an immediate full-volume rise. Only credit a lower
        # response once the reviewed maximum delivery and settling lag elapses.
        return _Bounds(self.low + dose * credit, self.high + dose)

    def cost(self, lower: Fraction, target: Fraction) -> Fraction:
        return max(target - self.low, self.high - target) + max(0, lower - self.low)


def _minimum(first: int, last: int, cost: Callable[[int], Fraction]) -> tuple[int, bool]:
    """Exact discrete convex minimisation, including flat segments."""
    if first > last:
        raise ValueError("Empty metering interval")
    lo, hi = first, last
    while lo < hi:
        mid = (lo + hi) // 2
        if cost(mid) <= cost(mid + 1):
            hi = mid
        else:
            lo = mid + 1
    # Treat costs indistinguishable at reporting precision as a tie too.
    tied = any(float(cost(i)) == float(cost(lo)) for i in (lo - 1, lo + 1) if first <= i <= last)
    return lo, tied


def _grid(
    minimum: Fraction,
    step: Fraction,
    ceiling: Fraction,
    room: Fraction,
    gain_low: Fraction,
    noise: Fraction,
) -> tuple[int, int]:
    # Feasible volumes are integral meter increments. The response must
    # strictly exceed noise, and peak storage must stay below the upper limit.
    first = max(ceil(minimum / step), floor(noise / (gain_low * step)) + 1)
    last = min(floor(ceiling / step), ceil(room / step) - 1)
    return first, last


@dataclass(frozen=True, slots=True)
class _Problem:
    midpoint: _Bounds
    endpoint: _Bounds
    lower: Fraction
    target: Fraction
    step: Fraction
    lag: Fraction
    gain: Fraction
    gain_low: Fraction

    def evaluate(self, timing: Timing, ticks: int) -> tuple[_Bounds, _Bounds, Fraction]:
        dose = ticks * self.step
        mid = self.midpoint
        if timing == "now":
            mid = mid.after(dose, self.gain_low if self.lag <= MID else Fraction(0))
        # A pulse is feasible only if settled by the final evaluation.
        end = self.endpoint.after(dose, self.gain_low)
        loss = dose * (1 - self.gain)
        return (
            mid,
            end,
            mid.cost(self.lower, self.target) + end.cost(self.lower, self.target) + loss,
        )

    def best(self, timing: Timing, first: int, last: int) -> Scenario:
        def objective(k: int) -> Fraction:
            return self.evaluate(timing, k)[2]

        ticks, tied = _minimum(first, last, objective)
        mid, end, cost = self.evaluate(timing, ticks)
        return Scenario(
            timing,
            float(self.step * ticks),
            float(mid.low),
            float(mid.high),
            float(end.low),
            float(end.high),
            float(cost),
            tied,
        )

    def solve(self, first: int, last: int) -> Plan:
        options = (self.best("none", 0, 0),)
        if self.lag > END:
            return Plan(None, "The verified response time exceeds the forecast horizon.", options)
        if first > last:
            return Plan(None, "No measurable meter increment fits the review limits.", options)
        options += (self.best("now", first, last),)
        if self.lag <= END - MID:
            options += (self.best("later", first, last),)
        return _select(options)


def _select(options: tuple[Scenario, ...]) -> Plan:
    winner = min(options, key=lambda s: s.cost_ml)
    if winner.tied or sum(s.cost_ml == winner.cost_ml for s in options) > 1:
        return Plan(None, "Tied alternatives. Reassess on a fresh observation.", options)
    if winner.timing != "now":
        return Plan(None, "No immediate dose selected. Replan on fresh evidence.", options)
    return Plan(
        winner.dose_ml, "Review the metered first step locally. No action is scheduled.", options
    )


def plan(
    *,
    current_ml: float,
    sd_ml: float,
    forecast_ml: float,
    low_ml: float,
    high_ml: float,
    lower_ml: float,
    target_ml: float,
    upper_ml: float,
    ceiling_ml: float,
    minimum_ml: float,
    increment_ml: float,
    adaptation: Adaptation,
    storage_min_ml: float,
    storage_max_ml: float,
    settle_minutes: float,
) -> Plan:
    """Narrow a previously authorised review ceiling using two decision epochs.

    The caller establishes identity, hardware availability, fit and freshness.
    settle_minutes includes delivery and the entire response lag. No fallback
    may reinstate an upstream recommendation if this planning step abstains.
    """
    current = _q(current_ml, "current_ml")
    noise = _q(sd_ml, "sd_ml") * Fraction(SD_MULTIPLIER)
    forecast = _q(forecast_ml, "forecast_ml")
    endpoint = _Bounds(_q(low_ml, "low_ml"), _q(high_ml, "high_ml"))
    start = _Bounds(current - noise, current + noise)
    lower = _q(lower_ml, "lower_ml")
    target = _q(target_ml, "target_ml")
    upper = _q(upper_ml, "upper_ml")
    ceiling = _q(ceiling_ml, "ceiling_ml")
    minimum = _q(minimum_ml, "minimum_ml")
    step = _q(increment_ml, "increment_ml")
    lag = _q(settle_minutes, "settle_minutes")
    floor_ml = _q(storage_min_ml, "storage_min_ml")
    limit = _q(storage_max_ml, "storage_max_ml")
    if not floor_ml <= lower < target < upper <= limit:
        raise ValueError("Review limits must lie within the calibrated interval")
    if (
        not min(noise, ceiling, minimum, step, lag) > 0
        or not endpoint.low < forecast < endpoint.high
    ):
        raise ValueError("Require nonzero uncertainty, metering limits and response time")
    if not isinstance(adaptation, Adaptation):
        raise ValueError("A verified per-pot adaptation is required")
    if adaptation.gain is None or adaptation.low is None:
        return Plan(None, "Require verified retention before planning.")
    if min(start.low, endpoint.low) < floor_ml or max(start.high, endpoint.high) >= target:
        return Plan(None, "Check the calibration range and headroom to target.")
    if min(start.high, endpoint.high) >= lower:
        return Plan(None, "No unambiguous low-storage interval.")
    if min(forecast - endpoint.low, endpoint.high - forecast) <= noise:
        return Plan(None, "Require the model margin in addition to state uncertainty.")
    if float(step) < ulp(float(limit)):
        return Plan(None, "Meter increment cannot be represented at this storage scale.")
    mid = _Bounds((start.low + endpoint.low) / 2, (start.high + endpoint.high) / 2)
    problem = _Problem(
        mid,
        endpoint,
        lower,
        target,
        step,
        lag,
        _q(adaptation.gain, "gain"),
        _q(adaptation.low, "gain_low"),
    )
    room = upper - max(start.high, endpoint.high)
    first, last = _grid(minimum, step, ceiling, room, problem.gain_low, noise)
    try:
        return problem.solve(first, last)
    except OverflowError as exc:
        raise ValueError("Planning score outside numerical range") from exc
