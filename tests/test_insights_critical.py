"""The time test in critical positions (server.insights.critical), which runs only with `build --engine`:
a threat is a null move that hands the opponent >= 200 cp or a new mate, an only move beats the second
best by the game's mistake threshold, and fast (< 10 s) and slow moves are compared inside each with
bootstrap intervals over games. The engine is a fake that records what it was asked."""
from __future__ import annotations

import threading

import chess

from server.core import engine
from server.core.engine import AnalysisResult, EngineLine
from server.insights import critical
from server.insights.critical import fast_vs_slow, is_threat, null_move_fen, only_move_gap
from server.insights.dataset import time_bucket

AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
IN_CHECK = "rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3"


def line(cp=None, mate=None):
    return EngineLine(cp=cp, mate=mate, pv_uci=[])


def row(game, loss, seconds=3.0, miss=False, fen=AFTER_E4, threshold=12.0, clock_pct=80.0):
    return {
        "game_id": game, "loss": loss, "tag": "positional", "sub": None, "thrown_win": False,
        "time_bucket": time_bucket(seconds), "phase": "middlegame", "opening": "other", "color": "white",
        "flagged": miss, "seconds_spent": seconds, "miss": miss, "fen_before": fen, "mistake_threshold": threshold,
        "clock_before_pct": clock_pct,
    }


# --- the rules -----------------------------------------------------------------------------------

def test_a_gain_of_200_cp_or_more_is_a_threat():
    assert is_threat(line(cp=0), line(cp=250))
    assert is_threat(line(cp=100), line(cp=100))


def test_a_gain_below_200_cp_is_not_a_threat():
    assert not is_threat(line(cp=-50), line(cp=180))
    assert not is_threat(line(cp=120), line(cp=79))


def test_a_null_move_handing_the_opponent_a_mate_is_a_threat():
    assert is_threat(line(cp=50), line(mate=3))


def test_a_mate_against_us_already_on_the_board_is_not_a_new_threat():
    assert not is_threat(line(mate=-5), line(mate=2))


def test_our_own_forced_mate_does_not_count_as_their_threat():
    assert not is_threat(line(mate=2), line(cp=300))
    assert not is_threat(line(cp=400), line(mate=-1))


def test_the_null_move_flips_the_side_to_move_and_is_skipped_in_check():
    flipped = chess.Board(null_move_fen(AFTER_E4))
    assert flipped.turn == chess.WHITE
    assert flipped.ep_square is None
    assert null_move_fen(IN_CHECK) is None


def test_the_gap_is_the_win_percent_difference_between_the_two_best_lines():
    gap = only_move_gap([line(cp=300), line(cp=0)])
    assert round(gap) == round(line(cp=300).win_percent - 50.0)
    assert gap >= 12.5


def test_a_single_legal_move_has_no_gap_and_two_mating_lines_have_none_to_speak_of():
    assert only_move_gap([line(cp=10)]) is None
    assert only_move_gap([line(mate=2), line(mate=5)]) == 0.0


def test_the_difference_is_slow_minus_fast_with_counts_per_cell():
    rows = []
    for g in range(6):
        rows.append(row(f"g{g}", 20.0, seconds=3.0, miss=True))
        rows.append(row(f"g{g}", 0.0, seconds=25.0, miss=False))
    result = fast_vs_slow(rows)
    assert result["fast"]["n_moves"] == 6
    assert result["slow"]["n_games"] == 6
    assert result["slow_minus_fast"]["miss_rate_pct"] == -100.0
    assert result["slow_minus_fast"]["mean_loss"] == -20.0
    assert result["slow_minus_fast"]["miss_rate_pct_ci"] == [-100.0, -100.0]


# --- the engine step -----------------------------------------------------------------------------

def _fake_engine(monkeypatch, lines_for):
    # Every search goes through engine.analyse with persist=True, so build --engine fills the shared
    # engine cache; the fake records (fen, depth, multipv, persist) and answers from `lines_for`.
    calls = []
    lock = threading.Lock()

    def analyse(fen, *, depth, multipv=1, persist=False):
        with lock:
            calls.append((fen, depth, multipv, persist))
        return AnalysisResult(fen=fen, depth=depth, lines=lines_for(fen, multipv))

    monkeypatch.setattr(engine, "analyse", analyse)
    return calls


def test_annotate_searches_each_position_once_and_the_null_move_unless_in_check(monkeypatch):
    def lines_for(fen, multipv):
        if chess.Board(fen).turn == chess.WHITE and fen != IN_CHECK:
            return [line(cp=260)]
        return [line(cp=40), line(cp=-200)][:multipv]

    calls = _fake_engine(monkeypatch, lines_for)
    rows = [row("g0", 0.0, fen=AFTER_E4), row("g0", 5.0, fen=AFTER_E4), row("g1", 9.0, fen=IN_CHECK)]
    timing = critical.annotate(rows, 9, lambda message: None)
    assert (timing["positions"], timing["searches"]) == (2, 3)
    assert sorted(calls) == sorted([
        (AFTER_E4, 9, 2, True), (null_move_fen(AFTER_E4), 9, 1, True), (IN_CHECK, 9, 2, True)
    ])
    first, _, checked = rows
    assert (first["threat"], first["threat_gain_cp"], first["in_check"]) == (True, 300, False)
    assert first["only_move_gap"] == round(line(cp=40).win_percent - line(cp=-200).win_percent, 1)
    assert first["only_move"] is True
    assert (checked["threat"], checked["in_check"]) == (None, True)


def test_the_time_test_splits_each_definition_by_clock_and_counts_undefined_moves(monkeypatch):
    rows = []
    for g in range(6):
        rows.append({**row(f"g{g}", 20.0, seconds=3.0, miss=True), "threat": True, "only_move": None})
        rows.append({**row(f"g{g}", 0.0, seconds=25.0, clock_pct=30.0), "threat": False, "only_move": False})
    result = critical.time_test(rows)
    assert list(result) == list(critical.DEFINITIONS)
    assert (result["threat"]["moves"], result["threat"]["undefined_moves"]) == (6, 0)
    assert (result["only_move"]["moves"], result["only_move"]["undefined_moves"]) == (0, 6)
    assert result["non_critical"]["moves"] == 6
    assert list(result["threat"]["cells"]) == list(critical.CLOCK_SPLITS)
    assert result["non_critical"]["cells"]["clock_half_or_less"]["slow"]["n_moves"] == 6
    assert result["non_critical"]["cells"]["clock_over_half"]["slow"]["n_moves"] == 0
