"""Move explainer (server.insights.explainer): the words for what each move of a short line does,
pinned on hand-built FEN positions. No engine, no network."""
from __future__ import annotations

import chess
import pytest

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
