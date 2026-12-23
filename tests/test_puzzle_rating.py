"""Glicko-2 math + puzzle state persistence.

The math is checked against the published worked example in Glickman's "Example of the Glicko-2
system" (rating 1500 / RD 200 / vol 0.06, tau 0.5, vs three opponents), whose answer is
r' ~= 1464.06, RD' ~= 151.52, vol' ~= 0.05999. No network, no engine.
"""
from __future__ import annotations

import io
import json
from copy import deepcopy
from pathlib import Path

import pytest

from server.core import puzzle_rating as pr


def test_glicko2_matches_published_worked_example():
    rating, rd, vol = pr.glicko2_update(
        1500.0, 200.0, 0.06,
        [(1400.0, 30.0, 1.0), (1550.0, 100.0, 0.0), (1700.0, 300.0, 0.0)],
        tau=0.5,
    )
    assert abs(rating - 1464.06) < 0.1, rating
    assert abs(rd - 151.52) < 0.1, rd
    assert abs(vol - 0.05999) < 0.0005, vol


def test_solving_a_harder_puzzle_raises_rating_failing_lowers_it():
    up_r, _, _ = pr.glicko2_update(1500.0, 200.0, 0.06, [(1600.0, 50.0, 1.0)])
    down_r, _, _ = pr.glicko2_update(1500.0, 200.0, 0.06, [(1600.0, 50.0, 0.0)])
    assert up_r > 1500.0 > down_r


def test_empty_period_only_inflates_rd():
    r, rd, vol = pr.glicko2_update(1500.0, 80.0, 0.06, [])
    assert r == 1500.0 and vol == 0.06
    assert rd >= 80.0  # RD grows toward the default when you don't play


def test_state_roundtrip_and_seed_is_stable(tmp_path):
    s1 = pr.load_state(data_dir=str(tmp_path))
    seed = s1["user_seed"]
    assert seed  # generated + persisted on first load
    s2 = pr.load_state(data_dir=str(tmp_path))
    assert s2["user_seed"] == seed  # stable across loads


def test_save_state_writes_the_bytes_of_json_dump(tmp_path):
    state = {
        "rating": 1500.1234567890123, "rd": 0.1 + 0.2, "vol": 5.999e-05, "large": 1e22, "user_seed": 2_000_000_000,
        "by_theme": {"Zoë ♞": {"seen": 1, "solved": None}}, "nested": [[1, 2.5, [True, "é"]], [[], {}]],
    }
    pr.save_state(state, str(tmp_path))
    expected = io.StringIO()
    json.dump(state, expected)
    assert Path(pr._state_path(str(tmp_path))).read_bytes() == expected.getvalue().encode("utf-8")


def test_a_puzzle_that_is_served_again_moves_to_the_end_of_the_seen_ones():
    state = pr._default_state()
    for puzzle_id in ("a", "b", "c", "", "a", "c", "c"):
        pr.mark_seen(state, puzzle_id)
    assert state["seen_ids"] == ["b", "a", "c"]


def test_record_result_rd_gate(tmp_path):
    # A puzzle with high RD (>= PUZZLE_MAX_RD) plays UNRATED: rating must not move.
    state = pr.load_state(data_dir=str(tmp_path))
    before = state["rating"]
    out = pr.record_result(
        state, puzzle_id="x", puzzle_rating=1500, puzzle_rd=300, themes=["fork"],
        score=1.0, rated=False,
    )
    assert out["rated"] is False
    assert state["rating"] == before  # unrated -> unchanged
    assert state["streak"] == 1  # streak + by_theme still update
    assert state["by_theme"]["fork"] == {"seen": 1, "solved": 1}

    # A well-established puzzle (rated) does move the rating.
    out2 = pr.record_result(
        state, puzzle_id="y", puzzle_rating=1600, puzzle_rd=40, themes=["pin"],
        score=1.0, rated=True,
    )
    assert out2["rated"] is True
    assert state["rating"] != before
    assert state["streak"] == 2


def test_failure_resets_streak(tmp_path):
    state = pr.load_state(data_dir=str(tmp_path))
    pr.record_result(state, puzzle_id="a", puzzle_rating=1200, puzzle_rd=40, themes=[], score=1.0, rated=True)
    pr.record_result(state, puzzle_id="b", puzzle_rating=1200, puzzle_rd=40, themes=[], score=1.0, rated=True)
    assert state["streak"] == 2 and state["best_streak"] == 2
    pr.record_result(state, puzzle_id="c", puzzle_rating=1200, puzzle_rd=40, themes=[], score=0.0, rated=True)
    assert state["streak"] == 0
    assert state["best_streak"] == 2  # best is remembered


def test_daily_streak_counts_once_per_day_and_extends_on_consecutive_days(streak_clock):
    state = pr._default_state()
    streak_clock("2026-12-12T23:00")
    pr.touch_daily_streak(state)
    assert state["last_active_date"] == "2026-12-12"
    assert state["daily_streak"] == 1 and state["best_daily_streak"] == 1

    before = deepcopy(state)
    pr.touch_daily_streak(state)
    assert state["daily_streak"] == 1
    assert state == before

    for day in (13, 14, 15):
        streak_clock(f"2026-12-{day}T23:00")
        pr.touch_daily_streak(state)
    assert state["daily_streak"] == 4 and state["last_active_date"] == "2026-12-15"
    before = deepcopy(state)
    streak_clock("2026-12-16T02:59")
    pr.touch_daily_streak(state)
    assert state == before

    streak_clock("2026-12-16T03:00")
    pr.touch_daily_streak(state)
    assert state["last_active_date"] == "2026-12-16"
    assert state["daily_streak"] == 5 and state["best_daily_streak"] == 5
    before = deepcopy(state)
    for at in ("08:59", "09:00"):
        streak_clock(f"2026-12-16T{at}")
        pr.touch_daily_streak(state)
        assert state == before

    streak_clock("2026-12-18T03:00")
    pr.touch_daily_streak(state)
    assert state["daily_streak"] == 1 and state["best_daily_streak"] == 5
    assert state["last_active_date"] == "2026-12-18"


@pytest.mark.parametrize("last, expected, two_days_later", [
    ("2026-12-16", 4, 0), ("2026-12-15", 4, 0), ("2026-12-17", 4, 4),
    ("2026-12-14", 0, 0), ("", 0, 0), ("garbage", 0, 0),
])
def test_effective_daily_streak_never_changes_state(streak_clock, last, expected, two_days_later):
    streak_clock("2026-12-17T02:59")
    state = pr._default_state()
    state.update(last_active_date=last, daily_streak=4, best_daily_streak=9)
    before = deepcopy(state)
    assert pr.effective_daily_streak(state) == expected
    assert state == before
    assert pr.effective_daily_streak(state, today="2026-12-18") == two_days_later
    assert state == before


@pytest.mark.parametrize("last, shown, touched", [
    ("2026-12-15", 4, 5), ("2026-12-14", 0, 1),
    ("2026-12-17", 4, 1), ("", 0, 1), ("garbage", 0, 1),
])
def test_daily_streak_carries_stored_dates_forward(streak_clock, last, shown, touched):
    streak_clock("2026-12-16T16:00")
    state = pr._default_state()
    state.update(last_active_date=last, daily_streak=4, best_daily_streak=9)
    assert pr.effective_daily_streak(state) == shown
    pr.touch_daily_streak(state)
    assert state["daily_streak"] == touched and state["best_daily_streak"] == 9
    assert state["last_active_date"] == "2026-12-16"


@pytest.mark.parametrize("theme", [None, "defensiveMove"])
@pytest.mark.parametrize("rated", [True, False])
@pytest.mark.parametrize("score", [0.0, 1.0])
def test_record_result_advances_daily_streak(tmp_path, streak_clock, theme, rated, score):
    state = pr.load_state(data_dir=str(tmp_path))
    assert state["daily_streak"] == 0
    for pid, at, day, count in [
        ("a", "02:59", "2026-12-15", 1),
        ("b", "03:00", "2026-12-16", 2),
        ("c", "09:00", "2026-12-16", 2),
    ]:
        streak_clock(f"2026-12-16T{at}")
        pr.record_result(state, puzzle_id=pid, puzzle_rating=1200, puzzle_rd=40, themes=[],
                         score=score, rated=rated, theme=theme)
        assert state["daily_streak"] == state["best_daily_streak"] == count
        assert state["last_active_date"] == day
