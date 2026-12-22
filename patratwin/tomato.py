"""Tomato phenology and per-profile water loss from reviewed field evidence."""

from dataclasses import dataclass
from datetime import UTC, datetime
from math import exp, fsum, isfinite

import numpy as np

from .balance import _nonnegative
from .telemetry import _identifier, _number
from .twins import PLANTS

STAGES = ("vegetative", "flowering", "fruit_set", "ripening", "harvest")
Vector = tuple[float, float, float]
Matrix = tuple[Vector, Vector, Vector]


def validate_transition(previous: str | None, stage: str) -> None:
    """First registration can be at any observed stage. Later progress is monotone."""
    if stage not in STAGES or (previous is not None and previous not in STAGES):
        raise ValueError("Unknown tomato stage")
    if previous is not None and STAGES.index(stage) - STAGES.index(previous) not in (0, 1):
        raise ValueError("Review missing or reversed tomato stages")


def _utc(at: datetime) -> datetime:
    if not isinstance(at, datetime) or at.utcoffset() is None:
        raise ValueError("An aware measurement clock is required")
    return at.astimezone(UTC)


def vpd_kpa(air_c: float, rh_pct: float) -> float:
    """Air vapour pressure deficit, FAO-56 Eq. 11 with concurrent relative humidity."""
    t = _number(air_c, "air temperature", -40, 85)
    rh = _number(rh_pct, "relative humidity", 0, 100)
    return 0.6108 * exp(17.27 * t / (t + 237.3)) * (1 - rh / 100)


@dataclass(frozen=True, slots=True)
class Climate:
    """In-house air and irradiance. Lux cannot substitute for W/m²."""

    at: datetime
    air_c: float
    rh_pct: float
    radiation_w_m2: float

    def __post_init__(self):
        object.__setattr__(self, "at", _utc(self.at))
        vpd_kpa(self.air_c, self.rh_pct)
        object.__setattr__(self, "radiation_w_m2", _nonnegative(self.radiation_w_m2, "irradiance"))


@dataclass(frozen=True, slots=True)
class Crop:
    """One reviewed tomato stage. Coefficients are field-fitted in mL per m² per hour."""

    plant_id: str
    profile_id: str
    cultivar: str
    transplant_utc: datetime
    stage: str
    lai: float
    area_m2: float
    root_zone_ml: float
    et_base: float
    et_vpd: float
    et_radiation: float
    max_et_ml_h: float
    forgetting: float
    prior_variance: float

    def __post_init__(self):
        validate_transition(None, self.stage)
        if self.plant_id not in PLANTS or not _identifier(self.profile_id):
            raise ValueError("Require one mapped plant and profile")
        if (
            not isinstance(self.cultivar, str)
            or not self.cultivar.strip()
            or not self.cultivar.isprintable()
        ):
            raise ValueError("Missing or invalid tomato cultivar")
        object.__setattr__(self, "transplant_utc", _utc(self.transplant_utc))
        for name in (
            "lai",
            "area_m2",
            "root_zone_ml",
            "et_base",
            "et_vpd",
            "et_radiation",
            "max_et_ml_h",
            "forgetting",
            "prior_variance",
        ):
            value = _nonnegative(getattr(self, name), name)
            if value == 0 and name not in ("et_base", "et_vpd", "et_radiation"):
                raise ValueError(f"{name} must be positive")
            object.__setattr__(self, name, value)
        if self.forgetting > 1 or max(self.et_vpd, self.et_radiation) == 0:
            raise ValueError("Check the forgetting factor and measured response coefficients")
        if self.et_base * self.area_m2 > self.max_et_ml_h or not isfinite(
            self.max_et_ml_h / self.area_m2
        ):
            raise ValueError("Inconsistent crop water-loss range")

    def days_after_transplant(self, at: datetime) -> int:
        days = (_utc(at) - self.transplant_utc).days
        if days < 0:
            raise ValueError("Climate predates transplant")
        return days


@dataclass(frozen=True, slots=True)
class Parameters:
    """Rebuild from ordered, independent gravimetric outcomes for this profile."""

    crop: Crop
    weights: Vector
    covariance: Matrix
    count: int
    last_at: datetime | None

    def __post_init__(self):
        if not isinstance(self.crop, Crop) or type(self.count) is not int or self.count < 0:
            raise ValueError("Invalid RLS identity or count")
        if (self.last_at is None) != (self.count == 0):
            raise ValueError("Inconsistent update history")
        if self.last_at is not None:
            self.crop.days_after_transplant(self.last_at)
        if (
            not isinstance(self.weights, (tuple, list))
            or len(self.weights) != 3
            or not isinstance(self.covariance, (tuple, list))
            or len(self.covariance) != 3
            or any(not isinstance(x, (tuple, list)) or len(x) != 3 for x in self.covariance)
            or any(type(v) not in (float, int) for row in self.covariance for v in row)
        ):
            raise ValueError("Expected three coefficients and their covariance")
        object.__setattr__(
            self, "weights", tuple(_nonnegative(w, "coefficient") for w in self.weights)
        )
        matrix = np.asarray(self.covariance, dtype=float)
        if not np.isfinite(matrix).all() or not np.array_equal(matrix, matrix.T):
            raise ValueError("Invalid RLS covariance")
        try:
            np.linalg.cholesky(matrix)
        except np.linalg.LinAlgError as exc:
            raise ValueError("RLS covariance lost positive definiteness") from exc
        object.__setattr__(self, "covariance", tuple(map(tuple, matrix.tolist())))


def initial(crop: Crop) -> Parameters:
    """Start at reviewed coefficients only. No default tomato parameters."""
    if not isinstance(crop, Crop):
        raise ValueError("A calibrated tomato profile is required")
    covariance = tuple(map(tuple, (np.eye(3) * crop.prior_variance).tolist()))
    return Parameters(crop, (crop.et_base, crop.et_vpd, crop.et_radiation), covariance, 0, None)


def _inputs(lai: float, demand_kpa: float, radiation_w_m2: float) -> Vector:
    """An interval mean cannot exceed the instantaneous sensor domain."""
    demand = _number(demand_kpa, "vapour pressure deficit", 0, vpd_kpa(85, 0))
    light = _nonnegative(radiation_w_m2, "irradiance")
    x = (1.0, lai * demand, lai * (light / 1000))
    if not all(map(isfinite, x)):
        raise ValueError("Climate input overflow")
    return x


def _check_profile(crop: Crop, params: Parameters, at: datetime) -> None:
    if not isinstance(params, Parameters) or params.crop != crop:
        raise ValueError("Check tomato identity, stage and profile")
    crop.days_after_transplant(at)


def _terms(crop: Crop, params: Parameters, x: Vector) -> Vector:
    terms = tuple(w * f * crop.area_m2 for w, f in zip(params.weights, x, strict=True))
    try:
        rate = fsum(terms)
    except OverflowError as exc:
        raise ValueError("Water-loss calculation overflow") from exc
    if not isfinite(rate) or rate > crop.max_et_ml_h:
        raise ValueError("Water loss outside the reviewed range")
    return terms


def contributions(crop: Crop, params: Parameters, climate: Climate) -> Vector:
    """Additive base, vapour-demand and radiation terms in mL/h."""
    if not isinstance(climate, Climate):
        raise ValueError("Measured climate is required")
    _check_profile(crop, params, climate.at)
    x = _inputs(crop.lai, vpd_kpa(climate.air_c, climate.rh_pct), climate.radiation_w_m2)
    return _terms(crop, params, x)


def et_rate(crop: Crop, params: Parameters, climate: Climate) -> float:
    return fsum(contributions(crop, params, climate))


def exposure_rate(
    crop: Crop,
    params: Parameters,
    at: datetime,
    mean_vpd_kpa: float,
    mean_radiation_w_m2: float,
) -> float:
    """Mean mL/h for one observed interval with a fixed profile and coefficient vector."""
    _check_profile(crop, params, at)
    x = _inputs(crop.lai, mean_vpd_kpa, mean_radiation_w_m2)
    return fsum(_terms(crop, params, x))


def _rls(
    weights: Vector, covariance: Matrix, x: Vector, y: float, forgetting: float
) -> tuple[Vector, Matrix]:
    """Joseph covariance update with unit observation weight and nonnegative slopes."""
    try:
        with np.errstate(divide="raise", invalid="raise", over="raise"):
            p = np.asarray(covariance, dtype=float) / forgetting
            phi = np.asarray(x, dtype=float)
            prior = np.asarray(weights, dtype=float)
            projected = p @ phi
            gain = projected / (1 + phi @ projected)
            adjusted = np.maximum(0.0, prior + gain * (y - phi @ prior))
            transform = np.eye(3) - np.outer(gain, phi)
            new = transform @ p @ transform.T + np.outer(gain, gain)
            new = (new + new.T) * 0.5
    except FloatingPointError as exc:
        raise ValueError("Unstable RLS update. Check profile scaling.") from exc
    return tuple(adjusted.tolist()), tuple(map(tuple, new.tolist()))


def _limit_covariance(cov: Matrix, prior_variance: float) -> Matrix:
    """Cap forgotten directions to prevent runaway gains in poorly observed conditions."""
    try:
        with np.errstate(invalid="raise", over="raise"):
            values, axes = np.linalg.eigh(cov)
            if not np.isfinite(values).all() or values[0] <= 0:
                raise ValueError("Unstable information matrix")
            if values[-1] <= prior_variance:
                return cov
            bounded = (axes * np.minimum(values, prior_variance)) @ axes.T
            return tuple(map(tuple, ((bounded + bounded.T) * 0.5).tolist()))
    except (FloatingPointError, np.linalg.LinAlgError) as exc:
        raise ValueError("Unable to stabilise RLS covariance") from exc


def update(crop: Crop, params: Parameters, climate: Climate, measured_et_ml_h: float) -> Parameters:
    """Use one measured climate reading that covers the entire weighing interval."""
    if not isinstance(climate, Climate):
        raise ValueError("Measured climate is required")
    return update_exposure(
        crop,
        params,
        climate.at,
        vpd_kpa(climate.air_c, climate.rh_pct),
        climate.radiation_w_m2,
        measured_et_ml_h,
    )


def update_exposure(
    crop: Crop,
    params: Parameters,
    at: datetime,
    mean_vpd_kpa: float,
    mean_radiation_w_m2: float,
    measured_et_ml_h: float,
) -> Parameters:
    """Use time-weighted exposures and measured loss at the end of one dry interval."""
    at = _utc(at)
    _check_profile(crop, params, at)
    if params.last_at is not None and at <= params.last_at:
        raise ValueError("Repeated or out-of-order gravimetric interval")
    x = _inputs(crop.lai, mean_vpd_kpa, mean_radiation_w_m2)
    rate = _nonnegative(measured_et_ml_h, "measured water loss")
    if rate > crop.max_et_ml_h:
        raise ValueError("Measured water loss outside the reviewed range")
    weights, cov = _rls(params.weights, params.covariance, x, rate / crop.area_m2, crop.forgetting)
    bounded = _limit_covariance(cov, crop.prior_variance)
    revised = Parameters(crop, weights, bounded, params.count + 1, at)
    # Reject extrapolation instead of disguising an out-of-range fit by clipping ET.
    _terms(crop, revised, x)
    return revised
