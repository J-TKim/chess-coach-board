"""Move explainer (server.insights.explainer): the words for what each move of a short line does,
pinned on hand-built FEN positions. No engine, no network."""
from __future__ import annotations

import re

import chess
import pytest

from server.insights import explainer
from server.insights.explainer import MAX_PLIES, explain_line, move_tokens
from server.insights.tagger import creates_pin, pin_victims, play

COVER = "6k1/6pp/8/5N2/6n1/8/3r1PPq/3NRK2 w - - 0 1"
SUPPORT = "5rk1/5ppp/8/7Q/8/3B4/8/6K1 b - - 0 1"
GUARDS = "4k2r/8/8/4q1B1/8/8/3N1PPP/5RK1 w k - 0 1"
LONG_DIAGONAL = "6k1/5ppp/8/4q3/8/3Q4/P1PR4/2K5 w - - 0 1"
BACK_RANK = "r5k1/5ppp/8/8/8/8/5PPP/6K1 w - - 0 1"
KNIGHT_ON_F5 = "2r3k1/3b4/8/5N2/8/8/8/7K w - - 0 1"
EXCHANGE_ON_D5 = "4k3/6p1/5n2/3p4/8/2N5/8/4K3 w - - 0 1"
RETAKE_ON_D5 = "4k3/6p1/5n2/3N4/8/8/8/4K3 b - - 0 1"


def _texts(fen, moves, recapture_square=None):
    return [move["text"] for move in explain_line(fen, moves, recapture_square)]


def _text(fen, move, recapture_square=None):
    return _texts(fen, [move], recapture_square)[0]


# --- mate threats --------------------------------------------------------------------------------

def test_covering_the_mating_square():
    # ...Qh1# is threatened; Ng3 covers h1 and the d1 knight still guards f2,
    # so ...Qh1+ is legal but not mate.
    assert _text(COVER, "Ng3") == "Knight g3 (Ng3) · guards h1 (stops Qh1#)"


def test_cutting_the_line_of_the_piece_that_supports_the_mate():
    assert _text(SUPPORT, "f5") == "Pawn f5 (f5) · blocks the d3 bishop's h7 diagonal (stops Qxh7#)"
    assert _texts(SUPPORT, "g6 Qh4") == [
        "Pawn g6 (g6) · attacks the queen + blocks the d3 bishop's h7 diagonal (stops Qxh7#)",
        "Queen h4 (Qh4) · escapes",
    ]


def test_a_pawn_in_the_mating_pieces_own_path_rules_the_move_out():
    assert _text(SUPPORT, "h6") == "Pawn h6 (h6) · blocks the h-file (rules out Qxh7#)"


def test_attack_and_cover_both_the_mating_square_and_the_attacked_bishop():
    assert _text(GUARDS, "Nf3") == "Knight f3 (Nf3) · attacks the queen + guards h2·g5 (stops Qxh2#)"


def test_stopping_the_mate_but_leaving_the_bishop():
    assert _texts(GUARDS, "h3 Qxg5") == [
        "Pawn h3 (h3) · blocks the h8 rook's h-file (stops Qxh2#)",
        "Queen g5 (Qxg5) · captures the bishop + attacks the knight",
    ]
    assert _texts(GUARDS, "g3 Qxg5") == [
        "Pawn g3 (g3) · blocks the h2 diagonal (rules out Qxh2#)",
        "Queen g5 (Qxg5) · captures the bishop + attacks the knight",
    ]


def test_trade_offer_that_also_blocks_the_long_diagonal():
    # ...Qa1 is mate after a null move: b1 cannot be blocked and d1 is covered through the king.
    assert (
        _text(LONG_DIAGONAL, "Qd4")
        == "Queen d4 (Qd4) · offers a queen trade + blocks the a1 diagonal (rules out Qa1#)"
    )
    assert _text(LONG_DIAGONAL, "c3") == "Pawn c3 (c3) · blocks the a1 diagonal (rules out Qa1#)"


def test_rules_out_when_the_threat_move_is_impossible_and_stops_when_it_only_stops_mating():
    assert _text(LONG_DIAGONAL, "Qd4").endswith("(rules out Qa1#)")
    assert _text(COVER, "Ng3").endswith("(stops Qh1#)")


def test_a_mate_stopped_without_cover_or_block_is_named_on_its_own():
    # Kf1 and h3 give the king a square, so ...Ra1+ is no longer mate.
    assert _text(BACK_RANK, "Kf1") == "King f1 (Kf1) · stops Ra1#"
    assert _text(BACK_RANK, "h3") == "Pawn h3 (h3) · stops Ra1#"


def test_capturing_the_mating_piece_puts_the_note_on_the_capture():
    assert (
        _text("r5k1/1B3ppp/8/8/8/8/5PPP/6K1 w - - 0 1", "Bxa8")
        == "Bishop a8 (Bxa8) · captures the rook (rules out Ra1#)"
    )


def test_a_move_that_leaves_a_mate_in_one_claims_nothing_about_it():
    assert _text(BACK_RANK, "Kh1") == "King h1 (Kh1)"


# --- purpose tags --------------------------------------------------------------------------------

def test_castling():
    assert _text("r3k2r/pppppppp/8/8/8/8/PPPPPPPP/R3K2R w KQkq - 0 1", "O-O") == "King g1 (O-O) · castles"


def test_promotion_with_check():
    assert _text("8/P7/8/8/8/8/8/k6K w - - 0 1", "a8=Q+") == "Pawn a8 (a8=Q+) · promotes to a queen + check"


def test_en_passant_captures_a_pawn():
    assert _text("4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 1", "exd6") == "Pawn d6 (exd6) · captures the pawn"


def test_mate_and_check():
    assert _text("6k1/5ppp/8/8/8/8/8/R5K1 w - - 0 1", "Ra8#") == "Rook a8 (Ra8#) · mate"
    assert _text("4k3/8/8/8/8/8/8/R3K3 w Q - 0 1", "Ra8+") == "Rook a8 (Ra8+) · check"


def test_attacks_on_undefended_or_more_valuable_pieces():
    assert _text("4k3/8/8/2n5/8/3P4/8/4K3 w - - 0 1", "d4") == "Pawn d4 (d4) · attacks the knight"


def test_a_double_attack_is_a_fork():
    assert _text("4k3/8/8/2n1b3/8/3P4/8/4K3 w - - 0 1", "d4") == "Pawn d4 (d4) · forks the knight and bishop"


def test_a_new_attacker_counts_even_when_the_piece_was_already_en_prise():
    # The d1 queen already attacks the g4 bishop; f3 adds a cheaper attacker and blocks the bishop's diagonal.
    assert (
        _text("4k3/8/8/8/6b1/8/5P2/3QK3 w - - 0 1", "f3")
        == "Pawn f3 (f3) · attacks the bishop + blocks the d1 diagonal (rules out Bxd1)"
    )


def test_pressure_on_a_defended_piece_of_equal_value_is_aiming():
    assert _text("r6k/1p6/2n5/8/8/8/8/4KB2 w - - 0 1", "Bb5") == "Bishop b5 (Bb5) · aims at the knight"


def test_repeated_names_get_squares_across_all_target_tags():
    assert (
        _text("4k3/8/8/r3r3/8/8/1N6/7K w - - 0 1", "Nc4")
        == "Knight c4 (Nc4) · attacks the a5 rook and e5 rook"
    )
    # One knight is undefended, the other is defended by the g7 pawn.
    assert (
        _text("4k3/6p1/5n2/8/1n6/8/8/3QK3 w - - 0 1", "Qd4")
        == "Queen d4 (Qd4) · attacks the b4 knight + aims at the f6 knight"
    )


def test_fork_with_check_and_the_escape_of_the_attacked_knight():
    # The d7 bishop attacks the undefended f5 knight; Ne7+ forks the king and the c8 rook from a safe square.
    assert _texts(KNIGHT_ON_F5, "Ne7+ Kf7") == [
        "Knight e7 (Ne7+) · check + forks the king and rook + escapes",
        "King f7 (Kf7) · attacks the knight + escapes check",
    ]


def test_escape_only_from_a_real_threat():
    assert _text("4k3/8/3p4/4N3/8/8/8/4K3 w - - 0 1", "Nf3") == "Knight f3 (Nf3) · escapes"
    # Attacked only by an equal knight while the d4 pawn defends it: moving away is not an escape.
    assert _text("4k3/8/2n5/4N3/3P4/8/8/4K3 w - - 0 1", "Nf3") == "Knight f3 (Nf3)"


def test_the_king_leaves_check():
    assert _text("4r1k1/8/8/8/8/8/8/4K3 w - - 0 1", "Kd1") == "King d1 (Kd1) · escapes check"


def test_retaking_on_the_square_of_the_last_capture():
    assert _texts(EXCHANGE_ON_D5, "Nxd5 Nxd5") == [
        "Knight d5 (Nxd5) · captures the pawn + aims at the knight",
        "Knight d5 (Nxd5) · recaptures the knight",
    ]
    assert _text(RETAKE_ON_D5, "Nxd5", recapture_square="d5") == "Knight d5 (Nxd5) · recaptures the knight"
    assert _text(RETAKE_ON_D5, "Nxd5") == "Knight d5 (Nxd5) · captures the knight"


def test_pin_to_the_king_uses_the_tagger_rule():
    board = chess.Board("3rk3/8/2n5/8/8/8/8/4KB2 w - - 0 1")
    move = board.parse_san("Bb5")
    assert pin_victims(play(board, [move]), move.to_square) == [chess.C6]
    assert creates_pin(board, move)
    assert _text(board.fen(), "Bb5") == "Bishop b5 (Bb5) · pins the knight"
    quiet = board.parse_san("Bd3")
    assert (pin_victims(play(board, [quiet]), quiet.to_square), creates_pin(board, quiet)) == ([], False)


def test_trade_offer_needs_the_same_piece_attacking_back_and_our_piece_defended():
    assert _text("4k3/8/8/3q4/8/8/2Q5/3RK3 w - - 0 1", "Qd3") == "Queen d3 (Qd3) · offers a queen trade"
    # Without the d1 rook our queen would be taken for free, so it is only an attack on the undefended queen.
    assert _text("4k3/8/8/3q4/8/8/2Q5/4K3 w - - 0 1", "Qd3") == "Queen d3 (Qd3) · attacks the queen"


def test_interposing_against_a_check():
    assert (
        _text("4k3/8/8/b7/8/8/8/2B1K3 w - - 0 1", "Bd2")
        == "Bishop d2 (Bd2) · offers a bishop trade + blocks the check"
    )


def test_a_discovered_defender_guards_the_attacked_knight():
    # d3 opens the c1 bishop's diagonal to g5, where the queen attacks the undefended knight.
    assert _text("3qk3/8/8/6N1/8/8/3P4/2B1K3 w - - 0 1", "d3") == "Pawn d3 (d3) · guards g5"


# --- lines ---------------------------------------------------------------------------------------

def test_move_numbers_are_skipped_and_strings_are_split():
    assert move_tokens("16.Qd4 Qxd4 17. Rxd4") == ["Qd4", "Qxd4", "Rxd4"]
    assert move_tokens(["15...f5", "Qh4"]) == ["f5", "Qh4"]


def test_each_move_is_explained_in_the_position_it_was_played():
    explained = explain_line(GUARDS, ["1.h3", "Qxg5"])
    assert [(move["color"], move["uci"], move["piece"], move["square"]) for move in explained] == [
        ("white", "h2h3", "pawn", "h3"),
        ("black", "e5g5", "queen", "g5"),
    ]
    assert explained[1]["tags"] == [
        {"tag": "capture", "text": "captures the bishop"},
        {"tag": "attack", "text": "attacks the knight"},
    ]


def test_up_to_six_plies():
    line = "Nf3 Nf6 Ng1 Ng8 Nf3 Nf6"
    assert len(explain_line(chess.STARTING_FEN, line)) == MAX_PLIES
    with pytest.raises(ValueError, match=f"at most {MAX_PLIES} plies"):
        explain_line(chess.STARTING_FEN, line + " Ng1")


def test_uci_is_accepted():
    assert _text(COVER, "f5g3") == "Knight g3 (Ng3) · guards h1 (stops Qh1#)"


def test_bad_input_is_a_value_error():
    with pytest.raises(ValueError, match="'Qxh7' is not a legal move"):
        explain_line(SUPPORT, ["Qxh7"])
    with pytest.raises(ValueError, match="'Ne3' is ambiguous"):
        explain_line(COVER, ["Ne3"])
    with pytest.raises(ValueError, match="bad FEN"):
        explain_line("not a fen", ["e4"])
    with pytest.raises(ValueError, match="no moves"):
        explain_line(SUPPORT, [])
    with pytest.raises(ValueError, match="bad recapture square"):
        explain_line(SUPPORT, ["f5"], "z9")


# --- "They:" / "You:" lines for the quiz cards -----------------------------------------------------

def _sided(fen, moves, player, recapture_square=None):
    return [move["text"] for move in explain_line(fen, moves, recapture_square, player)]


def test_a_line_seen_from_the_player_names_whose_move_it_is_and_takes_or_to():
    # ...Bd8+ checks the a5 king; Bc7 only blocks; ...Bxc7# mates, as the pawns cover a6 and b5.
    fen = "8/1p2b2k/2p5/K3B3/PP6/8/8/8 b - - 0 1"
    assert _sided(fen, "Bd8+ Bc7 Bxc7#", "white") == [
        "They: bishop to d8 (Bd8+) · check",
        "You: bishop to c7 (Bc7) · blocks the check",
        "They: bishop takes the bishop on c7 (Bxc7#) · mate",
    ]
    assert _sided(fen, "Bd8+ Bc7 Bxc7#", "black")[0] == "You: bishop to d8 (Bd8+) · check"


def test_a_reply_to_check_says_how_it_answers_the_check():
    assert _sided("4r1k1/8/8/8/8/8/8/4K3 w - - 0 1", "Kd1", "white") == ["You: king to d1 (Kd1) · king steps out"]
    assert _sided("4k3/8/8/8/8/8/3q4/4K3 w - - 0 1", "Kxd2", "white") == ["You: king takes the queen on d2 (Kxd2) · takes the checker"]
    assert _sided("4k3/8/8/b7/8/8/8/2B1K3 w - - 0 1", "Bd2", "black") == ["They: bishop to d2 (Bd2) · blocks the check"]


def test_a_capture_names_what_it_takes_and_keeps_a_note_and_other_purposes():
    assert _sided(BACK_RANK, "Kh1", "white") == ["You: king to h1 (Kh1)"]
    assert _sided("r5k1/1B3ppp/8/8/8/8/5PPP/6K1 w - - 0 1", "Bxa8", "white") == [
        "You: bishop takes the rook on a8 (Bxa8) · stops Ra1#"]
    assert _sided(EXCHANGE_ON_D5, "Nxd5 Nxd5", "white") == [
        "You: knight takes the pawn on d5 (Nxd5) · aims at the knight", "They: knight takes the knight on d5 (Nxd5)"]


def test_without_a_player_the_words_are_unchanged():
    assert _texts("4r1k1/8/8/8/8/8/8/4K3 w - - 0 1", "Kd1") == ["King d1 (Kd1) · escapes check"]
    assert explain_line(BACK_RANK, "Kh1")[0]["text"] == "King h1 (Kh1)"


CAPTURES = [
    pytest.param("6k1/8/4b3/8/8/8/8/4RK2 w - - 0 1", "Rxe6", "white",
                 ["You: rook takes the bishop on e6 (Rxe6)"], ["Rook e6 (Rxe6) · captures the bishop"], id="plain"),
    pytest.param("4k3/8/8/3n4/4P3/8/8/4K3 w - - 0 1", "exd5", "black",
                 ["They: pawn takes the knight on d5 (exd5)"], ["Pawn d5 (exd5) · captures the knight"], id="pawn"),
    pytest.param("k6K/5n2/8/8/8/8/8/5Q2 w - - 0 1", "Qxf7", "white",
                 ["You: queen takes the knight on f7 (Qxf7) · takes the checker"], ["Queen f7 (Qxf7) · captures the knight"],
                 id="answers-check"),
    pytest.param(EXCHANGE_ON_D5, "Nxd5 Nxd5", "white",
                 ["You: knight takes the pawn on d5 (Nxd5) · aims at the knight", "They: knight takes the knight on d5 (Nxd5)"],
                 ["Knight d5 (Nxd5) · captures the pawn + aims at the knight", "Knight d5 (Nxd5) · recaptures the knight"],
                 id="recapture-in-a-line"),
    pytest.param("4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 1", "exd6", "white",
                 ["You: pawn takes the pawn on d5 en passant (exd6)"], ["Pawn d6 (exd6) · captures the pawn"], id="en-passant"),
    pytest.param("r7/1P6/8/8/8/8/p7/k3K3 w - - 0 1", "bxa8=Q", "white",
                 ["You: pawn takes the rook on a8 and promotes to a queen (bxa8=Q)"],
                 ["Pawn a8 (bxa8=Q) · captures the rook + promotes to a queen"], id="promotion"),
    pytest.param("r3k3/1P6/8/8/8/8/8/4K3 w - - 0 1", "bxa8=Q+", "white",
                 ["You: pawn takes the rook on a8 and promotes to a queen (bxa8=Q+) · check"],
                 ["Pawn a8 (bxa8=Q+) · captures the rook + promotes to a queen + check"], id="promotion-with-check"),
    pytest.param("4k3/8/4b3/8/8/8/8/4RK2 w - - 0 1", "Rxe6+", "white",
                 ["You: rook takes the bishop on e6 (Rxe6+) · check"], ["Rook e6 (Rxe6+) · captures the bishop + check"],
                 id="check"),
    pytest.param("4r1k1/5ppp/8/8/8/8/8/4R1K1 w - - 0 1", "Rxe8#", "white",
                 ["You: rook takes the rook on e8 (Rxe8#) · mate"], ["Rook e8 (Rxe8#) · captures the rook + mate"], id="mate"),
    pytest.param("r3k3/2p5/8/3N4/8/8/8/4K3 w - - 0 1", "Nxc7+", "white",
                 ["You: knight takes the pawn on c7 (Nxc7+) · check + forks the king and rook"],
                 ["Knight c7 (Nxc7+) · captures the pawn + check + forks the king and rook"], id="fork"),
]


@pytest.mark.parametrize(("fen", "moves", "player", "labelled", "unlabelled"), CAPTURES)
def test_a_labelled_capture_names_the_piece_it_takes_and_the_unlabelled_text_stays_as_it_was(fen, moves, player, labelled, unlabelled):
    assert _sided(fen, moves, player) == labelled
    assert _texts(fen, moves) == unlabelled


CHECK_REPLIES = [
    pytest.param("7K/1k3n2/8/8/8/8/8/5Q2 w - - 0 1", "Qxf7+", "white",
                 ["You: queen takes the knight on f7 (Qxf7+) · takes the checker + check"],
                 ["Queen f7 (Qxf7+) · captures the knight + check"], id="takes-the-checker-with-check"),
    pytest.param("3k4/K6r/8/4B3/8/8/8/8 w - - 0 1", "Bc7+", "white",
                 ["You: bishop to c7 (Bc7+) · blocks the check + check"],
                 ["Bishop c7 (Bc7+) · check + blocks the check"], id="blocks-with-check"),
    # The a1 bishop sits behind the d4 king, so any king move off the long diagonal mates on h8.
    pytest.param("6bk/7p/8/2p5/3K4/8/8/B7 w - - 0 1", "Kd3#", "white",
                 ["You: king to d3 (Kd3#) · king steps out + mate"], ["King d3 (Kd3#) · mate"], id="king-steps-out-with-mate"),
    pytest.param("6bk/7p/8/2p5/3K4/8/8/B7 w - - 0 1", "Kxc5#", "white",
                 ["You: king takes the pawn on c5 (Kxc5#) · takes the checker + mate"],
                 ["King c5 (Kxc5#) · captures the pawn + mate"], id="king-takes-the-checker-with-mate"),
]


@pytest.mark.parametrize(("fen", "moves", "player", "labelled", "unlabelled"), CHECK_REPLIES)
def test_a_reply_to_check_that_gives_check_or_mate_says_so_after_the_answer(fen, moves, player, labelled, unlabelled):
    assert _sided(fen, moves, player) == labelled
    assert _texts(fen, moves) == unlabelled


STOPPED = [
    pytest.param(LONG_DIAGONAL, "c3", "white", ["You: pawn to c3 (c3) · blocks the a1 diagonal (stops Qa1#)"],
                 ["Pawn c3 (c3) · blocks the a1 diagonal (rules out Qa1#)"], id="blocks-a-mate"),
    pytest.param("4k3/8/8/8/6b1/8/5P2/3QK3 w - - 0 1", "f3", "white",
                 ["You: pawn to f3 (f3) · attacks the bishop + blocks the d1 diagonal (stops Bxd1)"],
                 ["Pawn f3 (f3) · attacks the bishop + blocks the d1 diagonal (rules out Bxd1)"], id="blocks-a-capture"),
]


@pytest.mark.parametrize(("fen", "moves", "player", "labelled", "unlabelled"), STOPPED)
def test_labelled_text_says_stops_where_the_unlabelled_text_says_rules_out(fen, moves, player, labelled, unlabelled):
    assert _sided(fen, moves, player) == labelled
    assert _texts(fen, moves) == unlabelled


# --- one plain sentence for one move ---------------------------------------------------------------

SHIELD = "4r1k1/5ppp/8/5p2/4B3/8/5PPP/4R1K1 w - - 0 20"
SMOTHERED = "5r1k/6pp/7N/8/8/1Q6/8/6K1 w - - 0 22"
FORK = "6k1/5ppp/8/8/3p1n2/8/5PPP/3Q2K1 w - - 0 25"
BACK = "6k1/5ppp/8/8/8/4b3/5PPP/3R2K1 w - - 0 11"
ATTACK = "3q2k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 14"
CHECK_ON_F8 = "5k2/8/8/8/8/8/8/4K2R w K - 0 1"
OPENED_FILE = "4k3/1p6/8/8/4B3/8/8/4RK2 w - - 0 1"
BLOCKED_FILE = "4r1k1/8/8/8/8/8/4BN2/6K1 w - - 0 1"


@pytest.mark.parametrize(("fen", "uci", "again", "said"), [
    (BACK, "f2e3", None, "You take the bishop on e3."),
    (BACK, "f2e3", "e3", "You take back on e3."),
    (ATTACK, "a1d1", None, "Your rook goes to d1 and attacks the queen."),
    (SMOTHERED, "b3g8", None, "Your queen goes to g8 with check."),
])
def test_a_move_in_one_plain_sentence(fen, uci, again, said):
    assert explainer.sentence(chess.Board(fen), chess.Move.from_uci(uci), "white", again) == said


def _both(fen, uci, recapture_square=None):
    board = chess.Board(fen)
    move = board.parse_uci(uci)
    assert board.is_valid()
    return [explainer.sentence(board, move, chess.COLOR_NAMES[side], recapture_square) for side in (board.turn, not board.turn)]


# What the player reads when the move is their own, and when it is the opponent's.
SENTENCES = [
    pytest.param("4k3/8/3b4/4N3/8/8/8/4K3 b - - 0 1", "d6e5",
                 "You take the knight on e5.", "Black takes your knight on e5.", id="capture"),
    pytest.param("4r1k1/5ppp/8/8/8/8/8/4R1K1 w - - 0 1", "e1e8",
                 "Your rook takes the rook on e8. Checkmate.", "White's rook takes your rook on e8. Checkmate.", id="capture-mates"),
    pytest.param("4k3/8/4b3/8/8/8/8/4RK2 w - - 0 1", "e1e6",
                 "You take the bishop on e6 with check.", "White takes your bishop on e6 with check.", id="capture-checks"),
    pytest.param(SMOTHERED.replace("5r1k", "6rk"), "h6f7",
                 "Your knight goes to f7. Checkmate.", "White's knight goes to f7. Checkmate.", id="mate"),
    pytest.param("7k/8/5K2/8/8/8/8/6Q1 w - - 0 1", "g1g6",
                 "Your queen goes to g6. Stalemate.", "White's queen goes to g6. Stalemate.", id="stalemate"),
    pytest.param("8/8/8/8/8/3q4/R7/k1K5 b - - 0 1", "a1a2",
                 "You take the rook on a2. Stalemate.", "Black takes your rook on a2. Stalemate.", id="capture-stalemates"),
    pytest.param("4k2r/8/8/8/8/8/8/4K2R w Kk - 0 1", "e1g1", "You castle.", "White castles.", id="castling"),
    pytest.param(CHECK_ON_F8, "e1g1", "You castle with check.", "White castles with check.", id="castling-checks"),
    pytest.param("8/P6k/8/8/8/8/8/K7 w - - 0 1", "a7a8q",
                 "Your pawn becomes a queen on a8.", "White's pawn becomes a queen on a8.", id="promotion"),
    pytest.param("7k/P7/8/8/8/8/8/K7 w - - 0 1", "a7a8n",
                 "Your pawn becomes a knight on a8.", "White's pawn becomes a knight on a8.", id="promotion-to-a-knight"),
    pytest.param("6k1/P4ppp/8/8/8/8/8/K7 w - - 0 1", "a7a8q",
                 "Your pawn becomes a queen on a8. Checkmate.", "White's pawn becomes a queen on a8. Checkmate.", id="promotion-mates"),
    pytest.param("3r4/4P2k/8/8/8/8/8/K7 w - - 0 1", "e7d8q",
                 "Your pawn takes the rook on d8 and becomes a queen.",
                 "White's pawn takes your rook on d8 and becomes a queen.", id="promotion-takes"),
    pytest.param("3r4/4P2k/8/8/8/8/8/K7 w - - 0 1", "e7d8n",
                 "Your pawn takes the rook on d8 and becomes a knight.",
                 "White's pawn takes your rook on d8 and becomes a knight.", id="promotion-takes-to-a-knight"),
    pytest.param("7k/8/8/8/8/8/4p3/K2R4 b - - 0 1", "e2d1q",
                 "Your pawn takes the rook on d1 and becomes a queen with check.",
                 "Black's pawn takes your rook on d1 and becomes a queen with check.", id="promotion-takes-and-checks"),
    pytest.param("4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 1", "e5d6",
                 "You take the pawn on d5 en passant.", "White takes your pawn on d5 en passant.", id="en-passant"),
    # The pawn leaves the e-file, so the rook behind it gives the check.
    pytest.param("4k3/8/8/3pP3/8/8/8/K3R3 w - d6 0 1", "e5d6",
                 "You take the pawn on d5 en passant with a discovered check.",
                 "White takes your pawn on d5 en passant with a discovered check.", id="en-passant-discovers"),
    pytest.param(OPENED_FILE, "e4d3", "Your bishop goes to d3 with a discovered check.",
                 "White's bishop goes to d3 with a discovered check.", id="discovered-check"),
    pytest.param(OPENED_FILE, "e4b7", "You take the pawn on b7 with a discovered check.",
                 "White takes your pawn on b7 with a discovered check.", id="capture-discovers"),
    pytest.param(OPENED_FILE, "e4g6", "Your bishop goes to g6 with check.",
                 "White's bishop goes to g6 with check.", id="double-check"),
    pytest.param("6k1/8/8/8/8/8/8/6K1 w - - 0 1", "g1h1", "Your king goes to h1.", "White's king goes to h1.", id="nothing"),
]


@pytest.mark.parametrize(("fen", "uci", "mine", "theirs"), SENTENCES)
def test_every_kind_of_move_reads_as_one_sentence_from_both_sides(fen, uci, mine, theirs):
    assert _both(fen, uci) == [mine, theirs]


# A quiet move also tells the first thing it does, but only what the moved piece itself does or opens.
EFFECTS = [
    pytest.param("6k1/8/1q1p1r2/8/8/2N5/8/7K w - - 0 1", "c3d5",
                 "Your knight goes to d5. It forks the queen and rook.",
                 "White's knight goes to d5. It forks your queen and rook.", id="fork"),
    pytest.param(ATTACK, "a1d1", "Your rook goes to d1 and attacks the queen.",
                 "White's rook goes to d1 and attacks your queen.", id="attack"),
    pytest.param("6k1/8/8/8/n6b/8/8/3R2K1 w - - 0 1", "d1d4",
                 "Your rook goes to d4. It attacks the knight and bishop.",
                 "White's rook goes to d4. It attacks your knight and bishop.", id="two-attacks"),
    pytest.param("6k1/8/8/8/n6n/8/8/3R2K1 w - - 0 1", "d1d4",
                 "Your rook goes to d4. It attacks the a4 knight and h4 knight.",
                 "White's rook goes to d4. It attacks your a4 knight and h4 knight.", id="two-of-a-kind"),
    # The queen attacks both rooks, and only the one on d1 has no guard.
    pytest.param("6k1/8/8/2q5/8/8/5RP1/3R2K1 b - - 0 1", "c5c2",
                 "Your queen goes to c2 and attacks the d1 rook.",
                 "Black's queen goes to c2 and attacks your d1 rook.", id="one-of-two-of-a-kind"),
    pytest.param("6k1/8/8/r7/8/8/5PPP/1R3QK1 w - - 0 1", "f1b5",
                 "Your queen goes to b5 and attacks the rook.",
                 "White's queen goes to b5 and attacks your rook.", id="next-to-its-own-rook"),
    # The knight on h4 is defended, so the rook does not attack it like the queen.
    pytest.param("6k1/8/8/6p1/1q5n/8/8/3R2K1 w - - 0 1", "d1d4",
                 "Your rook goes to d4 and attacks the queen.",
                 "White's rook goes to d4 and attacks your queen.", id="only-what-it-can-win"),
    pytest.param("4k3/8/2n5/8/8/8/8/4KB2 w - - 0 1", "f1b5",
                 "Your bishop goes to b5 and pins the knight.", "White's bishop goes to b5 and pins your knight.", id="pin"),
    pytest.param("4k3/3q4/8/8/8/8/4K3/Q7 w - - 0 1", "a1d1",
                 "Your queen goes to d1 and offers a queen trade.",
                 "White's queen goes to d1 and offers a queen trade.", id="trade"),
    pytest.param("6k1/6p1/5n2/8/8/8/8/3R2K1 w - - 0 1", "d1d6",
                 "Your rook goes to d6 and aims at the knight.", "White's rook goes to d6 and aims at your knight.", id="aim"),
    pytest.param("1r4k1/8/8/8/8/8/1Q6/6K1 w - - 0 1", "b2c3",
                 "Your queen goes to c3 and escapes the attack.", "White's queen goes to c3 and escapes the attack.", id="escape"),
    pytest.param("4r1k1/8/8/8/8/8/8/4K3 w - - 0 1", "e1d2",
                 "Your king goes to d2 and escapes check.", "White's king goes to d2 and escapes check.", id="escape-from-check"),
    # Black had a mate on b2 as well, but in check the king has to go anyway.
    pytest.param("6k1/4R3/1q6/8/8/8/r7/1K6 w - - 0 1", "b1c1",
                 "Your king goes to c1 and escapes check.", "White's king goes to c1 and escapes check.", id="escape-from-check-and-mate"),
    pytest.param("4r1k1/8/8/8/8/8/3B4/4K3 w - - 0 1", "d2e3",
                 "Your bishop goes to e3 and blocks the check.", "White's bishop goes to e3 and blocks the check.", id="blocks-the-check"),
    # The queen also attacks the other queen, but it goes there because of the check.
    pytest.param("6k1/8/1q6/8/8/8/8/3Q2K1 w - - 0 1", "d1d4",
                 "Your queen goes to d4 and blocks the check.",
                 "White's queen goes to d4 and blocks the check.", id="blocks-the-check-before-an-attack"),
    pytest.param("3r2k1/8/8/8/3N4/8/2P5/6K1 w - - 0 1", "c2c3",
                 "Your pawn goes to c3 and guards your knight on d4.",
                 "White's pawn goes to c3 and guards the knight on d4.", id="guard"),
    pytest.param("3r1rk1/8/8/8/3N1B2/8/4P3/6K1 w - - 0 1", "e2e3",
                 "Your pawn goes to e3. It guards your knight on d4 and your bishop on f4.",
                 "White's pawn goes to e3. It guards the knight on d4 and the bishop on f4.", id="two-guards"),
    # It blocks the e-file, but a line is hard to see for the reader: only a check and a mate are named.
    pytest.param(BLOCKED_FILE, "f2e4", "Your knight goes to e4.", "White's knight goes to e4.", id="a-blocked-line-is-left-out"),
    # A mate in one that is gone after the move, by a guard, by a block and by a way out for the king.
    pytest.param(COVER, "f5g3", "Your knight goes to g3 and stops the mate on h1.",
                 "White's knight goes to g3 and stops the mate on h1.", id="mate-guarded"),
    pytest.param(SUPPORT, "f7f5", "Your pawn goes to f5 and stops the mate on h7.",
                 "Black's pawn goes to f5 and stops the mate on h7.", id="mate-blocked"),
    pytest.param(BACK_RANK, "h2h3", "Your pawn goes to h3 and stops the mate on a1.",
                 "White's pawn goes to h3 and stops the mate on a1.", id="mate-escaped"),
    # The bishop leaves the d-file: the rook behind it attacks the queen, the bishop does not.
    pytest.param("3q2k1/5ppp/8/8/8/3B4/5PPP/3R2K1 w - - 0 1", "d3c4",
                 "Your bishop goes to c4 and opens an attack on the queen.",
                 "White's bishop goes to c4 and opens an attack on your queen.", id="opened-attack"),
    pytest.param("3q2k1/5ppp/4r3/8/8/3B4/5PPP/3R2K1 w - - 0 1", "d3c4",
                 "Your bishop goes to c4 and opens an attack on the queen.",
                 "White's bishop goes to c4 and opens an attack on your queen.", id="opened-attack-next-to-its-own"),
    pytest.param("3r4/6k1/8/7r/8/3B4/6PP/3R2K1 w - - 0 1", "d3c4",
                 "Your bishop goes to c4 and opens an attack on the d8 rook.",
                 "White's bishop goes to c4 and opens an attack on your d8 rook.", id="opened-attack-on-one-of-two"),
    pytest.param("3rr1k1/5ppp/8/8/8/3B4/5PPP/3R2K1 w - - 0 1", "d3c4",
                 "Your bishop goes to c4.", "White's bishop goes to c4.", id="opened-line-to-a-defended-rook"),
    pytest.param("3n3k/6pp/4q3/8/8/3B4/5PPP/3R2K1 w - - 0 1", "d3c4",
                 "Your bishop goes to c4 and attacks the queen.",
                 "White's bishop goes to c4 and attacks your queen.", id="its-own-attack-next-to-an-opened-one"),
    pytest.param("3qk3/8/8/6N1/8/8/3P4/2B1K3 w - - 0 1", "d2d3",
                 "Your pawn goes to d3.", "White's pawn goes to d3.", id="opened-guard"),
    pytest.param("2rqk3/8/8/6N1/2N5/8/3P4/2B1K3 w - - 0 1", "d2d3",
                 "Your pawn goes to d3 and guards your knight on c4.",
                 "White's pawn goes to d3 and guards the knight on c4.", id="its-own-guard-next-to-an-opened-one"),
    # A king cannot take a defended bishop, so it does not aim at it.
    pytest.param("5r1k/8/8/8/8/8/5b2/7K w - - 0 1", "h1g2",
                 "Your king goes to g2.", "White's king goes to g2.", id="a-king-does-not-aim"),
    pytest.param("7k/8/2p5/3r1N2/8/5K2/8/8 w - - 0 1", "f3e4",
                 "Your king goes to e4 and guards your knight on f5.",
                 "White's king goes to e4 and guards the knight on f5.", id="the-next-purpose-of-a-king"),
    # Safe on f3, but the other rook still attacks the knight.
    pytest.param("3r1rk1/8/8/8/3N4/8/6P1/6K1 w - - 0 1", "d4f3",
                 "Your knight goes to f3.", "White's knight goes to f3.", id="attacked-again"),
    pytest.param(GUARDS, "d2f3", "Your knight goes to f3 and stops the mate on h2.",
                 "White's knight goes to f3 and stops the mate on h2.", id="mate-before-an-attack"),
    # The pawn on d4 is guarded and worth no more than the pawn on e5, so only the bishop is in danger.
    pytest.param("6k1/8/3pp3/8/3P1B2/2P5/8/6K1 b - - 0 1", "e6e5",
                 "Your pawn goes to e5 and attacks the bishop.",
                 "Black's pawn goes to e5 and attacks your bishop.", id="no-fork"),
    # The knight can move: the king guards the rook behind it.
    pytest.param("r5k1/8/8/8/3N4/4P3/8/3RK3 b - - 0 1", "a8d8",
                 "Your rook goes to d8 and aims at the knight.",
                 "Black's rook goes to d8 and aims at your knight.", id="no-pin"),
]


@pytest.mark.parametrize(("fen", "uci", "mine", "theirs"), EFFECTS)
def test_a_quiet_move_tells_what_it_does(fen, uci, mine, theirs):
    assert _both(fen, uci) == [mine, theirs]


FREE_TO_MOVE = "r2qk2r/p1pb1ppp/2Q5/8/2B5/3P4/PPP2PPP/RNB1K2R w kq - 0 1"
FORK_OF_ONE = "6k1/8/2p5/3p1b2/8/3PP3/8/6K1 w - - 0 1"

# For the reader a fork is two men in danger and a pin is a man that cannot move, so the words are kept for that.
FORKS_AND_PINS = [
    pytest.param(FORK_OF_ONE, "e3e4", "Your pawn goes to e4 and attacks the bishop.", id="fork-a-guarded-pawn"),
    pytest.param("6k1/8/8/3p1b2/8/3PP3/8/6K1 w - - 0 1", "e3e4",
                 "Your pawn goes to e4. It forks the bishop and pawn.", id="fork-an-unguarded-pawn"),
    pytest.param("8/4bk2/1r6/8/8/2N5/8/6K1 w - - 0 1", "c3d5",
                 "Your knight goes to d5 and attacks the rook.", id="fork-a-guarded-bishop"),
    pytest.param("6k1/4b3/1r6/8/8/2N5/8/6K1 w - - 0 1", "c3d5",
                 "Your knight goes to d5. It forks the rook and bishop.", id="fork-an-unguarded-bishop"),
    pytest.param("5k2/4b3/1q1p1r2/8/8/2N5/8/7K w - - 0 1", "c3d5",
                 "Your knight goes to d5. It forks the queen and rook.", id="fork-two-of-three"),
    # The bishop on f6 is guarded and left out, but the reader still has to know which bishop is meant.
    pytest.param("6k1/2b3p1/1r3b2/8/8/2N5/8/6K1 w - - 0 1", "c3d5",
                 "Your knight goes to d5. It forks the rook and c7 bishop.", id="fork-one-of-two-bishops"),
    # The rook on a5 was attacked before the move as well.
    pytest.param("3rk3/8/8/r6R/8/8/8/6K1 w - - 0 1", "h5d5",
                 "Your rook goes to d5 and attacks the a5 rook.", id="no-fork-and-nothing-new"),
    pytest.param("3rk3/8/8/r6R/8/8/3n4/6K1 w - - 0 1", "h5d5",
                 "Your rook goes to d5. It attacks the a5 rook and knight.", id="no-fork-next-to-an-unguarded-knight"),
    pytest.param("3q2k1/8/2r3b1/8/8/3N4/8/3R2K1 w - - 0 1", "d3e5",
                 "Your knight goes to e5 and opens an attack on the queen.", id="no-fork-but-an-opened-line"),
    # The rook on d8 is attacked too, through the opened file. In the second position the king guards it.
    pytest.param("3r3k/5r2/8/1n6/8/3B4/8/3R2K1 w - - 0 1", "d3c4",
                 "Your bishop goes to c4. It forks the f7 rook and knight.", id="fork-next-to-an-opened-line"),
    pytest.param("3rk3/5r2/8/1n6/8/3B4/8/3R2K1 w - - 0 1", "d3c4",
                 "Your bishop goes to c4. It forks the f7 rook and knight.", id="fork-next-to-an-opened-line-that-aims"),
    pytest.param(KNIGHT_ON_F5, "f5e7", "Your knight goes to e7 with check.", id="fork-with-check"),
    # The forking piece can be taken, and nothing takes back.
    pytest.param("6k1/8/3N4/8/8/4n3/3r4/7K w - - 0 1", "d6c4",
                 "Your knight goes to c4. It attacks the rook and knight.", id="no-fork-the-knight-takes"),
    pytest.param("6k1/8/3N4/8/8/1P2n3/3r4/7K w - - 0 1", "d6c4",
                 "Your knight goes to c4. It forks the rook and knight.", id="fork-with-a-pawn-that-takes-back"),
    pytest.param("8/4k3/3N4/8/8/4n3/3r4/4R1K1 w - - 0 1", "d6c4",
                 "Your knight goes to c4. It forks the rook and knight.", id="fork-of-a-pinned-knight"),
    pytest.param("6k1/8/1N1K4/8/8/3Pn3/3r4/8 w - - 0 1", "b6c4",
                 "Your knight goes to c4. It attacks the rook and knight.", id="no-fork-with-a-pinned-pawn-behind"),
    pytest.param("5k2/1b2b3/1q1p1r2/8/8/2N5/7K/8 w - - 0 1", "c3d5",
                 "Your knight goes to d5. It attacks the queen and rook.", id="no-fork-another-piece-takes"),
    pytest.param("6k1/8/8/n1n5/2p5/8/1P6/6K1 w - - 0 1", "b2b4",
                 "Your pawn goes to b4. It attacks the a5 knight and c5 knight.", id="no-fork-taken-en-passant"),
    pytest.param("6k1/8/8/n1n5/2p5/8/PP6/6K1 w - - 0 1", "b2b4",
                 "Your pawn goes to b4. It forks the a5 knight and c5 knight.", id="fork-taken-back-after-en-passant"),
    # Their queen behind the bishop is guarded, so the bishop can move. The move attacks nothing new.
    pytest.param(FREE_TO_MOVE, "c6d5", "Your queen goes to d5 and aims at the bishop.", id="no-pin-to-a-guarded-queen"),
    pytest.param("6k1/1r1b2bp/6p1/qP1PQ1N1/p3P1n1/P1r5/1P2B1P1/K4R1R w - - 0 1", "e5e7",
                 "Your queen goes to e7 and pins the d7 bishop.", id="pin-one-of-two-bishops"),
    pytest.param("4rk2/8/2n5/8/8/8/8/5BK1 w - - 0 1", "f1b5",
                 "Your bishop goes to b5 and pins the knight.", id="pin-to-a-guarded-rook-worth-more"),
    pytest.param("3rk3/8/4p3/3n4/8/8/8/R5K1 w - - 0 1", "a1d1",
                 "Your rook goes to d1 and aims at the knight.", id="no-pin-to-a-guarded-rook-worth-the-same"),
    pytest.param("3r2k1/8/4p3/3n4/8/8/8/R5K1 w - - 0 1", "a1d1",
                 "Your rook goes to d1 and pins the knight.", id="pin-to-an-unguarded-rook-worth-the-same"),
    # Two rooks on the file take twice on d8, where only the king takes back.
    pytest.param("3rk3/8/4p3/3n4/8/7R/8/3R2K1 w - - 0 1", "h3d3",
                 "Your rook goes to d3 and pins the knight.", id="pin-with-a-second-rook"),
    pytest.param("3rk3/8/4p3/3n4/8/7R/8/6K1 w - - 0 1", "h3d3",
                 "Your rook goes to d3 and aims at the knight.", id="no-pin-without-the-second-rook"),
    pytest.param("r2rk3/8/4p3/3n4/8/7R/8/3R2K1 w - - 0 1", "h3d3",
                 "Your rook goes to d3 and aims at the knight.", id="no-pin-to-a-rook-guarded-twice"),
    pytest.param("3rk3/8/4p3/3n4/8/7R/8/3B2K1 w - - 0 1", "h3d3",
                 "Your rook goes to d3 and aims at the knight.", id="no-pin-with-a-bishop-behind-the-rook"),
    # The knight on c3 attacked d5 before the move as well, and it does not reach d8.
    pytest.param("3rk3/8/4p3/3n4/8/2N4R/8/6K1 w - - 0 1", "h3d3",
                 "Your rook goes to d3 and aims at the knight.", id="no-pin-next-to-a-knight-that-attacked-before"),
    pytest.param("6kr/4p3/5n2/8/8/2B5/8/3Q2K1 w - - 0 1", "d1d4",
                 "Your queen goes to d4 and pins the knight.", id="pin-with-a-bishop-behind-the-queen"),
    pytest.param("6kr/4p3/5n2/8/8/2P5/8/3Q2K1 w - - 0 1", "d1d4",
                 "Your queen goes to d4 and aims at the knight.", id="no-pin-with-a-pawn-behind-the-queen"),
    pytest.param("6kr/8/5n2/8/8/8/8/3Q2K1 w - - 0 1", "d1d4",
                 "Your queen goes to d4 and attacks the knight.", id="no-pin-of-an-unguarded-knight"),
    pytest.param("5r2/7k/5nn1/8/8/8/2Q5/6K1 w - - 0 1", "c2f5",
                 "Your queen goes to f5 and pins the g6 knight.", id="pin-one-of-two-knights"),
    pytest.param("4k3/3bb3/8/8/8/8/4Q3/4R1K1 w - - 0 1", "e2b5",
                 "Your queen goes to b5 and pins the d7 bishop.", id="pin-next-to-an-opened-line"),
    # The rook behind the queen now aims at the rook on d8, which is worth more than the knight.
    pytest.param("2kr3r/2p1p3/5n2/8/8/8/3Q4/3R2K1 w - - 0 1", "d2c3",
                 "Your queen goes to c3 and aims at the knight.", id="no-pin-next-to-an-opened-line"),
    pytest.param("r3k3/1p6/2n5/8/8/8/8/3Q2K1 w - - 0 1", "d1a4",
                 "Your queen goes to a4 and attacks the rook.", id="attack-before-a-pin"),
    # The knight can move and is unguarded, but it was attacked before the move as well.
    pytest.param("6kr/8/5n2/8/b7/8/1Q6/6K1 w - - 0 1", "b2d4",
                 "Your queen goes to d4 and attacks the bishop.", id="attack-next-to-no-pin"),
    # The bishop is pinned to the king. The knight can move, but it is unguarded.
    pytest.param("3kr2r/2p5/3b1n2/8/6Q1/8/8/6K1 w - - 0 1", "g4d4",
                 "Your queen goes to d4 and attacks the knight.", id="no-pin-of-an-unguarded-knight-before-a-pin"),
    pytest.param("3q2kr/4n3/5n2/8/8/4P3/8/Q5K1 w - - 0 1", "a1d4",
                 "Your queen goes to d4. It attacks the queen and knight.", id="no-pin-next-to-an-unguarded-queen"),
    pytest.param("3q3k/8/5n2/8/8/4P3/8/3Q2K1 w - - 0 1", "d1d4",
                 "Your queen goes to d4 and pins the knight.", id="pin-before-a-trade"),
    pytest.param("3q2kr/8/5n2/8/8/4P3/8/3Q2K1 w - - 0 1", "d1d4",
                 "Your queen goes to d4 and offers a queen trade.", id="no-pin-but-a-trade"),
]


def _mirrored(text):
    return re.sub(r"\b([a-h])([1-8])\b", lambda square: f"{square[1]}{9 - int(square[2])}", text)


@pytest.mark.parametrize(("fen", "uci", "said"), FORKS_AND_PINS)
def test_a_fork_and_a_pin_are_only_told_when_they_are_real(fen, uci, said):
    board, move, mirror = chess.Board(fen), chess.Move.from_uci(uci), chess.square_mirror
    assert board.is_valid() and move in board.legal_moves
    assert explainer.sentence(board, move, "white") == said
    mirrored = chess.Move(mirror(move.from_square), mirror(move.to_square))
    assert explainer.sentence(board.mirror(), mirrored, "black") == _mirrored(said)


def test_the_tags_still_name_every_fork_and_pin():
    assert _text(FORK_OF_ONE, "e4") == "Pawn e4 (e4) · forks the bishop and pawn"
    assert _text(FREE_TO_MOVE, "Qd5") == "Queen d5 (Qd5) · pins the bishop + escapes"


@pytest.mark.parametrize(("fen", "uci", "said"), [
    (BACK, "f2e3", "White takes the bishop on e3."),
    (ATTACK, "a1d1", "White's rook goes to d1 and attacks the queen."),
    ("3r2k1/8/8/8/3N4/8/2P5/6K1 w - - 0 1", "c2c3", "White's pawn goes to c3 and guards the knight on d4."),
])
def test_without_a_player_both_sides_go_by_their_colour(fen, uci, said):
    assert explainer.sentence(chess.Board(fen), chess.Move.from_uci(uci), None) == said


def test_taking_back_names_the_square_and_a_mate_names_the_piece():
    assert _both(BACK, "f2e3", "e3") == ["You take back on e3.", "White takes back on e3."]
    assert _both(BACK, "f2e3", "d4") == ["You take the bishop on e3.", "White takes your bishop on e3."]
    assert _both("4k3/8/4b3/8/8/8/8/4RK2 w - - 0 1", "e1e6", "e6")[0] == "You take back on e6 with check."
    assert _both("4r1k1/5ppp/8/8/8/8/8/4R1K1 w - - 0 1", "e1e8", "e8")[0] == "Your rook takes the rook on e8. Checkmate."


# --- the opponent's answer -------------------------------------------------------------------------

def test_a_quiet_answer_is_only_named():
    board = chess.Board()
    board.push_san("e4")
    assert explainer.answer_text(board, chess.Move.from_uci("e7e5"), "white") == "Black's best answer is 1…e5."
    board.push_san("e5")
    assert explainer.answer_text(board, chess.Move.from_uci("g1f3"), "black") == "White's best answer is 2.Nf3."
    assert explainer.answer_text(board, chess.Move.from_uci("g1f3"), "white") == "Your best answer is 2.Nf3."
    assert explainer.answer_text(chess.Board(BLOCKED_FILE), chess.Move.from_uci("f2e4"), "black") == "White's best answer is 1.Ne4."


@pytest.mark.parametrize(("fen", "uci", "again", "said"), [
    (BACK, "f2e3", None, "White takes your bishop on e3."),
    (BACK, "f2e3", "e3", "White takes back on e3."),
    (ATTACK, "a1d1", None, "White's rook goes to d1 and attacks your queen."),
    (SMOTHERED, "b3g8", None, "White's queen goes to g8 with check."),
    (SMOTHERED.replace("5r1k", "6rk"), "h6f7", None, "White's knight goes to f7. Checkmate."),
    ("4k2r/8/8/8/8/8/8/4K2R w Kk - 0 1", "e1g1", None, "White castles."),
    ("8/P6k/8/8/8/8/8/K7 w - - 0 1", "a7a8q", None, "White's pawn becomes a queen on a8."),
], ids=["capture", "recapture", "effect", "check", "mate", "castling", "promotion"])
def test_an_answer_that_does_something_is_told_like_any_move(fen, uci, again, said):
    assert explainer.answer_text(chess.Board(fen), chess.Move.from_uci(uci), "black", again) == said


# --- a line in scenes and sentences ----------------------------------------------------------------

def test_a_winning_line_shows_my_moves():
    shown = explainer.shown_line(SMOTHERED, ["b3g8", "f8g8", "h6f7"], "white")
    assert shown["scenes"] == [{"label": "Queen to g8", "plies": 1}, {"label": "Checkmate", "plies": 3}]
    assert shown["story"] == [
        "Your queen goes to g8 with check.", "Black takes your queen on g8.", "Your knight goes to f7. Checkmate.",
    ]


def test_a_punishment_shows_their_moves():
    shown = explainer.shown_line(FORK, ["d1d4", "f4e2", "g1h1", "e2d4"], "white", first="Qxd4", lost=True)
    assert shown["scenes"] == [
        {"label": "Qxd4", "plies": 1}, {"label": "Knight to e2", "plies": 2}, {"label": "Queen lost", "plies": 4},
    ]
    assert shown["story"] == [
        "If you take on d4, Black's knight goes to e2 with check.", "Then Black takes your queen on d4.",
    ]


def test_the_piece_that_held_the_line_is_named_first():
    shown = explainer.shown_line(SHIELD, ["e4f5", "e8e1"], "white", first="If you take on f5", lost=True)
    assert shown["scenes"] == [{"label": "If you take on f5", "plies": 1}, {"label": "Checkmate", "plies": 2}]
    assert shown["story"] == [
        "Your bishop on e4 shields your rook.",
        "If you take on f5, Black's rook takes your rook on e1. Checkmate.",
    ]


def _told(fen, moves, player="white", **options):
    shown = explainer.shown_line(fen, moves.split(), player, **options)
    assert chess.Board(fen).is_valid() and shown["ucis"] == moves.split() and len(shown["sans"]) == len(shown["ucis"])
    return shown


def test_a_shown_line_starts_at_its_board_and_stops_before_a_move_that_cannot_be_played():
    shown = explainer.shown_line(SMOTHERED, ["b3g8", "f8g8", "a1a2", "h6f7"], "white")
    assert shown == {
        "base": SMOTHERED, "ucis": ["b3g8", "f8g8"], "sans": ["Qg8+", "Rxg8"], "scenes": [{"label": "Queen to g8", "plies": 1}],
        "story": ["Your queen goes to g8 with check.", "Black takes your queen on g8."],
    }


ROOK_GIVEN = "8/8/8/8/8/3q4/2R5/k1K5 w - - 0 1"


def test_a_line_that_ends_when_they_leave_me_no_move_goes_on_to_that_move():
    shown = _told(ROOK_GIVEN, "c2a2 a1a2")
    assert shown["scenes"] == [{"label": "Rook to a2", "plies": 1}, {"label": "Stalemate", "plies": 2}]
    assert shown["story"] == ["Your rook goes to a2 with check.", "Black takes your rook on a2. Stalemate."]


def test_a_long_line_tells_the_stalemate_too():
    shown = _told("8/8/8/8/8/2kq4/3R4/2K5 w - - 0 1", "d2c2 c3b3 c2b2 b3a3 b2a2 a3a2")
    assert shown["scenes"] is None
    assert (shown["story"][0], shown["story"][-1]) == (
        "Your rook goes to c2 with check.", "At the end Black takes your rook on a2. Stalemate.",
    )


def test_a_line_that_leaves_two_kings_ends_there():
    shown = _told("8/8/8/6k1/5r2/1K6/4N3/8 w - - 0 1", "e2f4 g5f4")
    assert shown["scenes"] == [{"label": "Knight takes", "plies": 1}, {"label": "King takes", "plies": 2}]


def test_a_line_that_goes_on_after_their_move_ends_with_mine():
    # The king could still move, so their capture is nothing to stop at.
    shown = _told("8/8/8/8/8/3r4/2R5/k1K5 w - - 0 1", "c2a2 a1a2")
    assert shown["scenes"] == [{"label": "Rook to a2", "plies": 1}]


LADDER = "8/8/8/4k3/7R/8/6R1/1K6 w - - 0 1"
LADDER_AFTER_ONE = "8/8/3k4/6R1/7R/8/8/1K6 w - - 0 1"


def test_a_line_of_three_own_moves_has_three_scenes_and_one_sentence_for_each():
    shown = _told(LADDER_AFTER_ONE, "h4h6 d6d7 g5g7 d7d8 h6h8")
    assert shown["scenes"] == [
        {"label": "Rook to h6", "plies": 1}, {"label": "Rook to g7", "plies": 3}, {"label": "Checkmate", "plies": 5},
    ]
    assert shown["story"] == [
        "Your rook goes to h6 with check.", "Your rook goes to g7 with check.", "Your rook goes to h8. Checkmate.",
    ]


def test_a_longer_line_has_no_scenes_and_tells_only_its_first_and_last_move():
    shown = _told(LADDER, "g2g5 e5d6 h4h6 d6d7 g5g7 d7d8 h6h8")
    assert shown["scenes"] is None
    assert shown["story"] == ["Your rook goes to g5 with check.", "At the end your rook goes to h8. Checkmate."]
    theirs = _told(LADDER, "g2g5 e5d6 h4h6 d6d7 g5g7 d7d8 h6h8", "black")
    assert theirs["story"] == ["White's rook goes to g5 with check.", "At the end White's rook goes to h8. Checkmate."]


EXCHANGE = "6k1/8/5n2/3p4/8/2N5/8/3R2K1 w - - 0 1"


def test_taking_back_is_only_said_after_a_told_capture_that_was_a_fair_trade():
    # The knight took a pawn, so losing it is no trade. The knights are one.
    assert _told(EXCHANGE, "c3d5 f6d5 d1d5")["story"] == [
        "You take the pawn on d5.", "Black takes your knight on d5.", "You take back on d5.",
    ]
    # In a longer line their capture is not told, so nobody can take back.
    assert _told(EXCHANGE, "c3d5 f6d5 d1d5 g8f8 d5d8")["story"] == [
        "You take the pawn on d5.", "You take the knight on d5.", "Your rook goes to d8 with check.",
    ]
    assert _told("r3r1k1/5ppp/8/8/8/8/4R3/4R1K1 w - - 0 1", "e2e8 a8e8 e1e8")["story"] == [
        "You take the rook on e8 with check.", "Black takes back on e8.", "Your rook takes the rook on e8. Checkmate.",
    ]


@pytest.mark.parametrize(("fen", "line", "labels"), [
    ("4k2r/8/8/8/8/8/8/4K2R w Kk - 0 1", "e1g1", ["Castles"]),
    ("8/P6k/8/8/8/8/8/K7 w - - 0 1", "a7a8q", ["Pawn promotes"]),
    ("3r4/4P2k/8/8/8/8/8/K7 w - - 0 1", "e7d8q", ["Pawn promotes"]),
    (EXCHANGE, "c3d5 f6d5 d1d5", ["Knight takes", "Rook takes"]),
    ("4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 1", "e5d6", ["Pawn takes"]),
], ids=["castling", "promotion", "promotion-takes", "captures", "en-passant"])
def test_a_scene_has_a_few_plain_words(fen, line, labels):
    assert [scene["label"] for scene in _told(fen, line)["scenes"]] == labels


@pytest.mark.parametrize(("fen", "line", "first", "labels"), [
    ("6k1/8/5n2/3p4/5N2/2N5/8/6K1 w - - 0 1", "c3d5 f6d5 f4d5", None, ["Knight takes", "Takes back"]),
    ("6k1/8/8/p3p3/8/8/8/4R1K1 w - - 0 1", "e1e5 g8f7 e5a5", None, ["Rook takes", "Rook takes a5"]),
    ("6k1/5p2/8/4p3/3P4/8/8/6K1 w - - 0 1", "d4e5 f7f5 e5f6", None, ["Pawn takes", "Pawn takes f6"]),
    ("1r4k1/8/8/8/8/P7/PP6/6K1 w - - 0 1", "g1f1 b8b2 f1e1 b2a2", "Kf1", ["Kf1", "Rook takes", "Rook takes a2"]),
    ("6k1/p7/8/p3p3/8/8/8/4R1K1 w - - 0 1", "e1e5 g8f7 e5a5 f7f6 a5a7", None, ["Rook takes", "Rook takes a5", "Rook takes a7"]),
    ("6k1/8/5n2/3p4/1p3N2/2N5/8/6K1 w - - 0 1", "c3d5 f6d5 f4d5 g8f7 d5b4", None, ["Knight takes", "Takes back", "Knight takes b4"]),
], ids=["taking-back", "elsewhere", "en-passant", "their-captures", "three-captures", "after-taking-back"])
def test_two_scenes_side_by_side_have_different_names(fen, line, first, labels):
    assert [scene["label"] for scene in _told(fen, line, first=first)["scenes"]] == labels


def test_a_punishment_against_black_names_white():
    shown = _told("3q2k1/5ppp/8/3P1N2/8/8/5PPP/6K1 b - - 0 1", "d8d5 f5e7 g8h8 e7d5", "black", first="Qxd5", lost=True)
    assert [scene["label"] for scene in shown["scenes"]] == ["Qxd5", "Knight to e7", "Queen lost"]
    assert shown["story"] == [
        "If you take on d5, White's knight goes to e7 with check.", "Then White takes your queen on d5.",
    ]


@pytest.mark.parametrize("lost", [False, True])
def test_a_move_without_an_answer_is_one_scene_and_no_story(lost):
    shown = _told(FORK, "d1d4", first="Qxd4", lost=lost)
    assert (shown["scenes"], shown["story"]) == ([{"label": "Qxd4", "plies": 1}], [])


@pytest.mark.parametrize(("fen", "line", "story"), [
    (FORK, "d1d4 g8f8", "If you take on d4, Black's king goes to f8."),
    (FORK, "d1d2 g8f8", "If you play Qd2, Black's king goes to f8."),
    ("4k2r/8/8/8/8/8/8/4K2R w Kk - 0 1", "e1g1 e8e7", "If you castle, Black's king goes to e7."),
    ("4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 1", "e5d6 e8d7", "If you take en passant, Black's king goes to d7."),
    ("3r4/4P2k/8/8/8/8/8/K7 w - - 0 1", "e7e8q d8e8", "If you play e8=Q, Black takes your queen on e8."),
], ids=["capture", "quiet", "castling", "en-passant", "promotion"])
def test_the_story_of_an_asked_move_starts_with_the_move(fen, line, story):
    assert _told(fen, line, first="Your move")["story"] == [story]


def test_taking_back_is_not_said_twice_in_a_row():
    line = "d4e5 c6e5 e1e5"
    shown = _told("6k1/8/2n5/4p3/3P4/8/8/3QR1K1 w - - 0 1", line, first="dxe5")
    assert shown["story"] == ["If you take on e5, Black takes back on e5.", "Then you take the knight on e5."]


def test_the_last_scene_of_a_loss_names_the_piece_that_is_lost():
    # The queen takes a pawn, the knight takes the queen, the rook takes back.
    fen, line = "6k1/8/2n5/8/3p4/8/3Q4/3R2K1 w - - 0 1", "d2d4 c6d4 d1d4"
    lost = _told(fen, line, first="Qxd4", lost=True)
    assert [scene["label"] for scene in lost["scenes"]] == ["Qxd4", "Queen lost"]
    kept = _told(fen, line, first="Qxd4")
    assert [scene["label"] for scene in kept["scenes"]] == ["Qxd4", "Knight takes", "Rook takes"]
    assert lost["story"] == kept["story"] == [
        "If you take on d4, Black takes your queen on d4.", "Then you take back on d4.",
    ]


@pytest.mark.parametrize(("fen", "line", "labels"), [
    (FORK, "d1d4 f4e2", ["Your move", "Knight to e2"]),
    ("4k3/8/8/8/3p4/8/4P3/4K3 w - - 0 1", "e2e4 d4e3", ["Your move", "Pawn lost"]),
], ids=["takes-nothing", "en-passant"])
def test_a_loss_is_named_by_what_the_last_move_takes(fen, line, labels):
    assert [scene["label"] for scene in _told(fen, line, first="Your move", lost=True)["scenes"]] == labels


@pytest.mark.parametrize("first", [None, "Your move"])
def test_a_line_that_cannot_be_played_shows_nothing(first):
    shown = explainer.shown_line(FORK, ["d1d9"], "white", first=first)
    assert shown == {"base": FORK, "ucis": [], "sans": [], "scenes": [], "story": []}


DOUBLED = "r5k1/4bpp1/7p/8/8/8/3R4/3R2K1 w - - 0 1"


def test_a_capture_on_their_square_is_told_after_an_asked_move():
    even = _told(DOUBLED, "d2d8 a8d8 d1d8", first="Rd8+")
    # The line ends on my move here, so that move is a scene too.
    assert even["scenes"] == [
        {"label": "Rd8+", "plies": 1}, {"label": "Rook takes", "plies": 2}, {"label": "Takes back", "plies": 3},
    ]
    assert even["story"] == ["If you play Rd8+, Black takes your rook on d8.", "Then you take back on d8 with check."]
    lost = _told(DOUBLED, "d2d8 a8d8 d1d8 e7d8", first="Rd8+", lost=True)
    assert [scene["label"] for scene in lost["scenes"]] == ["Rd8+", "Rook takes", "Rook lost"]
    assert lost["story"][1:] == ["Then you take back on d8 with check.", "Then Black takes your rook on d8."]


@pytest.mark.parametrize(("fen", "line", "labels"), [
    (DOUBLED, "d2d8 a8d8 d1d8 e7d8", ["Your move", "Rook takes", "Bishop takes"]),
    (FORK, "d1d4 f4e2 g1h1", ["Your move", "Knight to e2"]),
], ids=["taking-back-before-the-end", "taking-nothing-at-the-end"])
def test_my_other_moves_are_no_scenes_after_an_asked_move(fen, line, labels):
    assert [scene["label"] for scene in _told(fen, line, first="Your move")["scenes"]] == labels


def test_the_asked_move_has_its_own_scene_before_three_answers():
    shown = _told("8/8/8/4k1R1/7R/8/8/1K6 b - - 0 1", "e5d6 h4h6 d6d7 g5g7 d7d8 h6h8", "black", first="Kd6", lost=True)
    assert shown["scenes"] == [
        {"label": "Kd6", "plies": 1}, {"label": "Rook to h6", "plies": 2},
        {"label": "Rook to g7", "plies": 4}, {"label": "Checkmate", "plies": 6},
    ]


def test_more_than_three_answers_have_no_scenes_and_tell_the_first_and_the_last():
    shown = _told("8/8/8/8/5k1R/8/6R1/1K6 b - - 0 1", "f4e5 g2g5 e5d6 h4h6 d6d7 g5g7 d7d8 h6h8", "black", first="Ke5", lost=True)
    assert shown["scenes"] is None
    assert shown["story"] == [
        "If you play Ke5, White's rook goes to g5 with check.", "At the end White's rook goes to h8. Checkmate.",
    ]


@pytest.mark.parametrize(("fen", "line", "story"), [
    pytest.param("4r1k1/5ppp/8/8/4R3/8/5PPP/4R1K1 w - - 0 1", "e4a4 e8e1", [
        "Your rook on e4 shields your e1 rook.", "If you play Ra4, Black's rook takes your rook on e1. Checkmate.",
    ], id="two-rooks"),
    # The line is open, but their rook takes nothing on it.
    pytest.param("4r1k1/5ppp/8/8/4B3/8/5PPP/6K1 w - - 0 1", "e4b7 e8e1", [
        "If you play Bb7, Black's rook goes to e1. Checkmate.",
    ], id="nothing-behind"),
    # The rook on e1 is taken by a knight, not along the line that the bishop left.
    pytest.param("4r1k1/5ppp/8/8/4B3/3n4/5PPP/4R1K1 w - - 0 1", "e4b7 d3e1", [
        "If you play Bb7, Black takes your rook on e1.",
    ], id="another-way"),
    pytest.param("4r1k1/5ppp/8/8/8/8/4BPPP/4R1K1 w - - 0 1", "e2d3 e8e1", [
        "Your bishop on e2 shields your rook.", "If you play Bd3, Black takes your rook on e1 with check.",
    ], id="next-to-it"),
    # Their pawn on d5 stood in the way too, and it leaves the line with mine.
    pytest.param("6k1/8/8/R2pP2r/8/8/8/6K1 w - d6 0 1", "e5d6 h5a5", [
        "If you take en passant, Black takes your rook on a5.",
    ], id="not-alone-in-between"),
])
def test_only_a_piece_that_stood_between_their_piece_and_ours_shields_it(fen, line, story):
    assert _told(fen, line, first="Your move")["story"] == story


def test_a_solution_tells_only_moves():
    assert _told(SHIELD, "e4f5 e8e1")["story"] == [
        "You take the pawn on f5.", "Black's rook takes your rook on e1. Checkmate.",
    ]
