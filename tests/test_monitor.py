"""Scalar boundaries, rank identities and bad input only. No field data or fits."""

import json
from collections import deque
from math import inf, nan

import pytest

from patratwin import monitor


@pytest.mark.parametrize("bad", [True, nan, inf, -inf, "0", 10**400, None])
def test_non_numeric_input_is_never_an_observation(bad):
    with pytest.raises(ValueError):
        monitor._real(bad)


def test_cusum_two_sided_symmetry_and_reset():
    for x in (0, 0.5, 1, 3):
        pos, neg = monitor._cusum(0, 0, x, 0.5)
        assert (neg, pos) == monitor._cusum(0, 0, -x, 0.5)
        assert pos == max(0, x - 0.5) and neg == 0
    assert monitor._cusum(0.5, 0.25, 0, 0.5) == (0, 0)
    assert monitor._cusum(4.5, 0, 1, 0.5) == (monitor.PROBE_LIMIT, 0)


@pytest.mark.parametrize("raw", [[], [False], [1.0], [-1], [4096], "", b"", None])
def test_incomplete_or_invalid_probe_contract(raw):
    with pytest.raises(ValueError):
        monitor.sensor_check([], raw)


def test_a_single_valid_adc_code_cannot_verify_an_innovation():
    for rail in (0, 4095):
        assert monitor.sensor_check([], [rail])


def test_alarm_boundary_uses_completed_coverage_window_or_persistent_bias():
    n, limit = monitor.CHECK_WINDOW, monitor.MIN_COVERED
    assert not monitor._alarm(0, 0, n - 1, 0)
    assert not monitor._alarm(0, 0, n, limit)
    assert "intervals" in monitor._alarm(0, 0, n, limit - 1)
    for args in ((0, monitor.BIAS_LIMIT), (monitor.BIAS_LIMIT, 0)):
        assert "bias" in monitor._alarm(*args, n, n)


def test_rolling_order_statistic_never_goes_below_approved_margin():
    # Unit ranks only. The finite-sample 90% rank among 60 is 55.
    assert monitor._rolling_margin(deque(), 1) == 1
    assert monitor._rolling_margin(deque(range(1, 19)), 1) == 1
    ranks = deque(range(60, 0, -1))
    assert monitor._rolling_margin(ranks, 1) == 55
    assert monitor._rolling_margin(ranks, 56) == 56


def test_no_scored_outcomes_retains_only_reviewed_margin():
    result = monitor.model_check(errors_ml=[], issued_margins_ml=[], base_margin_ml=1)
    assert not result.drift and result.alarm_at is None
    assert result.coverage is None and result.window_count == result.count == 0
    assert result.margin_ml == 1 and not result.reason
    assert json.loads(json.dumps(result.as_dict(), allow_nan=False)) == result.as_dict()


@pytest.mark.parametrize(
    "errors,widths,base",
    [
        ([], [], 0),
        ([], [], -1),
        ([], [], inf),
        ([], [], True),
        ([], [1], 1),
        ([1], [], 1),
        ([nan], [1], 1),
        ([0], [inf], 1),
        ([0], [0.5], 1),
        ([0], [True], 1),
        ("", [], 1),
        ([], {}, 1),
    ],
)
def test_bad_or_unpaired_forecast_scores_are_rejected(errors, widths, base):
    with pytest.raises(ValueError):
        monitor.model_check(errors_ml=errors, issued_margins_ml=widths, base_margin_ml=base)
