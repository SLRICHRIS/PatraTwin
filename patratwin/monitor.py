"""Pure, replayable fault and forecast checks on chronological local evidence."""

from collections import deque
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from math import isfinite
from numbers import Integral, Real

import numpy as np

from .hybrid import MIN_CALIBRATION, _margin

# Pilot alarm rules, not learned crop parameters. See docs/monitor.md.
JUMP_SD = 5.0
PROBE_ALLOWANCE = 0.5
PROBE_LIMIT = 5.0
FLAT_RUN = 10
BIAS_ALLOWANCE = 0.25
BIAS_LIMIT = 6.0
CHECK_WINDOW = 20
MIN_COVERED = 15
ROLLING_WINDOW = 60


def _real(value: Real) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError("Expected a numeric monitor input.")
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError("Monitor input too large.") from exc
    if not isfinite(number):
        raise ValueError("Non-finite monitor input.")
    return number


def _series(values: Sequence) -> None:
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes, bytearray)):
        raise ValueError("Use a chronological sequence of numeric values.")


def _cusum(up: float, down: float, value: float, allowance: float) -> tuple[float, float]:
    """Two nonnegative, one-sided cumulative deviations from zero."""
    return max(0.0, up + value - allowance), max(0.0, down - value - allowance)


def sensor_check(innovations: Sequence[float], raw: Sequence[int]) -> str | None:
    """Inspect one settled probe window. Raw ADC includes the filter's initial sample."""
    _series(innovations)
    _series(raw)
    if len(raw) != len(innovations) + 1:
        raise ValueError("Align one innovation per probe transition.")
    if any(isinstance(x, bool) or not isinstance(x, Integral) or not 0 <= x <= 4095 for x in raw):
        raise ValueError("Require 12-bit ADC counts.")
    if not innovations:
        return "Waiting for a second valid probe sample."
    up = down = 0.0
    run = 1
    for i, innovation in enumerate(innovations, 1):
        z = _real(innovation)
        if abs(z) >= JUMP_SD:
            return "Large probe innovation. Inspect the measurement and water balance."
        up, down = _cusum(up, down, z, PROBE_ALLOWANCE)
        if max(up, down) >= PROBE_LIMIT:
            return "Persistent probe innovation. Check calibration and water losses."
        run = run + 1 if raw[i] == raw[i - 1] else 1
        if run >= FLAT_RUN:
            return "Repeated identical ADC counts. Check the probe and multiplexer."
    return None


@dataclass(frozen=True, slots=True)
class Monitoring:
    """Coverage refers to originally issued margins in the latest check window."""

    count: int
    window_count: int
    coverage: float | None
    margin_ml: float
    drift: bool
    reason: str
    alarm_at: int | None

    def as_dict(self) -> dict:
        return asdict(self)


def _rolling_margin(scores: deque[float], base: float) -> float:
    if len(scores) < MIN_CALIBRATION:
        return base
    return max(base, _margin(np.asarray(scores, dtype=float)))


def _alarm(up: float, down: float, n: int, covered: int) -> str:
    if max(up, down) >= BIAS_LIMIT:
        return "Persistent forecast bias. Suspend this model for review."
    if n == CHECK_WINDOW and covered < MIN_COVERED:
        return "Forecast intervals miss too many outcomes. Suspend this model for review."
    return ""


def model_check(
    *,
    errors_ml: Sequence[float],
    issued_margins_ml: Sequence[float],
    base_margin_ml: float,
) -> Monitoring:
    """Replay scored forecasts for one pot, release and variant; return the next margin.

    Each error is observed minus predicted storage. Callers must supply aligned,
    eligible, nonoverlapping outcomes known before the next decision. A breach
    remains latched through replay even when recent coverage improves.
    """
    _series(errors_ml)
    _series(issued_margins_ml)
    base = _real(base_margin_ml)
    if base <= 0 or len(errors_ml) != len(issued_margins_ml):
        raise ValueError("Require a positive release margin and aligned forecast outcomes.")
    hits: deque[bool] = deque(maxlen=CHECK_WINDOW)
    scores: deque[float] = deque(maxlen=ROLLING_WINDOW)
    up = down = 0.0
    reason = ""
    alarm_at = None
    pairs = zip(errors_ml, issued_margins_ml, strict=True)
    for index, (signed_error, issued) in enumerate(pairs, 1):
        error, width = _real(signed_error), _real(issued)
        if width < base:
            raise ValueError("Issued half-width is below the release margin.")
        # Never re-score an historical forecast with a later, wider margin.
        hits.append(abs(error) <= width)
        scores.append(abs(error))
        if not reason:
            # Clip influence, not calibration scores. Widening cannot hide bias.
            scaled = max(-base, min(base, error)) / base
            up, down = _cusum(up, down, scaled, BIAS_ALLOWANCE)
            reason = _alarm(up, down, len(hits), sum(hits))
            if reason:
                alarm_at = index

    return Monitoring(
        count=len(errors_ml),
        window_count=len(scores),
        coverage=sum(hits) / len(hits) if hits else None,
        margin_ml=_rolling_margin(scores, base),
        drift=bool(reason),
        reason=reason,
        alarm_at=alarm_at,
    )
