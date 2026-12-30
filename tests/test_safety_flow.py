"""The Safety source through the board's routes: cards built from synthetic games (an unsafe move from each
game, paired with a safe move of the same game), served without their answer, answered Safe or Unsafe and the
piece you lose, the attempt history, the serving order, the day line, the stats, the rating left alone and the
`attempts` command. Stockfish must never start: Safety cards come from the cached analysis only. No network."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import shutil
import subprocess
import time
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import chess
import chess.engine
import pytest
from fastapi.testclient import TestClient

from server import config
from server.core import puzzle_rating
from server.core import puzzle_safety as ps
from server.core import puzzle_scan
from server.core import puzzle_session
from server.insights import __main__ as insights_cli
from server.insights import explainer, tactic_cards
from server.web import app as app_module
from server.web import routes_puzzles as rp
from test_deck_flow import assert_preview_is_the_next_card, play_fourteen_days, preview, set_engine
from test_insights_openings import synthetic_game

ITALIAN = ["e4", "e5", "Nf3", "Nc6", "Bc4", "Bc5", "c3", "Nf6", "d3", "d6", "O-O", "O-O", "h3", "h6", "Nbd2", "a6",
           "Ng5", "hxg5"]
SCHOLAR = ["e4", "e5", "Bc4", "Nc6", "Qh5", "Nf6", "Qxf7#"]
HUNG, BEST, PLAYED, MATED = "saf-g1-17", "saf-g1-13", "saf-g1-15", "saf-g2-6"
NOT_SAFE = "Not safe. You are the opponent now: play the move that punishes it."
NOT_THAT_PIECE = "Not that piece. You are the opponent now: play the move that punishes it."


def italian_game():
    # White's 9.Ng5 hangs the knight to 9...hxg5. 7.h3 is an inaccuracy whose best line, 7.Nbd2 Bxf2+, lets White
    # take back; 8.Nbd2 is a quiet move that loses nothing.
    game = synthetic_game(1, "white", ITALIAN, drops={13: ("inaccuracy", 6.0), 17: ("blunder", 30.0)},
                          best={13: "Nbd2", 17: "Re1"})
    lines = {13: ["b1d2", "c5f2"], 17: ["f1e1"]}
    for review in game.session.all_moves:
        review.best_line_uci = lines.get(review.ply, [])
        review.seconds_spent = 12.0
    game.session.timeline[17]["best_uci"] = "h6g5"
    return game


def scholar_game():
    # Black's 3...Nf6 allows 4.Qxf7# from a won position, so it is a thrown win.
    game = synthetic_game(2, "black", SCHOLAR, drops={6: ("blunder", 80.0)}, best={6: "g6"})
    for review in game.session.all_moves:
        if review.ply == 6:
            review.win_before, review.win_after = 80.0, 0.0
            review.best_line_uci = ["g7g6"]
    game.session.timeline[6]["best_uci"] = "h5f7"
    return game


FORK = "6k1/8/8/8/1n6/8/P6P/R3K3 w - - 0 1"
QUEEN = "r4rk1/ppp2ppp/5n2/2b1Q3/8/2N5/PPP2PPP/R1BR2K1 w - - 0 14"
KNIGHT = "6k1/pp3ppp/2p5/8/8/2N5/PP3PPP/6K1 w - - 0 20"
MISSED = "6k1/pp3ppp/2p5/8/4n3/2N5/PP3PPP/6K1 w - - 0 20"
EXCHANGE = "r3r1k1/pp3ppp/8/3N4/8/8/PP3PPP/3R2K1 b - - 0 24"
TRADE = "3q2k1/pp1r1ppp/5n2/8/8/2N1N3/PP3PPP/3R2K1 w - - 0 22"
LADDER = "6k1/8/8/1r6/r7/8/5K1P/8 w - - 0 41"
MATE_IN_THREE = "Rb3+ Ke2 Ra2+ Kd1 Rb1#"


def _mistake(fen, played, best, line, loss=30.0):
    board = chess.Board(fen)
    side = "white" if board.turn else "black"
    game = synthetic_game(1, side, [played], fen=fen, drops={1: ("mistake", loss)}, best={1: best})
    review, = game.session.mistakes
    review.best_line_uci = [board.parse_san(best).uci()]
    board.push_san(played)
    if line:
        review.comment = f"Played line: {line}."
        game.session.timeline[1]["best_uci"] = board.parse_san(line.split()[0]).uci()
    return game


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(rp, "_has_engine", lambda: True)
    # 13 and 14 December begin with a place for an unsafe and one for a safe card, which is the order of this pool.
    monkeypatch.setattr(ps, "_now", lambda: datetime(2026, 12, 13, 10, 0).astimezone())
    games = [italian_game(), scholar_game()]
    monkeypatch.setattr(ps.dataset, "load_games", lambda: (games, {}))
    monkeypatch.setattr(ps.dataset, "history_key", lambda: ("synthetic",))
    monkeypatch.setattr(ps, "_POOL", {})

    def no_engine(path):
        raise AssertionError("Safety must not start the engine")

    monkeypatch.setattr(chess.engine.SimpleEngine, "popen_uci", no_engine)
    puzzle_session.clear_current()
    yield TestClient(app_module.create_app())
    puzzle_session.clear_current()


def _next(client):
    return client.get("/api/puzzle/next", params={"source": "safety"})


def _answer(client, card_id, call, square=None):
    return client.post("/api/puzzle/answer", json={"id": card_id, "call": call, "square": square})


def _proof(client, card_id, uci):
    return client.post("/api/puzzle/move", json={"id": card_id, "uci": uci})


def _show(client, card_id):
    return client.post("/api/puzzle/giveup", json={"id": card_id})


def _history(card_id):
    return puzzle_rating.load_state()["quizzes"]["safety"][card_id]["history"]


def _card(card_id):
    return next(card for card in ps.pool()["cards"] if card["id"] == card_id)


# --- the cards -------------------------------------------------------------------------------------

def test_each_unsafe_move_is_paired_with_one_safe_move_of_its_game_and_thrown_wins_come_first(board):
    cards = ps.pool()["cards"]
    assert [(card["id"], card["expected"], card["pair"]) for card in cards] == [
        (MATED, "unsafe", None), (BEST, "safe", HUNG), (HUNG, "unsafe", None)]
    assert ps.pool()["held"] == {}


def test_deciding_days_include_only_rapid_losses_and_use_the_local_cutoff(board):
    games, _ = ps.dataset.load_games()
    games[1].session.result = "1-0"
    games[1].played = ps._now().replace(hour=2, minute=30)
    games.append(synthetic_game(3, "white", ITALIAN, outcome="draw"))
    games.append(synthetic_game(4, "white", ITALIAN, outcome="loss", speed="blitz"))
    games.append(synthetic_game(5, "white", ["e4"], outcome="loss"))
    assert ps.pool()["deciding"] == {MATED: "2026-12-12", "saf-g5-1": "2026-11-06"}


def test_a_hung_piece_card_names_the_lost_piece_and_its_line(board):
    card = _card(HUNG)
    assert (card["move"], card["move_san"], card["kind"], card["tags"], card["thrown_win"]) == (
        "f3g5", "Ng5", "hung_piece", ["hung a piece", "your move created it"], False)
    assert card["origin"] == "created"
    assert card["squares"] == ["f3", "g5"] and card["line"] == ["h6g5"] and card["line_san"] == ["hxg5"]
    assert card["explain"] == "After your move in the game (Ng5) you lose a knight. Your winning chances drop from 55% to 25%."
    assert (card["prev_fen"] is not None, card["setup"], card["setup_san"]) == (True, "a7a6", "a6")
    assert card["note"] == "In the game you played Ng5 in 12s."


def test_losing_two_knights_for_a_bishop_leaves_one_knight_short():
    before = chess.Board("4k3/3b4/8/2N2N2/8/8/8/4K3 w - - 0 1")
    after = before.copy()
    for uci in ("c5d7", "e8d7", "f5e7", "d7e7"):
        after.push_uci(uci)
    short, extra = explainer.lost_and_gained(before, after, chess.WHITE)
    assert (short, extra) == ({chess.KNIGHT: 1}, {})
    assert ps.played_text("Nxd7", False, -3, short, extra, {}) == "After your move in the game (Nxd7) you lose a knight."


def test_an_allowed_mate_card_marks_the_king(board):
    card = _card(MATED)
    assert (card["kind"], card["tags"], card["thrown_win"], card["squares"], card["line_san"]) == (
        "allowed_mate", ["allowed mate", "their threat was already there", "their reply was a check"], True, ["e8", "f7"], ["Qxf7#"])
    assert card["origin"] == "already"
    assert card["explain"] == "After your move in the game (Nf6) you get mated. They mate in 1."


def test_a_flagged_move_gives_a_safe_card_from_the_engines_best_move(board):
    card = _card(BEST)
    assert card["origin"] is None
    assert (card["move"], card["move_san"], card["squares"], card["line"]) == ("b1d2", "Nbd2", [], ["c5f2"])
    assert card["explain"] == (
        "Safe. It is the engine's best move, so your winning chances stay at 55%. "
        "After it nothing hangs and there is no mate in one.")
    assert card["note"] == "In the game you played h3 in 12s."


def test_an_unflagged_quiet_move_is_a_safe_candidate_without_a_reply():
    game = italian_game()
    unsafe, safe, held = ps.game_cards(game)
    assert [card["id"] for card in unsafe] == [HUNG] and not held
    played = next(card for card in safe if card["id"] == PLAYED)
    assert (played["move"], played["move_san"], played["line"]) == ("b1d2", "Nbd2", [])
    assert played["explain"] == (
        "Safe. After this move nothing hangs and there is no mate in one. Your winning chances stay at 55%.")


def test_the_cards_of_a_game_tag_each_flagged_move_once(monkeypatch):
    calls = []
    real = ps.dataset.tag_move
    monkeypatch.setattr(ps.dataset, "tag_move", lambda flagged: calls.append(flagged.move_uci) or real(flagged))
    monkeypatch.setattr(ps.dataset, "old_tags", lambda review, base: calls.append("old_tags"))
    monkeypatch.setattr(ps.dataset, "reply_is_fork", lambda flagged: calls.append("reply_is_fork"))
    unsafe, safe, _ = ps.game_cards(italian_game())
    assert [card["id"] for card in unsafe] == [HUNG] and safe
    assert calls == ["h2h3", "f3g5"]


def test_safe_cards_are_built_only_for_a_game_with_an_unsafe_card(monkeypatch):
    # A safe card is only ever the partner of an unsafe card of its game.
    calls = []
    real = ps.safe_card
    monkeypatch.setattr(ps, "safe_card", lambda cand: calls.append(cand["ply"]) or real(cand))
    held = scholar_game()
    held.session.timeline[6].update(best_uci="h5f3", mate_white=1)
    assert ps.game_cards(held) == ([], [], {"engine": 1}) and not calls
    unsafe, _, _ = ps.game_cards(italian_game())
    # The unsafe move on ply 17 is not asked again, the inaccuracy on ply 13 is.
    assert [card["id"] for card in unsafe] == [HUNG] and calls == [1, 3, 5, 7, 9, 11, 13, 15]


def test_a_flagged_move_at_the_end_of_the_timeline_gives_no_card():
    # 10.Qh5 hangs the queen, but the timeline stops before the position after it.
    game = synthetic_game(1, "white", [*ITALIAN, "Qh5"], drops={17: ("blunder", 30.0), 19: ("blunder", 30.0)})
    game.session.timeline[17]["best_uci"] = "h6g5"
    game.session.all_moves[-1].comment = "Played line: Nxh5."
    assert game.session.timeline.pop()["node"] == 19
    assert ps.dataset.move_rows(game)[-1]["tag"] == "hung_piece"
    unsafe, _, held = ps.game_cards(game)
    assert [card["ply"] for card in unsafe] == [17] and not held
    assert ps.prepare_targets([game], {}) == []


@pytest.mark.parametrize(("fen", "played", "best", "line", "tag", "squares"), [
    (FORK, "h3", "Kd2", "Nc2+ Ke2 Nxa1", "allowed_fork", ["a1"]),
    (QUEEN, "a3", "Be3", "Bxf2+ Kxf2 Ng4+ Kg1 Nxe5", "delayed_material", ["e5"]),
    (MISSED, "Nd5", "Nxe4", "h6 h3 a6 h4 cxd5", "missed_tactic", ["c3", "d5"]),
    (KNIGHT, "Nd5", "Ne4", "h6 h3 a6 h4 cxd5", "delayed_material", ["c3", "d5"]),
])
def test_material_proofs_at_the_mistake_limit(fen, played, best, line, tag, squares):
    game = _mistake(fen, played, best, line, loss=12.0)
    assert ps.dataset.session_tags(game.session)[1].primary == tag
    (card,), held = ps.safety_pool([game])
    assert not held and (card["kind"], card["squares"], card["line_san"]) == ("hung_piece", squares, line.split())
    assert ps.needs_two_moves(card)
    assert ps.prepare_targets([game], {}) == []


def test_the_games_limit_only_applies_to_other_tags():
    assert ps.TAGS == ("hung_piece", "allowed_mate")
    game = _mistake(FORK, "h3", "Kd2", "Nc2+ Ke2 Nxa1", loss=11.9)
    assert ps.game_cards(game) == ([], [], {})
    game.thresholds = [5.0, 11.9, 18.0]
    assert len(ps.game_cards(game)[0]) == 1
    for game in (italian_game(), scholar_game()):
        review = game.session.mistakes[-1]
        review.win_after = review.win_before - 6.0
        assert [card["ply"] for card in ps.game_cards(game)[0]] == [review.ply]


@pytest.mark.parametrize(("fen", "line", "tag"), [
    (QUEEN, "Bxf2+ Kxf2 Ng4+", "king_safety"),
    (QUEEN, "h6", "positional"),
    (QUEEN, "", "other"),
    (QUEEN.replace("0 14", "0 1"), "h6", "opening_inaccuracy"),
])
def test_a_stored_proof_counts_for_any_tag(fen, line, tag):
    game = _mistake(fen, "a3", "Be3", line)
    assert ps.dataset.session_tags(game.session)[1].primary == tag
    reply = ["c5f2", "g1f2", "f6g4", "f2g1", "g4e5"]
    (card,), held = ps.safety_pool([game], {(game.game_id, "white", 1): reply})
    assert not held and (card["kind"], card["line"], card["squares"]) == ("hung_piece", reply, ["e5"])


@pytest.mark.parametrize(("fen", "played", "best", "line"), [
    (EXCHANGE, "h6", "Red8", "Nc7 Rac8 Nxe8 Rxe8"),
    (TRADE, "Ncd5", "Rxd7", "Nxd5 Nxd5 Rxd5 Rxd5 Qxd5"),
])
def test_long_material_proofs_require_a_tag_other_than_mate(fen, played, best, line):
    game = _mistake(fen, played, best, line)
    assert ps.dataset.session_tags(game.session)[1].primary == "hung_piece"
    (card,), held = ps.safety_pool([game])
    assert not held and card["line_san"] == line.split()
    assert ps.needs_two_moves(card) is (fen == EXCHANGE)
    game.session.timeline[1]["mate_white"] = 3 if game.session.player == "black" else -3
    assert ps.dataset.session_tags(game.session)[1].primary == "allowed_mate"
    assert ps.safety_pool([game]) == ([], {"long": 1})


@pytest.mark.parametrize(("line", "kind", "shown"), [
    ("Rxa2 f4 Ra1#", "allowed_mate", "Rxa2 f4 Ra1#"),
    ("Rxa2 f4 Ra3 f5 Ra1#", "hung_piece", "Rxa2"),
    ("Ra3 f4 Ra5 f5 Rxa2 f6 Ra1#", "hung_piece", "Ra3 f4 Ra5 f5 Rxa2"),
])
def test_a_stored_mate_only_takes_precedence_in_time(line, kind, shown):
    game = _mistake("r7/8/1k6/8/8/8/R4PPP/7K w - - 0 1", "f3", "h3", "Kb5")
    assert ps.dataset.session_tags(game.session)[1].primary == "endgame_technique"
    board = chess.Board(game.session.mistakes[0].fen_after)
    reply = [board.push_san(san).uci() for san in line.split()]
    assert board.is_checkmate()
    (card,), held = ps.safety_pool([game], {(game.game_id, "white", 1): reply})
    assert not held and (card["kind"], card["line_san"]) == (kind, shown.split())


@pytest.mark.parametrize("kind", ["hung_piece", "allowed_mate"])
def test_a_cached_reply_without_mate_is_judged_by_when_the_piece_is_lost(kind):
    before = chess.Board()
    for san in ("Nf3", "d6"):
        before.push_san(san)
    after = before.copy()
    after.push_uci("f3e5")
    assert ps.refutation(before, after, ["a7a6"], kind) == {"held": "engine"}
    assert ps.refutation(before, after, ["a7a6", "h2h3", "b7b6", "h3h4", "d6e5"], kind) == {"held": "long"}
    shown = ps.refutation(before, after, ["d6e5"], kind)
    assert shown["kind"] == "hung_piece"
    assert [move.uci() for move in shown["moves"]] == ["d6e5"] and shown["final"] == -3


@pytest.mark.parametrize("kind", ["hung_piece", "allowed_mate"])
def test_max_plies_five_shows_a_knight_loss_on_ply_five(kind):
    before = chess.Board()
    for san in ("Nf3", "d6"):
        before.push_san(san)
    after = before.copy()
    after.push_uci("f3e5")
    reply = ["a7a6", "h2h3", "b7b6", "h3h4", "d6e5"]
    assert ps.refutation(before, after, reply, kind) == {"held": "long"}
    shown = ps.refutation(before, after, reply, kind, max_plies=5)
    assert shown["kind"] == "hung_piece"
    assert [move.uci() for move in shown["moves"]] == reply and shown["final"] == -3


def test_a_rook_loss_on_ply_three_counts_after_winning_back_a_knight():
    game = synthetic_game(3, "white", ["Nc3", "e5", "d3", "Nf6", "Bd2", "Nc6", "a4", "h6", "Ra3", "Be7", "b3"],
                          drops={11: ("blunder", 30.0)})
    review = game.session.all_moves[-1]
    review.comment = "Played line: Nh5 g4 Bxa3 gxh5."
    row = ps.dataset.move_rows(game)[-1]
    cand = ps.candidate(game, review, row)
    before, after = chess.Board(review.fen_before), chess.Board(review.fen_after)
    found = ps.refutation(before, after, cand["reply"], row["tag"])
    assert found["final"] == -2
    card, held = ps.unsafe_card(cand)
    assert held is None and card["line_san"] == ["Nh5", "g4", "Bxa3"]
    assert "you lose a rook." in card["explain"]
    assert card["explain"].endswith("Played out, you end up 2 points down.")

    # Winning back one more pawn leaves only a one-point loss.
    reply = [*cand["reply"], "b7b5", "a4b5"]
    assert ps.refutation(before, after, reply, row["tag"]) == {"held": "engine"}


def test_cached_knight_loss_makes_a_hung_piece_card_on_the_first_pass(board):
    game = synthetic_game(3, "black", ["e4", "e5", "Bc4", "Nc6", "Qh5", "Nh6"],
                          drops={6: ("blunder", 30.0)}, best={6: "g6"})
    review = game.session.all_moves[-1]
    game.session.timeline[review.ply].update(best_uci="h5f3", mate_white=4)
    # Qxf7# would be the seventh ply, just beyond the cached line.
    review.comment = "Played line: Qf3 Ng4 Qxg4 a6 Qf3 a5."
    assert ps.dataset.move_rows(game)[-1]["tag"] == "allowed_mate"

    unsafe, _, held = ps.game_cards(game)
    card, = unsafe
    assert not held and card["line_san"] == ["Qf3", "Ng4", "Qxg4"]
    assert card["kind"] == "hung_piece" and card["tags"][0] == "hung a piece"
    assert card["squares"] == ["g8", "h6"]


def test_a_stored_reply_that_wins_a_knight_for_a_mate_candidate_makes_a_material_card():
    game = scholar_game()
    game.session.timeline[6].update(best_uci="h5f3", mate_white=1)
    assert ps.game_cards(game)[2] == {"engine": 1}
    reply = ["h5f3", "f6g4", "f3g4"]
    unsafe, _, held = ps.game_cards(game, {(game.game_id, "black", 6): reply})
    card, = unsafe
    assert not held and card["line"] == reply
    assert card["kind"] == "hung_piece" and card["tags"] == ["hung a piece", "your move created it"]
    assert card["squares"] == ["f6", "g8"]
    assert card["explain"] == "After your move in the game (Nf6) you lose a knight. Your winning chances drop from 80% to 0%."


def test_mate_on_ply_five_stays_long_even_when_a_rook_falls_on_ply_one():
    before = chess.Board("r7/8/1k6/8/8/8/R4PPP/7K w - - 0 1")
    after = ps.play(before, [before.parse_uci("f2f3")])
    reply = ["a8a2", "f3f4", "a2a3", "f4f5", "a3a1"]
    assert ps.refutation(before, after, reply, "allowed_mate") == {"held": "long"}
    assert ps.refutation(before, after, reply, "hung_piece")["final"] == -5


def test_max_plies_five_shows_mate_on_ply_five_even_when_a_rook_falls_first():
    before = chess.Board("r7/8/1k6/8/8/8/R4PPP/7K w - - 0 1")
    after = ps.play(before, [before.parse_uci("f2f3")])
    reply = ["a8a2", "f3f4", "a2a3", "f4f5", "a3a1"]
    assert ps.refutation(before, after, reply, "allowed_mate") == {"held": "long"}
    shown = ps.refutation(before, after, reply, "allowed_mate", max_plies=5)
    assert shown["kind"] == "allowed_mate"
    assert [move.uci() for move in shown["moves"]] == reply
    assert shown["boards"][-1].is_checkmate()


@pytest.mark.parametrize(("reply", "plies", "lost"), [
    (["a8a2", "f3f4", "a2a1"], 4, True),
    # The mate comes too late to be shown, so the line ends with the rook.
    (["a8a2", "f3f4", "a2a3", "f4f5", "a3a1"], 2, True),
    (["b6b5", "a2a8"], 2, False),
], ids=["mate", "a-rook-before-a-late-mate", "nothing-lost"])
def test_a_punishment_ends_with_the_mate_or_the_lost_piece(reply, plies, lost):
    ucis = ["f2f3", *reply]
    assert ps.punished(chess.Board("r7/8/1k6/8/8/8/R4PPP/7K w - - 0 1"), ucis) == (ucis[:plies], lost)


@pytest.mark.parametrize("kind", ["hung_piece", "allowed_mate"])
def test_max_plies_at_or_below_the_default_keeps_these_refutations_unchanged(kind):
    before = chess.Board()
    for san in ("Nf3", "d6"):
        before.push_san(san)
    after = before.copy()
    after.push_uci("f3e5")
    delayed = ["a7a6", "h2h3", "b7b6", "h3h4", "d6e5"]
    held = ps.refutation(before, after, delayed, kind)
    assert held == {"held": "long"}
    shown = ps.refutation(before, after, ["d6e5"], kind)
    assert shown["kind"] == "hung_piece"
    assert [move.uci() for move in shown["moves"]] == ["d6e5"] and shown["final"] == -3
    for k in (1, 2, explainer.LINE_PLIES):
        assert ps.refutation(before, after, delayed, kind, max_plies=k) == held
        assert ps.refutation(before, after, ["d6e5"], kind, max_plies=k) == shown

    before = chess.Board("r7/8/1k6/8/8/8/R4PPP/7K w - - 0 1")
    after = ps.play(before, [before.parse_uci("f2f3")])
    reply = ["a8a2", "f3f4", "a2a3", "f4f5", "a3a1"]
    default = ps.refutation(before, after, reply, kind)
    if kind == "allowed_mate":
        assert default == {"held": "long"}
    else:
        assert default["kind"] == "hung_piece"
        assert [move.uci() for move in default["moves"]] == ["a8a2"] and default["final"] == -5
    for k in (1, 2, explainer.LINE_PLIES):
        assert ps.refutation(before, after, reply, kind, max_plies=k) == default


@pytest.mark.parametrize(("fen", "played", "kind", "line", "origin"), [
    # The pawn on d5 can already take the knight on e4.
    ("k7/8/8/3p4/4N3/8/P7/7K w - - 0 1", "a2a3", "hung_piece", ["d5e4"], "already"),
    # The knight leaves one pawn's attack and lands in another's.
    ("k7/8/8/3p4/8/4p3/5N2/7K w - - 0 1", "f2e4", "hung_piece", ["d5e4"], "created"),
    # The bishop on f3 is the knight's only defender against the bishop on b7.
    ("k7/1b6/8/8/4N3/5B2/8/7K w - - 0 1", "f3h5", "hung_piece", ["b7e4"], "created"),
    # The king must get out of check, even though the knight already hangs.
    ("k6r/8/8/3p4/4N3/8/8/7K w - - 0 1", "h1g1", "hung_piece", ["d5e4"], "created"),
    # Moving the f-pawn does nothing to stop the back-rank mate.
    ("r7/8/1k6/8/8/8/5PPP/7K w - - 0 1", "f2f3", "allowed_mate", ["a8a1"], "already"),
    # The knight clears the a-file for the mating rook.
    ("r7/8/1k6/N7/8/8/6PP/7K w - - 0 1", "a5b7", "allowed_mate", ["a8a1"], "created"),
    # Ra1+ was legal, but the king could escape to h2 before its own rook went there.
    ("r7/8/1k6/8/8/7R/6P1/7K w - - 0 1", "h3h2", "allowed_mate", ["a8a1"], "created"),
    # After a pass, Ra1 is already mate and the rest of this particular line is illegal.
    ("r7/1k6/8/3N4/8/8/6PP/7K w - - 0 1", "d5e3", "allowed_mate", ["a8a1", "e3f1", "a1f1"], "created"),
])
def test_threat_origin(fen, played, kind, line, origin):
    before = chess.Board(fen)
    assert before.is_valid()
    move = before.parse_uci(played)
    found = ps.refutation(before, ps.play(before, [move]), line, kind)
    assert [reply.uci() for reply in found["moves"]] == line
    mated = kind == "allowed_mate"
    squares = ps.lost_squares(before, move, found["moves"], found["boards"], mated)
    assert ps.threat_origin(before, move, line, squares, mated) == origin


def test_a_safe_candidate_is_dropped_when_a_piece_hangs_or_mate_in_one_is_allowed():
    game = italian_game()
    review = next(review for review in game.session.all_moves if review.ply == 15)
    row = {"tag": "below_threshold", "flagged": False, "loss": 0.0, "win_before": 55.0, "win_after": 55.0,
           "thrown_win": False, "date": "2026-11-02"}
    cand = ps.candidate(game, review, row)
    assert ps.safe_card(cand) is not None
    assert ps.safe_card({**cand, "played": "f3g5"}) is None
    assert ps.safe_card({**cand, "eval_before": 900.0}) is None
    assert ps.safe_card({**cand, "move_number": 3}) is None
    assert ps.safe_card({**cand, "row": {**row, "flagged": True}, "best_line": []}) is None


def _cand(fen, played, reply, tag="below_threshold"):
    """What `candidate` gives for a move of a game, here from a position."""
    before = chess.Board(fen)
    assert before.is_valid()
    return {
        **dict.fromkeys(ps.CARD_FIELDS), "fen": fen, "move_number": 10, "played": played,
        "played_san": before.san(before.parse_uci(played)), "best_line": [], "eval_before": 0.0, "secs": 12.0, "reply": reply,
        "row": {"tag": tag, "flagged": tag in ps.TAGS, "loss": 0.0, "win_before": 55.0, "win_after": 55.0, "thrown_win": False},
    }


QUIET_FORK = ("6k1/8/8/3pp3/8/2N1B3/P6P/6K1 w - - 0 1", "h2h3", ["d5d4", "e3f2", "d4c3"])


@pytest.mark.parametrize(("fen", "played", "reply", "check", "two_moves"), [
    # The knight forks the king and the rook, which falls on their second move.
    ("6k1/8/8/8/1n6/8/P6P/R3K3 w - - 0 1", "h2h3", ["b4c2", "e1e2", "c2a1"], True, True),
    # The knight takes the queen. The check comes from the bishop behind it.
    ("6k1/8/1b6/8/3n4/8/2Q2PP1/6K1 w - - 0 1", "f2f4", ["d4c2"], True, False),
    # The pawn attacks two pieces and takes one of them on their second move.
    (*QUIET_FORK, False, True),
    ("k7/8/8/3p4/4N3/8/P7/7K w - - 0 1", "a2a3", ["d5e4"], False, False),
    # Only their second move is a check, and mate.
    ("r7/8/8/8/8/7p/P4k1P/7K w - - 0 1", "a2a3", ["a8b8", "a3a4", "b8b1"], False, True),
    ("3r2k1/3r4/8/8/8/8/P5PP/R6K w - - 0 1", "a2a3", ["d7d1", "a1d1", "d8d1"], True, True),
    ("3r2k1/3r4/8/3N4/8/8/7P/3R3K w - - 0 1", "h2h3", ["d7d5", "d1d5", "d8d5"], False, False),
    ("r7/8/1k6/8/8/8/5PPP/7K w - - 0 1", "f2f3", ["a8a1"], True, False),
    ("k7/8/5n2/8/4P3/8/8/3R3K w - - 0 1", "d1d5", ["f6d5", "e4d5"], False, False),
    # The bishop removes the knight defending e4. After we take back on c3, the rook takes the knight on e4.
    ("4r1k1/8/8/8/1b2N3/2N5/1P5P/6K1 w - - 0 1", "h2h3", ["b4c3", "b2c3", "e8e4"], False, True),
], ids=["fork", "discovered-check", "quiet", "capture", "mate-in-two", "back-rank", "trade", "mate-in-one", "take-back",
        "removed-defender"])
def test_when_their_first_reply_is_a_check_and_when_they_need_two_moves(fen, played, reply, check, two_moves):
    card, _ = ps.unsafe_card(_cand(fen, played, reply, "allowed_mate"))
    assert card["line"] == reply and card["check"] is check
    assert card["tags"][2:] == (["their reply was a check"] if check else [])
    assert ps.needs_two_moves(card) is two_moves


@pytest.mark.parametrize(("fen", "played", "reply", "tag"), [
    ("r5k1/8/8/8/8/8/5PPP/1R5K w - - 0 1", "f2f3", "a8a5 b1b5 a5a7 b5a5 a7a5", "delayed_material"),
    ("3q2k1/pp1r1ppp/5n2/8/7Q/2N1N3/PP3PPP/3R2K1 w - - 0 22", "c3d5", "f6d5 e3d5 d7d5 d1d5 d8h4", "missed_tactic"),
    ("3q2k1/3r4/3r4/8/8/8/P4PPP/RR5K w - - 0 1", "a2a3", "d6d1 b1d1 d7d1 a1d1 d8d1", "allowed_mate"),
], ids=["same-first-and-last", "same-first-two", "mate-on-one-square"])
def test_two_moves_count_all_their_destinations_and_mate(fen, played, reply, tag):
    card, held = ps.unsafe_card(_cand(fen, played, reply.split(), tag))
    assert not held and card["line"] == reply.split()
    assert card["kind"] == ("allowed_mate" if tag == "allowed_mate" else "hung_piece")
    assert ps.needs_two_moves(card)


def test_an_unsafe_card_without_a_line_does_not_exist():
    for tag in ps.TAGS:
        assert ps.unsafe_card(_cand("k7/8/8/3p4/4N3/8/P7/7K w - - 0 1", "a2a3", [], tag)) == (None, "engine")


def test_a_pawn_does_not_count_as_a_piece():
    # Their rook wins two pawns.
    two_pawns = _cand("6k1/8/8/8/8/8/PP2r1PP/6K1 w - - 0 1", "h2h3", ["e2b2", "h3h4", "b2a2"], "hung_piece")
    assert ps.unsafe_card(two_pawns) == (None, "engine")
    # The pawn on d5 can take the pawn on e4, which hangs or has a guard on d3.
    for fen in ("6k1/8/8/3p4/4P3/8/P6P/6K1 w - - 0 1", "6k1/8/8/3p4/4P3/3P4/P6P/6K1 w - - 0 1"):
        card, tense = ps.safe_card(_cand(fen, "h2h3", []))
        assert (card["expected"], tense) == ("safe", False)


KNIGHTS_OUT = "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3"


@pytest.mark.parametrize(("fen", "played", "reply", "line", "check"), [
    ("r5k1/5ppp/8/8/8/8/5PPP/4K2R w - - 0 1", "h2h3", ["a8e8"], ["a8e8"], True),
    # The knight steps aside and the bishop behind it gives check.
    ("6k1/8/1b6/8/3n1P2/8/6PP/6K1 w - - 0 1", "h2h3", ["d4f5"], ["d4f5"], True),
    # 3.Bb5 a6 attacks the bishop, 3.d4 exd4 takes a pawn. 3.d3 a6 does neither, so the card shows no line.
    (KNIGHTS_OUT, "f1b5", ["a7a6"], ["a7a6"], False),
    (KNIGHTS_OUT, "d2d4", ["e5d4"], ["e5d4"], False),
    (KNIGHTS_OUT, "d2d3", ["a7a6"], [], False),
    (KNIGHTS_OUT, "d2d3", [], [], False),
], ids=["check", "discovered-check", "quiet", "capture", "reply-not-shown", "no-reply"])
def test_a_safe_card_knows_whether_their_best_reply_is_a_check(fen, played, reply, line, check):
    card, _ = ps.safe_card(_cand(fen, played, reply))
    assert card["line"] == line and card["check"] is check
    assert card["tags"] == []


@pytest.mark.parametrize(("fen", "played", "reply", "squares"), [
    ("r7/8/1k6/8/8/8/5PPP/7K w - - 0 1", "f2f3", ["a8a1"], ["h1"]),
    ("r1bqkbnr/pppp1ppp/2n5/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR b KQkq - 3 3", "g8f6", ["h5f7"], ["e8", "f7"]),
    ("5r1k/5r2/8/8/8/8/P5PP/5R1K w - - 0 1", "a2a3", ["f7f1"], ["f1", "h1"]),
    # The questioned move is Rf1, so the rook counts on a1 and at the end of the arrow.
    ("5r1k/5r2/8/8/8/8/6PP/R6K w - - 0 1", "a1f1", ["f7f1"], ["a1", "f1", "h1"]),
    # The bishop stands on d3 on the card's board. It goes to f1 to block the check, and the mate takes it there.
    ("2r4k/8/b7/8/8/3B4/5PPP/1R4K1 w - - 0 1", "b1b7", ["c8c1", "d3f1", "c1f1"], ["d3", "g1"]),
    # The pawn that has just gone from g2 to g4 is taken on g3.
    ("1k5r/1b6/8/8/7p/8/P3n1PK/8 w - - 0 1", "g2g4", ["h4g3"], ["g2", "g4", "h2"]),
], ids=["nothing", "a-pawn", "a-rook", "the-rook-that-just-moved", "a-bishop-that-blocked", "en-passant"])
def test_the_piece_the_mating_move_takes_counts_beside_the_king(fen, played, reply, squares):
    before = chess.Board(fen)
    move = before.parse_uci(played)
    found = ps.refutation(before, ps.play(before, [move]), reply, "allowed_mate")
    # Other code uses `lost_squares` too, and it still gives the king alone.
    assert ps.lost_squares(before, move, found["moves"], found["boards"], True) == [chess.square_name(before.king(before.turn))]
    card, _ = ps.unsafe_card(_cand(fen, played, reply, "allowed_mate"))
    assert card["line"] == reply and card["squares"] == squares


def _shuttle_game(unsafe, safe):
    """A game whose only candidates are White's moves with these numbers.

    At the unsafe moves the knight goes to g5, where the pawn on h6 can take it, and on the next move back to f3.
    A move in neither list is an inaccuracy without a better line, which gives no card."""
    odd = unsafe[0] % 2
    white = ["e3"] * odd + ["Nf3", "Ng5"] * 5
    black = ["h6", "a6", "b6", "c6", "d6", "a5", "b5", "c5", "d5", "a4"]
    drops = {2 * n - 1: ("blunder", 30.0) if n in unsafe else ("inaccuracy", 6.0) for n in range(1, 11) if n not in safe}
    game = synthetic_game(5, "white", [san for both in zip(white, black) for san in both], drops=drops)
    for n in unsafe:
        game.session.timeline[2 * n - 1]["best_uci"] = "h6g5"
    return game


@pytest.mark.parametrize(("unsafe", "safe", "partners"), [
    pytest.param([4], [5, 7], {4: 5}, id="an-early-partner"),
    pytest.param([4], [7], {4: 7}, id="no-early-candidate"),
    pytest.param([8], [5, 7], {8: 7}, id="a-late-card-leaves-the-early-candidate"),
    pytest.param([8], [5], {}, id="a-late-card-and-only-an-early-candidate"),
    pytest.param([4, 6], [5, 7], {4: 5, 6: 7}, id="two-early-cards-and-one-early-candidate"),
    pytest.param([4], [3, 7], {4: 7}, id="move-3-is-no-candidate"),
    pytest.param([5], [4, 8], {5: 4}, id="move-4-is-the-first-candidate"),
    pytest.param([5], [6, 8], {5: 6}, id="a-candidate-on-move-6-is-early"),
    pytest.param([6], [5, 7], {6: 5}, id="a-card-on-move-6-is-early"),
    pytest.param([7], [6, 8], {7: 8}, id="a-card-on-move-7-is-late"),
])
def test_an_early_unsafe_card_gets_an_early_safe_partner(unsafe, safe, partners):
    cards, _ = ps.safety_pool([_shuttle_game(unsafe, safe)])
    number = {card["id"]: card["move_number"] for card in cards}
    assert {number[card["pair"]]: card["move_number"] for card in cards if card["pair"]} == partners
    assert sorted(number.values()) == sorted([*unsafe, *partners.values()])


def test_tagged_losses_and_their_partners_precede_longer_proofs():
    new = _mistake(EXCHANGE, "h6", "Red8", "Nc7 Rac8 Nxe8 Rxe8")
    new.game_id = "g3"
    cards, held = ps.safety_pool([new, italian_game(), scholar_game()])
    assert not held and [card["id"] for card in cards] == [BEST, HUNG, MATED, ps.card_id(new, 1)]
    assert cards[0]["pair"] == HUNG


def test_the_only_partner_goes_to_the_tagged_loss():
    game = _shuttle_game([4, 8], [7])
    del game.session.timeline[7]["best_uci"]
    cards, held = ps.safety_pool([game], {(game.game_id, "white", 7): ["h6g5"]})
    assert not held and sorted(card["move_number"] for card in cards) == [4, 7, 8]
    partner, = [card for card in cards if card["expected"] == "safe"]
    assert partner["move_number"] == 7 and partner["pair"] == ps.card_id(game, 15)
    assert cards[-1]["move_number"] == 4


def test_the_partner_of_a_tagged_loss_keeps_its_id_when_the_played_move_has_a_proof():
    game = italian_game()
    game.session.mistakes[0].win_after = 25.0
    replies = {(game.game_id, "white", 13): ["h7h6", "c4f7", "f8f7"]}
    assert [review.ply for review, _ in ps.unsafe_candidates(game)] == [13, 17]
    unsafe, safe, _ = ps.game_cards(game, replies)
    assert [card["id"] for card in unsafe] == [HUNG] and safe[0]["id"] == BEST
    cards, held = ps.safety_pool([game], replies)
    assert not held and [(c["id"], c["expected"], c["move"], c["pair"]) for c in cards] == [
        (BEST, "safe", "b1d2", HUNG), (HUNG, "unsafe", "f3g5", None),
    ]


def test_a_new_partner_skips_an_unproved_candidate():
    game = italian_game()
    game.session.mistakes[0].win_after = 25.0
    del game.session.timeline[17]["best_uci"]
    replies = {(game.game_id, "white", 17): ["h6g5"]}
    cards, held = ps.safety_pool([game], replies)
    assert held == {"engine": 1} and {c["id"]: c["pair"] for c in cards} == {HUNG: None, PLAYED: HUNG}
    replies[game.game_id, "white", 13] = ["h7h6", "c4f7", "f8f7"]
    cards, held = ps.safety_pool([game], replies)
    assert not held and [c["id"] for c in cards if c["expected"] == "unsafe"] == [BEST, HUNG]


def test_merging_equal_positions_keeps_the_tagged_loss():
    new = italian_game()
    new.game_id = "g3"
    del new.session.timeline[17]["best_uci"]
    cards, held = ps.safety_pool([new, italian_game()], {(new.game_id, "white", 17): ["h6g5"]})
    assert not held and len(cards) == 4
    assert [card["id"] for card in ps.serving_order(cards)] == [BEST, HUNG]


# --- serving and answering -------------------------------------------------------------------------

def test_next_serves_the_first_card_without_its_answer(board):
    client = board
    served = _next(client).json()
    for hidden in ("expected", "squares", "line", "line_san", "explain", "kind", "tags", "thrown_win", "pair", "loss", "note"):
        assert hidden not in served, hidden
    payload = json.dumps(served)
    for hidden in ('"origin"', '"origin_label"', "their threat was already there", "your move created it"):
        assert hidden not in payload, hidden
    assert (served["id"], served["source"], served["move"], served["move_san"]) == (MATED, "safety", "g8f6", "Nf6")
    assert (served["setup_move"], served["setup_san"], served["side_to_move"]) == ("d1h5", "Qh5", "black")
    assert served["question"] == "Safe to play your knight to f6 (Nf6)?"
    # The synthetic pool has three cards, so the day's goal is 3 rather than 10.
    assert served["day"] == {"done": 0, "goal": 3, "clean": 0, "text": "Today 0/3"}
    assert served["badge"]["speed"] == "rapid"


def test_a_served_card_says_nothing_new(board):
    assert _next(board).json().keys() == {
        "id", "source", "fen", "setup_move", "setup_san", "solve_fen", "side_to_move", "move", "move_san", "question", "day",
        "game_id", "reviewed_side", "ply", "game_url", "badge"}


def test_next_does_not_reveal_whether_they_need_two_moves(board, monkeypatch):
    # The same rook can fall to Rxa1+ at once or to the fork Nc2+ Ke2 Nxa1.
    fen = "r5k1/8/8/8/1n6/8/7P/R3K3 w - - 0 1"
    served = []
    for card_id, reply in [("u0", ["a8a1"]), ("U0", ["b4c2", "e1e2", "c2a1"])]:
        card, _ = ps.unsafe_card(_cand(fen, "h2h3", reply, "hung_piece"))
        card["id"] = card_id
        assert ps.needs_two_moves(card) is (card_id == "U0")
        monkeypatch.setattr(ps, "pool", lambda: {"cards": [card], "deciding": {}})
        response = _next(board).json()
        assert response.pop("id") == card_id
        served.append(response)
    assert served[0] == served[1]


def test_preview_is_the_next_card(board, tmp_path):
    puzzle_rating.load_state()
    for card_id in (MATED, BEST, HUNG):
        card = assert_preview_is_the_next_card(board, "safety", tmp_path / "puzzles" / "state.json")
        assert card["id"] == card_id
        _answer(board, card_id, "safe")


def test_calling_safe_on_an_unsafe_move_is_a_miss_that_marks_what_you_lose(board):
    client = board
    _next(client)
    _answer(client, MATED, "safe")
    res = _show(client, MATED).json()
    assert (res["ok"], res["outcome"], res["headline"]) == (False, "missed", "This move was unsafe. See the marked squares")
    assert res["title"] == "Unsafe move: Nf6" and res["tags"] == [
        "allowed mate", "their threat was already there", "their reply was a check", "was winning"]
    assert res["marks"] == {"move": "g8f6", "threat": "h5f7", "squares": ["e8", "f7"], "pick": None, "pick_ok": False}
    assert res["line"] == {"base": _card(MATED)["fen"], "ucis": ["g8f6", "h5f7"], "sans": ["Nf6", "Qxf7#"]}
    assert res["steps_lead"] == "What follows" and res["steps"] == ["They: queen takes the pawn on f7 (Qxf7#) · mate"]
    assert res["why"] == []
    assert res["day"]["text"] == "Today 1/3 · right first try 0/1"
    attempt = _history(MATED)[0]
    assert attempt["origin"] == "already"
    assert {key: attempt[key] for key in ("ok", "expected", "answer", "kind", "move", "move_san")} == {
        "ok": False, "expected": "unsafe", "answer": "safe", "kind": "allowed_mate", "move": "g8f6", "move_san": "Nf6"}
    assert attempt["id"] == f"{MATED}@{attempt['at']}" and attempt["at"].startswith("2026-12-13T10:00:00")
    assert attempt["secs"] is not None


def test_unsafe_and_the_lost_piece_is_right_and_another_piece_is_half_right(board):
    client = board
    _next(client)
    res = _answer(client, MATED, "unsafe", "e8").json()
    assert (res["ok"], res["outcome"], res["headline"]) == (True, "caught", "Correct. You spotted the danger")
    assert res["marks"]["pick"] == "e8" and res["marks"]["pick_ok"] is True
    served = _next(client).json()
    assert served["id"] == BEST
    res = _answer(client, BEST, "unsafe", "f3").json()
    assert (res["ok"], res["outcome"], res["headline"]) == (False, "false_alarm", "This move was safe")
    assert _next(client).json()["id"] == HUNG
    _answer(client, HUNG, "unsafe", "c4")
    res = _show(client, HUNG).json()
    assert (res["ok"], res["outcome"]) == (False, "wrong_piece")
    assert res["tags"] == ["hung a piece", "your move created it"]
    assert _history(HUNG)[0]["origin"] == "created"
    assert res["headline"] == "Unsafe, yes, but not that piece. See the marked squares"


def test_the_arrows_end_square_counts_as_the_moved_piece(board):
    client = board
    for card_id in (MATED, BEST):
        _next(client)
        _answer(client, card_id, "safe")
    assert _next(client).json()["id"] == HUNG
    assert _answer(client, HUNG, "unsafe", "g5").json()["outcome"] == "caught"


def test_the_pawn_a_mate_takes_is_a_right_answer(board):
    _next(board)
    res = _answer(board, MATED, "unsafe", "f7").json()
    attempt, = _history(MATED)
    assert (attempt["answer"], attempt["ok"]) == ("f7", True)
    assert (res["ok"], res["outcome"], res["headline"]) == (True, "caught", "Correct. You spotted the danger")
    assert res["marks"] == {"move": "g8f6", "threat": "h5f7", "squares": ["e8", "f7"], "pick": "f7", "pick_ok": True}


def test_a_safe_move_called_safe_shows_their_best_reply_and_that_you_can_take_back(board):
    client = board
    _next(client)
    _answer(client, MATED, "safe")
    _next(client)
    res = _answer(client, BEST, "safe").json()
    assert (res["ok"], res["outcome"], res["headline"], res["title"]) == (
        True, "trusted", "Correct. It's a safe move", "Safe move: Nbd2")
    assert res["steps_lead"] == "Their best reply" and res["tags"] == []
    assert _history(BEST)[0]["origin"] is None
    assert res["steps"] == ["They: bishop takes the pawn on f2 (Bxf2+) · check. You can take back"]
    # Explain why: what the safe move itself does, then the stored line, at most three plies.
    assert res["why"] == ["You: knight to d2 (Nbd2)", "They: bishop takes the pawn on f2 (Bxf2+) · check"]
    assert res["marks"] == {"move": "b1d2", "threat": None, "squares": [], "pick": None, "pick_ok": True}


@pytest.mark.parametrize(("card_id", "answer", "ucis", "scenes", "story"), [
    (MATED, ("unsafe", "e8"), ["g8f6", "h5f7"], [("Nf6", 1), ("Checkmate", 2)],
     ["If you play Nf6, White's queen takes your pawn on f7. Checkmate."]),
    (HUNG, ("unsafe", "g5"), ["f3g5", "h6g5"], [("Ng5", 1), ("Knight lost", 2)],
     ["If you play Ng5, Black takes your knight on g5."]),
    (BEST, ("safe", None), ["b1d2", "c5f2"], [("Nbd2", 1), ("Bishop takes", 2)],
     ["If you play Nbd2, Black takes your pawn on f2 with check.", "You can take back."]),
], ids=["mated", "hung", "safe"])
def test_the_result_shows_what_the_move_leads_to(board, monkeypatch, card_id, answer, ucis, scenes, story):
    card = _card(card_id)
    monkeypatch.setattr(ps, "pool", lambda: {"cards": [card], "deciding": {}})
    _next(board)
    shown = _answer(board, card_id, *answer).json()["show"]
    assert (shown["base"], shown["ucis"], shown["story"]) == (card["fen"], ucis, story)
    assert shown["scenes"] == [{"label": label, "plies": plies} for label, plies in scenes]


@pytest.mark.parametrize(("played", "reply", "labels", "story"), [
    ("d2d4", ["e5d4", "f3d4"], ["d4", "Pawn takes", "Knight takes"],
     ["If you play d4, Black takes your pawn on d4.", "Then you take back on d4."]),
    # Without a third move the board alone says that the pawn can be taken.
    ("d2d4", ["e5d4"], ["d4", "Pawn takes"], ["If you play d4, Black takes your pawn on d4.", "You can take back."]),
    ("d2d4", ["e5d4", "c2c3"], ["d4", "Pawn takes"], ["If you play d4, Black takes your pawn on d4."]),
    ("f1b5", ["a7a6"], ["Bb5", "Pawn to a6"], ["If you play Bb5, Black's pawn goes to a6 and attacks your bishop."]),
    # The card keeps this answer to itself, because it threatens nothing.
    ("d2d3", ["a7a6", "h2h3"], ["d3"], []),
    ("d2d3", ["a7a6"], ["d3"], []),
    ("d2d3", [], ["d3"], []),
], ids=["taken-back", "can-take-back", "goes-on-in-another-way", "quiet", "answer-not-shown", "last-answer-not-shown", "no-answer"])
def test_a_safe_move_shows_their_answer_and_my_taking_back(played, reply, labels, story):
    card, _ = ps.safe_card(_cand(KNIGHTS_OUT, played, reply))
    shown = ps._show(dict(card, color="white"))
    assert [scene["label"] for scene in shown["scenes"]] == labels and shown["story"] == story
    assert shown["ucis"] == [played, *reply][:len(labels)]


@pytest.mark.parametrize(("fen", "played", "reply", "story"), [
    # Pawn for pawn. The rook could take the knight too, but that is no answer to the trade.
    ("6k1/5ppp/2np4/4p3/3P4/8/5PPP/3QR1K1 w - - 0 10", "d4e5", "c6e5", "If you take on e5, Black takes back on e5."),
    # The knight covers d4, but it shields the king from the rook. The pawn on c4 can only take on d5.
    ("4r1k1/5ppp/1b6/3p4/2PP4/8/4N2P/4K3 w - - 0 10", "h2h3", "b6d4", "If you play h3, Black takes your pawn on d4."),
], ids=["a-trade", "pinned"])
def test_taking_back_is_only_named_where_it_answers_a_capture_and_is_legal(fen, played, reply, story):
    card, _ = ps.safe_card(_cand(fen, played, [reply]))
    assert ps._show(dict(card, color="white"))["story"] == [story]


def test_a_piece_that_falls_later_is_shown_in_three_scenes():
    card, _ = ps.unsafe_card(_cand("6k1/8/8/8/1n6/8/P6P/R3K3 w - - 0 1", "h2h3", ["b4c2", "e1e2", "c2a1", "e2d2"], "hung_piece"))
    shown = ps._show(dict(card, color="white"))
    assert shown["ucis"] == ["h2h3", "b4c2", "e1e2", "c2a1"]
    assert shown["scenes"] == [{"label": "h3", "plies": 1}, {"label": "Knight to c2", "plies": 2}, {"label": "Rook lost", "plies": 4}]
    assert shown["story"] == ["If you play h3, Black's knight goes to c2 with check.", "Then Black takes your rook on a1."]


def test_mate_in_three_shows_the_whole_line(board, monkeypatch):
    game = _mistake(LADDER, "Ke3", "Kg3", MATE_IN_THREE)
    (card,), held = ps.safety_pool([game])
    assert not held and card["kind"] == "allowed_mate" and ps.needs_two_moves(card)
    monkeypatch.setattr(ps, "pool", lambda: {"cards": [card], "deciding": {}})
    served = _next(board).json()
    result = _answer(board, served["id"], "unsafe", "f2").json()
    assert result["ok"] and "tag" not in served and "tag" not in _history(served["id"])[0]
    assert result["line"]["sans"] == ["Ke3", *MATE_IN_THREE.split()]
    assert result["show"]["scenes"] == [
        {"label": "Ke3", "plies": 1}, {"label": "Rook to b3", "plies": 2},
        {"label": "Rook to a2", "plies": 4}, {"label": "Checkmate", "plies": 6},
    ]
    assert result["show"]["story"] == [
        "If you play Ke3, Black's rook goes to b3 with check.", "Then Black's rook goes to a2 with check.",
        "Then Black's rook goes to b1. Checkmate.",
    ]


def test_a_tap_that_is_not_your_piece_or_the_arrows_end_is_refused_and_the_card_stays_open(board):
    client = board
    _next(client)
    for square in ("d4", "zz", None):
        refused = _answer(client, MATED, "unsafe", square)
        assert refused.status_code == 400 and refused.json()["error"] == "Tap the piece you lose, or the arrow's end square."
    assert _answer(client, MATED, "maybe").status_code == 400
    assert _answer(client, MATED, "unsafe", "f6").json()["prompt"] == NOT_THAT_PIECE
    again = _answer(client, MATED, "safe")
    assert again.status_code == 400 and again.json()["error"] == "This card is already answered."
    assert len(_history(MATED)) == 1


def test_moves_hints_solutions_and_resume_are_off(board):
    client = board
    _next(client)
    assert client.post("/api/puzzle/move", json={"id": MATED, "uci": "g8f6"}).status_code == 400
    assert client.post("/api/puzzle/hint", json={"id": MATED}).json()["error"] == "Safety has no hints."
    assert client.post("/api/puzzle/giveup", json={"id": MATED}).status_code == 400
    assert client.get("/api/puzzle/current").json() == {"active": False}
    assert _answer(client, "saf-other-1", "safe").status_code == 409


def test_prove_only_returns_the_opponents_position_moves_and_prompt(board):
    served = _next(board).json()
    after = chess.Board(served["solve_fen"])
    after.push_uci(served["move"])
    response = _answer(board, MATED, "safe").json()
    assert response == {
        "phase": "prove", "fen": after.fen(), "legal_moves": [move.uci() for move in after.legal_moves],
        "prompt": NOT_SAFE,
    }
    current = puzzle_session.get_current()
    assert after.turn == chess.WHITE and current.scored and not current.finished
    assert _answer(board, MATED, "safe").status_code == 400
    for illegal in ("f6g8", "h5h8", "0000", "bad"):
        assert _proof(board, MATED, illegal).status_code == 400
    assert "found" not in _history(MATED)[0]
    assert _next(board).json()["id"] == BEST
    assert _proof(board, MATED, "h5f7").status_code == 409
    assert "found" not in _history(MATED)[0]
    assert _answer(board, BEST, "safe").json()["phase"] == "done"


@pytest.mark.parametrize("engine", ["free", "missing", "analysis"])
@pytest.mark.parametrize(("card_id", "call", "square", "headline", "prompt"), [
    (MATED, "unsafe", "e8", "Correct. You spotted the danger", None),
    (MATED, "safe", None, "This move was unsafe. See the marked squares", NOT_SAFE),
    (MATED, "unsafe", "f6", "Unsafe, yes, but not that piece. See the marked squares", NOT_THAT_PIECE),
    (BEST, "safe", None, "Correct. It's a safe move", None),
    (BEST, "unsafe", "f3", "This move was safe", None),
], ids=["right", "said-safe", "wrong-piece", "safe-trusted", "safe-doubted"])
def test_only_a_miss_on_an_unsafe_card_asks_for_the_reply_and_only_while_the_engine_is_free(
        board, monkeypatch, engine, card_id, call, square, headline, prompt):
    card = _card(card_id)
    monkeypatch.setattr(ps, "pool", lambda: {"cards": [card], "deciding": {}})
    set_engine(monkeypatch, engine)
    _next(board)
    response = _answer(board, card_id, call, square).json()
    current = puzzle_session.get_current()
    if prompt and engine == "free":
        after = chess.Board(card["fen"])
        after.push_uci(card["move"])
        assert response == {
            "phase": "prove", "fen": after.fen(), "legal_moves": [move.uci() for move in after.legal_moves], "prompt": prompt}
        assert not current.finished
    else:
        assert (response["phase"], response["headline"]) == ("done", headline) and "found" not in response
        assert current.finished and _proof(board, card_id, "h5f7").status_code == 400
    assert "found" not in _history(card_id)[0]


@pytest.mark.parametrize(("call", "square", "outcome"), [("safe", None, "missed"), ("unsafe", "f6", "wrong_piece")])
def test_show_it_ends_the_step_with_the_result_of_a_miss_and_stores_nothing(board, call, square, outcome):
    _next(board)
    refused = _show(board, MATED)
    assert refused.status_code == 400 and refused.json() == {"error": "Answer with Safe or Unsafe."}
    assert _answer(board, MATED, call, square).json()["phase"] == "prove"
    state = puzzle_rating.load_state()
    shown = _show(board, MATED)
    result = shown.json()
    assert shown.status_code == 200 and puzzle_session.get_current().finished
    assert (result["phase"], result["ok"], result["outcome"]) == ("done", False, outcome)
    assert result["headline"] == ps.HEADLINES[outcome] and result["marks"]["threat"] == "h5f7"
    assert not {"found", "expected_uci", "expected_san"} & result.keys()
    # The page may send it twice. A move after it comes too late.
    assert _show(board, MATED).json() == result
    assert _proof(board, MATED, "h5f7").status_code == 400
    assert puzzle_rating.load_state() == state and "found" not in _history(MATED)[0]


@pytest.mark.parametrize(("first", "phases"), [
    (("safe", None), ["prove", "done", "done", "prove"]),
    (("unsafe", "e8"), ["done", "prove", "done", "prove"]),
], ids=["missed-first", "right-first"])
def test_a_card_asks_for_the_reply_at_most_once_a_training_day(board, monkeypatch, first, phases):
    # A pool with one card serves it again on the same day. 02:00 still belongs to the day before.
    card = _card(MATED)
    monkeypatch.setattr(ps, "pool", lambda: {"cards": [card], "deciding": {}})
    seen = []
    for at, answer in zip(((13, 10), (13, 20), (14, 2), (14, 3)), [first] + [("safe", None)] * 3):
        now = datetime(2026, 12, *at).astimezone()
        monkeypatch.setattr(ps, "_now", lambda: now)
        _next(board)
        seen.append(_answer(board, MATED, *answer).json()["phase"])
    assert seen == phases


@pytest.mark.parametrize(("uci", "found"), [("h5f7", True), ("h5f3", False)])
def test_proof_updates_only_the_call_and_preserves_day_and_export(board, tmp_path, monkeypatch, uci, found, streak_clock):
    streak_clock("2026-12-14T02:59")
    _next(board)
    current = puzzle_session.get_current()
    clock = Mock()
    monkeypatch.setattr(ps, "time", clock)
    clock.time.return_value = current.started_at + 4.26
    _answer(board, MATED, "safe")
    monkeypatch.setattr(rp, "_has_engine", lambda: False)
    call, = _history(MATED)
    at = ps._now().isoformat(timespec="seconds")
    assert call == {
        "id": f"{MATED}@{at}", "at": at, "ok": False, "expected": "unsafe", "answer": "safe",
        "kind": "allowed_mate", "origin": "already", "move": "g8f6", "move_san": "Nf6", "secs": 4.3,
    }
    day = board.get("/api/puzzle/day?day=2026-12-13").json()
    assert day["safety"] == {"done": 1, "goal": 3, "clean": 0, "text": "Today 1/3 · right first try 0/1"}
    before = _attempts_output(str(tmp_path), "safety")
    assert before["docs"][MATED]["history"] == [call]
    clock.time.return_value += 2.64
    streak_clock("2026-12-14T03:00")
    reveal = _proof(board, MATED, uci).json()
    state = puzzle_rating.load_state()
    assert state["daily_streak"] == state["best_daily_streak"] == 1
    assert state["last_active_date"] == "2026-12-13"
    assert current.finished and reveal["phase"] == "done"
    assert reveal["ok"] is False and reveal["found"] is found
    assert reveal["headline"] == ("Found it." if found else "Their reply was Qxf7#.")
    if found:
        assert "expected_san" not in reveal and "expected_uci" not in reveal
    else:
        assert (reveal["expected_san"], reveal["expected_uci"]) == ("Qxf7#", "h5f7")
    assert reveal["marks"]["threat"] == "h5f7" and reveal["marks"]["pick_ok"] is False
    assert reveal["line"] == {"base": _card(MATED)["fen"], "ucis": ["g8f6", "h5f7"], "sans": ["Nf6", "Qxf7#"]}
    assert reveal["steps"] and reveal["explain"] and reveal["note"] and reveal["why"] == []
    assert reveal["times"]["card"] == 4.3 and reveal["day"] == day["safety"]
    assert _proof(board, MATED, "h5f7").status_code == 400
    updated = {**call, "found": found, "proof_uci": uci, "proof_secs": 2.6}
    assert _history(MATED) == [updated]
    assert board.get("/api/puzzle/day?day=2026-12-13").json() == day
    before["docs"][MATED].update(first=updated, last=updated, history=[updated])
    assert _attempts_output(str(tmp_path), "safety") == before


def test_stored_capture_skips_the_engine_and_updates_the_matching_attempt(board, monkeypatch):
    card = _card(HUNG)
    monkeypatch.setattr(ps, "pool", lambda: {"cards": [card], "deciding": {}})
    check = Mock(side_effect=AssertionError("The stored capture needs no engine verdict"))
    monkeypatch.setattr(ps.puzzle_flow, "_mistake_verdict", check)
    _next(board)
    prompt = _answer(board, HUNG, "safe").json()
    assert chess.Board(prompt["fen"]).turn == chess.BLACK
    state = puzzle_rating.load_state()
    history = state["quizzes"]["safety"][HUNG]["history"]
    call, = history
    later = {**call, "id": f"{HUNG}@later", "at": "2026-12-13T10:01:00", "answer": "f3", "ok": True}
    history.append(later)
    puzzle_rating.save_state(state)
    reveal = _proof(board, HUNG, "h6g5").json()
    assert reveal["found"] is True and reveal["headline"] == "Found it."
    saved, untouched = _history(HUNG)
    assert saved["proof_uci"] == "h6g5" and saved["found"] is True
    assert saved["id"] == call["id"] and untouched == later
    check.assert_not_called()


@pytest.mark.parametrize("engine_ok", [True, False])
def test_an_alternative_mate_skips_the_engine_and_keeps_the_stored_line(board, monkeypatch, engine_ok):
    check = Mock(side_effect=AssertionError("Mate needs no engine verdict"))
    monkeypatch.setattr(ps.puzzle_flow, "_mistake_verdict", check)
    game = scholar_game()
    game.session.timeline[6].update(best_uci="h5f3", mate_white=1)
    line = ["h5f3", "f6g4", "f3g4"]
    cards, _, _ = ps.game_cards(game, {(game.game_id, "black", 6): line})
    monkeypatch.setattr(ps, "pool", lambda: {"cards": cards, "deciding": {}})
    _next(board)
    assert _answer(board, MATED, "safe").json()["phase"] == "prove"
    monkeypatch.setattr(rp, "_has_engine", lambda: engine_ok)
    reveal = _proof(board, MATED, "h5f7").json()
    assert reveal["found"] is True and reveal["line"]["ucis"][1:] == line
    assert _history(MATED)[0]["proof_uci"] == "h5f7"
    check.assert_not_called()


@pytest.mark.parametrize(("swing", "found"), [(5.9, True), (6.0, False)])
def test_other_replies_use_the_deck_verdict_after_the_questioned_move(board, monkeypatch, swing, found):
    check = Mock(return_value={"move": {"win_swing": swing}})
    monkeypatch.setattr(ps.lines, "engine_line", check)
    _next(board)
    prompt = _answer(board, MATED, "safe").json()
    reveal = _proof(board, MATED, "h5f3").json()
    check.assert_called_once_with(prompt["fen"], move="h5f3")
    assert reveal["found"] is found and reveal["ok"] is False
    assert _history(MATED)[0]["found"] is found
    assert reveal["headline"] == ("Found it." if found else "Their reply was Qxf7#.")


@pytest.mark.parametrize("unavailable", ["missing", "analysis", "failed"])
def test_engine_unavailable_still_finishes_a_missed_proof(board, monkeypatch, unavailable):
    check = Mock(side_effect=RuntimeError("engine unavailable"))
    monkeypatch.setattr(ps.puzzle_flow, "_mistake_verdict", check)
    _next(board)
    _answer(board, MATED, "safe")
    set_engine(monkeypatch, unavailable)
    reveal = _proof(board, MATED, "h5f3").json()
    assert reveal["phase"] == "done" and reveal["found"] is False
    assert reveal["expected_uci"] == "h5f7" and reveal["marks"]["threat"] == "h5f7"
    assert check.call_count == int(unavailable == "failed")


@pytest.mark.parametrize("held", [None, "engine", "long"])
def test_correct_unsafe_without_a_refutation_reveals_immediately(board, held):
    _next(board)
    puzzle = puzzle_session.get_current().puzzle
    if held:
        puzzle["held"] = held
        del puzzle["line"], puzzle["line_san"]
    else:
        puzzle.update(line=[], line_san=[])
    reveal = _answer(board, MATED, "unsafe", "e8").json()
    assert reveal["phase"] == "done" and reveal["outcome"] == "caught"
    assert reveal["headline"] == "Correct. You spotted the danger" and reveal["explain"]
    assert reveal["marks"]["threat"] is None and reveal["line"]["ucis"] == ["g8f6"]
    assert "found" not in reveal and "found" not in _history(MATED)[0]
    assert _proof(board, MATED, "h5f7").status_code == 400


@pytest.mark.parametrize(("line", "held"), [([], None), (None, "engine"), (None, "long"), (["h5f7"], "engine")])
def test_a_miss_without_a_settled_refutation_ends_at_once(board, line, held):
    _next(board)
    puzzle = puzzle_session.get_current().puzzle
    if line is None:
        del puzzle["line"], puzzle["line_san"]
    else:
        puzzle.update(line=line, line_san=["Qxf7#"] * len(line))
    if held:
        puzzle["held"] = held
    reveal = _answer(board, MATED, "safe").json()
    assert (reveal["phase"], reveal["outcome"], reveal["line"]["ucis"]) == ("done", "missed", ["g8f6", *(line or [])])
    assert "found" not in reveal and _proof(board, MATED, "h5f7").status_code == 400


def _reply_lines(*histories):
    docs = {f"saf-{n}": {"history": history} for n, history in enumerate(histories)}
    return [line for line in ps.stats({"quizzes": {"safety": docs}})["lines"] if "found" in line or "called" in line]


def test_the_reply_line_counts_only_first_answers_that_were_wrong():
    miss = {"at": "2026-12-13T10:00:00", "expected": "unsafe", "answer": "safe", "ok": False}
    right = {**miss, "answer": "e8", "ok": True, "found": True}
    later = {"at": "2026-12-14T10:00:00"}
    not_counted = [
        [right], [{**right, "found": False}],  # old answers: the reply came after a right answer
        [miss],  # "Show it" or no engine
        [right, {**miss, **later, "found": True}], [miss, {**miss, **later, "found": True}],  # not the first answer
        [{**miss, "expected": "safe", "answer": "f3", "found": True}],
    ]
    assert _reply_lines(*not_counted) == []
    counted = [
        [{**miss, "found": True}], [{**miss, "answer": "f6", "found": True}],
        [{**miss, "found": False}, {**right, **later}],
    ]
    assert _reply_lines(*not_counted, *counted) == ["After a miss, found their reply 2/3 (67%)"]


def test_the_reply_line_uses_only_boolean_results():
    miss = {"at": "2026-12-10T10:00:00", "expected": "unsafe", "answer": "safe", "ok": False}
    assert _reply_lines(*[[{**miss, "found": found}] for found in (None, 1, "false", True, False)]) == [
        "After a miss, found their reply 1/2 (50%)"]


def test_an_unfinished_reply_adds_no_line(board):
    _next(board)
    assert _answer(board, MATED, "safe").json()["phase"] == "prove"
    stats = board.get("/api/puzzle/state").json()["safety"]
    assert stats["n"] == 1 and not any("After a miss" in line or "called" in line for line in stats["lines"])


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_safety_proof_board():
    subprocess.run(["node", Path(__file__).parent / "js/safety_proof.mjs"], check=True, timeout=30)


def test_unanswered_cards_come_first_then_misses_then_the_rest(board, monkeypatch):
    client = board
    ticks = iter(range(1000))
    # The day begins with an unsafe, a safe and two unsafe places.
    monkeypatch.setattr(ps, "_now", lambda: datetime(2026, 12, 17, 10, 0).astimezone() + timedelta(minutes=next(ticks)))
    _next(client)
    _answer(client, MATED, "unsafe", "e8")
    _next(client)
    _answer(client, BEST, "safe")
    _next(client)
    _answer(client, HUNG, "unsafe", "c4")
    assert _next(client).json()["id"] == HUNG
    _answer(client, HUNG, "unsafe", "f3")
    assert _next(client).json()["id"] == MATED


def test_recent_deciding_pair_leads_the_unseen_cards(board):
    games, _ = ps.dataset.load_games()
    games[0].session.result = "0-1"
    games[0].played = ps._now()
    assert [card["id"] for card in ps.pool()["cards"]] == [MATED, BEST, HUNG]
    assert _next(board).json()["id"] == HUNG
    _answer(board, HUNG, "safe")
    assert not _history(HUNG)[0]["ok"]
    assert _next(board).json()["id"] == BEST
    assert _answer(board, BEST, "safe").json()["ok"]
    assert _next(board).json()["id"] == MATED


def test_recent_clean_solve_stays_behind_every_unseen_card_and_first_try_miss(board):
    cards = ps.pool()["cards"]
    right = {"at": ps._now().isoformat(), "ok": True}
    attempts = {MATED: [right]}
    assert ps.pick_next(cards, attempts, recent={MATED})["id"] == BEST
    attempts[BEST] = [right]
    assert ps.pick_next(cards, attempts, recent={MATED})["id"] == HUNG
    attempts[HUNG] = [{**right, "ok": False}]
    assert ps.pick_next(cards, attempts, recent={MATED})["id"] == HUNG


def test_recent_deciding_miss_precedes_an_older_miss_only_at_equal_attempt_count(board):
    cards = ps.pool()["cards"]
    earlier = {"at": (ps._now() - timedelta(days=1)).isoformat(), "ok": False}
    later = {"at": ps._now().isoformat(), "ok": False}
    attempts = {MATED: [earlier], BEST: [{**later, "ok": True}], HUNG: [later]}
    assert ps.pick_next(cards, attempts)["id"] == MATED
    assert ps.pick_next(cards, attempts, recent={HUNG})["id"] == HUNG
    attempts[HUNG].append({**later, "at": (ps._now() + timedelta(minutes=1)).isoformat()})
    assert ps.pick_next(cards, attempts, recent={HUNG})["id"] == MATED


def test_deciding_pair_rolls_off_on_the_eighth_training_day(board, monkeypatch):
    games, _ = ps.dataset.load_games()
    games[0].session.result = "0-1"
    games[0].played = ps._now() - timedelta(days=6)
    now = datetime(2026, 12, 14, 2, 30).astimezone()
    monkeypatch.setattr(ps, "_now", lambda: now)
    assert ps.next_card({})["id"] == HUNG
    now += timedelta(minutes=30)
    assert ps.next_card({})["id"] == MATED


def test_future_deciding_pair_waits_until_its_training_day(board, monkeypatch):
    games, _ = ps.dataset.load_games()
    games[0].session.result = "0-1"
    games[0].played = ps._now() + timedelta(days=1)
    assert ps.next_card({})["id"] == MATED
    monkeypatch.setattr(ps, "_now", lambda: games[0].played)
    assert ps.next_card({})["id"] == HUNG


def test_recent_flag_is_third_in_both_serve_keys():
    missed = {"at": "2026-12-09T10:00:00", "ok": False}
    assert ps.serve_key([], 2, recent=True) == (0, 1, False, "", 2)
    assert ps.serve_key([missed], 3, recent=True) == (1, 0, False, missed["at"], 3)
    assert ps.serve_key([{**missed, "ok": True}], 4) == (1, 1, True, "", 4)


def test_default_pick_next_and_serve_key_keep_the_same_order():
    cards = [{"id": i} for i in ("twice", "clean", "late", "first", "early", "second")]
    missed = {"at": "2026-12-09T10:00:00", "ok": False}
    later = {"at": "2026-12-10T10:00:00", "ok": False}
    attempts = {"twice": [missed, later], "clean": [{**missed, "ok": True}], "late": [later], "early": [missed]}
    order = ["first", "second", "early", "late", "clean", "twice"]
    keys = {card["id"]: ps.serve_key(attempts.get(card["id"], []), index) for index, card in enumerate(cards)}
    assert sorted(keys, key=keys.__getitem__) == order
    for expected in order:
        card = ps.pick_next(cards, attempts)
        assert card["id"] == expected
        cards.remove(card)


# --- missed cards come back ------------------------------------------------------------------------

def _pool_of(monkeypatch, kinds, deciding=()):
    """Copies of cards in the order of `kinds`: "usu" is the pool u0, s0, u1.

    U and F need two moves, with a recapture on ply four for F. T and t take three moves, t all on one square."""
    two, _ = ps.unsafe_card(_cand(*QUIET_FORK, "hung_piece"))
    safe = _card(BEST)
    copies = {"u": _card(MATED), "U": two, "s": safe, "S": safe}
    for letter, position in (
        ("T", (LADDER, "Ke3", "Kg3", MATE_IN_THREE)),
        ("t", (TRADE, "Ncd5", "Rxd7", "Nxd5 Nxd5 Rxd5 Rxd5 Qxd5")),
        ("F", (EXCHANGE, "h6", "Red8", "Nc7 Rac8 Nxe8 Rxe8")),
    ):
        if letter in kinds:
            (card,), _ = ps.safety_pool([_mistake(*position)])
            copies[letter] = card
    cards = [
        dict(copies[kind], id=f"{kind}{kinds[:n].count(kind)}", game=f"game-{n}", pair=None, check=kind in "uST")
        for n, kind in enumerate(kinds)
    ]
    recent = {card_id: "2026-12-09" for card_id in deciding}
    monkeypatch.setattr(ps, "pool", lambda: {"cards": cards, "deciding": recent})


def _missed(kind, count, day):
    # The first `count` cards of a kind, missed on a day of December 2026.
    attempt = {"at": datetime(2026, 12, day, 10).astimezone().isoformat(), "ok": False}
    return {f"{kind}{n}": {"history": [attempt]} for n in range(count)}


def _solve(client, card_id, ok=True):
    if ok == card_id.startswith("u"):
        _answer(client, card_id, "unsafe", "e8" if ok else "f3")
    else:
        _answer(client, card_id, "safe")
    assert _history(card_id)[-1]["ok"] is ok


def _play(monkeypatch, docs, day, count=10, ok=True, scan=None):
    """Serve and answer `count` cards on a day of December 2026 and return their ids."""
    state = {"quizzes": {"safety": docs, "scan": scan or {}}}
    served = []
    for minute in range(count):
        now = datetime(2026, 12, day, 10, minute).astimezone()
        monkeypatch.setattr(ps, "_now", lambda: now)
        card_id = ps.next_card(state)["id"]
        puzzle_scan._file(state, ps.SOURCE, card_id, {"at": now.isoformat(), "ok": ok})
        served.append(card_id)
    return served


def test_missed_cards_come_back_until_two_right_answers(board, monkeypatch):
    _pool_of(monkeypatch, "us" * 50)
    days = {"u1": [], "s2": []}
    for day in (1, 2, 3, 4, 5, 6, 12, 31):
        for minute in range(10):
            now = datetime(2026, 12, day, 10, minute).astimezone()
            monkeypatch.setattr(ps, "_now", lambda: now)
            card_id = _next(board).json()["id"]
            if card_id in days:
                days[card_id].append(day)
            _solve(board, card_id, ok=day > 1 or card_id not in days)
    assert days == {"u1": [1, 2, 5], "s2": [1, 2, 5]}


def test_a_returning_card_is_served_like_a_new_one(board, monkeypatch):
    _pool_of(monkeypatch, "us" * 10)
    new = _next(board).json()
    _solve(board, new["id"], ok=False)
    # The first place of 14 December is for a returning unsafe card.
    monkeypatch.setattr(ps, "_now", lambda: datetime(2026, 12, 14, 10).astimezone())
    assert _next(board).json() == new


def test_without_a_miss_a_day_has_five_of_each_answer_and_the_recent_ones_first(board, monkeypatch):
    # Seven unsafe cards to one safe card. s3 is from a game lost this week. The second day has no new safe card left.
    _pool_of(monkeypatch, "uuuuuuus" * 5, deciding=["s3"])
    docs = {}
    assert _play(monkeypatch, docs, 10) == "s3 s0 u0 s1 s2 u1 u2 s4 u3 u4".split()
    assert _play(monkeypatch, docs, 14) == "u5 s3 s0 u6 u7 u8 s1 s2 s4 u9".split()


def test_twenty_days_without_a_miss_have_five_of_each_answer_and_both_sides_take_turns(board, monkeypatch):
    # The two-move cards and the safe checks wait behind all the others.
    _pool_of(monkeypatch, "u" * 60 + "s" * 80 + "U" * 80 + "S" * 40)
    docs = {}
    days = [_play(monkeypatch, docs, day) for day in range(1, 21)]
    assert all(Counter(card_id[0].lower() for card_id in day) == {"u": 5, "s": 5} for day in days)
    served = [card_id for day in days for card_id in day]
    assert [card_id for card_id in served if card_id[0] in "Uu"] == [
        card_id for n in range(34) for card_id in (f"U{2 * n}", f"U{2 * n + 1}", f"u{n}")][:100]
    assert [card_id for card_id in served if card_id[0] in "Ss"] == [
        card_id for n in range(34) for card_id in (f"S{n}", f"s{2 * n}", f"s{2 * n + 1}")][:100]


@pytest.mark.parametrize(("earlier", "served"), [
    ("U" * 9 + "u" * 10, "U9 U10 u10 U11 U12"),
    ("u" * 10 + "U" * 9, "U9 u10 U10 U11 u11"),
], ids=["after-ten-others", "after-nine-two-move-cards"])
def test_long_runs_of_earlier_answers_do_not_pile_up_turns(board, monkeypatch, earlier, served):
    _pool_of(monkeypatch, "usU" * 20)
    docs = {
        f"{kind}{earlier[:n].count(kind)}": {"history": [{"at": f"2026-12-09T10:{n:02d}:00", "ok": True}]}
        for n, kind in enumerate(earlier)
    }
    assert [card_id for card_id in _play(monkeypatch, docs, 10) if card_id[0] in "Uu"] == served.split()


def test_a_missed_card_returns_and_the_turn_goes_on_from_the_last_new_card(board, monkeypatch):
    _pool_of(monkeypatch, "us" * 10 + "US" * 10)
    docs = {}
    assert _play(monkeypatch, docs, 10) == "S0 s0 U0 s1 S1 U1 u0 s2 U2 U3".split()
    docs["u0"]["history"][0]["ok"] = False
    # U4 starts a pair. Returning u0 does not interrupt it or start a new pair.
    assert _play(monkeypatch, docs, 11) == "s3 u1 S2 s4 U4 s5 u0 U5 u2 S3".split()


@pytest.mark.parametrize(("deciding", "served"), [
    (["U5", "s5"], "s5 s0 U5 S0 s1 U0 u0 s2 U1 U2"),
    (["u5", "U5", "S5"], "S5 s0 U5 s1 S0 u5 U0 s2 U1 u0"),
], ids=["one-of-each-answer", "two-unsafe-cards"])
def test_new_cards_of_a_lost_game_come_first_and_the_turn_goes_on_after_them(board, monkeypatch, deciding, served):
    _pool_of(monkeypatch, "us" * 10 + "US" * 10, deciding=deciding)
    assert _play(monkeypatch, {}, 10) == served.split()


@pytest.mark.parametrize(("kinds", "deciding", "days"), [
    ("TTTTUUUUUUuuuuu", [], ["U0 U1 u0 U2 U3", "u1 U4 U5 u2 T0", "T1 u3 T2 T3 u4"]),
    ("TTTTUUuuuu", ["T1", "U1"], ["U1 U0 u0 T0 T1", "u1 T2 T3 u2 u3"]),
    ("ttUUUUUUuu", ["t1"], ["U0 U1 u0 U2 U3", "u1 U4 U5 t0 t1"]),
    ("TTUFUUuuuu", [], ["U0 F0 u0 U1 U2", "u1 T0 T1 u2 u3"]),
], ids=["keep-the-turn", "recent-losses", "exchange-on-one-square", "taking-back-on-ply-four"])
def test_new_cards_with_three_moves_wait_for_shorter_cards_of_their_turn(board, monkeypatch, kinds, deciding, days):
    _pool_of(monkeypatch, kinds + "s" * len(kinds), deciding=deciding)
    docs = {}
    for day, expected in enumerate(days, start=10):
        assert [key for key in _play(monkeypatch, docs, day) if key[0] != "s"] == expected.split()


@pytest.mark.parametrize(("kinds", "served"), [
    ("us" * 9 + "US", "S0 s0 U0 s1 s2 u0 u1 s3 u2 u3"),
    ("us" * 8 + "US" * 2, "S0 s0 U0 s1 S1 U1 u0 s2 u1 u2"),
])
def test_the_other_new_cards_go_on_when_the_two_move_cards_run_out(board, monkeypatch, kinds, served):
    _pool_of(monkeypatch, kinds)
    assert _play(monkeypatch, {}, 10) == served.split()


@pytest.mark.parametrize("kinds", ["uU", "sS"], ids=["only-unsafe", "only-safe"])
def test_a_pool_with_cards_for_one_answer_still_serves_ten(board, monkeypatch, kinds):
    _pool_of(monkeypatch, kinds * 10)
    assert len(set(_play(monkeypatch, {}, 10))) == 10


@pytest.mark.parametrize("ok", [True, False])
@pytest.mark.parametrize(("safe_missed", "served"), [
    (0, "s15 s0 u8 s1 s2 u9 u0 s3 u1 u10"),
    (8, "s15 s8 u8 s9 s0 u9 u0 s1 u1 u10"),
], ids=["only-unsafe-misses", "misses-of-both-kinds"])
def test_a_day_with_returning_cards_has_five_of_each_answer(board, monkeypatch, safe_missed, served, ok):
    # Of eight unsafe cards due, the oldest two return and three unsafe cards are new. Only two later safe
    # misses can still return. The first new safe card is s15, from a game lost this week.
    _pool_of(monkeypatch, "us" * 20, deciding=["s15"])
    docs = _missed("u", 8, day=8) | _missed("s", safe_missed, day=9)
    assert _play(monkeypatch, docs, 10, ok=ok) == served.split()


@pytest.mark.parametrize(("docs", "returning"), [
    (_missed("u", 2, 8) | _missed("U", 3, 9), "U0 u0"),
    (_missed("u", 6, 8) | _missed("U", 3, 9), "U0 u0"),
    (_missed("u", 3, 7) | _missed("u", 1, 8) | _missed("U", 1, 9), "U0 u1"),
    (_missed("u", 1, 7) | _missed("U", 2, 8) | _missed("U", 1, 9), "U1 u0"),
    (_missed("U", 3, 7) | _missed("U", 1, 9), "U1 U2"),
    (_missed("u", 3, 7) | _missed("u", 2, 8) | _missed("u", 1, 9), "u2 u1"),
    (_missed("T", 1, 7) | _missed("t", 1, 7) | _missed("U", 1, 8) | _missed("u", 1, 8), "T0 t0"),
], ids=["one-of-each", "past-four-older-misses", "one-two-move-card", "older-U-first", "only-U", "only-u", "three-moves"])
def test_missed_unsafe_cards_return_oldest_of_each_kind_two_moves_first(board, monkeypatch, docs, returning):
    _pool_of(monkeypatch, "uUs" * 10 + "Tt")
    missed = set(docs)
    assert [card_id for card_id in _play(monkeypatch, docs, 10) if card_id in missed] == returning.split()


def test_two_missed_unsafe_cards_return_each_day_until_they_are_due_again(board, monkeypatch):
    # Four older safe cards still return. After a right answer each card is due again three days later.
    _pool_of(monkeypatch, "uUs" * 20)
    docs = _missed("s", 4, 7) | _missed("u", 4, 8) | _missed("U", 2, 9)
    missed = set(docs)
    for day, returning in enumerate(("s0 s1 s2 U0 s3 u0", "U1 u1", "u2 u3", "s0 s1 s2 s3 U0 u0"), start=10):
        assert [card_id for card_id in _play(monkeypatch, docs, day) if card_id in missed] == returning.split()


def test_a_day_with_returning_cards_serves_each_card_once_before_any_again(board, monkeypatch):
    # The draw asks for five safe cards and this pool has one.
    _pool_of(monkeypatch, "s" + "u" * 11)
    for day in range(10, 15):
        served = _play(monkeypatch, _missed("u", 1, day=9), day, count=13)
        assert len(set(served[:12])) == 12


def test_fourteen_days_of_returning_safety_cards(board, monkeypatch):
    # The first ten cards of the pool, served while nothing is due yet, have five of each kind.
    _pool_of(monkeypatch, "ussU" * 40)
    docs = {}

    def serve(day, turn, ok):
        card_id, = _play(monkeypatch, docs, 1 + day, count=1, ok=ok)
        return card_id, card_id[0].lower()

    play_fourteen_days(serve, "us", most_per_side={"u": 2, "s": 3})


# --- positions answered in Tactic or not? ------------------------------------------------------------

def _scanned(card_ids, *times):
    """Answers in Tactic or not? to the positions of these cards, at (day, hour) of December 2026."""
    history = [{"at": datetime(2026, 12, day, hour).astimezone().isoformat(), "ok": True} for day, hour in times]
    return {tactic_cards.card_id(card["game"], card["ply"]): {"history": history}
            for card in ps.pool()["cards"] if card["id"] in card_ids}


def test_a_position_answered_in_tactic_or_not_rests_and_the_next_card_of_its_kind_comes(board, monkeypatch):
    _pool_of(monkeypatch, "us" * 10 + "US" * 10)
    assert _play(monkeypatch, {}, 10) == "S0 s0 U0 s1 S1 U1 u0 s2 U2 U3".split()
    scan = _scanned(["U0", "s0"], (10, 9))
    assert _play(monkeypatch, {}, 10, scan=scan) == "S0 s1 U1 s2 S1 U2 u0 s3 U3 U4".split()


@pytest.mark.parametrize(("times", "day", "dealt"), [
    ([(10, 9)], 10, False),
    ([(10, 9)], 23, False),
    ([(10, 9)], 24, True),
    # At two in the morning it is still the training day before.
    ([(10, 2)], 22, False),
    ([(10, 2)], 23, True),
    ([(1, 9), (10, 9)], 20, False),
], ids=["same-day", "day-13", "day-14", "day-13-of-a-late-answer", "day-14-of-a-late-answer", "the-last-answer-counts"])
def test_a_resting_card_is_dealt_again_from_day_fourteen_on(board, monkeypatch, times, day, dealt):
    _pool_of(monkeypatch, "us" * 20)
    assert ("u0" in _play(monkeypatch, {}, day, scan=_scanned(["u0"], *times))) is dealt


@pytest.mark.parametrize(("url", "ref"), [(None, "g1"), ("https://www.chess.com/game/live/100000000001", "100000000001")])
def test_a_card_rests_by_its_game_and_ply(board, monkeypatch, url, ref):
    # Only the position of ply 17 was answered in Tactic or not?. The other unsafe card comes in its place.
    (played, _), _ = ps.dataset.load_games()
    played.url = url
    scan = {f"scn-{ref}-17": {"history": [{"at": datetime(2026, 12, 13, 9).astimezone().isoformat(), "ok": True}]}}
    for answers, dealt in [(None, [f"saf-{ref}-17", f"saf-{ref}-13"]), (scan, [MATED, f"saf-{ref}-13"])]:
        docs = {MATED: {"history": [{"at": "2026-12-01T12:00:00Z", "ok": True}]}}
        assert _play(monkeypatch, docs, 13, count=2, scan=answers) == dealt


def test_the_partner_of_a_resting_card_is_dealt(board, monkeypatch):
    _pool_of(monkeypatch, "us" * 10)
    cards = {card["id"]: card for card in ps.pool()["cards"]}
    cards["s0"].update(game=cards["u0"]["game"], pair="u0")
    assert _play(monkeypatch, {}, 10, count=4, scan=_scanned(["u0"], (10, 9))) == "s0 s1 u1 s2".split()


def test_when_every_new_card_rests_one_answered_before_comes_as_if_none_were_new(board, monkeypatch):
    _pool_of(monkeypatch, "us" * 3)
    answered = {"at": datetime(2026, 12, 2, 10).astimezone().isoformat(), "ok": True}
    docs = {card_id: {"history": [answered]} for card_id in ("u0", "s0")}
    scan = _scanned(["u1", "u2", "s1", "s2"], (10, 9))
    assert sorted(_play(monkeypatch, docs, 10, count=2, scan=scan)) == ["s0", "u0"]


def test_a_missed_card_comes_back_although_its_position_was_answered_in_tactic_or_not(board, monkeypatch):
    _pool_of(monkeypatch, "us" * 20)
    scan = _scanned(["u0", "u1"], (9, 9))
    served = _play(monkeypatch, _missed("u", 1, day=9), 10, scan=scan)
    assert "u0" in served and "u1" not in served


@pytest.mark.parametrize("resting", ["u0 s1", "u0 u1 u2 s0 s1 s2"], ids=["two-of-six", "all-six"])
def test_a_small_pool_still_fills_its_day_and_the_resting_cards_come_last(board, monkeypatch, resting):
    _pool_of(monkeypatch, "us" * 3)
    served = _play(monkeypatch, {}, 10, count=6, scan=_scanned(resting.split(), (10, 9)))
    assert len(set(served)) == 6
    assert sorted(served[-len(resting.split()):]) == sorted(resting.split())


def test_the_day_line_counts_toward_ten_and_says_done_at_ten(monkeypatch):
    monkeypatch.setattr(ps, "pool", lambda: {"cards": [{}] * 25, "held": {}})

    def attempt(minute, ok):
        at = f"2026-12-10T10:{minute:02d}:00"
        return {"id": f"x@{at}", "at": at, "ok": ok}

    state = {"quizzes": {"safety": {f"saf-g{n}-1": {"history": [attempt(n, n % 3 != 0)]} for n in range(1, 11)}}}
    today = datetime(2026, 12, 10).date()
    assert ps.day_status(state, today) == {"done": 10, "goal": 10, "clean": 7, "text": "Today 10/10 done · right first try 7/10"}
    del state["quizzes"]["safety"]["saf-g10-1"]
    assert ps.day_status(state, today)["text"] == "Today 9/10 · right first try 6/9"
    assert ps.day_status(state, datetime(2026, 12, 11).date())["text"] == "Today 0/10"


def test_goal_status_counts_first_attempts_for_the_requested_mode():
    missed = {"id": "x@1", "at": "2026-12-10T10:00:00", "ok": False}
    right = {"id": "x@2", "at": "2026-12-10T10:01:00", "ok": True}
    earlier = {"id": "x@3", "at": "2026-12-09T10:00:00", "ok": True}
    state = {"quizzes": {
        "scan": {"a": {"history": [missed, right]}, "b": {"history": [right]}, "c": {"history": [earlier]}},
        "safety": {"d": {"history": [right]}},
    }}
    today = datetime(2026, 12, 10).date()
    assert ps.goal_status(state, "scan", 2, today) == {
        "done": 2, "goal": 2, "clean": 1, "text": "Today 2/2 done · right first try 1/2",
    }


def test_a_pool_smaller_than_ten_sets_the_goal_and_is_done_once_every_card_is_answered(monkeypatch):
    monkeypatch.setattr(ps, "pool", lambda: {"cards": [{}] * 2, "held": {}})
    history = {"history": [{"id": "x@1", "at": "2026-12-10T10:00:00", "ok": True}]}
    state = {"quizzes": {"safety": {"saf-g1-1": history, "saf-g2-1": history}}}
    assert ps.day_status(state, datetime(2026, 12, 10).date())["text"] == "Today 2/2 done · right first try 2/2"
    monkeypatch.setattr(ps, "pool", lambda: {"cards": [], "held": {}})
    assert ps.day_status({}, datetime(2026, 12, 10).date())["text"] == "Today 0/0"


@pytest.fixture
def seoul_clock(monkeypatch):
    with contextlib.ExitStack() as restore:
        if hasattr(time, "tzset"):
            restore.callback(time.tzset)
            local = restore.enter_context(monkeypatch.context())
            local.setenv("TZ", "Asia/Seoul")
            time.tzset()
        yield


def test_an_answer_at_one_in_the_morning_counts_toward_the_previous_training_day(board, monkeypatch, seoul_clock):
    client = board
    monkeypatch.setattr(ps, "_now", lambda: datetime(2026, 12, 14, 1, 0).astimezone())
    served = _next(client).json()
    assert served["day"]["text"] == "Today 0/3"
    _answer(client, MATED, "safe")
    assert _show(client, MATED).json()["day"]["text"] == "Today 1/3 · right first try 0/1"
    state = puzzle_rating.load_state()
    assert ps.day_status(state, datetime(2026, 12, 13).date())["done"] == 1
    monkeypatch.setattr(ps, "_now", lambda: datetime(2026, 12, 14, 3, 0).astimezone())
    assert ps.day_status(state)["text"] == "Today 0/3"
    _answer(client, _next(client).json()["id"], "safe")
    state = puzzle_rating.load_state()
    assert ps.day_status(state)["done"] == 1 and state[ps.QUEUE] == {"2026-12-13": 3, "2026-12-14": 3}


def test_a_capture_asks_whether_it_is_safe_to_take():
    after_e4_d5 = "rnbqkbnr/ppp1pppp/8/3p4/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
    assert ps.question({"fen": after_e4_d5, "move": "e4d5", "move_san": "exd5"}) == "Safe to take on d5 with your pawn (exd5)?"
    assert ps.question({"fen": after_e4_d5, "move": "g1f3", "move_san": "Nf3"}) == "Safe to play your knight to f3 (Nf3)?"


def test_no_games_means_no_cards(board, monkeypatch):
    client = board
    monkeypatch.setattr(ps.dataset, "load_games", lambda: ([], {}))
    monkeypatch.setattr(ps, "_POOL", {})
    missing = _next(client)
    assert missing.status_code == 200
    assert missing.json()["empty"] == "No Safety cards yet - analyse some of your rapid games first."
    assert "error" not in missing.json()
    assert missing.json()["day"] == {"done": 0, "goal": 0, "clean": 0, "text": "Today 0/0"}
    assert puzzle_rating.load_state()[ps.QUEUE] == {}
    assert preview(client, "safety") == {"empty": True}


# --- stats and the daily check ----------------------------------------------------------------------

def test_the_stats_report_right_first_try_per_side_by_kind_and_time(board):
    client = board
    assert client.get("/api/puzzle/state").json()["safety"] == {"n": 0, "lines": []}
    for card_id, call, square in ((MATED, "unsafe", "e8"), (BEST, "unsafe", "f3"), (HUNG, "safe", None)):
        _next(client)
        _answer(client, card_id, call, square)
    _next(client)
    _answer(client, BEST, "safe")
    safety = client.get("/api/puzzle/state").json()["safety"]
    assert safety["n"] == 3
    assert safety["lines"][:5] == [
        "Unsafe moves: right first try 1/2 (50%) · saw the danger 1/2",
        "Safe moves: right first try 0/1 (0%)",
        "By kind (right/seen): allowed mate 1/1 · hung a piece 0/1",
        "Right first try by origin: their threat was already there 1/1 · your move created it 0/1",
        "Their reply is a check: right 1/1",
    ]
    assert safety["lines"][5].startswith("Time per card: median ") and safety["lines"][5].endswith("(n=4)")


def test_origin_stats_count_only_first_attempts_with_a_known_origin():
    first = {"at": "2026-12-10T10:00:00", "expected": "unsafe", "ok": False}
    retry = {**first, "at": "2026-12-11T10:00:00", "ok": True, "origin": "created"}
    state = {"quizzes": {"safety": {HUNG: {"history": [retry, first]}}}}
    assert not any(line.startswith("Right first try by origin:") for line in ps.stats(state)["lines"])
    first["origin"] = "created"
    assert "Right first try by origin: your move created it 0/1" in ps.stats(state)["lines"]


def test_the_check_line_counts_first_answers_on_unsafe_cards_of_the_pool(board, monkeypatch):
    _pool_of(monkeypatch, "uuuUS")
    right = {"at": "2026-12-02T10:00:00", "expected": "unsafe", "ok": True}
    wrong_before = {**right, "at": "2026-12-01T10:00:00", "ok": False}
    # A reply that is no check, a safe card, and a card that left the pool.
    docs = {"U0": {"history": [right]}, "S0": {"history": [{**right, "expected": "safe"}]}, "u9": {"history": [right]}}
    state = {"quizzes": {"safety": docs}}
    assert not any(line.startswith("Their reply is a check") for line in ps.stats(state)["lines"])
    docs.update(u0={"history": [right]}, u1={"history": [right, wrong_before]})
    assert "Their reply is a check: right 1/2" in ps.stats(state)["lines"]


def _attempts_output(data_dir, mode):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert insights_cli.main(["attempts", "--mode", mode, "--data-dir", data_dir]) == 0
    return json.loads(out.getvalue())


def test_the_attempts_command_prints_the_history_for_the_daily_check_without_writing(board, tmp_path, monkeypatch):
    client = board
    _next(client)
    _answer(client, MATED, "unsafe", "e8")
    _next(client)
    _answer(client, BEST, "unsafe", "f3")
    state_path = tmp_path / "puzzles" / "state.json"
    before = hashlib.sha256(state_path.read_bytes()).hexdigest()
    monkeypatch.setattr(config, "DATA_DIR", "/nowhere")
    dump = _attempts_output(str(tmp_path), "safety")
    assert hashlib.sha256(state_path.read_bytes()).hexdigest() == before
    assert dump["mode"] == "safety" and sorted(dump["docs"]) == [BEST, MATED]
    doc = dump["docs"][MATED]
    assert set(doc) == {"pid", "set", "kind", "first", "last", "n", "updatedAt", "history"}
    assert (doc["pid"], doc["set"], doc["kind"], doc["n"]) == (MATED, "safety", "allowed_mate", 1)
    assert doc["first"] == doc["last"] == doc["history"][0] and doc["updatedAt"] == doc["last"]["at"]
    assert dump["records"][BEST] == {
        "id": BEST, "expected": "safe", "move": "b1d2", "move_san": "Nbd2", "kind": None, "kind_label": None,
        "origin": None, "origin_label": None}
    assert (dump["records"][MATED]["kind"], dump["records"][MATED]["kind_label"]) == ("allowed_mate", "allowed mate")
    assert (dump["records"][MATED]["origin"], dump["records"][MATED]["origin_label"]) == ("already", "their threat was already there")


def test_each_serve_records_the_days_goal_on_the_training_day_and_the_latest_serve_wins(board, monkeypatch):
    # At 01:00 the training day is still the previous date; after the pool shrinks, the next serve overwrites it.
    client = board
    monkeypatch.setattr(ps, "_now", lambda: datetime(2026, 12, 11, 1, 0).astimezone())
    _next(client)
    assert puzzle_rating.load_state()[ps.QUEUE] == {"2026-12-10": 3}
    monkeypatch.setattr(ps.dataset, "load_games", lambda: ([italian_game()], {}))
    monkeypatch.setattr(ps.dataset, "history_key", lambda: ("one game",))
    assert _next(client).json()["day"]["goal"] == 2
    assert puzzle_rating.load_state()[ps.QUEUE] == {"2026-12-10": 2}


def test_a_card_dealt_as_the_day_ends_belongs_to_that_day(board, monkeypatch):
    # The clock passes 03:00 right after the card is dealt, and the new day begins with a safe card.
    clock = iter([datetime(2026, 12, 15, 2, 59, 59).astimezone()])
    monkeypatch.setattr(ps, "_now", lambda: next(clock, datetime(2026, 12, 15, 3, 0).astimezone()))
    assert _next(board).json()["id"] == MATED
    assert puzzle_rating.load_state()[ps.QUEUE] == {"2026-12-14": 3}
    assert _next(board).json()["id"] == BEST


def test_the_attempts_command_prints_the_queue_and_an_old_state_without_it_still_loads(board, tmp_path, monkeypatch):
    client = board
    _next(client)
    state_path = tmp_path / "puzzles" / "state.json"
    monkeypatch.setattr(config, "DATA_DIR", "/nowhere")
    dump = _attempts_output(str(tmp_path), "safety")
    assert set(dump) == {"mode", "docs", "records", "queue"} and dump["queue"] == {"2026-12-13": 3}
    old = json.loads(state_path.read_text(encoding="utf-8"))
    del old[ps.QUEUE]
    state_path.write_text(json.dumps(old), encoding="utf-8")
    assert _attempts_output(str(tmp_path), "safety")["queue"] == {}
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    assert puzzle_rating.load_state()[ps.QUEUE] == {}


def test_the_attempts_command_reads_a_missing_state_as_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path / "elsewhere"))
    assert _attempts_output(str(tmp_path), "safety") == {"mode": "safety", "docs": {}, "records": {}, "queue": {}}
    assert not (tmp_path / "puzzles").exists()


def test_a_safety_attempt_advances_the_daily_streak_and_leaves_rating_and_history_alone(board, streak_clock):
    client = board
    streak_clock("2026-12-11T02:59")
    before = puzzle_rating.load_state()
    rating = client.get("/api/puzzle/config").json()
    for card_id in (MATED, BEST):
        _next(client)
        _answer(client, card_id, "safe")
        assert puzzle_rating.load_state()["daily_streak"] == 1
    after = puzzle_rating.load_state()
    changed = ("quizzes", ps.QUEUE, "daily_streak", "best_daily_streak", "last_active_date")
    assert {key: value for key, value in after.items() if key not in changed} == {
        key: value for key, value in before.items() if key not in changed}
    assert after["daily_streak"] == after["best_daily_streak"] == 1
    assert after["last_active_date"] == "2026-12-10"
    assert sorted(after["quizzes"]["safety"]) == [BEST, MATED]
    again = client.get("/api/puzzle/config").json()
    assert again["daily_streak"] == again["best_daily_streak"] == 1
    for key in ("your_rating", "rd", "streak", "best_streak"):
        assert again[key] == rating[key], key


def test_the_answers_of_the_removed_threats_drill_and_their_streak_survive_a_safety_answer(board, tmp_path, streak_clock):
    # The file of a player who answered only Threats cards on the day before. Its last day is part of the streak.
    streak_clock("2026-12-13T10:00")
    kept = {
        "threats": {"thr-g0-5": {"history": [
            {"id": "thr-g0-5@2026-12-12T21:11:03", "at": "2026-12-12T21:11:03", "ok": True, "expected": "free",
             "answer": "d4", "kind": "free", "missed": True, "pv": ["f3d4"], "pv_san": ["Nxd4"], "secs": 3.2},
        ]}},
        "threat_queue": {"2026-12-11": 9, "2026-12-12": 10},
    }
    state = puzzle_rating.load_state()
    state.update(quizzes={"threats": kept["threats"]}, threat_queue=kept["threat_queue"],
                 daily_streak=4, best_daily_streak=4, last_active_date="2026-12-12")
    state_path = tmp_path / "puzzles" / "state.json"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    assert puzzle_rating.load_state() == state
    puzzle_rating.save_state(puzzle_rating.load_state())
    assert json.loads(state_path.read_text(encoding="utf-8")) == state
    assert board.get("/api/puzzle/state").json()["daily_streak"] == 4

    _next(board)
    assert _answer(board, MATED, "unsafe", "e8").json()["ok"]
    stored = json.loads(state_path.read_text(encoding="utf-8"))
    assert {"threats": stored["quizzes"]["threats"], "threat_queue": stored["threat_queue"]} == kept
    assert list(stored["quizzes"]) == ["threats", "safety"]
    assert (stored["daily_streak"], stored["last_active_date"]) == (5, "2026-12-13")
