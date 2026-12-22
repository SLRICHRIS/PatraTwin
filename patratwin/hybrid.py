"""Per-pot, no-water residual forecasts on verified 30-minute field windows."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime, timedelta
from math import ceil, isfinite

import numpy as np

from .forecast import HORIZON, PLANTS, Features
from .twins import IST

MIN_TRAIN = 30
MIN_CALIBRATION = 19
MIN_TEST = 20
MIN_DAYS = 2
COVERAGE = 0.90
WINDOW_GAP = 2 * HORIZON + timedelta(minutes=1)
SCHEMA = "pt-hybrid/v1"
_PARTS = ("training", "calibration", "test")
_LIMITS = (MIN_TRAIN, MIN_CALIBRATION, MIN_TEST)


def _finite(value: object, *, signed: bool = False) -> float:
    if type(value) not in (int, float):
        raise ValueError("Expected a numeric scalar")
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError("Numeric overflow") from exc
    if not isfinite(number) or (not signed and number < 0):
        raise ValueError("Invalid numeric value")
    return number


def _exact(data: dict, keys: set[str]) -> None:
    if not isinstance(data, dict) or data.keys() != keys:
        raise ValueError("Unexpected hybrid artifact fields")


def _time(value: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError("Expected a UTC timestamp")
    dt = datetime.fromisoformat(value)
    if dt.utcoffset() is None or dt.astimezone(UTC).isoformat() != value:
        raise ValueError("Expected a canonical UTC timestamp")
    return dt


@dataclass(frozen=True, slots=True)
class Window:
    """Caller verifies settlement, no intervening water and a measured endpoint."""

    issued_at: datetime
    features: Features
    physics_ml: float
    observed_ml: float
    current_ml: float
    trend_ml: float

    def __post_init__(self) -> None:
        if not isinstance(self.issued_at, datetime) or self.issued_at.utcoffset() is None:
            raise ValueError("Expected an aware issue time")
        if not isinstance(self.features, Features):
            raise ValueError("Missing field features")
        object.__setattr__(self, "issued_at", self.issued_at.astimezone(UTC))
        for key in ("physics_ml", "observed_ml", "current_ml", "trend_ml"):
            object.__setattr__(self, key, _finite(getattr(self, key)))


@dataclass(frozen=True, slots=True)
class Prediction:
    ml: float
    margin_ml: float
    variant: str
    validated: bool
    terms_ml: dict[str, float]


@dataclass(frozen=True, slots=True)
class _Split:
    first_utc: str
    last_utc: str
    eligible: int
    retained: int
    days: int
    matched: int
    matched_days: int

    def check(self, minimum: int) -> None:
        counts = (self.eligible, self.retained, self.days, self.matched, self.matched_days)
        if any(type(v) is not int or v < 0 for v in counts):
            raise ValueError("Invalid evidence count")
        try:
            first = _time(self.first_utc).astimezone(IST)
            last = _time(self.last_utc).astimezone(IST)
        except OverflowError as exc:
            raise ValueError("Unusable split timestamps") from exc
        span = (last.date() - first.date()).days + 1
        if (
            last <= first
            or not minimum <= self.retained <= self.eligible
            or not MIN_DAYS <= self.days <= min(self.retained, span)
            or self.matched > self.retained
            or self.matched_days > min(self.matched, span)
            or bool(self.matched_days) != bool(self.matched)
        ):
            raise ValueError("Insufficient or inconsistent per-pot field evidence")


def _separate(before: datetime, after: datetime) -> None:
    if (
        after - before <= WINDOW_GAP
        or after.astimezone(IST).date() <= before.astimezone(IST).date()
    ):
        raise ValueError("Splits need distinct IST issue days and more than 61 minutes apart")


def _check_splits(splits: tuple[_Split, ...]) -> bool:
    for idx, (part, minimum) in enumerate(zip(splits, _LIMITS, strict=True)):
        part.check(minimum)
        if idx == 0:
            if part.eligible != part.retained:
                raise ValueError("Inconsistent training count")
        elif (_time(part.last_utc) - _time(part.first_utc)) / WINDOW_GAP <= part.retained - 1:
            raise ValueError("Too many retained windows for this split")
    for a, b in zip(splits, splits[1:]):
        _separate(_time(a.last_utc), _time(b.first_utc))
    return all(
        p.matched >= n and p.matched_days >= MIN_DAYS for p, n in zip(splits, _LIMITS, strict=True)
    )


def _thin(rows: Sequence[Window]) -> list[Window]:
    """Keep the first available issue following each full input and outcome window."""
    kept = []
    for row in rows:
        if not kept or row.issued_at - kept[-1].issued_at > WINDOW_GAP:
            kept.append(row)
    return kept


def _days(rows: Sequence[Window]) -> int:
    return len({r.issued_at.astimezone(IST).date() for r in rows})


def _features(f: Features, robot: bool) -> list[float]:
    # A single-pot fit has no need for the one-hot pot columns.
    fixed = f.fixed()[: -len(PLANTS)]
    if not robot:
        return fixed
    visit = f.visit()
    if visit is None:
        raise ValueError("A matched robot visit is required")
    return fixed + visit


def _terms(
    features: Features, physics_ml: float, intercept: float, weights: tuple[float, ...], robot: bool
) -> dict[str, float]:
    """Use identical named contributions for fitting reports and live forecasts."""
    names = (
        "moisture_index",
        "change_15m",
        "change_30m",
        "hour_sin",
        "hour_cos",
        "hours_since_water",
        "last_delivery",
    )
    if robot:
        names += ("air_c", "rh_pct", "light_klx", "leaf_minus_air_c", "visit_age_min")
    terms = {"physics": _finite(physics_ml), "intercept": intercept}
    terms.update(
        {
            name: _finite(w * x, signed=True)
            for name, w, x in zip(names, weights, _features(features, robot), strict=True)
        }
    )
    return terms


def _ridge(x: np.ndarray, y: np.ndarray) -> tuple[float, tuple[float, ...]]:
    """Ridge on residuals with unit penalty and unpenalised intercept."""
    mean, scale = x.mean(axis=0), x.std(axis=0)
    scale[scale < 1e-10] = 1
    centered = (x - mean) / scale
    design = np.vstack((centered, np.eye(x.shape[1])))
    target = np.concatenate((y - y.mean(), np.zeros(x.shape[1])))
    weights = np.linalg.lstsq(design, target, rcond=None)[0] / scale
    return float(y.mean() - mean @ weights), tuple(float(v) for v in weights)


def _margin(errors: np.ndarray) -> float:
    """Finite-sample split conformal order statistic, without interpolation."""
    if errors.ndim != 1 or len(errors) < MIN_CALIBRATION or not np.isfinite(errors).all():
        raise ValueError("Insufficient finite calibration residuals")
    rank = ceil((len(errors) + 1) * COVERAGE)
    return float(np.sort(np.abs(errors))[rank - 1])


def _passes(margin: float, coverage: float, mae: float, rivals: Sequence[float]) -> bool:
    return margin > 0 and coverage >= COVERAGE and mae < min(rivals)


@dataclass(frozen=True, slots=True)
class _Candidate:
    intercept: float
    weights: tuple[float, ...]
    margin_ml: float
    covered: int
    mae_ml: float
    physics_mae_ml: float
    persistence_mae_ml: float
    trend_mae_ml: float
    matched_probe_mae_ml: float | None
    all_probe_mae_ml: float | None

    def check(self, robot: bool, total: int) -> None:
        if len(self.weights) != (12 if robot else 7):
            raise ValueError("Incompatible coefficient vector")
        for value in (self.intercept, *self.weights):
            _finite(value, signed=True)
        if type(self.covered) is not int or not 0 <= self.covered <= total:
            raise ValueError("Invalid test coverage")
        for v in (
            self.margin_ml,
            self.mae_ml,
            self.physics_mae_ml,
            self.persistence_mae_ml,
            self.trend_mae_ml,
        ):
            _finite(v)
        for v in (self.matched_probe_mae_ml, self.all_probe_mae_ml):
            if robot:
                _finite(v)
            elif v is not None:
                raise ValueError("Unexpected matched comparison")

    def passes(self, total: int) -> bool:
        rivals = (
            self.physics_mae_ml,
            self.persistence_mae_ml,
            self.trend_mae_ml,
            self.matched_probe_mae_ml,
            self.all_probe_mae_ml,
        )
        return _passes(
            self.margin_ml,
            self.covered / total,
            self.mae_ml,
            [v for v in rivals if v is not None],
        )

    def report(self, total: int) -> dict:
        scores = asdict(self)
        del scores["weights"], scores["intercept"]
        return dict(scores, coverage=self.covered / total, validated=self.passes(total))


def _candidate(data: dict) -> _Candidate:
    _exact(data, {f.name for f in fields(_Candidate)})
    if not isinstance(data["weights"], list):
        raise ValueError("Expected a weight array")
    return _Candidate(**{**data, "weights": tuple(data["weights"])})


@dataclass(frozen=True, slots=True)
class Model:
    plant_id: str
    _splits: tuple[_Split, ...]
    _probe: _Candidate
    _robot: _Candidate | None

    def __post_init__(self) -> None:
        if self.plant_id not in PLANTS:
            raise ValueError("Unknown plant")
        robot_ready = _check_splits(self._splits)
        if robot_ready != (self._robot is not None):
            raise ValueError("Robot support is inconsistent with matched evidence")
        test = self._splits[-1]
        self._probe.check(False, test.retained)
        if self._robot:
            self._robot.check(True, test.matched)

    @property
    def test_end(self) -> datetime:
        return _time(self._splits[-1].last_utc)

    @property
    def validated(self) -> bool:
        test = self._splits[-1]
        return self._probe.passes(test.retained) or (
            self._robot is not None and self._robot.passes(test.matched)
        )

    def predict(self, features: Features, physics_ml: float) -> Prediction:
        if not isinstance(features, Features) or features.plant_id != self.plant_id:
            raise ValueError("Features do not match this plant")
        test = self._splits[-1]
        model, total, robot = self._probe, test.retained, False
        if self._robot and self._robot.passes(test.matched) and features.visit() is not None:
            model, total, robot = self._robot, test.matched, True
        terms = _terms(features, physics_ml, model.intercept, model.weights, robot)
        ml = _finite(sum(terms.values()))
        return Prediction(
            ml, model.margin_ml, "robot" if robot else "probe", model.passes(total), terms
        )

    def to_dict(self) -> dict:
        return {
            "schema": SCHEMA,
            "plant_id": self.plant_id,
            "splits": {k: asdict(v) for k, v in zip(_PARTS, self._splits, strict=True)},
            "probe": {**asdict(self._probe), "weights": list(self._probe.weights)},
            "robot": {**asdict(self._robot), "weights": list(self._robot.weights)}
            if self._robot
            else None,
        }

    @classmethod
    def from_dict(cls, data: dict) -> Model:
        """Read reviewed data only. Recompute all release gates from metrics."""
        _exact(data, {"schema", "plant_id", "splits", "probe", "robot"})
        if data["schema"] != SCHEMA:
            raise ValueError("Unknown hybrid schema")
        _exact(data["splits"], set(_PARTS))
        splits = []
        for key in _PARTS:
            part = data["splits"][key]
            _exact(part, {f.name for f in fields(_Split)})
            splits.append(_Split(**part))
        robot = _candidate(data["robot"]) if data["robot"] is not None else None
        return cls(data["plant_id"], tuple(splits), _candidate(data["probe"]), robot)

    @property
    def report(self) -> dict:
        out = self.to_dict()
        test = self._splits[-1]
        out["probe"] = self._probe.report(test.retained)
        out["robot"] = (
            self._robot.report(test.matched)
            if self._robot
            else {"validated": False, "reason": "Insufficient matched visits"}
        )
        out["validated"] = self.validated
        out["coverage_target"] = COVERAGE
        return out


def _train(rows: Sequence[Window], robot: bool) -> tuple[float, tuple[float, ...]]:
    x = np.array([_features(r.features, robot) for r in rows], dtype=float)
    residuals = np.array([r.observed_ml - r.physics_ml for r in rows])
    return _ridge(x, residuals)


def _score(
    training: Sequence[Window],
    calibration: Sequence[Window],
    test: Sequence[Window],
    probe: _Candidate | None = None,
) -> _Candidate:
    robot = probe is not None
    intercept, weights = _train(training, robot)

    def errors(rows, intercept, weights, robot):
        return np.array(
            [
                r.observed_ml
                - sum(_terms(r.features, r.physics_ml, intercept, weights, robot).values())
                for r in rows
            ]
        )

    def mae(errors):
        return float(np.mean(np.abs(errors)))

    margin = _margin(errors(calibration, intercept, weights, robot))
    held = errors(test, intercept, weights, robot)
    matched_probe = all_probe = None
    if probe:
        # Compare against both an equal-training-set ablation and the deployed fallback.
        matched_probe = mae(errors(test, *_train(training, False), False))
        all_probe = mae(errors(test, probe.intercept, probe.weights, False))
    return _Candidate(
        intercept,
        weights,
        margin,
        int(np.count_nonzero(np.abs(held) <= margin)),
        mae(held),
        mae([r.observed_ml - r.physics_ml for r in test]),
        mae([r.observed_ml - r.current_ml for r in test]),
        mae([r.observed_ml - r.trend_ml for r in test]),
        matched_probe,
        all_probe,
    )


def fit(training: Sequence[Window], calibration: Sequence[Window], test: Sequence[Window]) -> Model:
    """Train on a single pot. Calibration and test windows are thinned independently."""
    splits, fixed, matched = [], [], []
    plant = None
    for part, rows in zip(_PARTS, (training, calibration, test), strict=True):
        if not rows or not all(isinstance(r, Window) for r in rows):
            raise ValueError("Expected measured training, calibration and test windows")
        ordered = sorted(rows, key=lambda r: r.issued_at)
        plant = plant or ordered[0].features.plant_id
        if any(r.features.plant_id != plant for r in ordered):
            raise ValueError("Mixed plants in per-pot evidence")
        if len({r.issued_at for r in ordered}) != len(ordered):
            raise ValueError("Duplicate issue time")
        visits = [r for r in ordered if r.features.visit() is not None]
        if part == "training":
            probes = ordered
        else:
            probes, visits = _thin(ordered), _thin(visits)
        fixed.append(probes)
        matched.append(visits)
        splits.append(
            _Split(
                ordered[0].issued_at.isoformat(),
                ordered[-1].issued_at.isoformat(),
                len(ordered),
                len(probes),
                _days(probes),
                len(visits),
                _days(visits),
            )
        )
    robot = _check_splits(tuple(splits))
    try:
        with np.errstate(over="raise", invalid="raise", divide="raise"):
            probe = _score(*fixed)
            augmented = _score(*matched, probe=probe) if robot else None
    except (FloatingPointError, OverflowError, np.linalg.LinAlgError) as exc:
        raise ValueError("Unusable numerical scale in field windows") from exc
    # Validate the exact JSON form that the field service can persist and reload.
    model = Model(plant, tuple(splits), probe, augmented)
    return Model.from_dict(json.loads(json.dumps(model.to_dict(), allow_nan=False)))
