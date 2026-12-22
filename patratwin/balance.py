"""Scalar root-zone storage model in mL, with a per-pot Kalman update.

The caller owns pot identity, calibration revision, observation quality and
chronology. Every flux is a total over the same interval. A missing flux is
unknown and must not be silently interpreted as zero.
"""

from dataclasses import dataclass, fields
from math import fsum, isfinite, sqrt
from numbers import Real


def _nonnegative(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError(f"{name} must be numeric")
    try:
        result = float(value)
    except OverflowError as exc:
        raise ValueError(f"{name} is too large") from exc
    if not isfinite(result) or result < 0:
        raise ValueError(f"{name} must be finite and nonnegative")
    return result


@dataclass(frozen=True, slots=True)
class Calibration:
    """Reviewed affine conversion on a measured interval for a single pot.

    Both noise parameters are in storage units. Squaring the process
    coefficient gives the variance accumulated per hour in mL²/h.
    """

    index_min: float
    index_max: float
    storage_min_ml: float
    storage_max_ml: float
    probe_sd_ml: float
    process_sd_ml_sqrt_h: float

    def __post_init__(self) -> None:
        for field in fields(self):
            value = _nonnegative(getattr(self, field.name), field.name)
            object.__setattr__(self, field.name, value)
        if not self.index_min < self.index_max <= 100:
            raise ValueError("Expected an increasing index interval within 0 to 100")
        if self.storage_min_ml >= self.storage_max_ml:
            raise ValueError("Expected an increasing storage interval")
        if not 0 < self.ml_per_point < float("inf"):
            raise ValueError("Calibration slope must be finite and positive")
        for sd in (self.probe_sd_ml, self.process_sd_ml_sqrt_h):
            if not 0 < sd * sd < float("inf"):
                raise ValueError("Noise variances must be finite and positive")

    @property
    def ml_per_point(self) -> float:
        """Storage change per index point, not pump delivery per point."""
        return (self.storage_max_ml - self.storage_min_ml) / (self.index_max - self.index_min)

    def to_ml(self, index: float) -> float:
        index = _nonnegative(index, "index")
        if not self.index_min <= index <= self.index_max:
            raise ValueError("Moisture index outside the calibrated range")
        fraction = (index - self.index_min) / (self.index_max - self.index_min)
        if fraction == 1:
            return self.storage_max_ml
        return self.storage_min_ml + fraction * (self.storage_max_ml - self.storage_min_ml)

    def to_index(self, storage_ml: float) -> float:
        storage_ml = _nonnegative(storage_ml, "storage_ml")
        if not self.storage_min_ml <= storage_ml <= self.storage_max_ml:
            raise ValueError("Water storage outside the calibrated range")
        if storage_ml == self.storage_max_ml:
            return self.index_max
        return self.index_min + (storage_ml - self.storage_min_ml) / self.ml_per_point


@dataclass(frozen=True, slots=True)
class State:
    """Estimated storage in mL and its error variance in mL²."""

    ml: float
    variance: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "ml", _nonnegative(self.ml, "ml"))
        object.__setattr__(self, "variance", _nonnegative(self.variance, "variance"))
        if self.variance == 0:
            raise ValueError("State variance must be positive")

    @property
    def sd(self) -> float:
        return sqrt(self.variance)


def initial(calibration: Calibration, index: float) -> State:
    """Start from one fresh observation. Do not assimilate that reading twice."""
    return State(calibration.to_ml(index), calibration.probe_sd_ml * calibration.probe_sd_ml)


def advance(
    state: State,
    calibration: Calibration,
    *,
    hours: float,
    inflow_ml: float,
    drainage_ml: float,
    et_ml: float,
) -> State:
    """Propagate W + inflow − drainage − evapotranspiration and P + QΔt.

    Inflow is water reaching this pot. Extrapolation beyond the measured
    interval is an error, even if the next observation could bring it back.
    """
    calibration.to_index(state.ml)
    hours = _nonnegative(hours, "hours")
    if hours == 0:
        raise ValueError("The balance interval must advance time")
    inflow = _nonnegative(inflow_ml, "inflow_ml")
    drainage = _nonnegative(drainage_ml, "drainage_ml")
    et = _nonnegative(et_ml, "et_ml")
    try:
        predicted = fsum((state.ml, inflow, -drainage, -et))
    except OverflowError as exc:
        raise ValueError("Water balance overflow") from exc
    calibration.to_index(predicted)
    q = calibration.process_sd_ml_sqrt_h * calibration.process_sd_ml_sqrt_h
    return State(predicted, state.variance + q * hours)


def observe(prior: State, calibration: Calibration, index: float) -> State:
    """Assimilate one independent, quality-checked probe measurement.

    Use the smaller variance as numerator to avoid overflowing P + R or
    subtracting a gain close to unity in the posterior variance.
    """
    calibration.to_index(prior.ml)
    measured = calibration.to_ml(index)
    p, r = prior.variance, calibration.probe_sd_ml * calibration.probe_sd_ml
    base, other = (prior.ml, measured) if p <= r else (measured, prior.ml)
    smaller, larger = min(p, r), max(p, r)
    ratio = smaller / larger
    mean = base + (other - base) * (ratio / (1 + ratio))
    return State(mean, smaller / (1 + ratio))
