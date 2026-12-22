"""Algebraic checks on unit intervals only. No plant data or simulation."""

from dataclasses import replace
from math import inf, nan

import pytest

from patratwin.balance import Calibration, State, advance, initial, observe

UNIT = Calibration(0, 1, 0, 1, 1, 1)


def test_affine_inverse_with_nonzero_origin():
    transform = Calibration(1, 2, 1, 3, 1, 1)
    assert transform.ml_per_point == 2
    assert transform.to_ml(1) == 1
    assert transform.to_ml(2) == 3
    assert transform.to_index(2) == 1.5
    assert transform.to_index(transform.to_ml(1.25)) == 1.25
    with pytest.raises(ValueError):
        transform.to_ml(0)
    with pytest.raises(ValueError):
        transform.to_index(0)


@pytest.mark.parametrize(
    "field,value",
    [
        ("index_min", -1),
        ("index_max", 101),
        ("index_min", 1),
        ("storage_min_ml", 1),
        ("storage_max_ml", inf),
        ("probe_sd_ml", False),
        ("probe_sd_ml", 0),
        ("process_sd_ml_sqrt_h", 0),
        ("process_sd_ml_sqrt_h", 1e200),
        ("process_sd_ml_sqrt_h", 1e-200),
    ],
)
def test_invalid_calibration(field, value):
    with pytest.raises(ValueError):
        replace(UNIT, **{field: value})


@pytest.mark.parametrize("value", [True, -1, inf, nan, None, "1", 10**400])
def test_numeric_domains(value):
    with pytest.raises(ValueError):
        State(value, 1)
    with pytest.raises(ValueError):
        State(1, value)
    with pytest.raises(ValueError):
        initial(UNIT, value)
    with pytest.raises(ValueError):
        UNIT.to_index(value)


def test_balance_conserves_mass_and_grows_variance_linearly():
    transform = replace(UNIT, process_sd_ml_sqrt_h=2, probe_sd_ml=3)
    origin = initial(transform, 0)
    assert origin.sd == 3
    result = advance(origin, transform, hours=0.5, inflow_ml=1, drainage_ml=0.25, et_ml=0.5)
    assert result == State(0.25, 9 + 4 * 0.5)
    assert origin == State(0, 9)


@pytest.mark.parametrize(
    "field,value",
    [
        ("hours", 0),
        ("hours", -1),
        ("hours", True),
        ("inflow_ml", -1),
        ("inflow_ml", 2),
        ("drainage_ml", None),
        ("drainage_ml", 1),
        ("et_ml", -1),
        ("et_ml", nan),
    ],
)
def test_invalid_flux_or_extrapolation(field, value):
    args = dict(hours=1, inflow_ml=0, drainage_ml=0, et_ml=0)
    args[field] = value
    with pytest.raises(ValueError):
        advance(State(0, 1), UNIT, **args)


def test_no_zero_variance_or_extrapolation():
    with pytest.raises(ValueError):
        State(0, 0)
    with pytest.raises(ValueError):
        observe(State(2, 1), UNIT, 1)
    with pytest.raises(ValueError):
        observe(State(1, 1), UNIT, 2)
    with pytest.raises(ValueError):
        advance(State(2, 1), UNIT, hours=1, inflow_ml=0, drainage_ml=1, et_ml=0)


@pytest.mark.parametrize("variance", [0.25, 1, 4, 1e100])
def test_scalar_posterior_matches_precision_identity(variance):
    result = observe(State(0, variance), UNIT, 1)
    assert 1 / result.variance == pytest.approx(1 / variance + 1)
    assert result.ml == pytest.approx(variance / (variance + 1))


def test_zero_innovation_preserves_mean_and_combines_uncertainty():
    assert observe(State(1, 1), UNIT, 1) == State(1, 0.5)
