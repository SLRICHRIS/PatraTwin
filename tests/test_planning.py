"""Dimensionless optimization checks. No plant histories, doses or training data."""

import json
from fractions import Fraction as Q
from math import inf, nan

import pytest

from patratwin import planning as p


@pytest.mark.parametrize("bad", [nan, inf, None, True, "0", -1, 10**400])
def test_invalid_grid_input(bad):
    with pytest.raises(ValueError):
        p._q(bad, "step")


@pytest.mark.parametrize(
    "cost",
    [
        lambda k: abs(k - Q(7, 3)),
        lambda k: abs(k - Q(5, 2)),
        lambda k: max(Q(0), 2 - k, k - 7),
        lambda k: (Q(k) - 10) ** 2,
        lambda k: Q(5) - k,
        lambda k: Q(k),
        lambda k: Q(1),
    ],
)
def test_discrete_convex_solver_agrees_with_exhaustive_search(cost):
    for first, last in ((1, 1), (1, 9), (2, 4), (8, 12)):
        brute = {k: cost(k) for k in range(first, last + 1)}
        best = [k for k, value in brute.items() if value == min(brute.values())]
        assert p._minimum(first, last, cost) == (best[0], len(best) > 1)


def test_solver_rejects_empty_grid_and_marks_numerically_indistinguishable_costs():
    with pytest.raises(ValueError):
        p._minimum(1, 0, Q)
    assert p._minimum(1, 2, lambda k: Q(1) + k * Q(1, 10**30)) == (1, True)


def test_tenths_exact_ceiling_strict_headroom_and_noise_floor():
    # Exact decimal endpoints must be included for the cap but excluded for
    # the upper boundary. A change equal to noise is unresolved.
    unit = p._q(0.1, "step")
    assert unit == Q(1, 10)
    assert p._grid(unit, unit, 3 * unit, Q(1), Q(1, 2), unit) == (3, 3)
    assert p._grid(unit, unit, Q(1), 3 * unit, Q(1, 2), unit) == (3, 2)
    assert p._grid(3 * unit, 2 * unit, 5 * unit, Q(1), Q(1), unit) == (2, 2)


def test_integer_grid_covers_every_and_only_permitted_increment():
    unit = Q(1, 7)
    for gain in (Q(1, 4), Q(1, 2), Q(1)):
        for minimum in (unit, Q(1, 2), Q(1)):
            first, last = p._grid(minimum, unit, Q(1), 6 * unit, gain, unit)
            exhaustive = [
                i for i in range(1, 8) if minimum <= i * unit <= 1 and i < 6 and i * gain > 1
            ]
            assert list(range(first, last + 1)) == exhaustive


def test_interval_shift_never_discounts_peak_and_credits_only_a_settled_lower_bound():
    unit = p._Bounds(Q(0), Q(1))
    assert unit.after(Q(0), Q(1)) == unit
    assert unit.after(Q(1), Q(0)) == p._Bounds(Q(0), Q(2))
    assert unit.after(Q(1), Q(1, 2)) == p._Bounds(Q(1, 2), Q(2))


def test_midpoint_credit_changes_only_after_the_lag():
    # Unit intervals exercise the dimensionless cost and timing operators.
    interval = p._Bounds(Q(0), Q(1))
    for lag in (p.MID, p.END):
        opt = p._Problem(interval, interval, Q(1), Q(2), Q(1), lag, Q(1, 2), Q(1, 4))
        mid, end, score = opt.evaluate("now", 1)
        assert mid.low == (Q(1, 4) if lag <= p.MID else 0)
        assert mid.high == end.high == 2
        assert end.low == Q(1, 4)
        assert score - mid.cost(Q(1), Q(2)) - end.cost(Q(1), Q(2)) == Q(1, 2)
        if lag == p.MID:
            assert opt.evaluate("later", 1)[:2] == (interval, end)


@pytest.mark.parametrize(
    "lag,timings",
    [
        (p.MID, ("none", "now", "later")),
        (p.END, ("none", "now")),
        (p.END + 1, ("none",)),
    ],
)
def test_only_settleable_pulses_are_compared_and_each_is_an_exact_grid_optimum(lag, timings):
    interval = p._Bounds(Q(0), Q(1))
    opt = p._Problem(interval, interval, Q(1), Q(2), Q(1, 7), lag, Q(3, 4), Q(1, 2))
    empty = opt.solve(2, 1)
    assert empty.dose_ml is None and tuple(s.timing for s in empty.scenarios) == ("none",)
    result = opt.solve(1, 28)
    assert tuple(s.timing for s in result.scenarios) == timings
    if lag > p.END:
        assert result.dose_ml is None
    for s in result.scenarios:
        grid = (0,) if s.timing == "none" else range(1, 29)
        costs = {i: opt.evaluate(s.timing, i)[2] for i in grid}
        optimum = min(costs.values())
        minima = [i for i, score in costs.items() if score == optimum]
        assert s.cost_ml == float(optimum)
        assert s.dose_ml == float(minima[0] * opt.step)
        assert s.tied == (len(minima) > 1)


def test_selection_holds_on_deferred_flat_or_equal_scores():
    # Uniform normalized interval, no observation records or measured profiles.
    origin = p._Bounds(Q(0), Q(0))
    opt = p._Problem(origin, origin, Q(1), Q(2), Q(1), p.MID, Q(1), Q(1))
    zero = opt.best("none", 0, 0)
    now = opt.best("now", 1, 2)
    later = opt.best("later", 1, 2)
    assert p._select((zero, now, later)).dose_ml == now.dose_ml
    assert p._select((zero,)).dose_ml is None
    assert p._select((zero, later)).dose_ml is None
    # At half-unit target spacing the two adjoining integers tie.
    flat = p._Problem(origin, origin, Q(1), Q(3, 2), Q(1), p.MID, Q(1), Q(1))
    assert flat.best("now", 1, 2).tied
    assert p._select((flat.best("now", 1, 2),)).dose_ml is None
    # Exact equality between timing scores also precludes a first step.
    one = p._Bounds(Q(1), Q(1))
    tie = p._Problem(one, origin, Q(0), Q(2), Q(1), p.MID, Q(1), Q(1))
    options = (tie.best("none", 0, 0), tie.best("now", 2, 2), tie.best("later", 2, 2))
    assert options[1].cost_ml == options[2].cost_ml < options[0].cost_ml
    assert p._select(options).dose_ml is None
    assert json.loads(json.dumps(p._select((zero,)).as_dict(), allow_nan=False))["dose_ml"] is None
