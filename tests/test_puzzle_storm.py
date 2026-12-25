"""Puzzle storm (timed rush) core logic, on the vendored baseline with a fake clock.

No network, no Stockfish, no wall-time sleeps: every entry point takes an injectable `now`, so the
countdown, combo bonuses, and time penalties are asserted deterministically. State is redirected to a
tmp DATA_DIR. Confirms storm never touches the Glicko rating (it's unrated by design).
"""
from __future__ import annotations

import json

import chess
import pytest

from server import config
from server.core import puzzle_rating
from server.core import puzzle_session
from server.core import puzzle_storm
from server.core import puzzles as puzzles_mod
from test_puzzles import first_of_the_shuffle, rated_pool


@pytest.fixture(autouse=True)
def _tmp_state(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "PUZZLE_STORM_DURATION", 180)
    monkeypatch.setattr(puzzle_storm, "_RUN", None)
    monkeypatch.setattr(puzzle_session, "_CURRENT", None)


def _solve_current(state, *, now):
    """Play the full solution for the puzzle currently in the session; return the final move dict."""
    prog = puzzle_session.get_current()
    moves = puzzles_mod.get_puzzle(prog.id)["moves"]
    last = None
    for i in range(1, len(moves), 2):
        last = puzzle_storm.submit_move(state, moves[i], now=now)
        if last.get("puzzle_done"):
            break
    return last


def test_start_serves_a_puzzle_and_starts_the_clock(streak_clock):
    streak_clock("2026-12-16T02:59")
    state = puzzle_rating.load_state()
    view = puzzle_storm.start(state, now=1000.0)
    assert view["active"] is True and view["ended"] is False
    assert view["score"] == 0 and view["remaining"] == 180
    assert view["puzzle"]["id"] and view["puzzle"]["side_to_move"] in ("white", "black")
    # The shared session now holds the storm puzzle (board parity).
    assert puzzle_session.get_current().id == view["puzzle"]["id"]
    assert state["daily_streak"] == 1 and state["last_active_date"] == "2026-12-15"
    for at in ("03:00", "09:00"):
        streak_clock(f"2026-12-16T{at}")
        puzzle_storm.start(puzzle_rating.load_state(), now=1001.0)
        saved = puzzle_rating.load_state()
        assert saved["daily_streak"] == saved["best_daily_streak"] == 2
        assert saved["last_active_date"] == "2026-12-16"


def test_solving_scores_and_leaves_glicko_untouched():
    state = puzzle_rating.load_state()
    rating_before = state["rating"]
    puzzle_storm.start(state, now=1000.0)
    res = _solve_current(state, now=1001.0)
    assert res["solved"] is True and res["puzzle_done"] is True
    assert res["score"] == 1
    # Storm is unrated: the persisted Glicko rating must be unchanged.
    assert puzzle_rating.load_state()["rating"] == rating_before


def test_a_run_has_no_mix():
    state = {**puzzle_rating.load_state(), "user_seed": 7}
    puzzle_storm.start(state, now=1000.0)
    run, seen = puzzle_storm.get_run(), set()
    for _ in range(12):
        band = puzzles_mod._candidates(run._target_rating(), None)
        served = puzzle_session.get_current().id
        assert served == first_of_the_shuffle(band, run.seed + run.score, seen)
        seen.add(served)
        assert _solve_current(state, now=1000.0)["solved"]
        puzzle_storm.next_puzzle(state, now=1000.0)


def test_wrong_move_breaks_combo_and_costs_time():
    state = puzzle_rating.load_state()
    puzzle_storm.start(state, now=1000.0)
    res = puzzle_storm.submit_move(state, "a1a1", now=1000.0)  # illegal/wrong
    assert res["correct"] is False and res["puzzle_done"] is True
    assert res["combo"] == 0 and res["misses"] == 1
    assert res["remaining"] == pytest.approx(180 - 8.0)  # _WRONG_PENALTY


def test_combo_milestone_grants_time_bonus():
    state = puzzle_rating.load_state()
    puzzle_storm.start(state, now=1000.0)
    last = None
    for _ in range(puzzle_storm._COMBO_BONUS_EVERY):
        last = _solve_current(state, now=1000.0)
        if not last.get("solved"):
            pytest.skip("hit an unsolvable/duplicate baseline pick before the milestone")
        puzzle_storm.next_puzzle(state, now=1000.0)
    assert last["combo"] == puzzle_storm._COMBO_BONUS_EVERY
    assert last["time_bonus"] == puzzle_storm._COMBO_TIME_BONUS
    # The bonus extended the clock past the base duration (no time elapsed in the fake clock).
    assert last["remaining"] > 180


def test_clock_expiry_ends_run_and_persists_highscore():
    state = puzzle_rating.load_state()
    puzzle_storm.start(state, now=1000.0)
    _solve_current(state, now=1000.0)  # score 1
    # Ask for the next puzzle after the clock has run out.
    view = puzzle_storm.next_puzzle(state, now=1000.0 + 999)
    assert view["ended"] is True
    assert view["score"] == 1 and view["new_high"] is True
    assert puzzle_rating.load_state()["storm_high"] == 1


def test_move_after_expiry_finishes_gracefully():
    state = puzzle_rating.load_state()
    puzzle_storm.start(state, now=1000.0)
    res = puzzle_storm.submit_move(state, "e2e4", now=1000.0 + 999)
    assert res["ended"] is True


def test_run_logs_resolved_puzzles_for_review():
    """Each resolved puzzle is recorded (solution-free) so the run can be reviewed after time-up."""
    state = puzzle_rating.load_state()
    view = puzzle_storm.start(state, now=1000.0)
    first_id = view["puzzle"]["id"]
    # A miss, then a solve.
    puzzle_storm.submit_move(state, "a1a1", now=1000.0)
    puzzle_storm.next_puzzle(state, now=1000.0)
    _solve_current(state, now=1000.0)
    log = puzzle_storm.get_run().log
    assert len(log) == 2
    assert log[0]["id"] == first_id and log[0]["solved"] is False and log[0]["your_move"] == "a1a1"
    assert log[1]["solved"] is True
    assert all("moves" not in e and e["fen"] for e in log)  # never carries the solution
    # The final view exposes the log so the game-over card can render it without a second call.
    final = puzzle_storm.next_puzzle(state, now=1000.0 + 999)
    assert final["ended"] is True and len(final["log"]) == 2


@pytest.fixture
def two_solved(monkeypatch):
    """Starts a run that has solved two made-up puzzles and has a third one open. Returns the pool."""
    def play(**bests):
        pool = rated_pool(r1350=20)
        monkeypatch.setattr(puzzles_mod, "_merged_pool", lambda: pool)
        state = {**puzzle_rating.load_state(), **bests}
        puzzle_storm.start(state, now=1000.0)
        for _ in range(2):
            assert _solve_current(state, now=1000.0)["solved"]
            puzzle_storm.next_puzzle(state, now=1000.0)
        return pool

    return play


def _time_over(state, pool):
    return puzzle_storm.next_puzzle(state, now=1180.0)


def _late_move(state, pool):
    return puzzle_storm.submit_move(state, "a1a1", now=1180.0)


def _wrong_move_in_the_last_seconds(state, pool):
    return puzzle_storm.submit_move(state, "a1a1", now=1175.0)


def _no_puzzle_left(state, pool):
    pool.clear()
    return puzzle_storm.next_puzzle(state, now=1060.0)


def _ended_early(state, pool):
    return puzzle_storm.end(state, now=1060.0)


FINISHES = [_time_over, _late_move, _wrong_move_in_the_last_seconds, _no_puzzle_left, _ended_early]


@pytest.mark.parametrize("finish", FINISHES)
@pytest.mark.parametrize("high, combo, new_high", [
    pytest.param(0, 0, True, id="first run"),
    pytest.param(None, None, True, id="damaged bests"),
    pytest.param(1, 1, True, id="new best"),
    pytest.param(1, 9, True, id="new best without a new combo"),
    pytest.param(2, 2, False, id="as good as the best"),
    pytest.param(7, 1, False, id="new combo only"),
])
def test_every_end_tells_the_bests_before_the_run(two_solved, finish, high, combo, new_high):
    pool = two_solved(storm_high=high, storm_best_combo=combo)
    view = finish(puzzle_rating.load_state(), pool)
    assert (view["active"], view["ended"], view["remaining"]) == (False, True, 0.0)
    assert (view["score"], view["best_combo"], view["new_high"]) == (2, 2, new_high)
    assert view["previous_high"] == (high or 0)
    assert view["high"] == max(high or 0, 2)
    saved = puzzle_rating.load_state()
    assert (saved["storm_high"], saved["storm_best_combo"]) == (max(high or 0, 2), max(combo or 0, 2))

    # The end of the same run once more: its own score is not the best before it. An exercise may have one of its puzzles open now.
    puzzle_session.set_current(next(puzzle for puzzle in rated_pool(r1350=20) if puzzle["id"] == view["log"][0]["id"]))
    for ask_again in (puzzle_storm.next_puzzle, puzzle_storm.end):
        again = ask_again(puzzle_rating.load_state(), now=1300.0)
        assert again == {field: view[field] for field in again}
        assert again["log"] == view["log"]
        assert puzzle_rating.load_state() == saved
        assert puzzle_session.get_current() is not None


@pytest.mark.parametrize("finish", FINISHES)
def test_a_finished_run_stays_until_the_next_start(two_solved, finish):
    pool = two_solved()
    view = finish(puzzle_rating.load_state(), pool)
    state = puzzle_storm.state_view(now=1300.0)
    assert (state["active"], state["ended"], state["remaining"], state["score"]) == (False, True, 0.0, 2)
    assert puzzle_storm.get_run().log == view["log"] and [entry["solved"] for entry in view["log"][:2]] == [True, True]
    assert puzzle_storm.submit_move(puzzle_rating.load_state(), "a1a1", now=1300.0) == {"error": "No active storm.", "ended": True}

    pool[:] = rated_pool(r1350=20)
    assert puzzle_storm.start(puzzle_rating.load_state(), now=1400.0)["active"] is True
    assert puzzle_storm.get_run().log == []
    second = puzzle_storm.end(puzzle_rating.load_state(), now=1401.0)
    assert (second["score"], second["previous_high"], second["new_high"]) == (0, 2, False)
    assert (second["high"], second["log"]) == (2, [])


@pytest.mark.parametrize("finish", [_no_puzzle_left, _ended_early])
def test_an_early_end_stops_the_clock(two_solved, finish):
    pool = two_solved()
    view = finish(puzzle_rating.load_state(), pool)
    pool[:] = rated_pool(r1350=20)
    assert puzzle_storm.state_view(now=1060.0)["remaining"] == 0.0
    assert puzzle_storm.next_puzzle(puzzle_rating.load_state(), now=1061.0) == view


def test_a_better_score_that_was_saved_during_the_run_stays(two_solved):
    two_solved(storm_high=1)
    puzzle_rating.save_state({**puzzle_rating.load_state(), "storm_high": 9})
    assert puzzle_storm.end(puzzle_rating.load_state(), now=1060.0)["high"] == 9
    assert puzzle_rating.load_state()["storm_high"] == 9


def test_the_result_has_its_fields_in_this_order(two_solved):
    two_solved()
    assert list(puzzle_storm.end(puzzle_rating.load_state(), now=1060.0)) == [
        "active", "ended", "score", "combo", "best_combo", "misses", "remaining", "high", "new_high",
        "previous_high", "results", "log",
    ]


@pytest.mark.parametrize("left_at", [1060.0, 1300.0], ids=["still running", "time over"])
def test_a_new_start_ends_the_run_before_it_and_keeps_its_bests(two_solved, left_at):
    two_solved(storm_high=1, storm_best_combo=1)
    left = puzzle_storm.get_run()
    first = puzzle_storm.start(puzzle_rating.load_state(), now=left_at)["puzzle"]
    saved = puzzle_rating.load_state()
    assert (left.ended, saved["storm_high"], saved["storm_best_combo"]) == (True, 2, 2)
    run = puzzle_storm.get_run()
    assert run is not left and (run.ended, run.score, run.log) == (False, 0, [])
    assert puzzle_session.get_current().id == first["id"]

    assert _solve_current(puzzle_rating.load_state(), now=left_at)["score"] == 1
    result = puzzle_storm.end(puzzle_rating.load_state(), now=left_at)
    assert (result["score"], result["previous_high"], result["high"], result["new_high"]) == (1, 2, 2, False)


def test_a_new_start_does_not_end_a_finished_run_again(two_solved, monkeypatch):
    two_solved()
    puzzle_storm.end(puzzle_rating.load_state(), now=1060.0)
    puzzle_rating.save_state({**puzzle_rating.load_state(), "storm_high": 0, "storm_best_combo": 0})
    puzzle_storm.start(puzzle_rating.load_state(), now=1100.0)
    saved = puzzle_rating.load_state()
    assert (saved["storm_high"], saved["storm_best_combo"], puzzle_storm.get_run().previous_high) == (0, 0, 0)


def test_ending_no_run_does_nothing():
    state = puzzle_rating.load_state()
    assert puzzle_storm.end(dict(state), now=1000.0) == {"ended": True}
    assert puzzle_storm.get_run() is None
    assert puzzle_rating.load_state() == state


@pytest.mark.parametrize("finish", FINISHES)
def test_a_run_closes_its_own_card(two_solved, finish):
    pool = two_solved()
    finish(puzzle_rating.load_state(), pool)
    assert puzzle_session.get_current() is None


@pytest.mark.parametrize("finish", FINISHES[:1] + FINISHES[3:])
def test_a_run_without_an_open_card_can_end(two_solved, finish):
    pool = two_solved()
    puzzle_session.clear_current()
    assert finish(puzzle_rating.load_state(), pool)["score"] == 2
    assert puzzle_session.get_current() is None


@pytest.mark.parametrize("finish", [_time_over, _ended_early])
def test_a_run_leaves_a_card_alone_that_was_opened_elsewhere(two_solved, finish):
    pool = two_solved()
    card = puzzle_session.set_current({"id": "another", "fen": chess.STARTING_FEN, "moves": ["e2e4", "e7e5"]})
    finish(puzzle_rating.load_state(), pool)
    assert puzzle_session.get_current() is card
    puzzle_storm.next_puzzle(puzzle_rating.load_state(), now=1300.0)
    assert puzzle_session.get_current() is card


def test_the_log_has_the_move_before_each_puzzle_and_no_solution(monkeypatch):
    # The opponent answers in the middle of this puzzle, so another move is the last one when it is over.
    fork = {
        "id": "fork", "fen": "r4k2/8/8/3N4/8/8/8/6K1 b - - 0 1", "moves": ["f8e8", "d5c7", "e8d7", "c7a8"],
        "rating": 1350, "rd": 50, "themes": ["fork", "endgame"],
    }
    monkeypatch.setattr(puzzles_mod, "_merged_pool", lambda: [fork])
    state = puzzle_rating.load_state()
    entry = {
        "id": "fork", "fen": "r3k3/8/8/3N4/8/8/8/6K1 w - - 1 2", "last_move": "f8e8", "side_to_move": "white",
        "themes": ["fork", "endgame"], "rating": 1350,
    }
    served = puzzle_storm.start(state, now=1000.0)["puzzle"]
    assert served == {field: entry[field] for field in ("id", "fen", "side_to_move", "themes", "rating")}
    assert puzzle_storm.submit_move(state, "d5c7", now=1000.0)["opponent_reply_uci"] == "e8d7"
    assert puzzle_storm.get_run().log == []
    puzzle_storm.submit_move(state, "c7b5", now=1000.0)
    [missed] = puzzle_storm.get_run().log
    assert missed == {**entry, "solved": False, "your_move": "c7b5", "ply_index": 3}
    assert not any(move in json.dumps(missed) for move in fork["moves"][1:])

    puzzle_storm.next_puzzle(state, now=1000.0)
    puzzle_storm.submit_move(state, "d5c7", now=1000.0)
    puzzle_storm.submit_move(state, "c7a8", now=1000.0)
    assert puzzle_storm.get_run().log == [missed, {**entry, "solved": True, "your_move": "c7a8", "ply_index": 3}]

    puzzle_storm.start(state, now=1000.0)
    puzzle_storm.submit_move(state, "d5b4", now=1000.0)
    assert puzzle_storm.get_run().log == [{**entry, "solved": False, "your_move": "d5b4", "ply_index": 1}]


def test_a_puzzle_that_cannot_be_read_has_no_last_move(monkeypatch):
    damaged = {"id": "damaged", "fen": chess.STARTING_FEN, "moves": [], "rating": 1350, "rd": 50, "themes": []}
    monkeypatch.setattr(puzzles_mod, "_merged_pool", lambda: [damaged])
    state = puzzle_rating.load_state()
    puzzle_storm.start(state, now=1000.0)
    puzzle_storm.submit_move(state, "e2e4", now=1000.0)
    [entry] = puzzle_storm.get_run().log
    assert (entry["id"], entry["fen"], entry["last_move"]) == ("damaged", chess.STARTING_FEN, None)


def test_summarize_clean_run_needs_no_llm():
    """A miss-free run is recapped with a canned message (no LLM call, so it works offline)."""
    from server import claude_bridge

    out = claude_bridge.summarize_storm_run([
        {"id": "a", "solved": True, "themes": ["fork"]},
        {"id": "b", "solved": True, "themes": ["pin"]},
    ])
    assert "Clean run" in out["answer"] and out["session_id"] is None


def test_summarize_misses_with_no_motif_label_needs_no_llm():
    """Misses whose only themes are phase/outcome tags don't push the LLM to invent a motif."""
    from server import claude_bridge

    out = claude_bridge.summarize_storm_run([
        {"id": "a", "solved": False, "themes": ["opening", "middlegame"]},
        {"id": "b", "solved": True, "themes": ["endgame"]},
    ])
    # No tactical motif survives the filter -> canned process tip, no session (no LLM call).
    assert out["session_id"] is None and "1 of 2" in out["answer"]
