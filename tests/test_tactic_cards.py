"""The "Tactic or not?" cards (server.insights.tactic_cards): forcing and quiet wins from the user's games with
their chips, the odds table, the decoys read from the night run's refutations, where each card's line ends,
and the daily mix. Engine-free: every game is synthetic, built with the openings tests' synthetic_game."""
from __future__ import annotations

import datetime
import itertools
import json

import chess
import pytest

from server import config
from server.core.puzzle_safety import card_id
from server.insights import dataset, principles, tactic_cards
from server.insights.tactic_cards import (
    NO_TACTIC,
    TACTIC,
    daily_mix,
    decoy_pool,
    game_ref,
    odds_line,
    read_refutations,
    refutations_path,
    tactic_plies,
    tactic_pool,
)
from server.insights.tagger import tactic_kind
from test_insights_openings import synthetic_game

# 2...Nd4 leaves the knight with no defender and 3.Nxd4 wins it; as White I play 3.c3 instead.
LOOSE_KNIGHT = ["e4", "Nc6", "Nf3", "Nd4", "c3", "Nxf3+", "Qxf3"]
# The same position, where I take the knight.
LOOSE_KNIGHT_TAKEN = ["e4", "Nc6", "Nf3", "Nd4", "Nxd4"]
# 3...Nf6 allows 4.Qxf7#, which I play.
SCHOLAR = ["e4", "e5", "Qh5", "Nc6", "Bc4", "Nf6", "Qxf7#"]
# 5...Bxd1 takes the queen and allows mate in two: 6.Bxf7+ Ke7 7.Nd5#.
LEGAL = ["e4", "e5", "Nf3", "d6", "Bc4", "Bg4", "Nc3", "g6", "Nxe5", "Bxd1"]
# After 2...Nc6 the best move is the quiet 3.Bb5; 3.Nxe5 is refuted by 3...Nxe5.
QUIET = ["e4", "e5", "Nf3", "Nc6", "Bb5"]
# 2...dxe4 takes the e4 pawn, and 3.Nxe4 takes back on the same square: forced in mid-exchange, not a tactic.
TAKE_BACK = ["e4", "d5", "Nc3", "dxe4", "Nxe4"]
# The last move is a quiet pawn move that attacks a knight and a bishop at once. Only one of them can leave.
PAWN_FORKS = {
    "white": (["e4", "d6", "d4", "Nc6", "Nf3", "Be6", "d5"], ["d4d5", "e6d7", "d5c6", "d7c6"]),
    "black": (["Nc3", "d5", "d3", "e5", "Be3", "d4"], ["d5d4", "e3d2", "d4c3", "d2c3"]),
}
# 1.Qd2 attacks both knights: 1...Ne6 2.Qxa5.
DOUBLE_ATTACK = "5rk1/5ppp/8/n5n1/8/8/5PPP/3Q2K1 w - - 0 1", "d1d2 g5e6 d2a5"
# 1.Ra7 locks the king in, and 2.Rb8# follows.
QUIET_MATE = "7k/8/8/8/8/8/R7/1R4K1 w - - 0 1", "a2a7 h8g8 b1b8"
TODAY = datetime.date(2026, 12, 3)
KST = datetime.timezone(datetime.timedelta(hours=9))


def game(number, sans, best=None, lines=None, drops=None, wins=None, url="", side="white", fen=chess.STARTING_FEN):
    found = synthetic_game(number, side, sans, drops=drops, best=best, fen=fen)
    found.url = url
    for review in found.session.all_moves:
        if review.ply in (lines or {}):
            review.best_line_uci = lines[review.ply]
        if review.ply in (wins or {}):
            review.win_before, review.win_after = wins[review.ply]
    return found


def missed_knight(url=""):
    return game(0, LOOSE_KNIGHT, best={5: "Nxd4"}, lines={5: ["f3d4"]}, drops={5: ("mistake", 15.0)}, url=url)


def found_mate():
    # Before Black's 3...Nf6 I was already winning (90%), so the mate is not fresh.
    return game(1, SCHOLAR, lines={7: ["h5f7"]}, wins={5: (90.0, 90.0)})


def fork_game(number, side="white", played=None, loss=15.0):
    # Played to the quiet pawn fork, or with the move `played` in its place, which costs `loss`.
    sans, line = PAWN_FORKS[side]
    ply = len(sans)
    return game(number, [*sans[:-1], played or sans[-1]], best={ply: sans[-1]}, lines={ply: line},
                drops={ply: ("mistake", loss)} if played else None, side=side)


def one_move_game(fen, line, side="white"):
    # The game starts at `fen` and ends after the first move of `line`. For Black the colours are swapped.
    board, moves = chess.Board(fen), [chess.Move.from_uci(uci) for uci in line.split()]
    if side == "black":
        board = board.mirror()
        moves = [chess.Move(chess.square_mirror(move.from_square), chess.square_mirror(move.to_square), move.promotion)
                 for move in moves]
    return game(0, [board.san(moves[0])], lines={1: [move.uci() for move in moves]}, side=side, fen=board.fen())


def last_move(played):
    return list(principles.user_moves(played, dataset.move_rows(played)))[-1]


def fen_after(sans):
    board = chess.Board()
    for san in sans:
        board.push_san(san)
    return board.fen()


def refute_record(card, game_id, ply, sans, clean=True, dry_run=False, best="Bb5"):
    # A record shaped like the night runner's out/night-refute.jsonl lines; the numbers are made up.
    return {
        "id": card, "game": game_id, "date": "2026-11-04", "ply": ply, "move_number": (ply + 1) // 2, "color": "white",
        "fen": fen_after(sans), "sweep_best_san": best, "recapture": None, "win_before": 55.0, "prior_win": 55.0,
        "balanced": True, "chips": {"C1": False, "C2_hit": False, "C3_strict": False, "C4": False}, "chip_count": 0, "c_count": 0,
        "tries": [{"uci": "f3e5", "san": "Nxe5", "check": False, "capture": True, "recapture": False, "refutation_uci": ["c6e5", "d2d4"],
                   "line_uci": ["f3e5", "c6e5", "d2d4"], "line_san": ["Nxe5", "Nxe5", "d4"], "win": 22.0, "drop": 33.0,
                   "mate_for_us": False, "gain": -2, "wins": False}],
        "clean": clean, "depth": 14, "searches": [], "dry_run": dry_run,
    }


def card(card_id, expected=TACTIC, fresh=False, balanced=False, missed=False, failed_try=False):
    return {
        "id": card_id, "expected": expected, "fresh": fresh, "balanced": balanced, "missed": missed, "failed_try": failed_try,
    }


def ids(cards):
    return [found["id"] for found in cards]


@pytest.fixture
def pool():
    cards, odds = tactic_pool([missed_knight(), found_mate()])
    return cards, odds


# --- the pool ------------------------------------------------------------------------------------

def test_every_forcing_win_becomes_a_card_misses_first(pool):
    cards, _ = pool
    knight, mate = cards
    assert ids(cards) == ["scn-g0-5", "scn-g1-7"]
    assert {key: knight[key] for key in ("expected", "best", "best_san", "line", "motif", "missed", "fresh", "free")} == {
        "expected": TACTIC, "best": "f3d4", "best_san": "Nxd4", "line": ["f3d4"], "motif": "missed_capture_simple",
        "missed": True, "fresh": True, "free": ["d4"],
    }
    assert (mate["best_san"], mate["motif"], mate["missed"], mate["fresh"]) == ("Qxf7#", "mate", False, False)


def test_the_pool_tags_no_move(monkeypatch):
    # The missed knight is a flagged move. No card reads its tag, and tagging is the slow part of a move row.
    calls = []
    real = tactic_cards.dataset.tag_move
    monkeypatch.setattr(tactic_cards.dataset, "tag_move", lambda flagged: calls.append(1) or real(flagged))
    cards, _ = tactic_pool([missed_knight(), found_mate()])
    assert ids(cards) == ["scn-g0-5", "scn-g1-7"] and not calls


def test_cards_carry_their_last_move_and_the_chip_squares(pool):
    knight, mate = pool[0]
    assert (knight["tempt"], mate["tempt"]) == (4, 2)
    assert (knight["prev_fen"], knight["setup"], knight["setup_san"]) == (fen_after(LOOSE_KNIGHT[:3]), "c6d4", "Nd4")
    assert knight["conditions"] == {"open_king": [], "loose": [["d4"]], "overloaded": [], "line": []}
    assert (mate["conditions"]["line"], mate["count"]) == ([["h5", "e8", "f7"]], 1)


def test_cards_carry_the_board_game_the_line_length_and_the_accept_threshold(pool):
    knight, mate = pool[0]
    assert {key: knight[key] for key in ("game_id", "reviewed_side", "plies", "recapture", "accept_swing")} == {
        "game_id": "g0", "reviewed_side": "white", "plies": 1, "recapture": None, "accept_swing": 6.0,
    }
    assert mate["plies"] == 1


def test_one_card_per_position_and_the_missed_copy_wins():
    cards, _ = tactic_pool([game(2, LOOSE_KNIGHT_TAKEN, lines={5: ["f3d4"]}), missed_knight()])
    assert ids(cards) == ["scn-g0-5"]
    cards, _ = tactic_pool([fork_game(2), fork_game(1, played="a3"), fork_game(3)])
    assert ids(cards) == ["scn-g1-7"]


@pytest.mark.parametrize(("side", "sans", "best", "mate_white", "mate"), [
    pytest.param("white", [*SCHOLAR[:6], "d3"], "Qxf7#", 1, 1, id="white-mates-in-one"),
    pytest.param("black", ["f3", "e5", "g4", "d6"], "Qh4#", -1, 1, id="black-mates-in-one"),
    pytest.param("white", [*LEGAL, "Nxd1"], "Bxf7+", 2, 2, id="white-mates-in-two"),
    # 3.Nxd4 wins a knight. Here White is the one who gets mated in the end.
    pytest.param("white", LOOSE_KNIGHT[:5], "Nxd4", -1, None, id="black-is-the-one-who-mates"),
    pytest.param("white", LOOSE_KNIGHT[:5], "Nxd4", None, None, id="no-mate"),
])
def test_a_card_knows_how_soon_it_mates(side, sans, best, mate_white, mate):
    ply = len(sans)
    played = game(0, sans, best={ply: best}, lines={ply: ["f3d4"]} if best == "Nxd4" else None, side=side)
    played.session.timeline[ply - 1]["mate_white"] = mate_white
    (only,), _ = tactic_pool([played])
    assert only["mate"] == mate


@pytest.mark.parametrize(("best", "loss", "missed"), [
    (True, 0.0, False), (True, 15.0, False), (False, 11.9, False), (False, 12.0, True),
], ids=["best-move", "best-move-that-cost-15", "cost-less", "cost-12"])
def test_a_card_counts_as_missed_when_the_game_move_was_a_mistake(best, loss, missed):
    # Quiet wins and checks or captures follow the same rule. For the latter it is the verdict of the habit check.
    # Even the best move can cost something, when the search after it sees more than the one before.
    quiet = fork_game(0, played="d5" if best else "a3", loss=loss)
    taking = game(1, [*LOOSE_KNIGHT[:4], "Nxd4" if best else "c3"], best={5: "Nxd4"}, lines={5: ["f3d4"]},
                  drops={5: ("mistake", loss)})
    cards, _ = tactic_pool([quiet, taking])
    assert {found["id"]: found["missed"] for found in cards} == {"scn-g0-7": missed, "scn-g1-5": missed}
    assert (principles.forcing_with_mate(last_move(taking)) == principles.MISSED) is missed


def test_a_tactic_card_is_no_failed_try_and_says_nothing_of_the_game_move():
    # As White I played 4.Qxe5+ instead of 4.Qxf7# and lost the queen.
    played = game(1, [*SCHOLAR[:6], "Qxe5+"], best={7: "Qxf7#"}, lines={7: ["h5f7"]}, drops={7: ("blunder", 40.0)})
    (only,), _ = tactic_pool([played])
    assert (only["missed"], only["failed_try"], only["note"]) == (True, False, None)


def test_the_odds_count_every_position_by_its_chip_count(pool):
    _, odds = pool
    assert sum(band["positions"] for band in odds) == 8
    assert sum(band["forcing_wins"] for band in odds) == 2
    assert [band["conditions"] for band in odds] == [0, 1, 2, 3]
    assert odds[1]["forcing_wins"] == 2


def test_a_chess_com_game_is_named_by_its_link_and_any_other_by_the_board_id():
    linked = missed_knight(url="https://www.chess.com/game/live/100000000001")
    assert game_ref(linked) == "100000000001"
    assert tactic_pool([linked])[0][0]["id"] == "scn-100000000001-5"
    headers = missed_knight()
    headers.session.headers["Link"] = "https://www.chess.com/game/daily/77"
    assert game_ref(headers) == "77"
    assert game_ref(missed_knight(url="https://lichess.org/abcd1234")) == "g0"


@pytest.mark.parametrize("link_id", [
    pytest.param("9a1b2c3d-0000-4000-8000-000000000001", id="one-digit-first"),
    pytest.param("12345678-0000-4000-8000-000000000002", id="eight-digits-first"),
    pytest.param("a1b2c3d4-0000-4000-8000-000000000003", id="letter-first"),
])
def test_a_link_id_that_is_not_all_digits_leaves_the_game_its_board_id(link_id):
    linked = missed_knight(url=f"https://www.chess.com/game/live/{link_id}")
    headers = missed_knight()
    headers.session.headers["Link"] = linked.url
    assert (game_ref(linked), game_ref(headers)) == ("g0", "g0")


@pytest.mark.parametrize("kind", ["live", "daily"])
@pytest.mark.parametrize("ending", ["", "/", "?move=12", "#x"], ids=["nothing", "slash", "query", "fragment"])
def test_a_link_number_names_the_game_whatever_follows_it(kind, ending):
    assert game_ref(missed_knight(url=f"https://www.chess.com/game/{kind}/100000000001{ending}")) == "100000000001"


def test_games_whose_link_ids_start_with_the_same_digit_keep_separate_cards():
    # The same ply in two different positions: no pool merges the cards, and only the game can tell their ids apart.
    games = [
        missed_knight(url="https://www.chess.com/game/live/9a1b2c3d-0000-4000-8000-000000000001"),
        game(1, ["d3", *LOOSE_KNIGHT_TAKEN[1:]], lines={5: ["f3d4"]},
             url="https://www.chess.com/game/live/9f8e7d6c-0000-4000-8000-000000000004"),
    ]
    assert (ids(tactic_pool(games)[0]), [card_id(each, 5) for each in games]) == (["scn-g0-5", "scn-g1-5"], ["saf-g0-5", "saf-g1-5"])


# --- quiet wins ----------------------------------------------------------------------------------

@pytest.mark.parametrize("side", ["white", "black"])
@pytest.mark.parametrize(("fen", "line", "quiet"), [
    pytest.param(*DOUBLE_ATTACK, True, id="a-double-attack"),
    pytest.param(*QUIET_MATE, True, id="a-mate-in-two"),
    # Each of the others breaks one condition and meets all the rest.
    pytest.param("6k1/5p1p/6p1/n5n1/8/8/5PPP/3Q2K1 w - - 0 1", "d1d8 g8g7 d8g5", False, id="a-check"),
    pytest.param("5rk1/5ppp/8/n5n1/8/8/3p1PPP/3Q2K1 w - - 0 1", "d1d2 g5e6 d2a5", False, id="a-capture"),
    pytest.param("8/4P3/7k/8/n7/8/8/4K3 w - - 0 1", "e7e8q a4c5 e8c8", False, id="a-promotion"),
    pytest.param("6k1/5ppp/8/8/1b1n4/8/1PP2PPP/3QK3 w - - 0 1", "c2c3 d4c6 c3b4 c6b4", False, id="out-of-check"),
    # 1.e7 queens next, but it attacks no piece and threatens no mate.
    pytest.param("8/8/4P3/8/7k/8/8/4K3 w - - 0 1", "e6e7 h4g5 e7e8q", False, id="no-threat"),
    # The rook's check comes in between, so the knight falls on the fifth half-move.
    pytest.param("1r4k1/5ppp/8/n5n1/8/7P/5PP1/3Q2K1 w - - 0 1", "d1d2 b8b1 g1h2 g5e6 d2a5", False, id="five-half-moves"),
    pytest.param("6k1/8/8/8/R3R3/8/8/7K w - - 0 1", "a4a7 g8f8 h1g2 f8g8 e4e8", False, id="a-mate-in-three"),
    # 2.Qxg5 wins a knight, and on the sixth half-move 3...Rxa1 takes one back.
    pytest.param("1r4k1/5ppp/8/n5n1/8/7P/5PP1/N2Q2K1 w - - 0 1", "d1d2 a5c4 d2g5 b8b1 g1h2 b1a1", False, id="given-back"),
    pytest.param("6k1/5ppp/8/8/r3p3/8/5PPP/3N2K1 w - - 0 1", "d1c3 a4a5 c3e4", False, id="only-a-pawn"),
])
def test_a_quiet_win_threatens_something_and_is_through_within_three_half_moves(fen, line, quiet, side):
    assert tactic_cards.quiet_win(last_move(one_move_game(fen, line, side))) is quiet


def test_without_a_stored_line_a_quiet_move_is_no_win():
    played = one_move_game(*DOUBLE_ATTACK)
    played.session.all_moves[0].best_line_uci = []
    assert tactic_cards.quiet_win(last_move(played)) is False
    assert tactic_pool([played])[0] == []


@pytest.mark.parametrize(("side", "played", "best", "best_san", "line_end"), [
    ("white", "a3", "d4d5", "d5", "d5c6"), ("black", "a6", "d5d4", "d4", "d4c3"),
])
def test_a_quiet_win_is_a_card_whether_it_was_found_or_missed(side, played, best, best_san, line_end):
    (found,), _ = tactic_pool([fork_game(0, side)])
    (missed,), _ = tactic_pool([fork_game(0, side, played=played)])
    assert [(only["missed"], only["loss"]) for only in (found, missed)] == [(False, 0.0), (True, 15.0)]
    for only in (found, missed):
        assert {key: only[key] for key in ("expected", "color", "best", "best_san", "motif", "mate", "plies", "failed_try", "note")} == {
            "expected": TACTIC, "color": side, "best": best, "best_san": best_san, "motif": "quiet", "mate": None, "plies": 3,
            "failed_try": False, "note": None,
        }
        assert only["line"][2] == line_end


@pytest.mark.parametrize("side", ["white", "black"])
@pytest.mark.parametrize(("fen", "line", "kind"), [
    pytest.param(*DOUBLE_ATTACK, "other", id="a-double-attack"),
    pytest.param("6k1/5ppp/2n1b3/8/3P4/8/5PPP/3R2K1 w - - 0 1", "d4d5 e6g4 d5c6", "fork", id="a-fork"),
    pytest.param("4k3/3q4/8/8/P7/8/8/4KB2 w - - 0 1", "f1b5 d7b5 a4b5", "pin", id="a-pin"),
    pytest.param(*QUIET_MATE, "mate", id="a-mate-in-two"),
])
def test_a_quiet_win_is_called_quiet_whatever_else_it_is(side, fen, line, kind):
    (only,), _ = tactic_pool([one_move_game(fen, line, side)])
    moves = [chess.Move.from_uci(uci) for uci in only["line"]]
    assert (tactic_kind(chess.Board(only["fen"]), moves, None, None), only["motif"]) == (kind, "quiet")


def test_a_quiet_win_counts_in_the_odds_of_its_band():
    played, without = fork_game(0), fork_game(0)
    without.session.all_moves[-1].best_line_uci = []
    (only,), odds = tactic_pool([played])
    none, plain = tactic_pool([without])
    assert none == [] and sum(band["forcing_wins"] for band in plain) == 0
    plain[only["count"]]["forcing_wins"] = 1
    assert odds == plain


@pytest.mark.parametrize("side", ["white", "black"])
@pytest.mark.parametrize(("fen", "line", "mate"), [
    pytest.param(*DOUBLE_ATTACK, None, id="a-double-attack"), pytest.param(*QUIET_MATE, 2, id="a-mate-in-two"),
])
def test_a_position_with_a_quiet_win_is_never_a_decoy(side, fen, line, mate):
    # The night run once found that no check or capture works here, which is true.
    played = one_move_game(fen, line, side)
    node = played.session.timeline[0]
    node["mate_white"] = mate and (mate if side == "white" else -mate)
    (only,), _ = tactic_pool([played])
    record = {**refute_record(only["id"], only["game"], 1, [], best=only["best_san"]), "fen": only["fen"], "color": side, "tries": []}
    assert decoy_pool([record], [played]) == []
    # Without the stored win the same record is one.
    node["mate_white"], played.session.all_moves[0].best_line_uci = None, []
    assert ids(decoy_pool([record], [played])) == [only["id"]]


# --- where the line ends --------------------------------------------------------------------------

def _moves(fen, ucis):
    return chess.Board(fen), [chess.Move.from_uci(uci) for uci in ucis]


def test_a_free_piece_completes_on_the_first_move():
    board, moves = _moves("4k3/8/8/3n4/8/8/3Q4/4K3 w - - 0 1", ["d2d5", "e8e7", "d5d4", "e7e6", "e1e2", "e6e7"])
    assert tactic_plies(board, moves) == 1


def test_a_fork_completes_when_the_forked_piece_falls():
    board, moves = _moves("r3k3/8/8/1N6/8/8/8/4K3 w - - 0 1", ["b5c7", "e8d7", "c7a8", "d7c8", "e1e2", "c8b8"])
    assert tactic_plies(board, moves) == 3


def test_a_mate_completes_on_the_mating_move_even_past_six_plies():
    board, moves = _moves(fen_after(SCHOLAR[:6]), ["h5f7"])
    assert tactic_plies(board, moves) == 1
    long_mate = "6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1"
    board, moves = _moves(long_mate, ["g1f1", "g8h8", "f1e1", "h8g8", "e1d1", "g8h8", "a1a8"])
    assert tactic_plies(board, moves) == 7


def test_a_win_that_does_not_hold_falls_back_to_the_last_move_in_six_plies():
    # 1.Qxd5 takes the knight, but the d8 rook takes the queen two moves later, so no move in six plies keeps the win.
    board, moves = _moves("3rk3/8/8/3n4/8/8/3Q4/3K4 w - - 0 1", ["d2d5", "e8e7", "d1e1", "d8d5", "e1e2", "d5e5"])
    assert tactic_plies(board, moves) == 5


# --- odds lines ----------------------------------------------------------------------------------

ODDS = [{"conditions": 0, "positions": 7296, "forcing_wins": 374}, {"conditions": 1, "positions": 3382, "forcing_wins": 596},
        {"conditions": 2, "positions": 1063, "forcing_wins": 345}, {"conditions": 3, "positions": 0, "forcing_wins": 0}]


def test_the_odds_line_names_the_band_its_share_and_counts():
    assert odds_line(ODDS, 1) == "With 1 condition, 18% of your positions had a tactic (596/3382)."
    assert odds_line(ODDS, 2) == "With 2 conditions, 32% of your positions had a tactic (345/1063)."


def test_three_or_four_share_the_top_band_and_an_empty_band_says_so():
    assert odds_line(ODDS, 4) == "With 3+ conditions: no positions in your games yet."


# --- decoys from the night run -------------------------------------------------------------------

@pytest.fixture
def night(tmp_path):
    path = tmp_path / "night-refute.jsonl"
    records = [
        refute_record("scn-g3-5", "g3", 5, QUIET[:4]),
        refute_record("scn-g4-5", "g4", 5, QUIET[:4], clean=False),
        refute_record("scn-g5-5", "g5", 5, QUIET[:4], dry_run=True),
        refute_record("scn-g9-5", "g9", 5, QUIET[:4]),
    ]
    path.write_text(
        "\n".join(json.dumps(record) for record in records[:2]) + "\n{not json\n"
        + "\n".join(json.dumps(record) for record in records[2:]) + "\n",
        encoding="utf-8",
    )
    return path


def test_the_reader_skips_broken_lines_and_dry_runs(night, tmp_path):
    assert [record["id"] for record in read_refutations(str(night))] == ["scn-g3-5", "scn-g4-5", "scn-g9-5"]
    assert read_refutations(str(tmp_path / "missing.jsonl")) == []


def test_the_refutations_file_follows_the_data_folder_of_the_run(night, tmp_path, monkeypatch):
    # --data-dir changes the folder after the modules are imported.
    copy = tmp_path / "copy" / "puzzles" / "tactic-refutations.jsonl"
    copy.parent.mkdir(parents=True)
    copy.write_bytes(night.read_bytes())
    assert read_refutations() == []
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path / "copy"))
    assert refutations_path() == str(copy)
    assert len(read_refutations()) == 3


def test_only_clean_cards_of_loaded_games_become_decoys(night):
    games = [game(3, QUIET), game(4, QUIET)]
    (decoy,) = decoy_pool(read_refutations(str(night)), games)
    assert {key: decoy[key] for key in ("id", "expected", "best", "best_san", "setup", "setup_san", "balanced", "fresh", "missed", "count")} == {
        "id": "scn-g3-5", "expected": NO_TACTIC, "best": "f1b5", "best_san": "Bb5", "setup": "b8c6", "setup_san": "Nc6",
        "balanced": True, "fresh": False, "missed": False, "count": 0,
    }
    assert [found["line_san"] for found in decoy["tries"]] == [["Nxe5", "Nxe5", "d4"]]
    assert (decoy["game_id"], decoy["accept_swing"]) == ("g3", 6.0)


@pytest.mark.parametrize(("side", "sans", "best", "wins", "loss"), [
    ("white", [*QUIET[:4], "a3"], "Bb5", (62.0, 48.0), 14.0),
    ("black", ["e4", "e5", "Nf3", "a6"], "Nc6", (48.0, 43.1), 4.9),
    ("black", ["e4", "e5", "Nf3", "Nc6"], "Nc6", (48.0, 49.5), 0.0),
], ids=["white", "black", "nothing-lost"])
def test_a_decoy_knows_the_win_chance_and_what_the_game_move_cost(side, sans, best, wins, loss):
    played = synthetic_game(3, side, sans)
    review = tactic_cards.review_at(played, len(sans))
    review.win_before, review.win_after = wins
    record = {**refute_record("scn-g3", "g3", len(sans), sans[:-1], best=best), "color": side, "tries": []}
    (decoy,) = decoy_pool([record], [played])
    assert (decoy["win_before"], decoy["loss"]) == (wins[0], loss)


def test_a_decoy_whose_best_move_takes_back_on_their_capture_square_is_left_out():
    games = [game(6, TAKE_BACK), game(3, QUIET)]
    records = [refute_record("scn-g6-5", "g6", 5, TAKE_BACK[:4], best="Nxe4"), refute_record("scn-g3-5", "g3", 5, QUIET[:4])]
    assert ids(decoy_pool(records, games)) == ["scn-g3-5"]
    assert tactic_cards.plain_recapture(records[0], games[0])
    assert not tactic_cards.plain_recapture(records[1], games[1])


@pytest.mark.parametrize(("line", "kept"), [
    pytest.param(["f1b5", "c6b4", "c2c3", "b4d3", "b5d3"], False, id="wins-a-knight"),
    pytest.param(["f1b5", "g8e7", "f3e5", "h7h6", "e5f7"], False, id="wins-two-pawns"),
    pytest.param(["f1b5", "a7a6", "b5c6", "d7c6", "f3e5"], True, id="wins-one-pawn"),
])
def test_a_decoy_whose_quiet_best_move_wins_material_is_left_out(line, kept):
    # No check or capture works here, but "No tactic" would be the wrong answer when 3.Bb5 wins a piece.
    record = refute_record("scn-g3-5", "g3", 5, QUIET[:4])
    assert ids(decoy_pool([record], [game(3, QUIET, lines={5: line})])) == (["scn-g3-5"] if kept else [])


@pytest.mark.parametrize(("side", "mate_white", "kept"), [
    ("white", 4, False), ("white", -4, True), ("black", -4, False), ("black", 4, True),
])
def test_a_decoy_with_a_mate_for_the_side_to_move_is_left_out(side, mate_white, kept):
    sans = QUIET if side == "white" else QUIET[:4]
    played = synthetic_game(3, side, sans)
    played.session.timeline[len(sans) - 1]["mate_white"] = mate_white
    record = {**refute_record("scn-g3", "g3", len(sans), sans[:-1], best=sans[-1]), "color": side, "tries": []}
    assert ids(decoy_pool([record], [played])) == (["scn-g3"] if kept else [])


def test_a_decoy_of_a_game_reviewed_from_the_other_side_has_no_line_to_check():
    record = refute_record("scn-g3-5", "g3", 5, QUIET[:4])
    (decoy,) = decoy_pool([record], [synthetic_game(3, "black", QUIET)])
    assert (decoy["loss"], decoy["failed_try"], decoy["note"]) == (None, False, None)


@pytest.mark.parametrize(("sans", "wins", "failed", "note"), [
    ([*QUIET[:4], "Nxe5"], (70.0, 12.0), True, "In the game you played Nxe5, and your win chance fell from 70% to 12%."),
    ([*QUIET[:4], "Nxe5"], (55.4, 43.4), True, "In the game you played Nxe5, and your win chance fell from 55% to 43%."),
    ([*QUIET[:4], "Nxe5"], (55.0, 43.1), False, None),
    (["e4", "f6", "d4", "d6", "Qh5+"], (70.0, 12.0), True, "In the game you played Qh5+, and your win chance fell from 70% to 12%."),
    ([*QUIET[:4], "a3"], (62.0, 48.0), False, "In the game you played a3, and your win chance fell from 62% to 48%."),
], ids=["a-capture", "just-12", "less-than-12", "a-check", "a-quiet-mistake"])
def test_a_decoy_knows_the_real_mistake_of_the_game_and_whether_it_was_a_try(sans, wins, failed, note):
    # The record is one of the old night runs, which knew nothing of the game move.
    record = {**refute_record("scn-g3-5", "g3", 5, sans[:4], best="Be2"), "tries": []}
    (decoy,) = decoy_pool([record], [game(3, sans, wins={5: wins})])
    assert (decoy["failed_try"], decoy["note"]) == (failed, note)


def test_a_game_without_a_link_joins_its_decoy_by_position_when_only_it_has_that_position():
    # The night run names the game by its Chess.com id; this board game has no link, so the id can't match.
    record = refute_record("scn-100000000002-5", "100000000002", 5, QUIET[:4])
    (decoy,) = decoy_pool([record], [game(3, QUIET), game(6, TAKE_BACK)])
    assert (decoy["id"], decoy["game_id"]) == ("scn-100000000002-5", "g3")
    # Two link-less games reach the same position at the same ply: no guess.
    assert decoy_pool([record], [game(3, QUIET), game(4, QUIET)]) == []
    # A linked game is never matched by position, only by its id.
    assert decoy_pool([record], [game(3, QUIET, url="https://www.chess.com/game/live/1")]) == []


# --- old scan cards and the daily mix ------------------------------------------------------------

def test_old_scan_cards_without_a_forcing_win_are_left_out_of_the_mix(pool):
    cards, _ = pool
    assert "scn-g0-5" in ids(cards)
    assert "scn-g7-9" not in ids(cards)
    assert "scn-g7-9" not in ids(daily_mix(cards, {}, TODAY))


def _mix_pool(fresh=5, rest=3, balanced=6, other=2):
    cards = [card(f"scn-f{n}", fresh=True, missed=n in (2, 4)) for n in range(fresh)]
    cards += [card(f"scn-r{n}", missed=n == 1) for n in range(rest)]
    cards += [card(f"scn-b{n}", NO_TACTIC, balanced=True) for n in range(balanced)]
    cards += [card(f"scn-o{n}", NO_TACTIC) for n in range(other)]
    return cards


def test_five_tactics_with_three_fresh_and_five_balanced_decoys_misses_first():
    picked = daily_mix(_mix_pool(), {}, TODAY, KST)
    assert ids(picked) == sorted(["scn-f2", "scn-f4", "scn-f0", "scn-r1", "scn-r0", "scn-b0", "scn-b1", "scn-b2", "scn-b3", "scn-b4"])


def test_short_groups_are_filled_from_the_other_side():
    picked = ids(daily_mix(_mix_pool(fresh=2, balanced=3), {}, TODAY, KST))
    assert sorted(found for found in picked if found.startswith(("scn-f", "scn-r"))) == ["scn-f0", "scn-f1", "scn-r0", "scn-r1", "scn-r2"]
    assert sorted(found for found in picked if found.startswith(("scn-b", "scn-o"))) == ["scn-b0", "scn-b1", "scn-b2", "scn-o0", "scn-o1"]


def test_answered_cards_wait_their_turn_and_wrong_answers_come_back_first():
    yesterday = "2026-12-02T10:00:00Z"
    attempts = {"scn-f2": [{"at": yesterday, "ok": True}], "scn-f4": [{"at": yesterday, "ok": False}],
                "scn-f0": [{"at": yesterday, "ok": True}], "scn-f1": [{"at": yesterday, "ok": True}]}
    picked = ids(daily_mix(_mix_pool(), attempts, TODAY, KST))
    # f3 is the only fresh card not yet served. Of the served ones, f4 was answered wrong and comes next,
    # then f2, a miss in the game, ahead of f0 and f1.
    assert sorted(found for found in picked if found.startswith("scn-f")) == ["scn-f2", "scn-f3", "scn-f4"]


def test_cards_answered_today_stay_in_todays_list():
    # 19:00 UTC on 12-02 is 04:00 on 12-03 in Korea, after the 03:00 start of the training day.
    attempts = {"scn-f3": [{"at": "2026-12-02T19:00:00Z", "ok": True}], "scn-o1": [{"at": "2026-12-02T19:30:00Z", "ok": False}]}
    picked = ids(daily_mix(_mix_pool(), attempts, TODAY, KST))
    assert "scn-f3" in picked and "scn-o1" in picked
    assert len(picked) == 10
    assert sum(1 for found in picked if found.startswith("scn-f")) == 3
    assert sum(1 for found in picked if found.startswith("scn-b")) == 4


@pytest.mark.parametrize(("missed", "tactics", "decoys"), [
    ("r0 r2", "f0 f2 f4 r0 r2", "b0 b1 b2 b3 b4"),
    ("f0 f1 f3", "f0 f1 f3 r0 r1", "b0 b1 b2 b3 b4"),
    ("f0 f1 f2 f3", "f0 f1 f2 f3 r1", "b0 b1 b2 b3 b4"),
    ("o1 r2 o0", "f0 f2 f4 r1 r2", "b0 b1 b2 o0 o1"),
], ids=["not-fresh", "fresh", "four-fresh", "decoys-too"])
def test_missed_cards_are_in_the_mix_and_count_toward_the_fresh_share(missed, tactics, decoys):
    picked = ids(daily_mix(_mix_pool(), {}, TODAY, KST, [f"scn-{name}" for name in missed.split()]))
    assert picked == sorted(f"scn-{name}" for name in f"{tactics} {decoys}".split())


@pytest.mark.parametrize(("answered", "tactics"), [
    ("f0 f1 r0", "f0 f1 f3 r0 r2"),
    ("f0 f1 f2 r0 r1", "f0 f1 f2 r0 r1"),
], ids=["two-places-left", "all-five-answered"])
def test_missed_cards_only_take_the_places_an_already_begun_day_has_left(answered, tactics):
    # Without the order of the missed cards f4 and r1, misses in the game, would take the two places.
    attempts = {f"scn-{name}": [{"at": "2026-12-03T10:00:00Z", "ok": True}] for name in answered.split()}
    picked = ids(daily_mix(_mix_pool(), attempts, TODAY, KST, ["scn-r2", "scn-f3", "scn-f4", "scn-r1"]))
    assert [found for found in picked if found[4] in "fr"] == [f"scn-{name}" for name in tactics.split()]


@pytest.mark.parametrize(("failed", "others", "dealt"), [
    (5, 5, "t0 t1 t2 b0 b1"), (2, 5, "t0 t1 b0 b1 b2"), (0, 6, "b0 b1 b2 b3 b4"), (6, 1, "t0 t1 t2 t3 b0"), (6, 0, "t0 t1 t2 t3 t4"),
], ids=["three-and-two", "two-are-left", "none", "one-other", "only-failed-tries"])
def test_three_of_the_five_decoys_are_failed_tries(failed, others, dealt):
    # Every other decoy tempts more, so by the score alone no failed try would come.
    cards = [dict(card(f"scn-b{n}", NO_TACTIC), tempt=9 - n) for n in range(others)]
    cards += [dict(card(f"scn-t{n}", NO_TACTIC, failed_try=True), tempt=0) for n in range(failed)]
    assert ids(daily_mix(cards, {}, TODAY, KST)) == sorted(f"scn-{name}" for name in dealt.split())


def test_the_three_failed_tries_stay_the_same_while_the_day_is_played():
    cards = [dict(card(f"scn-b{n}", NO_TACTIC), tempt=9) for n in range(5)]
    cards += [dict(card(f"scn-t{n}", NO_TACTIC, failed_try=True), tempt=0) for n in range(5)]
    day = ids(daily_mix(cards, {}, TODAY, KST))
    for order in itertools.permutations(day):
        attempts = {}
        for card_id in order:
            attempts[card_id] = [{"at": "2026-12-02T19:00:00Z", "ok": True}]
            assert ids(daily_mix(cards, attempts, TODAY, KST)) == day


def test_the_board_counts_days_in_its_own_local_zone_by_default():
    # 00:30 local time belongs to the training day that started at 03:00 the day before.
    local = datetime.datetime(2026, 12, 3, 0, 30).astimezone()
    attempts = {"scn-f3": [{"at": local.isoformat(), "ok": True}]}
    assert "scn-f3" in ids(daily_mix(_mix_pool(), attempts, config.training_day(local)))
    assert "scn-f3" in ids(daily_mix(_mix_pool(), attempts, datetime.date(2026, 12, 2)))


@pytest.mark.parametrize(("fen", "count", "score"), [
    pytest.param(chess.STARTING_FEN, 0, 0, id="no-terms"),
    pytest.param("4k3/8/8/8/8/8/R7/4K3 w - - 0 1", 0, 1, id="check-only"),
    pytest.param("4k3/8/8/3p4/2P5/8/8/4K3 w - - 0 1", 0, 0, id="loose-pawn-capture"),
    pytest.param("4k3/8/4p3/3n4/8/8/3Q4/4K3 w - - 0 1", 1, 2, id="piece-capture-defended"),
    pytest.param("3rk3/8/4p3/3n4/2P5/8/8/4K3 w - - 0 1", 0, 3, id="cheaper-capture-hanging"),
    pytest.param("4r2k/8/8/8/8/3n4/4P3/4K3 w - - 0 1", 1, 3, id="hanging-but-capture-pinned"),
    pytest.param("4k3/4p3/8/3n4/8/8/3QR3/4K3 w - - 0 1", 3, 6, id="conditions-capped-at-two"),
])
def test_scan_tempt_terms(fen, count, score):
    board = chess.Board(fen)
    assert board.is_valid()
    assert tactic_cards.condition_count(tactic_cards.chip_conditions(board)) == count
    assert tactic_cards.scan_tempt(board, count) == score


def test_hidden_refutation_uses_largest_capture_then_first_check():
    board = chess.Board("4k3/8/4p3/3n2p1/8/8/3Q4/R3K3 w - - 0 1")

    def stored(uci, reply):
        move = board.parse_uci(uci)
        after = board.copy()
        after.push(move)
        return {"uci": uci, "check": after.is_check(), "refutation_uci": [after.parse_uci(reply).uci()]}

    check = stored("a1a8", "e8f7")
    pawn = stored("d2g5", "e8f8")
    knight = stored("d2d5", "e6d5")
    quiet = stored("e1f1", "e8f8")
    assert not tactic_cards.hidden_refutation(board, [quiet])
    assert tactic_cards.hidden_refutation(board, [quiet, check])
    assert not tactic_cards.hidden_refutation(board, [check, pawn, knight])
    assert not tactic_cards.hidden_refutation(board, [pawn, dict(knight, refutation_uci=[])])
    assert tactic_cards.hidden_refutation(board, [check, pawn, stored("d2d5", "e8e7")])
    # The board shows the same try: the largest capture, then the first check, and never a quiet move.
    for tries, tempting in (
        ([], None), ([quiet], None), ([quiet, check], check), ([check, pawn, knight], knight), ([pawn, dict(pawn), check], pawn),
    ):
        assert tactic_cards.tempting_try(board, tries) is tempting


def test_decoy_pool_scores_the_call_position_and_stored_reply():
    g = game(3, QUIET)
    record = refute_record("scn-g3-5", "g3", 5, QUIET[:4])
    assert decoy_pool([record], [g])[0]["tempt"] == 0
    record["tries"][0]["refutation_uci"] = ["g8f6"]
    assert decoy_pool([record], [g])[0]["tempt"] == 2
    board = chess.Board("4k3/4p3/8/3n4/8/8/3QR3/4K3 w - - 0 1")
    tries = [{"uci": "d2d5", "refutation_uci": ["e8f8"]}]
    assert tactic_cards.scan_tempt(board, tactic_cards.condition_count(tactic_cards.chip_conditions(board)), tries) == 8


def test_daily_decoys_rank_by_attempts_tempt_balance_and_file_order(monkeypatch):
    specs = [("low", 1, True), ("unbalanced", 3, False), ("first", 3, True),
             ("second", 3, True), ("high", 8, False), ("tried", 8, True), ("twice", 8, True)]
    cards = [dict(card(cid, NO_TACTIC, balanced=bal), tempt=t) for cid, t, bal in specs]
    old = {"at": "2026-12-01T12:00:00Z", "ok": False}
    attempts = {"tried": [old], "twice": [old, old]}
    ranked = ["high", "first", "second", "unbalanced", "low", "tried", "twice"]
    with monkeypatch.context() as patch:
        for slots in range(1, len(cards) + 1):
            patch.setattr(tactic_cards, "DAILY_DECOYS", slots)
            assert ids(daily_mix(cards, attempts, TODAY, KST)) == sorted(ranked[:slots])
    chosen = ids(daily_mix(cards, attempts, TODAY, KST))
    assert chosen == sorted(ranked[:5])
    for cid in chosen:
        attempts[cid] = [{"at": "2026-12-03T12:00:00Z", "ok": True}]
        assert ids(daily_mix(cards, attempts, TODAY, KST)) == chosen
