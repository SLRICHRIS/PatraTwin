"""Numerical identities and rejection paths only. No field observations or model fixtures."""

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from patratwin import hybrid


def test_centered_orthogonal_ridge_identity():
    # A centered orthogonal basis with unit column variances has X'X = nI.
    # Unit ridge therefore shrinks every slope by n/(n+1), preserving the mean.
    x = np.vstack((np.eye(2), -np.eye(2))) * np.sqrt(2)
    intercept, slope = hybrid._ridge(x, x.sum(axis=1) + 1)
    assert intercept == pytest.approx(1)
    assert slope == pytest.approx((4 / 5, 4 / 5))


def test_constant_columns_do_not_perturb_intercept():
    intercept, slope = hybrid._ridge(np.ones((2, 2)), np.ones(2))
    assert intercept == 1
    assert slope == pytest.approx((0, 0))


def test_conformal_order_statistic_is_absolute_and_not_interpolated():
    # For 20 ordered magnitudes, the 90% split rank is ceil(21*0.9)=19.
    assert hybrid._margin(np.arange(-20, 0, dtype=float)) == 19
    assert hybrid._margin(np.arange(1, 20, dtype=float)) == 18


@pytest.mark.parametrize(
    "errors",
    (np.empty(0), np.ones(hybrid.MIN_CALIBRATION - 1), np.full(20, np.nan), np.eye(20)),
)
def test_invalid_conformal_scores_fail_closed(errors):
    with pytest.raises(ValueError):
        hybrid._margin(errors)


def test_separate_days_alone_cannot_prevent_window_overlap():
    # IST midnight lands at 18:30 UTC.
    before = datetime(2000, 1, 1, 18, 0, tzinfo=UTC)
    with pytest.raises(ValueError):
        hybrid._separate(before, before + timedelta(minutes=61))
    hybrid._separate(before, before + timedelta(minutes=61, microseconds=1))


def test_disjoint_utc_dates_may_share_an_ist_day():
    before = datetime(2000, 1, 1, 23, 0, tzinfo=UTC)
    with pytest.raises(ValueError):
        hybrid._separate(before, before + timedelta(hours=2))


def test_empty_field_evidence_never_trains():
    with pytest.raises(ValueError, match="measured"):
        hybrid.fit([], [], [])


@pytest.mark.parametrize("invalid", [True, "1", float("inf"), float("nan"), -1, 10**400])
def test_invalid_storage_rejected(invalid):
    with pytest.raises(ValueError):
        hybrid._finite(invalid)


@pytest.mark.parametrize("data", [None, {}, {"validated": True}, {"schema": "pt-hybrid/v0"}])
def test_cannot_restore_model_from_an_approval_flag_or_missing_fields(data):
    with pytest.raises(ValueError):
        hybrid.Model.from_dict(data)


def test_release_policy_rejects_vacuous_margins_and_ties():
    assert not hybrid._passes(0, 1, 0, [1])
    assert not hybrid._passes(1, hybrid.COVERAGE, 1, [2, 1])
    assert not hybrid._passes(1, hybrid.COVERAGE / 2, 0, [1])
    assert hybrid._passes(1, hybrid.COVERAGE, 0, [1])
