"""Learn pot-specific retention from verified outcomes and propose manual review.

This module has no I/O or control path. The ledger must establish provenance,
timing, settlement, calibration and a single isolated delivery before use.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from math import isfinite, sqrt
from statistics import median
from typing import Literal

from .balance import _nonnegative
from .telemetry import _identifier
from .twins import PLANTS

MIN_RESPONSES = 3
RECENT_RESPONSES = 5
SD_MULTIPLIER = 2.0


def _positive(value: float, name: str) -> float:
    number = _nonnegative(value, name)
    if not number:
        raise ValueError(f"{name} must be positive")
    return number


@dataclass(frozen=True, slots=True)
class Response:
    """One verified, metered delivery paired with two calibrated probe readings."""

    plant_id: str
    command_id: str
    started_at: datetime
    settled_at: datetime
    before_ml: float
    after_ml: float
    delivered_ml: float

    def __post_init__(self) -> None:
        if self.plant_id not in PLANTS or not _identifier(self.command_id):
            raise ValueError("Invalid pot or command identifier")
        for key in ("started_at", "settled_at"):
            when = getattr(self, key)
            if not isinstance(when, datetime) or when.utcoffset() is None:
                raise ValueError("Require time zone for each response timestamp")
            object.__setattr__(self, key, when.astimezone(UTC))
        if self.started_at >= self.settled_at:
            raise ValueError("Response must settle after delivery starts")
        for key in ("before_ml", "after_ml"):
            object.__setattr__(self, key, _nonnegative(getattr(self, key), key))
        object.__setattr__(self, "delivered_ml", _positive(self.delivered_ml, "delivered_ml"))


@dataclass(frozen=True, slots=True)
class Adaptation:
    """Eligible sample count and net retained mL per delivered mL."""

    plant_id: str
    count: int
    gain: float | None
    low: float | None
    high: float | None
    reason: str = ""

    def __post_init__(self) -> None:
        if self.plant_id not in PLANTS:
            raise ValueError("Unknown pot")
        if type(self.count) is not int or not 0 <= self.count <= RECENT_RESPONSES:
            raise ValueError("Invalid response count")
        if self.gain is None and self.low is None and self.high is None:
            return
        for key in ("gain", "low", "high"):
            object.__setattr__(self, key, _positive(getattr(self, key), key))
        if self.count < MIN_RESPONSES or not self.low <= self.gain <= self.high <= 1:
            raise ValueError("Insufficient or invalid response bounds")


def _retention(change: float, delivered: float, noise: float) -> tuple[float, float, float] | None:
    """Bound the net change under a two-reading noise allowance."""
    if change <= noise or change > delivered:
        return None
    low = (change - noise) / delivered
    if low == 0:
        return None
    gain = change / delivered
    return low, gain, min(1.0, gain + noise / delivered)


def learn(plant_id: str, responses: Sequence[Response], probe_sd_ml: float) -> Adaptation:
    """Recompute a bounded rolling estimate, independent of input order."""
    if plant_id not in PLANTS:
        raise ValueError("Unknown pot")
    noise = SD_MULTIPLIER * sqrt(2) * _positive(probe_sd_ml, "probe_sd_ml")
    if not isfinite(noise):
        raise ValueError("Measurement noise overflow")
    rows = tuple(responses)
    seen = set()
    for row in rows:
        if not isinstance(row, Response) or row.plant_id != plant_id:
            raise ValueError("Expected reviewed responses for a single pot")
        if row.command_id in seen:
            raise ValueError("Duplicate delivery command")
        seen.add(row.command_id)
    ordered = sorted(rows, key=lambda row: row.started_at)
    if any(first.settled_at >= second.started_at for first, second in zip(ordered, ordered[1:])):
        raise ValueError("Overlapping delivery or settlement intervals")
    estimates = [
        _retention(row.after_ml - row.before_ml, row.delivered_ml, noise)
        for row in ordered[-RECENT_RESPONSES:]
    ]
    usable = [e for e in estimates if e is not None]
    count = len(usable)
    if estimates and estimates[-1] is None:
        reason = "Inspect the latest response. Its rise is unresolved or exceeds delivery."
        return Adaptation(plant_id, count, None, None, None, reason)
    if count < MIN_RESPONSES:
        reason = f"Require {MIN_RESPONSES} resolved responses in the last {RECENT_RESPONSES} doses."
        return Adaptation(plant_id, count, None, None, None, reason)
    lows, gains, highs = zip(*usable, strict=True)
    return Adaptation(plant_id, count, median(gains), min(lows), max(highs))


@dataclass(frozen=True, slots=True)
class Advice:
    """A review candidate or abstention, with no-water bounds in storage mL."""

    status: Literal["hold", "monitor", "review"]
    reason: str
    dose_ml: float | None
    low_ml: float
    high_ml: float


def _candidate(
    deficit: float, gain: float, gain_low: float, gain_high: float, cap: float, headroom: float
) -> float:
    """Smaller of median-based and minimax volumes, capped at full retention."""
    conservative_gain = max(gain, (gain_low + gain_high) / 2)
    return min(deficit / conservative_gain, cap, headroom)


def advise(
    *,
    current_ml: float,
    sd_ml: float,
    forecast_ml: float,
    margin_ml: float,
    lower_ml: float,
    target_ml: float,
    upper_ml: float,
    cap_ml: float,
    adaptation: Adaptation,
) -> Advice:
    """Require clear low-storage evidence and protect both time horizons."""
    current = _nonnegative(current_ml, "current_ml")
    forecast = _nonnegative(forecast_ml, "forecast_ml")
    state_margin = SD_MULTIPLIER * _positive(sd_ml, "sd_ml")
    margin = _nonnegative(margin_ml, "margin_ml")
    lower = _nonnegative(lower_ml, "lower_ml")
    target = _positive(target_ml, "target_ml")
    upper = _positive(upper_ml, "upper_ml")
    cap = _positive(cap_ml, "cap_ml")
    if not lower < target < upper:
        raise ValueError("Require lower < target < upper")
    if not isinstance(adaptation, Adaptation):
        raise ValueError("Require a pot-specific response assessment")
    now_low, now_high = current - state_margin, current + state_margin
    spread = margin + state_margin
    low, high = forecast - spread, forecast + spread
    if not all(isfinite(n) for n in (now_low, now_high, low, high)):
        raise ValueError("Storage uncertainty overflow")

    def hold(reason: str) -> Advice:
        return Advice("hold", reason, None, low, high)

    if margin == 0 or min(now_low, low) < 0:
        return hold("Check the prediction interval and calibrated storage range.")
    if max(now_high, high) >= upper:
        return hold("The current or forecast range reaches the upper limit.")
    if min(now_low, low) >= lower:
        return Advice("monitor", "Both ranges stay at or above the low threshold.", None, low, high)
    if min(now_high, high) >= lower:
        return hold("Neither range lies entirely below the low threshold. Recheck the probe.")
    if max(now_high, high) >= target:
        return hold("Storage could already reach the target without watering.")
    if adaptation.gain is None:
        return hold(adaptation.reason or "Require a verified response estimate.")

    # Forecast determines urgency. Size from the current deficit only. Reserve
    # enough headroom even if the next dose is retained in full.
    dose = _candidate(
        target - now_high,
        adaptation.gain,
        adaptation.low,
        adaptation.high,
        cap,
        upper - max(now_high, high),
    )
    if dose * adaptation.low <= state_margin:
        return hold("A conservative dose may produce an unmeasurable change.")
    return Advice("review", "Review this volume locally against a fresh reading.", dose, low, high)
