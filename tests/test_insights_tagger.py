"""Mistake tagger (server.insights.tagger): primary-tag precedence, sub-types and the thrown-win flag,
pinned on hand-built FEN positions with fixed best and reply lines. No engine, no network."""
from __future__ import annotations

import chess
import pytest

from server.core import history
from server.insights.tagger import (
    DELAYED_OPPONENT_MOVES,
    HUNG_OPPONENT_MOVES,
    SIMPLE_CAPTURE,
    TACTIC_CONDITIONS,
    FlaggedMove,
    Tag,
    allows_fork,
    condition_count,
    conditions_on,
    guard_jobs,
    hangs_material,
    legal_prefix,
    line_ups,
    loose_attacked_pieces,
    mate_duty,
    open_king,
    overloaded_strict,
    play,
    tag_move,
    thrown_win,
)

MISTAKE = 12.5


def _flagged(
    fen,
    move,
    best=(),
    reply=(),
    reply_mate=None,
    best_mate=None,
    win_before=60.0,
    win_after=40.0,
    recapture_square=None,
):
    return FlaggedMove(
        fen_before=fen,
        move_uci=move,
        best_line=tuple(best),
        reply_line=tuple(reply),
        reply_mate=reply_mate,
        best_mate=best_mate,
        win_before=win_before,
        win_after=win_after,
        mistake_threshold=MISTAKE,
        move_number=chess.Board(fen).fullmove_number,
        recapture_square=recapture_square,
    )


def _hangs(fen, move, best, reply, opponent_moves):
    board = chess.Board(fen)
    played = chess.Move.from_uci(move)
    after = play(board, [played])
    return hangs_material(
        board,
        after,
        legal_prefix(board, best),
        played,
        legal_prefix(after, reply),
        board.turn,
        opponent_moves,
    )


BACK_RANK = "4r1k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1"
KING_OFF_BACK_RANK = "R2R2k1/6p1/6p1/8/8/8/8/6K1 b - - 0 1"
SCHOLAR = "r1bqkbnr/pppp1ppp/2n5/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR b KQkq - 3 3"
KNIGHT_FORK_DEFENDER = "r3k3/pp4pp/8/1N6/8/8/6PP/6K1 b - - 0 1"
KNIGHT_FORK_ATTACKER = "r3k3/pp4pp/8/1N6/8/8/6PP/6K1 w - - 0 1"
RECAPTURE_FORK = "6k1/8/2B1p3/3n4/2N1N3/8/8/6K1 w - - 0 1"
HANGING_KNIGHT = "6k1/pp6/7p/8/8/5N2/PP6/6K1 w - - 0 1"
HANGING_KNIGHT_NEXT_TO_LOOSE_ROOK = "6k1/pp6/7p/4r3/8/5N2/PP6/6K1 w - - 0 1"
EVEN_TRADE = "6k1/1p6/2n5/1B6/8/8/P7/6K1 w - - 0 1"
TRAPPED_KNIGHT = "N7/1k4pp/8/8/8/8/6PP/6K1 w - - 0 1"
PIN = "4k3/6pp/2n5/8/8/8/6PP/5BK1 w - - 0 1"
DISCOVERY = "k7/pp2q3/8/8/4N3/8/6PP/4R1K1 w - - 0 1"
BACK_RANK_ATTACK = "6k1/5ppp/8/8/8/8/6PP/3R2K1 w - - 0 1"
LOOSE_KNIGHT = "6k1/5ppp/8/3n4/8/8/6PP/3Q2K1 w - - 0 1"
LUFT_CHECK = "6k1/5pp1/8/8/8/8/6PP/3R2K1 w - - 0 1"
DEFENDED_KNIGHT = "6k1/pp6/8/3p4/4n3/2N5/PP6/6K1 w - - 0 1"
RECAPTURE_THAT_FORKS = "8/ppr1k3/8/3b4/8/2N5/PP6/6K1 w - - 0 1"
SLOW_PAWN_TRAP = "5bk1/pp4p1/8/8/8/2N5/PP4P1/6K1 w - - 0 1"
QUEEN_CHECKS = "3q2k1/ppp3pp/8/8/8/7P/PPP3P1/6K1 w - - 0 1"
QUEEN_REACHES_H4 = "3q2k1/p4ppp/8/8/8/5N2/P4PPP/6K1 w - - 0 1"
KING_AND_PAWN = "8/8/3k4/8/3KP3/8/8/8 w - - 0 1"
OPEN_GAME = "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
MIDDLEGAME = "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 20"

PAWN_TRAP_LINE = ["b7b5", "g1f2", "b5b4", "f2e3", "b4c3", "b2c3"]
TWO_CHECKS_LINE = ["d8d4", "g1h2", "d4f4", "h2g2", "f4f3", "g2g1"]
QUIET_DEVELOPMENT = ["g8f6", "b1c3", "f8c5", "g1f3", "b8c6", "f1c4"]


# --- every synthetic position and line below is legal in full ------------------------------------

@pytest.mark.parametrize(
    "fen, ucis",
    [
        (BACK_RANK, ["d1d2", "e8e1"]),
        (KING_OFF_BACK_RANK, ["g8h7", "d8h8"]),
        (SCHOLAR, ["g8f6", "h5f7"]),
        (KNIGHT_FORK_DEFENDER, ["h7h6", "b5c7", "e8d7", "c7a8", "d7c8", "g1f2", "c8b8"]),
        (RECAPTURE_FORK, ["c6d5", "e6d5", "e4f6", "g8h8", "c4e3"]),
        (HANGING_KNIGHT, ["f3g5", "h6g5", "a2a3", "g8g7", "b2b3", "g7g6", "a3a4"]),
        (HANGING_KNIGHT_NEXT_TO_LOOSE_ROOK, ["f3e5", "g8g7", "e5d7", "g7g6", "g1g2"]),
        (EVEN_TRADE, ["b5c6", "b7c6", "a2a3", "g8f7"]),
        (TRAPPED_KNIGHT, ["h2h3", "b7a8", "g2g4", "a8b7"]),
        (PIN, ["f1b5"]),
        (DISCOVERY, ["e4c5"]),
        (BACK_RANK_ATTACK, ["d1d8"]),
        (LOOSE_KNIGHT, ["d1d5"]),
        (LUFT_CHECK, ["d1d8"]),
        (DEFENDED_KNIGHT, ["a2a3", "g8f7", "g1h1", "f7e6", "h1g1"]),
        (DEFENDED_KNIGHT, ["c3e4", "d5e4", "g1f2", "g8f7"]),
        (RECAPTURE_THAT_FORKS, ["a2a3", "d5c4", "b2b3", "c4d5", "g1f2"]),
        (SLOW_PAWN_TRAP, ["g2g3"] + PAWN_TRAP_LINE),
        (SLOW_PAWN_TRAP, ["c3d5", "g8f7", "g1f2", "f7e6", "d5f4", "e6e5", "f2e3"]),
        (SLOW_PAWN_TRAP, ["a2a3"] + PAWN_TRAP_LINE[:5]),
        (QUEEN_CHECKS, ["g2g4"] + TWO_CHECKS_LINE),
        (QUEEN_CHECKS, ["c2c3", "d8d6", "g1h1", "d6e6", "h1g1", "e6e1"]),
        (QUEEN_CHECKS, ["a2a3", "d8d4", "g1h2", "d4f4", "h2g1", "f4c1"]),
        (QUEEN_REACHES_H4, ["f3e5", "d8h4", "e5f3", "h4h5", "a2a3", "h5g6", "g1h1"]),
        (QUEEN_REACHES_H4, ["a2a3", "d8d5", "g1h1", "d5f5", "h1g1", "f5f6"]),
        (KING_AND_PAWN, ["d4c4", "d6e5", "c4d3", "e5f4", "d3e2", "f4e4", "e2f2"]),
        (KING_AND_PAWN, ["d4e3", "d6e5", "e3f3", "e5d4", "f3f4", "d4d3"]),
        (OPEN_GAME, ["a2a3"] + QUIET_DEVELOPMENT),
        (MIDDLEGAME, ["a2a3"] + QUIET_DEVELOPMENT),
    ],
)
def test_every_synthetic_line_replays_in_full(fen, ucis):
    assert len(legal_prefix(chess.Board(fen), ucis)) == len(ucis)


# --- allowed mate --------------------------------------------------------------------------------

def test_rook_mate_on_our_back_rank_gets_back_rank_sub_tag():
    move = _flagged(BACK_RANK, "d1d2", best=["h2h3"], reply=["e8e1"], reply_mate=1, win_after=0.0)
    assert tag_move(move) == Tag("allowed_mate", "back_rank", False)


def test_rook_mate_on_the_back_rank_square_with_our_king_off_it_has_no_sub_tag():
    move = _flagged(KING_OFF_BACK_RANK, "g8h7", best=["g8f7"], reply=["d8h8"], reply_mate=1, win_after=0.0)
    assert tag_move(move) == Tag("allowed_mate", None, False)


def test_queen_mate_off_the_back_rank_has_no_sub_tag():
    move = _flagged(SCHOLAR, "g8f6", best=["d8e7"], reply=["h5f7"], reply_mate=1, win_after=0.0)
    assert tag_move(move) == Tag("allowed_mate", None, False)


def test_engine_mate_score_counts_even_when_the_cached_line_stops_early():
    move = _flagged(KNIGHT_FORK_DEFENDER, "h7h6", reply=["b5c7", "e8d7"], reply_mate=4)
    assert tag_move(move) == Tag("allowed_mate", None, False)


def test_mate_for_us_after_our_move_is_not_allowed_mate():
    move = _flagged(KNIGHT_FORK_DEFENDER, "h7h6", reply=["g1f1", "a8c8"], reply_mate=-3, win_after=55.0)
    assert tag_move(move).primary != "allowed_mate"


# --- allowed fork --------------------------------------------------------------------------------

FORK_LINE = ["b5c7", "e8d7", "c7a8", "d7c8", "g1f2", "c8b8"]
FORK_SAFE_BEST = ["e8d7", "g1f2", "d7c6", "b5c3", "a8e8", "f2f3"]


def test_knight_fork_that_wins_the_rook_is_allowed_fork():
    move = _flagged(KNIGHT_FORK_DEFENDER, "h7h6", best=FORK_SAFE_BEST, reply=FORK_LINE)
    assert tag_move(move) == Tag("allowed_fork", None, False)


def test_allowed_fork_outranks_hung_piece_on_the_same_move():
    board = chess.Board(KNIGHT_FORK_DEFENDER)
    after = play(board, [chess.Move.from_uci("h7h6")])
    assert _hangs(KNIGHT_FORK_DEFENDER, "h7h6", FORK_SAFE_BEST, FORK_LINE, HUNG_OPPONENT_MOVES)
    assert allows_fork(after, legal_prefix(after, FORK_LINE), chess.BLACK)


def test_fork_that_wins_nothing_in_the_line_is_not_allowed_fork():
    move = _flagged(
        KNIGHT_FORK_DEFENDER,
        "h7h6",
        best=FORK_SAFE_BEST,
        reply=["b5c7", "e8d7", "c7b5", "d7c6", "b5c3", "a8e8"],
        win_before=50.0,
        win_after=44.0,
    )
    assert tag_move(move).primary != "allowed_fork"


def test_recapture_that_forks_but_wins_nothing_more_is_not_allowed_fork():
    after = play(chess.Board(RECAPTURE_FORK), [chess.Move.from_uci("c6d5")])
    assert history._is_fork(after, chess.Move.from_uci("e6d5"))
    move = _flagged(
        RECAPTURE_FORK,
        "c6d5",
        best=["g1f2", "g8f7"],
        reply=["e6d5", "e4f6", "g8h8", "c4e3"],
        win_before=50.0,
        win_after=44.0,
    )
    assert tag_move(move).primary != "allowed_fork"


# --- hung piece ----------------------------------------------------------------------------------

def test_knight_left_en_prise_to_a_pawn_is_hung_piece():
    move = _flagged(
        HANGING_KNIGHT,
        "f3g5",
        best=["a2a3", "g8g7", "b2b3", "g7g6", "g1g2"],
        reply=["h6g5", "a2a3", "g8g7", "b2b3", "g7g6", "a3a4"],
    )
    assert tag_move(move) == Tag("hung_piece", None, False)


def test_hung_piece_outranks_a_missed_tactic():
    move = _flagged(
        HANGING_KNIGHT_NEXT_TO_LOOSE_ROOK,
        "f3g5",
        best=["f3e5", "g8g7", "e5d7", "g7g6", "g1g2"],
        reply=["h6g5", "a2a3", "g8g7", "b2b3", "g7g6", "a3a4"],
        win_before=70.0,
        win_after=30.0,
    )
    assert tag_move(move).primary == "hung_piece"


def test_even_trade_is_not_lost_material():
    move = _flagged(
        EVEN_TRADE,
        "b5c6",
        best=["a2a3", "g8f7", "g1f2"],
        reply=["b7c6", "a2a3", "g8f7", "g1f2", "f7e6", "f2e3"],
        win_before=50.0,
        win_after=44.0,
    )
    assert tag_move(move).primary not in ("hung_piece", "delayed_material")


def test_piece_lost_in_the_best_line_too_is_not_lost_material():
    move = _flagged(
        TRAPPED_KNIGHT,
        "h2h3",
        best=["a8c7", "b7c7", "g2g4", "c7d6", "g1g2"],
        reply=["b7a8", "g2g4", "a8b7", "g1g2", "b7c6", "g2g3"],
        win_before=40.0,
        win_after=34.0,
    )
    assert tag_move(move).primary not in ("hung_piece", "delayed_material")


# --- delayed material ----------------------------------------------------------------------------

DELAYED_SAFE_BEST = ["c3d5", "g8f7", "g1f2", "f7e6", "d5f4", "e6e5", "f2e3"]


def test_piece_won_on_the_third_opponent_move_is_delayed_material():
    move = _flagged(SLOW_PAWN_TRAP, "g2g3", best=DELAYED_SAFE_BEST, reply=PAWN_TRAP_LINE)
    assert not _hangs(SLOW_PAWN_TRAP, "g2g3", DELAYED_SAFE_BEST, PAWN_TRAP_LINE, HUNG_OPPONENT_MOVES)
    assert _hangs(SLOW_PAWN_TRAP, "g2g3", DELAYED_SAFE_BEST, PAWN_TRAP_LINE, DELAYED_OPPONENT_MOVES)
    assert tag_move(move) == Tag("delayed_material", None, False)


def test_same_loss_in_the_best_line_is_not_delayed_material():
    move = _flagged(SLOW_PAWN_TRAP, "g2g3", best=["a2a3"] + PAWN_TRAP_LINE[:5], reply=PAWN_TRAP_LINE)
    assert tag_move(move).primary != "delayed_material"


# --- king safety ---------------------------------------------------------------------------------

QUIET_BEST = ["c2c3", "d8d6", "g1h1", "d6e6", "h1g1", "e6e1"]


def test_two_checks_within_three_plies_that_the_best_line_avoids():
    move = _flagged(
        QUEEN_CHECKS, "g2g4", best=QUIET_BEST, reply=TWO_CHECKS_LINE, win_before=30.0, win_after=10.0
    )
    assert tag_move(move) == Tag("king_safety", None, False)


def test_more_attacked_squares_next_to_our_king_that_the_best_line_avoids():
    move = _flagged(
        QUEEN_REACHES_H4,
        "f3e5",
        best=["a2a3", "d8d5", "g1h1", "d5f5", "h1g1", "f5f6"],
        reply=["d8h4", "e5f3", "h4h5", "a2a3", "h5g6", "g1h1"],
        win_before=50.0,
        win_after=42.0,
    )
    assert tag_move(move) == Tag("king_safety", None, False)


def test_checks_that_the_best_line_also_allows_are_not_king_safety():
    move = _flagged(
        QUEEN_CHECKS,
        "g2g4",
        best=["a2a3", "d8d4", "g1h2", "d4f4", "h2g1", "f4c1"],
        reply=TWO_CHECKS_LINE,
        win_before=30.0,
        win_after=10.0,
    )
    assert tag_move(move).primary != "king_safety"


# --- phase buckets -------------------------------------------------------------------------------

def test_quiet_endgame_mistake_is_endgame_technique():
    move = _flagged(
        KING_AND_PAWN,
        "d4c4",
        best=["d4e3", "d6e5", "e3f3", "e5d4", "f3f4", "d4d3"],
        reply=["d6e5", "c4d3", "e5f4", "d3e2", "f4e4", "e2f2"],
        win_before=60.0,
        win_after=52.0,
    )
    assert tag_move(move) == Tag("endgame_technique", None, False)


def test_balanced_opening_mistake_is_opening_inaccuracy():
    move = _flagged(
        OPEN_GAME, "a2a3", best=["g1f3"], reply=QUIET_DEVELOPMENT, win_before=52.0, win_after=44.0
    )
    assert tag_move(move) == Tag("opening_inaccuracy", None, False)


def test_lopsided_opening_mistake_is_positional():
    move = _flagged(
        OPEN_GAME, "a2a3", best=["g1f3"], reply=QUIET_DEVELOPMENT, win_before=80.0, win_after=72.0
    )
    assert tag_move(move) == Tag("positional", None, False)


def test_quiet_middlegame_mistake_is_positional():
    move = _flagged(
        MIDDLEGAME, "a2a3", best=["g1f3"], reply=QUIET_DEVELOPMENT, win_before=52.0, win_after=44.0
    )
    assert tag_move(move) == Tag("positional", None, False)


def test_middlegame_move_without_a_reply_line_falls_through_to_other():
    move = _flagged(MIDDLEGAME, "a2a3", best=["g1f3"], reply=(), win_before=52.0, win_after=44.0)
    assert tag_move(move) == Tag("other", None, False)


# --- missed tactic -------------------------------------------------------------------------------

QUIET_REPLY = ["a7a6", "g1h1", "b7b6", "h1g1", "a8b7", "g1h1"]


def test_missed_knight_fork():
    move = _flagged(
        KNIGHT_FORK_ATTACKER,
        "h2h3",
        best=["b5c7", "e8d7", "c7a8"],
        reply=["e8d7", "g1f2", "d7c6", "b5c3", "a8e8", "f2f3"],
    )
    assert tag_move(move) == Tag("missed_tactic", "fork", False)


def test_missed_pin_of_a_knight_to_the_king():
    move = _flagged(PIN, "h2h3", best=["f1b5", "e8d7", "b5c6"], reply=["c6e5", "g1h2", "e8e7", "f1e2"])
    assert tag_move(move) == Tag("missed_tactic", "pin", False)


def test_missed_discovered_attack_on_the_queen():
    move = _flagged(DISCOVERY, "h2h3", best=["e4c5", "e7e1"], reply=QUIET_REPLY)
    assert tag_move(move) == Tag("missed_tactic", "discovery", False)


def test_missed_mate_uses_the_cached_mate_score():
    move = _flagged(
        BACK_RANK_ATTACK,
        "h2h3",
        best=["d1d8"],
        reply=["h7h6", "g1h2"],
        best_mate=1,
        win_before=100.0,
        win_after=60.0,
    )
    assert tag_move(move) == Tag("missed_tactic", "mate", False)


def test_missed_mate_found_in_the_best_line_without_a_mate_score():
    move = _flagged(
        BACK_RANK_ATTACK, "h2h3", best=["d1d8"], reply=["h7h6", "g1h2"], win_before=100.0, win_after=60.0
    )
    assert tag_move(move).sub == "mate"


def test_free_capture_of_an_undefended_piece_is_a_simple_capture():
    move = _flagged(LOOSE_KNIGHT, "h2h3", best=["d1d5", "g8h8"], reply=["d5f4", "g1h2", "f4e6", "d1d7"])
    assert tag_move(move) == Tag("missed_tactic", SIMPLE_CAPTURE, False)


def test_recapture_of_a_defended_piece_is_a_simple_capture():
    move = _flagged(
        DEFENDED_KNIGHT,
        "a2a3",
        best=["c3e4", "d5e4", "g1f2", "g8f7"],
        reply=["g8f7", "g1h1", "f7e6", "h1g1"],
        recapture_square="e4",
    )
    assert tag_move(move) == Tag("missed_tactic", SIMPLE_CAPTURE, False)


def test_capture_of_a_defended_piece_that_is_not_a_recapture_stays_capture():
    move = _flagged(
        DEFENDED_KNIGHT,
        "a2a3",
        best=["c3e4", "d5e4", "g1f2", "g8f7"],
        reply=["g8f7", "g1h1", "f7e6", "h1g1"],
    )
    assert tag_move(move) == Tag("missed_tactic", "capture", False)


def test_recapture_that_forks_counts_as_the_fork():
    move = _flagged(
        RECAPTURE_THAT_FORKS,
        "a2a3",
        best=["c3d5", "e7d6", "d5c7", "d6c7"],
        reply=["d5c4", "b2b3", "c4d5", "g1f2"],
        recapture_square="d5",
    )
    assert tag_move(move) == Tag("missed_tactic", "fork", False)


def test_missed_plain_check_is_sub_type_other():
    move = _flagged(LUFT_CHECK, "h2h3", best=["d1d8", "g8h7"], reply=["g7g6", "g1h2", "g8g7", "d1d7"])
    assert tag_move(move) == Tag("missed_tactic", "other", False)


def test_forcing_best_move_below_the_mistake_threshold_is_not_a_missed_tactic():
    move = _flagged(
        KNIGHT_FORK_ATTACKER,
        "h2h3",
        best=["b5c7", "e8d7", "c7a8"],
        reply=["e8d7", "g1f2", "d7c6", "b5c3", "a8e8", "f2f3"],
        win_before=50.0,
        win_after=40.0,
    )
    assert tag_move(move).primary != "missed_tactic"


def test_quiet_best_move_is_not_a_missed_tactic():
    move = _flagged(KNIGHT_FORK_ATTACKER, "h2h3", best=["g1f2", "e8d7"], reply=["e8d7", "g1f2"])
    assert tag_move(move).primary != "missed_tactic"


# --- precedence ----------------------------------------------------------------------------------

def test_allowed_mate_outranks_allowed_fork():
    move = _flagged(
        KNIGHT_FORK_DEFENDER,
        "h7h6",
        best=FORK_SAFE_BEST,
        reply=FORK_LINE,
        reply_mate=5,
    )
    assert tag_move(move).primary == "allowed_mate"


def test_king_safety_outranks_the_phase_buckets():
    move = _flagged(
        QUEEN_CHECKS, "g2g4", best=QUIET_BEST, reply=TWO_CHECKS_LINE, win_before=30.0, win_after=10.0
    )
    assert history._phase(QUEEN_CHECKS, 1) == "endgame"
    assert tag_move(move).primary == "king_safety"


# --- thrown win ----------------------------------------------------------------------------------

def test_thrown_win_boundaries():
    assert thrown_win(70.0, 50.0)
    assert thrown_win(85.0, 20.0)
    assert not thrown_win(69.9, 20.0)
    assert not thrown_win(90.0, 50.1)


def test_thrown_win_flag_rides_along_with_the_primary_tag():
    move = _flagged(
        BACK_RANK, "d1d2", best=["h2h3"], reply=["e8e1"], reply_mate=1, win_before=75.0, win_after=0.0
    )
    assert tag_move(move) == Tag("allowed_mate", "back_rank", True)


# --- the four "Tactic or not?" chips -------------------------------------------------------------
# Black is the side that would be hit in each position; White is to move.

def _named(finds):
    return [[chess.square_name(square) for square in find] for find in finds]


def _black_side(fen, rule):
    return _named(rule(chess.Board(fen), chess.BLACK))


# Pawns on f7, g7 and h7 shelter the g8 king.
SHELTERED = "6k1/5ppp/8/8/8/8/5PPP/3Q2K1 w - - 0 1"
# Only the h7 pawn is left in front of the g8 king.
THIN = "6k1/7p/8/8/8/8/5PPP/3Q2K1 w - - 0 1"
# The king walked to d6 behind its c5, d5 and e5 pawns.
WALKED = "8/8/3k4/2ppp3/8/8/5PPP/3Q2K1 w - - 0 1"
# The e5 knight has no defender but nothing attacks it; the a8 rook on its home square is attacked by the e4 bishop.
LOOSE = "r5k1/5ppp/8/4n3/4B3/8/5PPP/6K1 w - - 0 1"
# The d7 knight alone guards the b6 bishop and the f6 knight; the b1 and f1 rooks attack both.
TWO_CHARGES = "6k1/3n1p1p/1b3n2/8/8/8/6PP/1R3RK1 w - - 0 1"
# The f3 bishop alone guards the e4 rook and the h5 knight, which the h4 rook attacks, and Rf8# is there anyway.
TWO_CHARGES_AND_A_MATE = "6k1/1Q6/3B4/5R1n/4r2R/5b2/8/6K1 w - - 0 1"
# The d8 rook alone guards the d5 knight, which the b3 bishop attacks, and stops Re8# on the back rank.
MATE_GUARD = "3r2k1/5ppp/8/3n4/8/1B6/5PPP/4R1K1 w - - 0 1"
# The e1 rook eyes the e7 queen and, behind it, the e8 king; the b5 bishop pins the d7 knight.
LINED = "4k3/3nq3/8/1B6/8/8/8/4R1K1 w - - 0 1"
# Two pieces stand between b5 and e8, and the a1 queen is worth more than the d1 rook.
UNLINED = "4k3/3n4/2p5/1B6/8/8/8/Q2r2K1 w - - 0 1"


def test_open_king_needs_their_queen_and_a_thin_or_walked_shelter():
    assert _black_side(SHELTERED, open_king) == []
    assert _black_side(THIN, open_king) == [["g8", "f7", "f6", "g7", "g6"]]
    assert _black_side(THIN.replace("3Q2K1", "3R2K1"), open_king) == []
    assert _black_side(WALKED, open_king) == [["d6"]]


def test_loose_needs_no_defender_and_an_attacker_even_on_its_home_square():
    assert _black_side(LOOSE, loose_attacked_pieces) == [["a8"]]
    assert _black_side(SHELTERED, loose_attacked_pieces) == []


def test_a_sole_guard_of_two_attacked_pieces_is_overloaded():
    assert _black_side(TWO_CHARGES, overloaded_strict) == [["d7", "b6", "f6"]]
    # Nothing attacks b6 or f6 without the b1 and f1 rooks, so guarding them is no burden.
    assert _black_side(TWO_CHARGES.replace("1R3RK1", "6K1"), overloaded_strict) == []


def test_a_mate_on_the_back_rank_counts_as_a_second_duty():
    assert _black_side(MATE_GUARD, overloaded_strict) == [["d8", "d5"]]
    # Without the e1 rook nothing mates on e8, so one charge is not enough.
    assert _black_side(MATE_GUARD.replace("4R1K1", "6K1"), overloaded_strict) == []


def _old_overloaded_strict(board, victim):
    # The rule as it was first written: it asks for the mate in one before it looks at any piece.
    mate_now = history._allowed_mate_in_1(board) is not None
    found = []
    for defender, piece in sorted(board.piece_map().items()):
        if piece.color != victim or piece.piece_type == chess.KING:
            continue
        jobs = guard_jobs(board, victim, defender)
        if not jobs:
            continue
        mate = not mate_now and len(jobs) < 2 and mate_duty(board, victim, defender, set(jobs))
        if len(jobs) + mate >= 2:
            found.append([defender, *jobs])
    return found


@pytest.mark.parametrize(
    ("fen", "mate_in_one", "overloaded"),
    [
        pytest.param(LOOSE, False, [], id="no-job"),
        pytest.param(BACK_RANK_ATTACK, True, [], id="no-job-mate-on-the-board"),
        pytest.param(TWO_CHARGES, False, [["d7", "b6", "f6"]], id="two-jobs"),
        pytest.param(TWO_CHARGES_AND_A_MATE, True, [["f3", "e4", "h5"]], id="two-jobs-mate-on-the-board"),
        pytest.param(MATE_GUARD.replace("4R1K1", "6K1"), False, [], id="one-job"),
        pytest.param(MATE_GUARD, False, [["d8", "d5"]], id="one-job-and-a-mate"),
        # Qf8# is there with or without the c2 queen, which guards the f2 knight.
        pytest.param("7k/7p/8/8/p4Q2/8/2q2n2/6K1 w - - 0 1", True, [], id="one-job-and-a-mate-on-the-board"),
        pytest.param("7k/n2q2pp/p7/5b2/Q7/8/5R2/7K w - - 0 1", False, [["f5", "d7"], ["d7", "f5"]], id="two-pieces"),
        pytest.param("6k1/2Q2pp1/3q4/8/8/3BR1bn/8/4n2K w - - 0 1", False, [["g3", "e1", "d6"], ["d6", "g3"]], id="both-kinds"),
        pytest.param("b1Q1n2k/5R1p/B1q5/5P1N/8/8/8/6K1 w - - 0 1", True, [["c6", "a8", "e8"]], id="both-kinds-mate-on-the-board"),
    ],
)
def test_overloaded_pieces_are_the_same_as_before(fen, mate_in_one, overloaded):
    board = chess.Board(fen)
    assert (history._allowed_mate_in_1(board) is not None) == mate_in_one
    assert _black_side(fen, overloaded_strict) == overloaded
    for victim in chess.COLORS:
        assert overloaded_strict(board, victim) == _old_overloaded_strict(board, victim)


@pytest.mark.parametrize(
    ("fen", "searches"),
    [
        pytest.param(LOOSE, 0, id="no-job"),
        pytest.param(BACK_RANK_ATTACK, 0, id="no-job-mate-on-the-board"),
        pytest.param(TWO_CHARGES_AND_A_MATE, 0, id="two-jobs-mate-on-the-board"),
        pytest.param(MATE_GUARD.replace("4R1K1", "6K1"), 0, id="one-job"),
        pytest.param(MATE_GUARD, 1, id="one-job-and-a-mate"),
    ],
)
def test_the_mate_in_one_is_looked_for_only_when_it_decides(fen, searches, monkeypatch):
    calls = []
    real = history._allowed_mate_in_1
    monkeypatch.setattr(history, "_allowed_mate_in_1", lambda board: calls.append(1) or real(board))
    overloaded_strict(chess.Board(fen), chess.BLACK)
    assert len(calls) == searches


def test_lines_take_one_piece_between_and_a_dearer_target():
    assert _black_side(LINED, line_ups) == [["e1", "e8", "e7"], ["e1", "e7"], ["b5", "e8", "d7"]]
    assert _black_side(UNLINED, line_ups) == []


def test_the_four_conditions_are_counted_when_they_are_on():
    assert list(TACTIC_CONDITIONS) == ["open_king", "loose", "overloaded", "line"]
    assert condition_count(conditions_on(chess.Board(LOOSE), chess.BLACK, TACTIC_CONDITIONS)) == 2
    assert condition_count(conditions_on(chess.Board(THIN), chess.BLACK, TACTIC_CONDITIONS)) == 1
    assert condition_count(conditions_on(chess.Board(SHELTERED), chess.BLACK, TACTIC_CONDITIONS)) == 0
