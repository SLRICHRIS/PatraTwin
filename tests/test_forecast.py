"""Mathematical and input-contract tests. No training or sensor datasets."""

import pytest

from patratwin.forecast import baselines, m0, m1, train


def test_persistence_needs_only_the_current_value():
    assert baselines(50) == {"m0": 50, "m1": None}
    assert m0(0) == 0
    assert m0(100) == 100


def test_trend_extrapolation_and_saturation():
    assert m1(50, 50) == 50
    assert m1(50, 51) == 50 + 2 * (50 - 51)
    assert m1(1, 2) == 0
    assert m1(99, 98) == 100


@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), -1, 101, True, "50", None])
def test_invalid_measurements_are_rejected(invalid):
    with pytest.raises(ValueError):
        m0(invalid)
    with pytest.raises(ValueError):
        m1(50, invalid)


def test_fitting_requires_measured_training_and_calibration_records():
    with pytest.raises(ValueError, match="required"):
        train([], [])
