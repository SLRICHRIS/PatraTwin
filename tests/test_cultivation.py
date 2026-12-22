"""Empty ledgers, timestamp algebra and dimensional checks only."""

import sqlite3
from contextlib import closing
from dataclasses import fields
from datetime import UTC, datetime, timedelta
from math import inf, nan

import pytest

from patratwin import cultivation as c
from patratwin import evidence, tomato

ORIGIN = datetime.fromtimestamp(0, UTC)
TICK = datetime.resolution
MINUTE = timedelta(minutes=1)


def test_shared_contract_has_no_duplicate_or_omitted_fields():
    assert c.FORMS is evidence.CULTIVATION_FIELDS
    assert set(c.FORMS) == {"crop", "climate", "weighing"}
    assert {f.name for f in fields(tomato.Crop)} <= set(c.FORMS["crop"])
    for kind, keys in c.FORMS.items():
        assert evidence.FIELDS[kind] == keys
        assert len(keys) == len(set(keys))


@pytest.mark.parametrize("kind", [*c.FORMS, "profile", "unknown", None])
def test_empty_ledger_rejects_missing_evidence(kind):
    with closing(sqlite3.connect(":memory:")) as db:
        evidence.initialize(db)
        c.initialize(db)
        c.initialize(db)
        with pytest.raises(ValueError):
            c.record(db, kind, {}, ORIGIN)
        assert db.total_changes == 0
        for table in ("tomato_crops", "tomato_climate", "tomato_weights"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)


def test_profile_scoped_time_keys_are_unique_and_indexed():
    with closing(sqlite3.connect(":memory:")) as db:
        c.initialize(db)
        for table, expected in (
            ("tomato_crops", {("plant", "registered")}),
            ("tomato_climate", {("profile", "at")}),
            ("tomato_weights", {("profile", "reviewed"), ("profile", "started")}),
        ):
            keys = {
                tuple(row[2] for row in db.execute("SELECT * FROM pragma_index_info(?)", (idx,)))
                for (idx,) in db.execute(
                    'SELECT name FROM pragma_index_list(?) WHERE "unique"=1', (table,)
                )
            }
            assert expected <= keys


def test_missing_weather_cannot_supply_an_interval():
    weather = c.Weather([], [], [], [])
    with pytest.raises(ValueError, match="Missing"):
        weather.exposure(ORIGIN, ORIGIN + MINUTE, ORIGIN + MINUTE)


def test_half_open_segments_exclude_delayed_receipts_on_both_sides_of_start():
    # Clock order only. The two internal positions with late receipts are invisible.
    times = [ORIGIN + i * MINUTE for i in range(6)]
    end = times[-1]
    receipts = [ORIGIN, end + TICK, end + TICK, times[3], times[4], times[5]]
    clock = c.Weather(times, receipts, [], [])
    assert list(clock._segments(times[1], end, end)) == [(0, 0.5), (3, 0.25), (4, 0.25)]
    assert list(clock._segments(times[1], end, end + TICK)) == [
        (1, 0.25),
        (2, 0.25),
        (3, 0.25),
        (4, 0.25),
    ]


def test_late_receipt_cannot_bridge_a_gap():
    end = ORIGIN + c.MAX_AGE
    clock = c.Weather([ORIGIN, end], [ORIGIN, end + 2 * TICK], [], [])
    assert list(clock._segments(ORIGIN, end, end)) == [(0, 1)]
    with pytest.raises(ValueError, match="Incomplete"):
        list(clock._segments(ORIGIN, end + TICK, end + TICK))
    with pytest.raises(ValueError, match="stale"):
        clock.index(end + TICK, end + TICK)


@pytest.mark.parametrize("length", [-TICK, timedelta(), TICK])
def test_incomplete_or_nonpositive_exposure_rejected(length):
    with pytest.raises(ValueError, match="positive"):
        c.Weather([], [], [], []).exposure(ORIGIN, ORIGIN + length, ORIGIN)


def test_overlap_includes_alignment_on_both_sides():
    windows = [(ORIGIN, ORIGIN + MINUTE), (ORIGIN + 3 * MINUTE, ORIGIN + 4 * MINUTE)]
    assert not c._overlaps([], ORIGIN, ORIGIN)
    for start, end in windows:
        for point in (start - c.ALIGNMENT, start, end, end + c.ALIGNMENT):
            assert c._overlaps(windows, point, point)
        for point in (start - c.ALIGNMENT - TICK, end + c.ALIGNMENT + TICK):
            assert not c._overlaps(windows, point, point)
    assert c._overlaps(windows, ORIGIN - MINUTE, ORIGIN + 5 * MINUTE)
    assert not c._overlaps(windows, ORIGIN + 2 * MINUTE, ORIGIN + 2 * MINUTE + TICK)
    with pytest.raises(ValueError):
        c._overlaps(windows, ORIGIN, ORIGIN - TICK)
    with pytest.raises(ValueError):
        c._overlaps([], datetime.min, datetime.min)


def test_weight_intervals_respect_clock_and_late_receipt_limits():
    for sign in (-1, 1):
        end = ORIGIN + 30 * MINUTE + sign * c.ALIGNMENT
        earliest = end + evidence.PROBE_LIMIT + c.ALIGNMENT
        c._check_interval(ORIGIN, end, earliest)
        with pytest.raises(ValueError):
            c._check_interval(ORIGIN, end, earliest - TICK)
        with pytest.raises(ValueError):
            c._check_interval(ORIGIN, end + sign * TICK, earliest + MINUTE)


def test_new_reference_cannot_reuse_fit_data():
    c._check_fit(ORIGIN, None)
    c._check_fit(ORIGIN + c.ALIGNMENT + TICK, ORIGIN)
    for delta in (-TICK, timedelta(), c.ALIGNMENT):
        with pytest.raises(ValueError):
            c._check_fit(ORIGIN + delta, ORIGIN)


def test_mass_conservation_and_rate_units():
    assert c._loss_rate(1, 1, 0, 1, 1) == 0
    assert c._loss_rate(1, 0, 1, 1, 1) == 0
    assert c._loss_rate(1, 0, 0, 0.5, 2) == 2


@pytest.mark.parametrize(
    "args", [(0, 1, 0, 1, 1), (1, 1, 1, 1, 1), (1, 0, 0, 0, 1), (1, 0, 0, 0.5, 1)]
)
def test_impossible_dry_losses_are_rejected(args):
    with pytest.raises(ValueError):
        c._loss_rate(*args)


def test_report_needs_independent_evidence():
    empty = c.reference_report([], 1)
    assert empty["count"] == 0 and not empty["passed"]
    assert empty["mae_ml"] is empty["bias_ml"] is empty["worst_ml"] is None
    for invalid in (nan, inf, False, None):
        with pytest.raises(ValueError):
            c.reference_report([invalid], 1)
    with pytest.raises(ValueError):
        c.reference_report([], 0)


def test_report_uses_signed_bias_and_never_drops_outliers():
    # The symmetric unit basis has zero signed mean and nonzero absolute error.
    errors = [-1, 0, 1]
    assert not c.reference_report(errors[:-1], 1)["passed"]
    report = c.reference_report(errors, 1)
    assert report["bias_ml"] == 0 and report["mae_ml"] == pytest.approx(2 / 3)
    assert report["worst_ml"] == 1 and report["passed"]
    assert not c.reference_report(errors, 0.5)["passed"]
