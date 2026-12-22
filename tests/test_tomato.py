"""Algebraic and contract checks. No crop observations, reference labels or fitted profile."""

from dataclasses import MISSING, fields
from datetime import datetime
from math import inf, nan

import numpy as np
import pytest

from patratwin import tomato


def test_no_field_inputs_have_seed_values():
    for cls in (tomato.Crop, tomato.Climate, tomato.Parameters):
        assert all(f.default is MISSING and f.default_factory is MISSING for f in fields(cls))
    with pytest.raises(ValueError):
        tomato.initial(None)
    with pytest.raises(ValueError):
        tomato.et_rate(None, None, None)
    with pytest.raises(ValueError):
        tomato.exposure_rate(None, None, None, None, None)
    with pytest.raises(ValueError):
        tomato.update(None, None, None, None)
    with pytest.raises(ValueError, match="clock"):
        tomato.update_exposure(None, None, datetime.min, None, None, None)


def test_transitions_require_reviewed_order():
    for i, current in enumerate(tomato.STAGES):
        tomato.validate_transition(None, current)
        for j, next_stage in enumerate(tomato.STAGES):
            if j - i in (0, 1):
                tomato.validate_transition(current, next_stage)
            else:
                with pytest.raises(ValueError):
                    tomato.validate_transition(current, next_stage)


@pytest.mark.parametrize("invalid", [None, "", "unknown", "Flowering", "fruiting", False])
def test_no_guessed_stage(invalid):
    with pytest.raises(ValueError):
        tomato.validate_transition(None, invalid)


def test_vpd_boundaries():
    # At zero °C the exponential in FAO-56 eq. 11 reduces to one.
    assert tomato.vpd_kpa(0, 0) == 0.6108
    assert tomato.vpd_kpa(0, 50) == 0.6108 / 2
    assert tomato.vpd_kpa(0, 100) == 0
    assert tomato.vpd_kpa(85, 100) == 0


@pytest.mark.parametrize(
    "t,rh", [(nan, 0), (0, inf), (-237.3, 0), (0, False), (0, -1), (0, 101), (0, "0"), (None, 0)]
)
def test_vpd_input_domain(t, rh):
    with pytest.raises(ValueError):
        tomato.vpd_kpa(t, rh)


def test_dimensionless_basis_and_weighted_exposure_identity():
    # Normalise by 1 kPa and 1000 W/m². Constant LAI preserves weighted means.
    demand = np.array(tomato._inputs(1, 1, 0))
    light = np.array(tomato._inputs(1, 0, 1000))
    assert tuple(demand) == (1, 1, 0)
    assert tuple(light) == (1, 0, 1)
    fraction = 1 / 3
    combined = tomato._inputs(1, fraction, (1 - fraction) * 1000)
    np.testing.assert_allclose(combined, fraction * demand + (1 - fraction) * light)
    assert tomato._inputs(2, 1, 1000) == (1, 2, 2)


@pytest.mark.parametrize(
    "demand,light",
    [
        (None, 0),
        (nan, 0),
        (-1, 0),
        (False, 0),
        (tomato.vpd_kpa(85, 0) + 1, 0),
        (0, None),
        (0, -1),
        (0, inf),
        (0, True),
    ],
)
def test_invalid_exposure_rejected(demand, light):
    with pytest.raises(ValueError):
        tomato._inputs(1, demand, light)


def test_unrepresentable_exposure_rejected():
    with pytest.raises(ValueError, match="overflow"):
        tomato._inputs(1e308, 2, 0)


def test_no_naive_observation_clock():
    with pytest.raises(ValueError):
        tomato._utc(datetime.min)


@pytest.mark.parametrize("forgetting", [1, 0.5])
def test_information_identity_and_zero_innovation(forgetting):
    eye = np.eye(3)
    basis = (1, 0, 0)
    w, p = tomato._rls(basis, eye, basis, 1, forgetting)
    assert w == basis
    # Unit-weight observation adds x x' to the discounted information matrix.
    np.testing.assert_allclose(np.linalg.inv(p), forgetting * eye + np.outer(basis, basis))
    np.testing.assert_array_equal(np.array(p).T, p)


def test_joseph_form_matches_direct_normal_equation():
    eye = np.eye(3)
    direction = (1, 1, 1)
    w, p = tomato._rls((0, 0, 0), eye, direction, 1, 1)
    information = eye + np.outer(direction, direction)
    np.testing.assert_allclose(information @ w, direction)
    np.testing.assert_allclose(information @ p, eye, atol=1e-14)


def test_projection_disallows_negative_slopes():
    w, _ = tomato._rls((1, 0, 0), np.eye(3), (1, 1, 0), 0, 1)
    assert w[0] == pytest.approx(2 / 3)
    assert w[1:] == (0, 0)


def test_unstable_discount_fails_closed():
    with pytest.raises(ValueError):
        tomato._rls((0, 0, 0), np.eye(3), (1, 0, 0), 1, 1e-320)


def test_prior_variance_limits_unobserved_directions():
    _, p = tomato._rls((0, 0, 0), np.eye(3), (1, 0, 0), 0, 0.5)
    bounded = tomato._limit_covariance(p, 1)
    np.testing.assert_allclose(bounded, np.diag([2 / 3, 1, 1]))
    assert tomato._limit_covariance(bounded, 1) == bounded
    with pytest.raises(ValueError):
        tomato._limit_covariance(np.diag([-1, 1, 1]), 1)
