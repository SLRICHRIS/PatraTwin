"""Pure arithmetic, rejection and abstention. No field data or manufactured responses."""

from math import inf, nan

import pytest

from patratwin.advice import Adaptation, _candidate, _retention, advise, learn


def test_empty_ledger_has_no_response_estimate():
    outcome = learn("P1", (), 1)
    assert outcome.count == 0
    assert outcome.gain is outcome.low is outcome.high is None
    assert outcome.reason


@pytest.mark.parametrize("sd", [0, -1, True, nan, inf, "1", 10**400, None])
def test_no_learning_without_finite_positive_probe_noise(sd):
    with pytest.raises(ValueError):
        learn("P1", (), sd)


def test_unbound_or_malformed_response_is_never_used():
    with pytest.raises(ValueError, match="Unknown pot"):
        learn("", (), 1)
    with pytest.raises(ValueError, match="single pot"):
        learn("P1", [None], 1)


@pytest.mark.parametrize("change", [-1, 0, 0.5, 1, 2.1])
def test_exclude_changes_at_or_below_noise_or_above_inflow(change):
    assert _retention(change, delivered=2, noise=1) is None


def test_retention_is_scale_invariant_and_cannot_exceed_one():
    assert _retention(1, 2, 0.5) == _retention(2, 4, 1) == (0.25, 0.5, 0.75)
    assert _retention(1, 1, 0.5) == (0.5, 1, 1)


def test_incomplete_or_unsupported_retention_rejected():
    with pytest.raises(ValueError):
        Adaptation("P1", 0, 1, 1, 1)
    with pytest.raises(ValueError):
        Adaptation("P1", 3, 1, None, 1)
    with pytest.raises(ValueError):
        Adaptation("P1", 3, 1, 1, 2)


def test_candidate_respects_caps_and_minimax_solution():
    # Dimensionless algebra with unit deficit and symmetric or skewed intervals.
    assert _candidate(1, 1, 1, 1, inf, inf) == 1
    assert _candidate(1, 1, 1, 1, 0.5, inf) == 0.5
    assert _candidate(1, 1, 1, 1, inf, 0.25) == 0.25
    result = _candidate(1, 0.25, 0.25, 0.75, 4, 4)
    assert 1 - result * 0.25 == result * 0.75 - 1
    assert _candidate(1, 0.75, 0.25, 0.75, 4, 4) < result


def _empty_policy(**changes):
    # Exercise policy inequalities without constructing any observation or response.
    limits = dict(
        current_ml=1,
        sd_ml=0.125,
        forecast_ml=1,
        margin_ml=0.25,
        lower_ml=2,
        target_ml=3,
        upper_ml=4,
        cap_ml=1,
        adaptation=learn("P1", (), 1),
    )
    return advise(**(limits | changes))


def test_no_evidence_no_dose_even_with_clear_deficit():
    outcome = _empty_policy()
    assert outcome.status == "hold" and outcome.dose_ml is None
    assert (outcome.low_ml, outcome.high_ml) == (0.5, 1.5)
    assert "responses" in outcome.reason


def test_ambiguous_or_upper_limit_evidence_prevents_review():
    boundary = _empty_policy(current_ml=2, forecast_ml=1.5)
    assert boundary.status == "hold" and boundary.dose_ml is None
    assert "below" in boundary.reason
    upper = _empty_policy(current_ml=3.75)
    assert upper.status == "hold" and "upper" in upper.reason
    assert _empty_policy(forecast_ml=3.5).reason == upper.reason
    assert _empty_policy(margin_ml=0).status == "hold"


def test_adequate_storage_is_monitor_only():
    outcome = _empty_policy(current_ml=2.5, forecast_ml=2.5)
    assert outcome.status == "monitor" and outcome.dose_ml is None


@pytest.mark.parametrize(
    "values",
    [
        {"sd_ml": False},
        {"sd_ml": 0},
        {"margin_ml": nan},
        {"current_ml": -1},
        {"forecast_ml": inf},
        {"lower_ml": 3},
        {"target_ml": 4},
        {"cap_ml": 0},
        {"adaptation": None},
    ],
)
def test_policy_rejects_invalid_inputs(values):
    with pytest.raises(ValueError):
        _empty_policy(**values)
