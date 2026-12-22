"""Thirty-minute baselines and offline fitting for measured, matched histories."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import cos, isfinite, sin, tau
from numbers import Real

import numpy as np

PLANTS = tuple(f"P{i}" for i in range(1, 10))
MAX_VISIT_MIN = 10
HORIZON = timedelta(minutes=30)


def _number(value: float, name: str, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError(f"{name} must be numeric")
    if not low <= value <= high or not isfinite(value):
        raise ValueError(f"{name} must be finite and between {low} and {high}")
    return float(value)


def m0(moisture: float) -> float:
    """Persistence baseline for a valid current observation."""
    return _number(moisture, "moisture", 0, 100)


def m1(moisture: float, ago15: float) -> float:
    """Extend a clean 15-minute trend over 30 minutes, bounded to the sensor scale."""
    current = m0(moisture)
    prior = _number(ago15, "ago15", 0, 100)
    return max(0.0, min(100.0, current + 2 * (current - prior)))


def baselines(moisture: float, ago15: float | None = None) -> dict[str, float | None]:
    """Omit the trend value until an eligible 15-minute history exists."""
    return {"m0": m0(moisture), "m1": m1(moisture, ago15) if ago15 is not None else None}


@dataclass(frozen=True, slots=True)
class Features:
    """A single clean, settled 30-minute history and optional matching visit."""

    plant_id: str
    moisture: float
    ago15: float
    ago30: float
    hour: float
    hours_since_water: float
    last_ml: float
    air_c: float | None = None
    rh_pct: float | None = None
    light_klx: float | None = None
    leaf_c: float | None = None
    visit_age_min: float | None = None

    def __post_init__(self) -> None:
        if self.plant_id not in PLANTS:
            raise ValueError("Expected plant P1 through P9")
        # Normalise integer readings before subtraction, including unsigned ADC data.
        bounds = {
            "moisture": (0, 100),
            "ago15": (0, 100),
            "ago30": (0, 100),
            "hour": (0, 24),
            "hours_since_water": (0, 1_000_000),
            "last_ml": (0, 1_000_000),
            "air_c": (-80, 100),
            "rh_pct": (0, 100),
            "light_klx": (0, 1_000),
            "leaf_c": (-80, 100),
            "visit_age_min": (0, 60_000_000),
        }
        for name, (low, high) in bounds.items():
            value = getattr(self, name)
            if value is None and name in {
                "air_c",
                "rh_pct",
                "light_klx",
                "leaf_c",
                "visit_age_min",
            }:
                continue
            object.__setattr__(self, name, _number(value, name, low, high))
        if self.hour >= 24:
            raise ValueError("hour must be less than 24")

    def fixed(self) -> list[float]:
        angle = tau * self.hour / 24
        return [
            self.moisture,
            self.moisture - self.ago15,
            self.moisture - self.ago30,
            sin(angle),
            cos(angle),
            self.hours_since_water,
            self.last_ml,
            *(float(self.plant_id == plant) for plant in PLANTS),
        ]

    def visit(self) -> list[float] | None:
        if (
            self.air_c is None
            or self.rh_pct is None
            or self.light_klx is None
            or self.leaf_c is None
            or self.visit_age_min is None
            or self.visit_age_min > MAX_VISIT_MIN
        ):
            return None
        return [
            self.air_c,
            self.rh_pct,
            self.light_klx,
            self.leaf_c - self.air_c,
            self.visit_age_min,
        ]


@dataclass(frozen=True, slots=True)
class Example:
    """One eligible plant-time pair. Caller checks stable, intervention-free endpoints."""

    issued_at: datetime
    features: Features
    observed_after_30: float

    def __post_init__(self) -> None:
        if not isinstance(self.issued_at, datetime) or self.issued_at.utcoffset() is None:
            raise ValueError("Use a timezone-aware issue time")
        object.__setattr__(self, "issued_at", self.issued_at.astimezone(UTC))
        _number(self.observed_after_30, "observed_after_30", 0, 100)
        if self.features.visit() is None:
            raise ValueError("Training and calibration require matched, recent visits")


@dataclass(frozen=True, slots=True)
class _Ridge:
    intercept: float
    weights: np.ndarray
    margin: float

    def estimate(self, predictors: list[float]) -> float:
        # The first feature is the current moisture. Ridge predicts only its change.
        value = predictors[0] + self.intercept + predictors @ self.weights
        return round(float(np.clip(value, 0, 100)), 1)


@dataclass(frozen=True, slots=True)
class Models:
    fixed: _Ridge
    augmented: _Ridge

    def predict(self, features: Features) -> dict[str, float | None]:
        fixed, visit = features.fixed(), features.visit()
        return {
            **baselines(features.moisture, features.ago15),
            "m2": self.fixed.estimate(fixed),
            "m3": self.augmented.estimate(fixed + visit) if visit else None,
            "margin2": self.fixed.margin,
            "margin3": self.augmented.margin if visit else None,
        }


def _matrix(rows: Sequence[Example]) -> tuple[np.ndarray, np.ndarray]:
    x = np.array([r.features.fixed() + (r.features.visit() or []) for r in rows], dtype=float)
    return x, np.array([r.observed_after_30 for r in rows], dtype=float)


def _fit(
    x: np.ndarray, y: np.ndarray, held: np.ndarray, actual: np.ndarray, penalty: float
) -> _Ridge:
    delta = y - x[:, 0]
    mean, scale = x.mean(axis=0), x.std(axis=0)
    scale[scale < 1e-10] = 1
    z = (x - mean) / scale
    # Solve the augmented least-squares problem to avoid squaring the condition
    # number. The full set of pot indicators is collinear after centring.
    regularizer = np.sqrt(float(penalty)) * np.eye(z.shape[1])
    target = np.concatenate((delta - delta.mean(), np.zeros(z.shape[1])))
    coef = np.linalg.lstsq(np.vstack((z, regularizer)), target, rcond=None)[0]
    weights = coef / scale
    weights.setflags(write=False)
    intercept = float(delta.mean() - mean @ weights)
    predicted = np.clip(held[:, 0] + intercept + held @ weights, 0, 100)
    margin = float(np.quantile(np.abs(actual - predicted), 0.9))
    return _Ridge(intercept, weights, round(margin, 1))


def train(
    training: Sequence[Example], calibration: Sequence[Example], *, penalty: float = 1.0
) -> Models:
    """Fit offline to matched measurements only. No activation or persistence occurs."""
    if not training or not calibration:
        raise ValueError("Both training and calibration rows are required")
    if isinstance(penalty, bool) or not isinstance(penalty, Real) or not 0 < penalty <= 1e9:
        raise ValueError("Use a finite positive ridge penalty up to 1e9")
    keys = {(r.features.plant_id, r.issued_at) for rows in (training, calibration) for r in rows}
    if len(keys) != len(training) + len(calibration):
        raise ValueError("Duplicate plant and issue time")
    if max(r.issued_at for r in training) + 2 * HORIZON >= min(r.issued_at for r in calibration):
        raise ValueError("Calibration windows must follow training without overlap")
    x, y = _matrix(training)
    held, actual = _matrix(calibration)
    n = len(training[0].features.fixed())
    return Models(
        _fit(x[:, :n], y, held[:, :n], actual, penalty), _fit(x, y, held, actual, penalty)
    )
