"""'Tactic or not?' through the board's routes: serving a card without its answer, the call, the full line
with automatic replies, a mate, another winning move or one that is worth as much accepted, a slower win, a safe or
losing miss with one retry, tactics that start with a quiet move, decoys answered either way, the quiet move after a right No tactic,
what was played in the game, the day's ten cards, the attempt history, the stats, the rating left alone, the
`attempts` command and the night run that finds new decoys. The pool is hand-built from synthetic positions.
Stockfish is a fake process behind the real engine pool, so the engine cache and the depth and time limits are
exercised: no Stockfish, no network."""
from __future__ import annotations

import contextlib
import hashlib
import io
import itertools
import json
import random
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, call

import chess
import chess.engine
import pytest
from chess.engine import Cp, Mate
from fastapi.testclient import TestClient

from server import config
from server.core import engine
from server.core import puzzle_mistakes
from server.core import puzzle_rating
from server.core import puzzle_scan as ps
from server.core import puzzle_session
from server.core import puzzles
from server.insights import __main__ as insights_cli
from server.insights import tactic_cards
from server.insights.tactic_cards import NO_TACTIC, TACTIC
from server.insights.tagger import condition_count
from server.web import app as app_module
from server.web import routes_puzzles as rp
from test_deck_flow import assert_preview_is_the_next_card, board as deck_board, interleave, play_fourteen_days, preview, set_engine
from test_history_cache import _keep
from test_insights_openings import SHUFFLE, synthetic_game
from test_tactic_cards import QUIET, fork_game, game, missed_knight, refute_record

ODDS = [{"conditions": 0, "positions": 7322, "forcing_wins": 365}, {"conditions": 1, "positions": 3400, "forcing_wins": 603},
        {"conditions": 2, "positions": 1070, "forcing_wins": 347}, {"conditions": 3, "positions": 114, "forcing_wins": 65}]
# Black's 1...Ke8 walks into 2.Nc7+, forking the king and the a8 rook: 2...Kd7 3.Nxa8.
FORK_BEFORE = "r2k4/8/8/1N6/8/8/8/4K3 b - - 0 1"
# Black's 1...Nd4 leaves the knight loose; the card's line takes it, but 2.Ra8# mates at once.
MATE_BEFORE = "6k1/5ppp/8/1n6/8/8/3Q1PPP/R5K1 b - - 0 1"
# After 1.e4 e5 2.Nf3 Nc6 the best move is the quiet 3.Bb5, and 3.Nxe5 is refuted by 3...Nxe5 4.d4.
QUIET_BEFORE = "rnbqkbnr/pppp1ppp/8/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 1 2"
NXE5 = {"uci": "f3e5", "san": "Nxe5", "check": False, "capture": True, "recapture": False,
        "refutation_uci": ["c6e5", "d2d4"], "line_uci": ["f3e5", "c6e5", "d2d4"], "line_san": ["Nxe5", "Nxe5", "d4"],
        "win": 22.0, "drop": 33.0, "mate_for_us": False, "gain": -2, "wins": False}
# What the fake engine answers after each move it is asked about: the continuation, opponent first.
REPLIES = {
    # 2.Kd2 still wins the rook in time: 2...Kd8 3.Nc7 Kd7 4.Nxa8.
    "e1d2": ["e8d8", "b5c7", "d8d7", "c7a8"],
    # 2.Ke2 wins the rook only on the ninth ply, after three king shuffles.
    "e1e2": ["e8d8", "e2e3", "d8c8", "e3e4", "c8d8", "b5c7", "d8d7", "c7a8"],
    # 2.Kf1 loses nothing but wins nothing.
    "e1f1": ["e8d8", "f1e1"],
    # 2.Nd6+ Kd7 3.Ke2 Kxd6 loses the knight.
    "b5d6": ["e8d7", "e1e2", "d7d6"],
    # 3.d4 exd4 4.Nxd4 Nxd4 loses a knight for a pawn.
    "d2d4": ["e5d4", "f3d4", "c6d4"],
}


def _card(card_id, before, setup, line, expected=TACTIC, motif="fork", fresh=True, tries=()):
    board = chess.Board(before)
    setup_san = board.san(chess.Move.from_uci(setup))
    board.push_uci(setup)
    chips = tactic_cards.chip_conditions(board)
    moves = [chess.Move.from_uci(uci) for uci in line]
    return {
        "id": card_id, "expected": expected, "game": card_id, "date": "2026-11-20", "ply": 21, "move_number": 11,
        "color": "white", "fen": board.fen(), "prev_fen": before, "setup": setup, "setup_san": setup_san,
        "best": line[0], "best_san": board.san(moves[0]), "line": line, "mate": None,
        "motif": motif if expected == TACTIC else None, "conditions": tactic_cards.square_names(chips),
        "count": condition_count(chips), "free": [], "fresh": fresh, "balanced": True, "missed": False,
        "loss": 20.0 if expected == TACTIC else 2.0, "failed_try": False, "note": None,
        "tries": list(tries), "recapture": None, "tempt": tactic_cards.scan_tempt(board, condition_count(chips), tries),
        "plies": tactic_cards.tactic_plies(board, moves) if expected == TACTIC else 0,
        "game_id": "g-" + card_id, "reviewed_side": "white", "game_url": None, "white": "me", "black": "opp",
        "speed": "rapid", "accept_swing": 7.0,
    }


FORK = _card("scn-a-fork", FORK_BEFORE, "d8e8", ["b5c7", "e8d7", "c7a8"])
MATE = _card("scn-b-mate", MATE_BEFORE, "b5d4", ["d2d4"], motif="missed_capture_simple")
DECOY = _card("scn-c-decoy", QUIET_BEFORE, "b8c6", ["f1b5"], expected=NO_TACTIC, tries=[NXE5])
# Black's 1...Nc3 leaves the knight loose, but 2.Ra8# mates at once, and so does 2.Qd8#.
MATE_IN_ONE = dict(_card("scn-e-mate-in-one", MATE_BEFORE, "b5c3", ["a1a8"], motif="mate"), mate=1)
# Black's 1...Ng2 loses the knight to 2.Kxg2, but 2.Ra7 locks the king in for 3.Rb8#.
MATE_IN_TWO = dict(
    _card("scn-f-mate-in-two", "7k/8/8/8/8/4n3/R7/1R4K1 b - - 0 1", "e3g2", ["a2a7", "h8g8", "b1b8"], motif="quiet"), mate=2)
# Black's 1...h5 leaves the queen and the knight loose. 2.Bxc6+ takes the knight with check first.
BETWEEN = _card("scn-i-between", "3rk3/5ppp/2n1P3/1B4b1/7q/2N5/5PP1/3QK2R b - - 0 1", "h7h5", ["b5c6"], motif="missed_capture_simple")
# Black's 1...Ba6 lets a pawn through: 2.Ne8+ Kc5 3.h7 Kxb6 4.h8=Q.
RACE = _card("scn-j-race", "5K2/6N1/1P1k3P/1b6/8/8/8/8 b - - 0 1", "b5a6", ["g7e8", "d6c5", "h6h7", "c5b6", "h7h8q"])


def _after(fen, uci):
    board = chess.Board(fen)
    board.push_uci(uci)
    return board.fen()


AFTER = {_after(card["fen"], uci): pv for card in (FORK, DECOY) for uci, pv in REPLIES.items()
         if chess.Move.from_uci(uci) in chess.Board(card["fen"]).legal_moves}
# Its score for the side to move: after a card's own move White is five pawns up, after any other move it is even.
SCORES: dict[str, chess.engine.Score] = {}


def _own_moves(cards):
    # The position after every move of the user in the lines of the cards, with the rest of the line.
    found = {}
    for card in cards:
        position = chess.Board(card["fen"])
        for number, uci in enumerate(card["line"][:card["plies"]], start=1):
            position.push_uci(uci)
            if number % 2:
                found[position.fen()] = card["line"][number:card["plies"]]
    return found


def _judged(monkeypatch, fen, uci, reply, score):
    monkeypatch.setitem(AFTER, _after(fen, uci), reply)
    monkeypatch.setitem(SCORES, _after(fen, uci), score)


class FakeStockfish:
    def __init__(self, searches, cards):
        self.id = {"name": "Fake"}
        self.searches = searches
        self.cards = cards

    def configure(self, options):
        pass

    def analyse(self, board, limit, multipv=1):
        fen = board.fen()
        self.searches.append({"fen": fen, "depth": limit.depth, "time": limit.time})
        found = {**_own_moves(self.cards), **AFTER}
        score = SCORES.get(fen, Cp(0 if fen in AFTER else -500))
        pv = [chess.Move.from_uci(uci) for uci in found[fen]]
        return [{"score": chess.engine.PovScore(score, board.turn), "pv": pv, "depth": limit.depth}]

    def quit(self):
        pass


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", 1)
    monkeypatch.setattr(rp, "_has_engine", lambda: True)
    monkeypatch.setattr(ps, "_now", lambda: datetime(2026, 12, 10, 10, 0).astimezone())
    cards = [FORK, MATE, DECOY]
    monkeypatch.setattr(ps, "pool", lambda: {"cards": cards, "odds": ODDS})
    searches = []
    monkeypatch.setattr(chess.engine.SimpleEngine, "popen_uci", lambda path: FakeStockfish(searches, cards))
    monkeypatch.setattr(engine, "_POOL", engine._EnginePool())
    puzzle_session.clear_current()
    yield TestClient(app_module.create_app()), cards, searches
    puzzle_session.clear_current()


def _next(client):
    return client.get("/api/puzzle/next", params={"source": "scan"})


def _call(client, card_id, call):
    return client.post("/api/puzzle/answer", json={"id": card_id, "call": call})


def _move(client, card_id, uci):
    return client.post("/api/puzzle/move", json={"id": card_id, "uci": uci})


def _history(card_id):
    return puzzle_rating.load_state()["quizzes"]["scan"][card_id]["history"]


def _serve(board, card):
    # Make `card` today's only card and serve it.
    client, cards, _ = board
    cards[:] = [card]
    served = _next(client).json()
    assert served["id"] == card["id"], served
    return served


# --- serving and the call ------------------------------------------------------------------------

@pytest.mark.parametrize("quiet", [False, True], ids=["loose-knight", "pawn-fork"])
def test_interleave_takes_only_the_tactic_from_a_stored_rapid_review(deck_board, monkeypatch, quiet):
    client, calls = deck_board
    interleave(monkeypatch)
    played = fork_game(0, played="a3") if quiet else missed_knight()
    # Give the ordinary first move a bigger loss than the missed tactic so it leads the deck.
    first = played.session.all_moves[0]
    first.classification, first.win_swing, first.win_after = "mistake", 25.0, first.win_before - 25.0
    first.best_move_san, first.best_line_uci = "d4", ["d2d4"]
    _keep(played)
    (tactic,) = ps.pool()["cards"]
    assert (tactic["expected"], tactic["ply"]) == (TACTIC, 7 if quiet else 5)
    deck = puzzle_mistakes.build_deck({})
    assert [deck["cards"][key]["ply"] for key in deck["plan"]["fresh"]] == [1, tactic["ply"]]
    card = client.get("/api/puzzle/next").json()
    assert (card["source"], card["solve_fen"]) == ("your_games", tactic["fen"])
    assert _move(client, card["id"], tactic["best"]).json()["correct"]
    for _ in range(2):
        assert "rating" in client.get("/api/puzzle/next").json()
    assert client.get("/api/puzzle/next?source=your_games").json()["ply"] == 1
    assert puzzle_mistakes.deck_status(puzzle_rating.load_state())["cards"] == 2
    assert calls == []


def test_next_serves_the_card_without_its_answer(board, streak_clock):
    client, _, _ = board
    streak_clock("2026-12-11T02:59")
    before = puzzle_rating.load_state()
    served = _serve(board, FORK)
    after = puzzle_rating.load_state()
    for key in ("daily_streak", "best_daily_streak", "last_active_date"):
        assert after[key] == before[key]
    for hidden in ("expected", "line", "conditions", "count", "best", "best_san", "tries", "motif", "moves", "free", "odds", "tempt"):
        assert hidden not in served, hidden
    assert (served["source"], served["fen"], served["setup_move"], served["setup_san"]) == ("scan", FORK_BEFORE, "d8e8", "Ke8")
    assert served["solve_fen"] == FORK["fen"] and served["side_to_move"] == "white"
    assert "chips" not in served
    assert served["day"] == {"done": 0, "total": 1, "clean": 0, "text": "Today 0/1"}


def test_calling_no_tactic_on_a_tactic_card_is_a_miss_that_shows_the_line(board):
    client, _, searches = board
    _serve(board, FORK)
    res = _call(client, FORK["id"], NO_TACTIC).json()
    assert (res["phase"], res["outcome"], res["ok"], res["headline"]) == ("done", "miss", False, "Missed: there was a tactic")
    assert res["line"]["sans"] == ["Nc7+", "Kd7", "Nxa8"]
    assert res["line"]["words"][0].startswith("You: knight to c7 (Nc7+)") and len(res["line"]["words"]) == 3
    assert res["line"]["words"][1] == "They: king to d7 (Kd7) · king steps out"
    assert res["credit"]["text"] == "Line: 0 of 2 moves right first time"
    assert res["motif"] == "fork" and res["odds"] == tactic_cards.odds_line(ODDS, FORK["count"])
    assert [chip["label"] for chip in res["chips"]] == ["Open king", "Loose and attacked", "Overloaded", "On one line"]
    for chip in res["chips"]:
        assert set(chip) == {"name", "label", "detector", "finds", "text"}
        assert chip["finds"] == FORK["conditions"][chip["name"]]
        assert chip["detector"] is bool(chip["finds"])
    assert (attempt := _history(FORK["id"])[0])["ok"] is False
    assert "chips" not in attempt
    assert (attempt["expected"], attempt["call"], attempt["line_moves"], attempt["moves"]) == (TACTIC, NO_TACTIC, 2, [])
    assert attempt["best_san"] == "Nc7+" and attempt["call_secs"] is not None and attempt["secs"] is not None
    assert searches == []


def test_calling_tactic_unlocks_the_line_and_shows_the_detectors_count(board):
    client, _, _ = board
    _serve(board, FORK)
    res = _call(client, FORK["id"], TACTIC).json()
    assert res == {
        "phase": "line", "count": FORK["count"], "odds": tactic_cards.odds_line(ODDS, FORK["count"]),
        "ahead": [
            {"moves": {"b5c7": {"correct": True, "is_complete": False, "opponent_reply_uci": "e8d7"}}, "others": None},
            {"moves": {"c7a8": {"correct": True, "is_complete": True}}, "others": None},
        ],
    }
    assert _call(client, FORK["id"], TACTIC).status_code == 400
    prog = puzzle_session.get_current()
    assert prog is not None and "chips" not in prog.puzzle


def test_an_answer_from_a_cached_page_ignores_chips(board):
    client, _, _ = board
    _serve(board, DECOY)
    res = client.post("/api/puzzle/answer", json={"id": DECOY["id"], "call": NO_TACTIC, "chips": ["line"]})
    assert res.status_code == 200 and res.json()["outcome"] == "correct_no"
    assert "chips" not in _history(DECOY["id"])[0]


def test_a_move_before_the_call_is_refused(board):
    client, _, _ = board
    _serve(board, FORK)
    assert _move(client, FORK["id"], "b5c7").json()["error"] == "Call it first: Tactic or No tactic."
    assert _call(client, FORK["id"], "maybe").status_code == 400


# --- the line ------------------------------------------------------------------------------------

def test_the_cached_line_plays_with_automatic_replies_and_files_a_clean_hit(board):
    client, _, searches = board
    _serve(board, FORK)
    _call(client, FORK["id"], TACTIC)
    first = _move(client, FORK["id"], "b5c7").json()
    assert first == {"correct": True, "is_complete": False, "verdict": "line", "opponent_reply_uci": "e8d7"}
    done = _move(client, FORK["id"], "c7a8").json()
    assert (done["correct"], done["is_complete"], done["verdict"]) == (True, True, "line")
    res = done["result"]
    assert (res["outcome"], res["ok"], res["headline"]) == ("hit", True, "Tactic found · line right first time")
    assert res["credit"] == {"right": 2, "of": 2, "text": "Line: 2 of 2 moves right first time"} and res["repeat"] is None
    assert res["day"]["done"] == 1 and res["day"]["clean"] == 1
    attempt = _history(FORK["id"])[0]
    assert attempt["ok"] is True and [step["verdict"] for step in attempt["moves"]] == ["line", "line"]
    assert searches == []


def test_a_mate_at_any_step_completes_the_card_without_the_engine(board):
    client, _, searches = board
    _serve(board, MATE)
    _call(client, MATE["id"], TACTIC)
    done = _move(client, MATE["id"], "a1a8").json()
    assert (done["correct"], done["is_complete"], done["verdict"]) == (True, True, "mate")
    assert done["result"]["ok"] is True and done["result"]["line"]["sans"] == ["Ra8#"]
    assert searches == []


def test_another_move_that_keeps_the_win_counts_and_the_line_follows_the_engine(board):
    client, _, searches = board
    _serve(board, FORK)
    _call(client, FORK["id"], TACTIC)
    first = _move(client, FORK["id"], "e1d2").json()
    # The list that came with the call no longer fits, so the answer brings the rest of the new line.
    assert first == {
        "correct": True, "is_complete": False, "verdict": "keeps", "opponent_reply_uci": "e8d8", "ahead": [
            {"moves": {"b5c7": {"correct": True, "is_complete": False, "opponent_reply_uci": "d8d7"}}, "others": None},
            {"moves": {"c7a8": {"correct": True, "is_complete": True}}, "others": None},
        ],
    }
    assert _move(client, FORK["id"], "b5c7").json() == {
        "correct": True, "is_complete": False, "verdict": "line", "opponent_reply_uci": "d8d7",
    }
    done = _move(client, FORK["id"], "c7a8").json()
    assert done["result"]["ok"] is True and done["result"]["credit"]["text"] == "Line: 3 of 3 moves right first time"
    assert done["result"]["line"]["sans"] == ["Kd2", "Kd8", "Nc7", "Kd7", "Nxa8"]
    assert [search["fen"] for search in searches] == [_after(FORK["fen"], "e1d2")]


def test_the_check_searches_the_position_after_the_move_at_the_sweep_depth_with_a_time_cap(board):
    client, _, searches = board
    _serve(board, FORK)
    _call(client, FORK["id"], TACTIC)
    _move(client, FORK["id"], "e1d2")
    assert searches == [{"fen": _after(FORK["fen"], "e1d2"), "depth": config.SWEEP_DEPTH, "time": ps.CHECK_SECONDS}]
    assert (config.SWEEP_DEPTH, ps.CHECK_SECONDS) == (16, 3.0)


def test_a_repeat_check_comes_from_the_engine_cache_even_after_a_restart(board, monkeypatch):
    client, _, searches = board
    _serve(board, FORK)
    _call(client, FORK["id"], TACTIC)
    _move(client, FORK["id"], "e1d2")
    prog = puzzle_session.set_current(ps._puzzle(FORK, ODDS))
    ps.answer(prog, TACTIC)
    assert ps.apply_move(prog, "e1d2")["verdict"] == "keeps" and len(searches) == 1
    # A fresh pool stands for a restarted board: the result comes back from engine-cache.jsonl.
    monkeypatch.setattr(engine, "_POOL", engine._EnginePool())
    prog = puzzle_session.set_current(ps._puzzle(FORK, ODDS))
    ps.answer(prog, TACTIC)
    assert ps.apply_move(prog, "e1d2")["verdict"] == "keeps" and len(searches) == 1


@pytest.mark.parametrize("card, right", [
    pytest.param(FORK, [["b5c7"], ["c7a8"]], id="two-moves"),
    # Here a mate counts at every move.
    pytest.param(MATE, [["d2d4", "a1a8"]], id="a-mate-instead-of-the-last-move"),
    pytest.param(dict(_card("scn-h-mates", "6k1/1p3ppp/8/1n6/8/8/3Q1PPP/R5K1 b - - 0 1", "b5d4", ["d2d4", "b7b6", "d4d8"]), plies=3),
                 [["d2d4", "a1a8"], ["d4d8", "a1a8"]], id="a-mate-instead-of-any-move"),
    pytest.param(MATE_IN_ONE, [["a1a8", "d2d8"]], id="two-mates"),
    pytest.param(MATE_IN_TWO, [["a2a7"], ["b1b8"]], id="a-mate-in-two"),
    pytest.param(DECOY, [], id="no-tactic"),
])
def test_the_list_that_comes_with_the_call_agrees_with_every_answer(board, monkeypatch, card, right):
    client, _, searches = board
    monkeypatch.setattr(rp, "_has_engine", lambda: False)
    served = _serve(board, card)
    assert "ahead" not in served and "ahead" not in client.get("/api/puzzle/current").json()
    ahead = _call(client, card["id"], TACTIC).json()["ahead"]
    assert [sorted(step["moves"]) for step in ahead] == [sorted(ucis) for ucis in right]
    for number, step in enumerate(ahead):
        ply = 1 + 2 * number
        fen = puzzles.position_fen({"fen": card["prev_fen"], "moves": [card["setup"], *card["line"]]}, ply)
        for move in chess.Board(fen).legal_moves:
            prog = puzzle_session.set_current(ps._puzzle(card, ODDS))
            ps.answer(prog, TACTIC)
            prog.ply_index = ply
            answer = _move(client, card["id"], move.uci()).json()
            known = step["moves"].get(move.uci(), step["others"])
            # Only the engine could say whether another move is as good.
            assert known.items() <= answer.items() if known else answer["needs_engine"], move.uci()
    assert searches == []


def test_a_slower_win_is_good_but_not_first_time_right(board):
    client, _, _ = board
    _serve(board, FORK)
    _call(client, FORK["id"], TACTIC)
    res = _move(client, FORK["id"], "e1e2").json()
    assert (res["correct"], res["is_complete"], res["revealed"], res["verdict"]) == (False, True, True, "slower")
    assert res["headline"] == "Good, but the tactic was Nc7+ Kd7 Nxa8." and res["refutation"] is None
    assert res["solution_uci"] == ["b5c7", "e8d7", "c7a8"] and res["solution_san"] == ["Nc7+", "Kd7", "Nxa8"]
    assert res["result"]["ok"] is False and res["result"]["credit"]["right"] == 0
    assert _history(FORK["id"])[0]["moves"] == [{"uci": "e1e2", "ok": False, "verdict": "slower"}]


@pytest.mark.parametrize(("uci", "reply", "score"), [
    pytest.param("d2c3", ["h7h6", "a1a8", "g8h7"], Cp(-2000), id="takes-the-knight"),
    pytest.param("d2f4", ["c3d5", "a1a8"], Mate(-1), id="mates-a-move-later"),
])
def test_on_a_mate_in_one_any_other_win_is_good_but_a_miss(board, monkeypatch, uci, reply, score):
    client, _, searches = board
    _judged(monkeypatch, MATE_IN_ONE["fen"], uci, reply, score)
    _serve(board, MATE_IN_ONE)
    _call(client, MATE_IN_ONE["id"], TACTIC)
    res = _move(client, MATE_IN_ONE["id"], uci).json()
    assert (res["correct"], res["is_complete"], res["revealed"], res["verdict"]) == (False, True, True, "slower")
    assert res["headline"] == "Good, but the tactic was Ra8#." and res["solution_san"] == ["Ra8#"]
    assert (res["result"]["ok"], res["result"]["credit"]["text"]) == (False, "Line: 0 of 1 move right first time")
    (attempt,) = _history(MATE_IN_ONE["id"])
    assert (attempt["ok"], attempt["moves"]) == (False, [{"uci": uci, "ok": False, "verdict": "slower"}])
    assert len(searches) == 1


@pytest.mark.parametrize(("uci", "san"), [("a1a8", "Ra8#"), ("d2d8", "Qd8#")])
def test_on_a_mate_in_one_every_mating_move_is_right(board, uci, san):
    client, _, searches = board
    _serve(board, MATE_IN_ONE)
    _call(client, MATE_IN_ONE["id"], TACTIC)
    done = _move(client, MATE_IN_ONE["id"], uci).json()
    assert (done["correct"], done["verdict"], done["result"]["ok"]) == (True, "mate", True)
    assert done["result"]["line"]["sans"] == [san] and searches == []


def test_on_a_longer_mate_a_move_that_wins_material_is_still_right(board, monkeypatch):
    client, _, _ = board
    monkeypatch.setitem(AFTER, _after(MATE_IN_TWO["fen"], "g1g2"), ["h8g8", "a2a7", "g8f8"])
    _serve(board, MATE_IN_TWO)
    _call(client, MATE_IN_TWO["id"], TACTIC)
    done = _move(client, MATE_IN_TWO["id"], "g1g2").json()
    assert (done["correct"], done["is_complete"], done["verdict"]) == (True, True, "keeps")
    assert done["result"]["ok"] is True and done["result"]["line"]["sans"] == ["Kxg2"]


def test_on_a_mate_a_mate_that_comes_much_later_is_good_but_a_miss(board, monkeypatch):
    client, _, searches = board
    later = ["h8g8", "a2a7", "g8f8", "h1h2", "f8e8", "h2h1", "e8f8", "b1b8"]
    _judged(monkeypatch, MATE_IN_TWO["fen"], "g1h1", later, Mate(-4))
    _serve(board, MATE_IN_TWO)
    _call(client, MATE_IN_TWO["id"], TACTIC)
    res = _move(client, MATE_IN_TWO["id"], "g1h1").json()
    assert (res["correct"], res["verdict"], res["headline"]) == (False, "slower", "Good, but the tactic was Ra7 Kg8 Rb8#.")
    assert len(searches) == 1


# --- a move that is worth as much as the stored one -------------------------------------------------

# 2.Rxh4 wins the queen, and after the in-between check 2...Rxd1+ 3.Nxd1 Bxh4 4.exf7+ Kf8 5.Bxc6 the knight a move later.
IN_BETWEEN = (BETWEEN, "h1h4", ["d8d1", "c3d1", "g5h4", "e6f7", "e8f8", "b5c6"])
# 2.b7 Bxb7 3.h7 Ke5 4.Ke7 Ke4 5.h8=Q: the pawn queens a move later.
A_MOVE_LATER = (RACE, "b6b7", ["a6b7", "h6h7", "d6e5", "f8e7", "e5e4", "h7h8q"])


@pytest.mark.parametrize(("card", "uci", "reply", "main"), [
    pytest.param(*IN_BETWEEN, "Bxc6+", id="an-in-between-check"),
    pytest.param(*A_MOVE_LATER, "Ne8+", id="a-pawn-that-queens-later"),
    pytest.param(FORK, "b5d6", REPLIES["b5d6"], "Nc7+", id="a-sacrifice"),
])
def test_a_move_that_is_worth_as_much_as_the_stored_one_ends_the_card_as_right(board, monkeypatch, card, uci, reply, main):
    client, _, searches = board
    _judged(monkeypatch, card["fen"], uci, reply, Cp(-460))
    _serve(board, card)
    _call(client, card["id"], TACTIC)
    done = _move(client, card["id"], uci).json()
    res = done.pop("result")
    assert done == {"correct": True, "is_complete": True, "verdict": "keeps"}
    assert (res["outcome"], res["ok"], res["repeat"]) == ("hit", True, f"That works too. Main line: {main}.")
    assert res["credit"] == {"right": 1, "of": 1, "text": "Line: 1 of 1 move right first time"}
    # What follows explains the stored tactic.
    assert res["line"]["ucis"] == card["line"][:card["plies"]] and res["show"]["sans"] == res["line"]["sans"]
    assert res["day"]["text"] == "Today 1/1 · right first try 1/1"
    (attempt,) = _history(card["id"])
    assert (attempt["ok"], attempt["line_moves"]) == (True, 1)
    assert attempt["moves"] == [{"uci": uci, "ok": True, "verdict": "keeps"}]
    assert [(tried["uci"], tried["correct"]) for tried in puzzle_session.get_current().tried] == [(uci, True)]
    assert [search["fen"] for search in searches] == [_after(card["fen"], uci), _after(card["fen"], card["best"])]
    assert client.post("/api/puzzle/giveup", json={"id": card["id"]}).json()["result"] == res


@pytest.mark.parametrize(("stored", "played", "right"), [
    pytest.param(Cp(-500), Cp(-420), True, id="eight-tenths-of-a-pawn-less"),
    pytest.param(Cp(-500), Cp(-419), False, id="more-than-eight-tenths-of-a-pawn-less"),
    pytest.param(Cp(-500), Cp(-400), False, id="a-pawn-less"),
    pytest.param(Cp(-500), Cp(-700), True, id="better"),
    # The win chance is the same after both, and still one of them misses a rook.
    pytest.param(Cp(-2000), Cp(-1500), False, id="a-rook-less-in-a-won-position"),
    pytest.param(Cp(-500), Mate(-9), True, id="a-mate-instead-of-a-piece"),
    pytest.param(Mate(-9), Cp(-900), False, id="a-piece-instead-of-a-mate"),
    # The review saw no mate at all after the stored move.
    pytest.param(Mate(-8), Mate(-9), True, id="a-mate-that-takes-a-move-longer"),
    pytest.param(Cp(-500), Mate(9), False, id="gets-mated"),
    # After the stored move the user is mated as well, only later.
    pytest.param(Mate(3), Mate(1), False, id="gets-mated-sooner"),
])
@pytest.mark.parametrize(("uci", "verdict"), [("e1e2", "slower"), ("b5d6", "wrong")])
def test_the_score_after_the_move_is_compared_with_the_score_after_the_stored_one(
    board, monkeypatch, uci, verdict, stored, played, right,
):
    client, _, _ = board
    _judged(monkeypatch, FORK["fen"], uci, REPLIES[uci], played)
    monkeypatch.setitem(SCORES, _after(FORK["fen"], "b5c7"), stored)
    _serve(board, FORK)
    _call(client, FORK["id"], TACTIC)
    res = _move(client, FORK["id"], uci).json()
    assert (res["correct"], res["verdict"]) == ((True, "keeps") if right else (False, verdict))


def test_a_safe_move_is_never_the_tactic_whatever_it_is_worth(board, monkeypatch):
    client, _, searches = board
    _judged(monkeypatch, FORK["fen"], "e1f1", REPLIES["e1f1"], Cp(-500))
    _serve(board, FORK)
    _call(client, FORK["id"], TACTIC)
    assert _move(client, FORK["id"], "e1f1").json()["verdict"] == "safe" and len(searches) == 1


@pytest.mark.parametrize("score", [Cp(-900), Mate(-9)])
def test_a_stored_move_that_ends_the_game_with_mate_is_worth_more_than_any_win(board, monkeypatch, score):
    client, _, searches = board
    # A review without a word about the mate; 2.h3 h6 3.g3 g6 4.f3 Kg7 5.Qxc3+ wins the knight late.
    card = dict(MATE_IN_ONE, mate=None)
    _judged(monkeypatch, card["fen"], "h2h3", ["h7h6", "g2g3", "g7g6", "f2f3", "g8g7", "d2c3"], score)
    _serve(board, card)
    _call(client, card["id"], TACTIC)
    assert _move(client, card["id"], "h2h3").json()["verdict"] == "slower" and len(searches) == 1


def test_the_second_move_of_a_line_is_compared_with_the_stored_one_of_that_place(board, monkeypatch):
    client, _, searches = board
    place = _after(_after(RACE["fen"], "g7e8"), "d6c5")
    # 3.Ng7 Kxb6 4.h7 Kc5 5.h8=Q: the pawn queens a move later than with 3.h7.
    _judged(monkeypatch, place, "e8g7", ["c5b6", "h6h7", "b6c5", "h7h8q"], Cp(-460))
    _serve(board, RACE)
    _call(client, RACE["id"], TACTIC)
    assert _move(client, RACE["id"], "g7e8").json()["opponent_reply_uci"] == "d6c5"
    done = _move(client, RACE["id"], "e8g7").json()
    assert (done["correct"], done["is_complete"], done["verdict"]) == (True, True, "keeps")
    res = done["result"]
    assert (res["ok"], res["repeat"]) == (True, "That works too. Main line: h7.")
    assert res["credit"]["text"] == "Line: 2 of 2 moves right first time" and res["line"]["ucis"] == RACE["line"]
    assert [step["verdict"] for step in _history(RACE["id"])[0]["moves"]] == ["line", "keeps"]
    assert [search["fen"] for search in searches] == [_after(place, "e8g7"), _after(place, "h6h7")]


def test_a_stored_move_that_leaves_a_dead_draw_is_worth_no_more_than_a_draw(board, monkeypatch):
    client, _, searches = board
    place = _after(_after(FORK["fen"], "b5c7"), "e8d7")
    # 3.Nxa8 leaves a knight against a bare king, and so does 3.Nd5 Kd6 4.Nb6 Kc6 5.Nxa8.
    _judged(monkeypatch, place, "c7d5", ["d7d6", "d5b6", "d6c6", "b6a8"], Cp(0))
    _serve(board, FORK)
    _call(client, FORK["id"], TACTIC)
    _move(client, FORK["id"], "b5c7")
    done = _move(client, FORK["id"], "c7d5").json()
    assert (done["correct"], done["result"]["repeat"]) == (True, "That works too. Main line: Nxa8.")
    assert [search["fen"] for search in searches] == [_after(place, "c7d5")]


def test_a_move_worth_as_much_after_a_miss_is_right_but_not_the_first_time(board, monkeypatch):
    client, _, _ = board
    _judged(monkeypatch, FORK["fen"], "e1e2", REPLIES["e1e2"], Cp(-500))
    _serve(board, FORK)
    _call(client, FORK["id"], TACTIC)
    assert _move(client, FORK["id"], "e1f1").json()["can_retry"]
    done = _move(client, FORK["id"], "e1e2").json()
    assert (done["correct"], done["is_complete"], done["verdict"]) == (True, True, "keeps")
    res = done["result"]
    assert (res["ok"], res["headline"]) == (False, "Tactic found · 0/1 moves first time")
    assert _history(FORK["id"])[0]["moves"] == [{"uci": "e1f1", "ok": False, "verdict": "keeps"}]


def test_a_move_worth_as_much_gets_the_same_verdict_again_even_after_a_restart(board, monkeypatch):
    client, _, searches = board
    _judged(monkeypatch, FORK["fen"], "e1e2", REPLIES["e1e2"], Cp(-450))
    for restarted in (False, False, True):
        if restarted:
            monkeypatch.setattr(engine, "_POOL", engine._EnginePool())
        prog = puzzle_session.set_current(ps._puzzle(FORK, ODDS))
        ps.answer(prog, TACTIC)
        assert ps.apply_move(prog, "e1e2")["verdict"] == "keeps" and len(searches) == 2


def test_a_safe_move_that_wins_nothing_is_a_gentle_miss_with_one_retry(board):
    client, _, _ = board
    _serve(board, FORK)
    _call(client, FORK["id"], TACTIC)
    safe = _move(client, FORK["id"], "e1f1").json()
    assert safe == {"correct": False, "is_complete": False, "can_retry": True, "verdict": "safe",
                    "headline": "Safe, but it misses the tactic.", "refutation_uci": [], "refutation": None}
    shown = _move(client, FORK["id"], "e1f1").json()
    assert (shown["revealed"], shown["verdict"], shown["refutation"]) == (True, "safe", None)
    assert shown["headline"] == "The tactic was Nc7+ Kd7 Nxa8." and shown["result"]["ok"] is False


def test_a_move_that_loses_material_shows_its_refutation_and_one_retry_is_allowed(board):
    client, _, _ = board
    _serve(board, FORK)
    _call(client, FORK["id"], TACTIC)
    wrong = _move(client, FORK["id"], "b5d6").json()
    assert (wrong["correct"], wrong["can_retry"], wrong["verdict"], wrong["headline"]) == (False, True, "wrong", "Not the tactic.")
    assert wrong["refutation_uci"] == REPLIES["b5d6"]
    assert wrong["refutation"]["san"] == "Nd6+" and wrong["refutation"]["why"] == "loses your knight"
    assert wrong["refutation"]["words"][0].startswith("You: knight to d6 (Nd6+)")
    assert len(wrong["refutation"]["words"]) == 3
    assert _move(client, FORK["id"], "b5c7").json()["opponent_reply_uci"] == "e8d7"
    res = _move(client, FORK["id"], "c7a8").json()["result"]
    assert (res["outcome"], res["ok"], res["headline"]) == ("hit", False, "Tactic found · 1/2 moves first time")
    assert [step["ok"] for step in _history(FORK["id"])[0]["moves"]] == [False, True]


@pytest.mark.parametrize(("tail", "why"), [([], None), (["f3f4"], "loses your knight")])
def test_a_wrong_tactic_move_in_check_needs_a_cached_evasion(board, monkeypatch, tail, why):
    client, _, _ = board
    reply = REPLIES["b5d6"] + ["e2f3", "a8a3"] + tail
    monkeypatch.setitem(AFTER, _after(FORK["fen"], "b5d6"), reply)
    _serve(board, FORK)
    _call(client, FORK["id"], TACTIC)
    wrong = _move(client, FORK["id"], "b5d6").json()
    assert wrong["verdict"] == "wrong" and wrong["refutation_uci"] == reply
    assert wrong["refutation"]["sans"][-1] == "Ra3+"
    assert wrong["refutation"]["why"] == why


def test_a_wrong_tactic_move_settles_the_even_trade_after_losing_a_queen(board, monkeypatch):
    client, _, searches = board
    card = _card("scn-queen-loss", "7Q/k6r/8/8/1b6/2N1K3/1P5P/8 b - - 0 31", "a7a6", ["h8h7"])
    reply = ["h7h8", "d4d3", "h8h7", "d3e3", "b4c3", "b2c3", "h7h2"]
    monkeypatch.setitem(AFTER, _after(card["fen"], "e3d4"), reply)
    _serve(board, card)
    _call(client, card["id"], TACTIC)
    wrong = _move(client, card["id"], "e3d4").json()
    assert wrong["verdict"] == "wrong" and len(searches) == 2
    assert wrong["refutation"]["sans"] == ["Kd4", "Rxh8", "Kd3", "Rh7", "Ke3", "Bxc3"]
    assert wrong["refutation"]["why"] == "loses your queen"


def test_a_second_wrong_move_shows_the_line(board):
    client, _, _ = board
    _serve(board, FORK)
    _call(client, FORK["id"], TACTIC)
    _move(client, FORK["id"], "b5d6")
    res = _move(client, FORK["id"], "b5d6").json()
    assert (res["correct"], res["is_complete"], res["revealed"], res["verdict"]) == (False, True, True, "wrong")
    assert res["headline"] == "The tactic was Nc7+ Kd7 Nxa8." and res["solution_uci"] == ["b5c7", "e8d7", "c7a8"]
    assert res["refutation"]["san"] == "Nd6+"
    assert res["result"]["ok"] is False


def test_without_the_engine_an_unchecked_move_asks_for_it_and_keeps_the_try(board, monkeypatch):
    client, _, searches = board
    monkeypatch.setattr(rp, "_has_engine", lambda: False)
    _serve(board, FORK)
    _call(client, FORK["id"], TACTIC)
    res = _move(client, FORK["id"], "e1d2")
    assert res.status_code == 409 and res.json()["needs_engine"] is True
    _move(client, FORK["id"], "b5c7")
    done = _move(client, FORK["id"], "c7a8").json()
    assert done["result"]["ok"] is True and searches == []


def test_a_move_that_ends_the_game_is_judged_without_the_engine(board, monkeypatch):
    client, _, searches = board
    monkeypatch.setattr(rp, "_has_engine", lambda: False)
    # 2.Qc8 mates, 2.Qc7 stalemates.
    card = dict(_card("scn-k-stalemate", "1k6/8/1K6/8/8/8/8/2Q5 b - - 0 1", "b8a8", ["c1c8"], motif="mate"), mate=1)
    _serve(board, card)
    _call(client, card["id"], TACTIC)
    assert _move(client, card["id"], "c1c7").json()["verdict"] == "safe" and searches == []


def test_show_line_reveals_the_rest_and_counts_the_unplayed_move_as_missed(board):
    client, _, _ = board
    _serve(board, FORK)
    _call(client, FORK["id"], TACTIC)
    _move(client, FORK["id"], "b5c7")
    shown = client.post("/api/puzzle/giveup", json={"id": FORK["id"]}).json()
    assert shown["solution_uci"] == ["c7a8"] and shown["solution_san"] == ["Nxa8"]
    assert shown["result"]["credit"]["text"] == "Line: 1 of 2 moves right first time"
    assert shown["result"]["ok"] is False


# --- quiet wins ------------------------------------------------------------------------------------

@pytest.fixture
def quiet_win():
    """The card of a game in which 4.d5 was missed. It attacks a knight and a bishop: 4...Bd7 5.dxc6."""
    (card,), _ = tactic_cards.tactic_pool([fork_game(5, played="a3")])
    return card


def test_nothing_before_the_answer_tells_a_quiet_win_from_another_tactic(board, monkeypatch, quiet_win):
    client, cards, _ = board
    # Neither 2.Kf1 on the fork card nor 4.Nc3 here loses anything, and one more try is left.
    monkeypatch.setitem(AFTER, _after(quiet_win["fen"], "b1c3"), ["g8f6", "a2a3"])
    seen = []
    for card, miss in ((FORK, "e1f1"), (quiet_win, "b1c3")):
        cards[:] = [card]
        seen.append([_next(client), _call(client, card["id"], TACTIC), _move(client, card["id"], miss)])
    other, quiet = seen
    assert quiet[0].json()["id"] == quiet_win["id"] and quiet[2].json() == other[2].json()
    for before, response in zip(other, quiet):
        assert response.status_code == 200 and response.json().keys() == before.json().keys()
        assert "quiet" not in response.text.lower()


@pytest.mark.parametrize(("call", "ok", "headline", "credit"), [
    (TACTIC, True, "Tactic found · line right first time", "Line: 2 of 2 moves right first time"),
    (NO_TACTIC, False, "Missed: there was a tactic", "Line: 0 of 2 moves right first time"),
], ids=["found", "called-no-tactic"])
def test_after_the_answer_a_quiet_win_is_called_a_quiet_move(board, tmp_path, quiet_win, call, ok, headline, credit):
    client, _, searches = board
    _serve(board, quiet_win)
    res = _call(client, quiet_win["id"], call).json()
    if call == TACTIC:
        assert _move(client, quiet_win["id"], "d4d5").json()["opponent_reply_uci"] == "e6d7"
        res = _move(client, quiet_win["id"], "d5c6").json()["result"]
    assert (res["ok"], res["headline"], res["credit"]["text"], res["motif"]) == (ok, headline, credit, "quiet move")
    assert res["line"]["sans"] == ["d5", "Bd7", "dxc6"] and searches == []
    assert client.get("/api/puzzle/state").json()["scan"]["motifs"] == f"Motifs (called/seen): quiet move {int(ok)}/1"
    record = _attempts_output(str(tmp_path))["records"][quiet_win["id"]]
    assert (record["best_san"], record["motif"], record["motif_label"]) == ("d5", "quiet", "quiet move")


# --- decoys ----------------------------------------------------------------------------------------

def test_decoy_tempt_stays_in_the_session_and_attempt(board):
    client, cards, _ = board
    card = dict(DECOY, tempt=2)
    cards[:] = [card]
    response = _next(client)
    assert response.json()["id"] == card["id"]
    assert '"tempt"' not in response.text
    assert client.get("/api/puzzle/current").json() == {"active": False}
    prog = puzzle_session.get_current()
    assert prog is not None and prog.puzzle["tempt"] == card["tempt"]
    assert _call(client, card["id"], NO_TACTIC).status_code == 200
    assert _history(card["id"])[0]["tempt"] == card["tempt"]


def test_a_decoy_called_no_tactic_is_right_and_shows_why_nothing_works(board):
    client, _, _ = board
    _serve(board, DECOY)
    res = _call(client, DECOY["id"], NO_TACTIC).json()
    assert (res["outcome"], res["ok"], res["headline"], res["line"], res["credit"]) == (
        "correct_no", True, "Right: no tactic here", None, None)
    (tried,) = res["tries"]
    assert tried["san"] == "Nxe5" and tried["ucis"] == NXE5["line_uci"] and tried["sans"] == NXE5["line_san"]
    assert tried["text"] == "Nxe5: loses your knight for their pawn"
    assert tried["words"][0].startswith("You: knight takes the pawn on e5 (Nxe5)")


def test_a_decoy_called_tactic_looks_like_a_tactic_card_until_the_first_move(board):
    client, _, searches = board
    _serve(board, DECOY)
    unlocked = _call(client, DECOY["id"], TACTIC).json()
    assert set(unlocked) == {"phase", "count", "odds", "ahead"} and unlocked["phase"] == "line"
    assert unlocked["ahead"] == []
    res = _move(client, DECOY["id"], "f3e5").json()
    assert (res["correct"], res["is_complete"], res["false_alarm"]) == (False, True, True)
    result = res["result"]
    assert (result["outcome"], result["ok"], result["headline"]) == ("false_alarm", False, "False alarm: no tactic here")
    assert result["your_move"]["san"] == "Nxe5" and result["your_move"]["best"] is False
    assert result["your_move"]["words"][1].startswith("They: knight takes the knight on e5 (Nxe5)")
    assert result["your_move"]["ucis"] == ["f3e5", "c6e5", "d2d4"] and result["your_move"]["sans"] == ["Nxe5", "Nxe5", "d4"]
    assert result["tries"] == [] and result["tries_more"] is None
    assert result["tries_note"] == "Nxe5 was the only check or capture."
    assert searches == []


def test_a_quiet_move_on_a_decoy_gets_its_refutation_from_the_engine(board):
    _, _, searches = board
    prog = puzzle_session.set_current(ps._puzzle(DECOY, ODDS))
    ps.answer(prog, TACTIC)
    res = ps.apply_move(prog, "d2d4", engine_ok=True)
    assert res["false_alarm"] is True and [search["fen"] for search in searches] == [_after(DECOY["fen"], "d2d4")]
    assert res["result"]["your_move"]["san"] == "d4" and len(res["result"]["your_move"]["words"]) == 3


# --- the line in scenes and sentences ------------------------------------------------------------

def _shown(fen, ucis, sans, scenes, story):
    return {
        "base": fen, "ucis": ucis, "sans": sans, "story": story,
        "scenes": [{"label": label, "plies": plies} for label, plies in scenes],
    }


NXE5_SHOWN = _shown(
    DECOY["fen"], ["f3e5", "c6e5"], ["Nxe5", "Nxe5"], [("If you take on e5", 1), ("Knight lost", 2)],
    ["If you take on e5, Black takes your knight on e5."])
# After 1.e4 e5 2.Nf3 Nf6 3.Nc3, 3...Nxe4 loses the knight for a pawn.
BLACK_DECOY = dict(
    _card("scn-g-black-decoy", "rnbqkb1r/pppp1ppp/5n2/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3", "b1c3", ["b8c6"],
          expected=NO_TACTIC, tries=[dict(NXE5, uci="f6e4", san="Nxe4", refutation_uci=["c3e4", "d7d5"])]),
    color="black", reviewed_side="black")


def test_a_tactic_is_shown_by_its_own_moves(board):
    client, _, _ = board
    _serve(board, FORK)
    shown = _call(client, FORK["id"], NO_TACTIC).json()["show"]
    assert shown == _shown(
        FORK["fen"], ["b5c7", "e8d7", "c7a8"], ["Nc7+", "Kd7", "Nxa8"], [("Knight to c7", 1), ("Knight takes", 3)],
        ["Your knight goes to c7 with check.", "Black's king goes to d7 and attacks your knight.", "You take the rook on a8."])


def test_the_line_that_was_played_is_the_line_that_is_shown(board):
    client, _, _ = board
    _serve(board, FORK)
    _call(client, FORK["id"], TACTIC)
    for uci in ("e1d2", "b5c7", "c7a8"):
        done = _move(client, FORK["id"], uci).json()
    shown = done["result"]["show"]
    assert shown["sans"] == done["result"]["line"]["sans"]
    assert [scene["label"] for scene in shown["scenes"]] == ["King to d2", "Knight to c7", "Knight takes"]


@pytest.mark.parametrize("call", [NO_TACTIC, TACTIC])
def test_no_tactic_shows_what_the_try_loses(board, call):
    client, _, _ = board
    _serve(board, DECOY)
    result = _call(client, DECOY["id"], call).json()
    if call == TACTIC:
        result = _move(client, DECOY["id"], "f3e5").json()["result"]
    assert result["show"] == NXE5_SHOWN


def test_no_tactic_as_black_names_white(board):
    client, _, _ = board
    _serve(board, BLACK_DECOY)
    shown = _call(client, BLACK_DECOY["id"], NO_TACTIC).json()["show"]
    assert [scene["label"] for scene in shown["scenes"]] == ["If you take on e4", "Knight lost"]
    assert shown["story"] == ["If you take on e4, White takes your knight on e4."]


# White can give a check on a8, take the pawn on g5 or take the knight on d5.
TRIES_FEN = "4k3/8/4p3/3n2p1/8/8/3Q4/R3K3 w - - 0 1"
CHECK = dict(NXE5, uci="a1a8", san="Ra8+", check=True, capture=False, refutation_uci=["e8f7", "d2d5"])
PAWN = dict(NXE5, uci="d2g5", san="Qxg5", refutation_uci=["d5f6", "g5f6"])
KNIGHT = dict(NXE5, uci="d2d5", san="Qxd5", refutation_uci=["e6d5", "a1a5"])


@pytest.mark.parametrize(("tries", "story"), [
    ([CHECK, PAWN, KNIGHT], ["If you take on d5, Black takes your queen on d5."]),
    ([CHECK, PAWN], ["If you take on g5, Black's knight goes to f6."]),
    ([CHECK], ["If you play Ra8+, Black's king goes to f7 and escapes check."]),
    ([dict(KNIGHT, refutation_uci=["e6d5"])], ["If you take on d5, Black takes your queen on d5."]),
    ([], None),
    ([dict(KNIGHT, refutation_uci=[])], None),
], ids=["most-valuable-capture", "capture-before-check", "check", "only-the-answer-known", "nothing-to-try", "no-known-answer"])
def test_the_most_tempting_try_is_shown(board, tries, story):
    client, _, _ = board
    card = dict(DECOY, id="scn-h-tries", fen=TRIES_FEN, best="e1f1", best_san="Kf1", tries=tries)
    _serve(board, card)
    shown = _call(client, card["id"], NO_TACTIC).json()["show"]
    assert (shown and shown["story"]) == story


def test_an_even_trade_is_shown_until_i_have_taken_back(board):
    prog = puzzle_session.set_current(ps._puzzle(DECOY, ODDS))
    ps.answer(prog, TACTIC)
    shown = ps.apply_move(prog, "d2d4")["result"]["show"]
    assert shown == _shown(
        DECOY["fen"], ["d2d4", "e5d4", "f3d4"], ["d4", "exd4", "Nxd4"],
        [("If you play d4", 1), ("Pawn takes", 2), ("Knight takes", 3)],
        ["If you play d4, Black takes your pawn on d4.", "Then you take back on d4."])


@pytest.mark.parametrize(("uci", "engine_ok"), [("f1b5", True), ("d2d4", False)], ids=["the-best-move", "no-engine"])
def test_a_move_without_a_known_answer_leaves_the_place_to_the_try(board, uci, engine_ok):
    prog = puzzle_session.set_current(ps._puzzle(DECOY, ODDS))
    ps.answer(prog, TACTIC)
    assert ps.apply_move(prog, uci, engine_ok=engine_ok)["result"]["show"] == NXE5_SHOWN


def test_nothing_is_shown_before_the_card_is_finished(board, monkeypatch):
    client, cards, _ = board
    set_engine(monkeypatch, "free")
    _serve(board, FORK)
    open_answers = [_next(client), _call(client, FORK["id"], TACTIC), _move(client, FORK["id"], "b5d6"), _move(client, FORK["id"], "b5c7")]
    cards[:] = [dict(DECOY, loss=14.0)]
    open_answers += [_next(client), _call(client, DECOY["id"], NO_TACTIC)]
    assert open_answers[-1].json()["phase"] == "prove"
    for response in open_answers:
        assert response.status_code == 200
        for field in ('"show"', '"story"', '"scenes"'):
            assert field not in response.text


# --- the quiet move after a right No tactic ------------------------------------------------------

# In both games there was no tactic, and the move played there cost 14 win%.
STEP = {
    "white": SimpleNamespace(
        card=dict(DECOY, loss=14.0, win_before=62.0), best="f1b5", best_san="Bb5", other="f1c4", other_san="Bc4", reply="Nf6"),
    # After 1.e4 e5 2.Nf3 the best move is 2...Nc6.
    "black": SimpleNamespace(
        card=dict(
            _card("scn-d-black", "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2", "g1f3", ["b8c6"], expected=NO_TACTIC),
            color="black", reviewed_side="black", loss=14.0, win_before=48.0),
        best="b8c6", best_san="Nc6", other="g8f6", other_san="Nf6", reply="Nxe5"),
}
STEP_FIELDS = {"found", "proof_uci", "proof_secs"}
CALL_FIRST = {"correct": False, "is_complete": False, "error": "Call it first: Tactic or No tactic."}


@pytest.fixture(params=["white", "black"])
def quiet(request, board, monkeypatch):
    """The day's only card: calling it No tactic is right and opens the step."""
    set_engine(monkeypatch, "free")
    case = STEP[request.param]
    _serve(board, case.card)
    return case


def _open(client, case):
    asked = _call(client, case.card["id"], NO_TACTIC).json()
    assert asked["phase"] == "prove", asked
    return asked


def _show(client, card):
    return client.post("/api/puzzle/giveup", json={"id": card["id"]})


def _judge(monkeypatch, drop, *reply, **mock):
    """The engine as it judges a move: the win% it loses and their best reply."""
    search = Mock(return_value={"move": {"win_swing": drop, "refutation_line_san": list(reply)}}, **mock)
    monkeypatch.setattr(ps.lines, "engine_line", search)
    return search


def test_a_right_no_tactic_asks_what_you_play_when_the_game_move_cost_a_lot(board, quiet):
    client, _, searches = board
    served = _next(client)
    asked = _call(client, quiet.card["id"], NO_TACTIC)
    position = chess.Board(quiet.card["fen"])
    assert asked.status_code == 200 and asked.json() == {
        "phase": "prove", "fen": quiet.card["fen"], "legal_moves": [move.uci() for move in position.legal_moves],
        "prompt": "Right, no tactic. So what do you play?",
    }
    assert position.turn == (quiet.card["color"] == "white")
    # The first answer is judged, stored and counted already, and it can't be given again.
    (attempt,) = _history(quiet.card["id"])
    assert attempt["ok"] is True and not STEP_FIELDS & attempt.keys()
    state = puzzle_rating.load_state()
    assert ps.day_status(state)["text"] == "Today 1/1 · right first try 1/1"
    assert not puzzle_session.get_current().finished
    again = _call(client, quiet.card["id"], TACTIC)
    assert (again.status_code, again.json()) == (400, {"error": "This card is already called."})
    assert puzzle_rating.load_state() == state and searches == []
    # Before the answer the card says nothing of the move or of what the game move cost.
    for hidden in ('"best', '"loss"', '"win_before"', '"accept_swing"', quiet.best, quiet.best_san):
        assert hidden not in served.text


@pytest.mark.parametrize(("limit", "loss", "phase"), [
    (7.0, None, "done"), (7.0, 0.0, "done"), (7.0, 6.9, "done"), (7.0, 7.0, "prove"), (6.0, 6.9, "prove"), (8.0, 7.0, "done"),
])
@pytest.mark.parametrize("side", ["white", "black"])
def test_only_a_game_move_that_would_be_wrong_in_the_step_opens_it(board, monkeypatch, side, limit, loss, phase):
    client, _, _ = board
    set_engine(monkeypatch, "free")
    card = _serve(board, dict(STEP[side].card, loss=loss, accept_swing=limit))
    assert _call(client, card["id"], NO_TACTIC).json()["phase"] == phase
    assert puzzle_session.get_current().finished is (phase == "done")


@pytest.mark.parametrize("engine_state", ["free", "missing", "analysis"])
def test_the_step_opens_only_while_the_engine_is_free(board, quiet, monkeypatch, engine_state):
    client, _, _ = board
    set_engine(monkeypatch, engine_state)
    res = _call(client, quiet.card["id"], NO_TACTIC).json()
    assert res["phase"] == ("prove" if engine_state == "free" else "done")
    if engine_state != "free":
        assert res["headline"] == "Right: no tactic here" and res["proof_note"] is None


@pytest.mark.parametrize("end", ["a-move", "show-line"])
def test_after_tactic_a_card_without_one_ends_as_before(board, quiet, end):
    client, _, _ = board
    assert _call(client, quiet.card["id"], TACTIC).json()["phase"] == "line"
    done = _move(client, quiet.card["id"], quiet.best) if end == "a-move" else _show(client, quiet.card)
    result = done.json()["result"]
    assert (result["phase"], result["ok"], result["proof_note"]) == ("done", False, None)
    assert puzzle_session.get_current().finished and not STEP_FIELDS & _history(quiet.card["id"])[0].keys()


@pytest.mark.parametrize("call", [TACTIC, NO_TACTIC])
def test_a_tactic_card_never_opens_the_step(board, monkeypatch, call):
    client, _, _ = board
    set_engine(monkeypatch, "free")
    _serve(board, MATE)
    assert MATE["loss"] == 20.0
    res = _call(client, MATE["id"], call).json()
    if call == TACTIC:
        res = _move(client, MATE["id"], "a1a8").json()["result"]
    assert (res["phase"], res["ok"], res["proof_note"]) == ("done", call == TACTIC, None)
    assert puzzle_session.get_current().finished


@pytest.mark.parametrize("engine_state", ["free", "missing"])
def test_the_engines_move_is_right_without_a_search(board, quiet, monkeypatch, engine_state):
    client, _, _ = board
    _open(client, quiet)
    search = _judge(monkeypatch, 99.0)
    set_engine(monkeypatch, engine_state)
    done = _move(client, quiet.card["id"], quiet.best).json()
    assert done["proof_note"] == f"{quiet.best_san} is the engine's move."
    assert _history(quiet.card["id"])[0]["found"] is True and not search.called


@pytest.mark.parametrize(("side", "drop", "found", "text"), [
    ("white", 3.2, True, "Bc4 keeps 59% win chance. The engine plays Bb5."),
    ("black", 6.9, True, "Nf6 keeps 41% win chance. The engine plays Nc6."),
    ("white", 7.0, False, "Bc4 loses 7% win chance after Nf6. The engine plays Bb5."),
    ("black", 13.6, False, "Nf6 loses 14% win chance after Nxe5. The engine plays Nc6."),
    # In a deeper look a move can even gain, but nobody keeps more than there was.
    ("white", -1.4, True, "Bc4 keeps 62% win chance. The engine plays Bb5."),
], ids=["good", "just-below-the-limit", "at-the-limit", "bad", "better-than-the-engines"])
def test_another_move_is_judged_against_the_limit_of_the_card(board, monkeypatch, side, drop, found, text):
    client, _, _ = board
    case = STEP[side]
    set_engine(monkeypatch, "free")
    _serve(board, case.card)
    _open(client, case)
    search = _judge(monkeypatch, drop, case.reply, "d3")
    done = _move(client, case.card["id"], case.other)
    search.assert_called_once_with(case.card["fen"], move=case.other)
    assert done.status_code == 200 and done.json()["proof_note"] == text
    assert _history(case.card["id"])[0]["found"] is found


def test_a_bad_move_without_a_stored_reply_names_none(board, quiet, monkeypatch):
    client, _, _ = board
    _open(client, quiet)
    _judge(monkeypatch, 14.4)
    note = _move(client, quiet.card["id"], quiet.other).json()["proof_note"]
    assert note == f"{quiet.other_san} loses 14% win chance. The engine plays {quiet.best_san}."


def test_a_lost_position_keeps_nothing_below_zero(board, monkeypatch):
    client, _, _ = board
    case = STEP["black"]
    set_engine(monkeypatch, "free")
    _serve(board, dict(case.card, win_before=2.0))
    _open(client, case)
    _judge(monkeypatch, 3.2)
    assert _move(client, case.card["id"], case.other).json()["proof_note"] == "Nf6 keeps 0% win chance. The engine plays Nc6."


@pytest.mark.parametrize(("side", "text"), [
    ("white", "Bc4 keeps 60% win chance. The engine plays Bb5."),
    ("black", "Nf6 keeps 46% win chance. The engine plays Nc6."),
])
def test_a_move_judged_for_the_own_deck_needs_no_search(board, monkeypatch, side, text):
    # From your games keeps its verdicts by position.
    client, _, _ = board
    case = STEP[side]
    set_engine(monkeypatch, "free")
    puzzle_rating.update_state(lambda state: puzzle_mistakes.remember_verdict(state, case.card, case.other, {"win_swing": 2.4}))
    _serve(board, case.card)
    _open(client, case)
    search = _judge(monkeypatch, 0.0)
    assert _move(client, case.card["id"], case.other).json()["proof_note"] == text
    assert _history(case.card["id"])[0]["found"] is True and not search.called


def test_an_analysis_that_starts_after_the_step_opened_does_not_stop_the_judge(board, quiet, monkeypatch):
    client, _, _ = board
    _open(client, quiet)
    _judge(monkeypatch, 14.0, quiet.reply)
    set_engine(monkeypatch, "analysis")
    note = _move(client, quiet.card["id"], quiet.other).json()["proof_note"]
    assert note == f"{quiet.other_san} loses 14% win chance after {quiet.reply}. The engine plays {quiet.best_san}."


@pytest.mark.parametrize("failure", ["missing", OSError, RuntimeError, chess.engine.EngineError, "no-verdict"])
def test_a_move_the_engine_cannot_judge_ends_the_card_without_the_line(board, quiet, monkeypatch, failure):
    client, _, _ = board
    _open(client, quiet)
    before = puzzle_rating.load_state()
    search = _judge(monkeypatch, 0.0, side_effect=failure if isinstance(failure, type) else None)
    if failure == "missing":
        set_engine(monkeypatch, "missing")
    elif failure == "no-verdict":
        search.return_value = {"move": None}
    done = _move(client, quiet.card["id"], quiet.other)
    assert done.status_code == 200
    assert (done.json()["phase"], done.json()["headline"], done.json()["proof_note"]) == ("done", "Right: no tactic here", None)
    assert search.called is (failure != "missing")
    assert puzzle_rating.load_state() == before and puzzle_session.get_current().finished
    # The card is over, so nothing brings the line back.
    assert _show(client, quiet.card).json()["result"] == done.json()


@pytest.mark.parametrize("end", ["best", "bad", "show-it"])
def test_the_result_after_the_step_is_todays_with_one_more_line(board, quiet, monkeypatch, end):
    client, _, _ = board
    clock = Mock()
    monkeypatch.setattr(ps, "time", clock)
    _judge(monkeypatch, 14.0, quiet.reply)
    results = []
    # The same card on two days: on the first the engine is missing, so the card ends as it always did.
    for day, engine_state in ((10, "missing"), (11, "free")):
        monkeypatch.setattr(ps, "_now", lambda: datetime(2026, 12, day, 10).astimezone())
        set_engine(monkeypatch, engine_state)
        assert _next(client).json()["id"] == quiet.card["id"]
        clock.time.return_value = puzzle_session.get_current().started_at + 7.4
        results.append(_call(client, quiet.card["id"], NO_TACTIC).json())
    plain, asked = results
    assert (plain["phase"], plain["proof_note"], asked["phase"]) == ("done", None, "prove")
    clock.time.return_value += 30.0
    if end == "show-it":
        done = _show(client, quiet.card).json()["result"]
    else:
        done = _move(client, quiet.card["id"], quiet.best if end == "best" else quiet.other).json()
    note = {
        "best": f"{quiet.best_san} is the engine's move.",
        "bad": f"{quiet.other_san} loses 14% win chance after {quiet.reply}. The engine plays {quiet.best_san}.",
        "show-it": f"The engine plays {quiet.best_san}.",
    }[end]
    # The board shows the engine's move. Without the step it plays the first line of why nothing works.
    assert plain["best"] is None
    assert done == {**plain, "proof_note": note, "best": {"ucis": [quiet.best], "sans": [quiet.best_san]}}


@pytest.mark.parametrize(("end", "found"), [("best", True), ("bad", False)])
def test_the_move_adds_three_fields_to_its_attempt_and_changes_nothing_else(board, quiet, monkeypatch, tmp_path, end, found):
    client, _, _ = board
    clock = Mock()
    monkeypatch.setattr(ps, "time", clock)
    _next(client)
    card_id, started = quiet.card["id"], puzzle_session.get_current().started_at
    clock.time.return_value = started + 4.26
    _open(client, quiet)
    # A later answer to the same card stays as it is.
    (attempt,) = _history(card_id)
    later = {**attempt, "id": "later", "at": attempt["at"].replace("T10", "T11")}
    puzzle_rating.update_state(lambda state: state["quizzes"]["scan"][card_id]["history"].append(later))
    state, dump = puzzle_rating.load_state(), _attempts_output(str(tmp_path))
    day = client.get("/api/puzzle/day?day=2026-12-10").json()

    clock.time.return_value = started + 6.9
    # The time the engine takes is not the player's.
    _judge(monkeypatch, 14.0).side_effect = lambda *_, **__: (
        setattr(clock.time, "return_value", started + 60) or {"move": {"win_swing": 14.0}})
    uci = quiet.best if end == "best" else quiet.other
    _move(client, card_id, uci)
    proof = {"found": found, "proof_uci": uci, "proof_secs": 2.6}
    after = puzzle_rating.load_state()
    assert after["quizzes"]["scan"][card_id]["history"] == [{**attempt, **proof}, later]
    after["quizzes"]["scan"][card_id]["history"][0] = attempt
    # The verdict of the engine goes to the shared store of From your games.
    assert {**after, "accepts": None} == {**state, "accepts": None}
    assert client.get("/api/puzzle/day?day=2026-12-10").json() == day
    assert ps.day_status(after)["text"] == "Today 1/1 · right first try 1/1"
    exported = _attempts_output(str(tmp_path))
    assert exported["docs"][card_id].pop("history") == [{**attempt, **proof}, later]
    assert exported["docs"][card_id].pop("first") == {**attempt, **proof}
    for key in ("history", "first"):
        del dump["docs"][card_id][key]
    assert exported == dump


def test_show_it_ends_the_step_and_stores_nothing(board, quiet):
    client, _, _ = board
    refused = _show(client, quiet.card)
    assert (refused.status_code, refused.json()) == (400, {"error": CALL_FIRST["error"]})
    _open(client, quiet)
    state = puzzle_rating.load_state()
    shown = _show(client, quiet.card)
    assert shown.status_code == 200 and (shown.json()["solution_uci"], shown.json()["solution_san"]) == ([], [])
    result = shown.json()["result"]
    assert (result["phase"], result["ok"], result["proof_note"]) == ("done", True, f"The engine plays {quiet.best_san}.")
    assert puzzle_session.get_current().finished
    # The page may send it twice. A move after it comes too late.
    assert _show(client, quiet.card).json() == shown.json()
    assert _move(client, quiet.card["id"], quiet.best).json() == CALL_FIRST
    assert puzzle_rating.load_state() == state


def test_a_second_move_while_the_first_is_judged_is_refused(board, quiet, monkeypatch):
    client, _, _ = board
    _open(client, quiet)
    prog, second = puzzle_session.get_current(), []
    search = _judge(monkeypatch, 14.0)
    search.side_effect = lambda *_, **__: second.append(ps.apply_move(prog, quiet.best)) or search.return_value
    note = _move(client, quiet.card["id"], quiet.other).json()["proof_note"]
    assert second == [CALL_FIRST] and note == f"{quiet.other_san} loses 14% win chance. The engine plays {quiet.best_san}."
    assert _history(quiet.card["id"])[0]["proof_uci"] == quiet.other


def test_a_move_counts_only_while_the_step_is_open(board, quiet, monkeypatch):
    client, _, _ = board
    card_id = quiet.card["id"]
    _judge(monkeypatch, 14.0, quiet.reply)
    assert _move(client, card_id, quiet.best).json() == CALL_FIRST
    _open(client, quiet)
    state = puzzle_rating.load_state()
    for illegal in ("e1e8", "0000", "bad"):
        assert _move(client, card_id, illegal).json()["error"] == "Illegal or unparseable move."
    assert puzzle_rating.load_state() == state and not puzzle_session.get_current().finished
    done = _move(client, card_id, quiet.other).json()
    state = puzzle_rating.load_state()
    # One try: neither a better move nor Show it changes the line.
    assert _move(client, card_id, quiet.best).json() == CALL_FIRST
    assert _show(client, quiet.card).json()["result"] == done
    assert puzzle_rating.load_state() == state and state["quizzes"]["scan"][card_id]["history"][0]["found"] is False


def test_the_next_card_forgets_the_open_step(board, quiet):
    client, cards, _ = board
    _open(client, quiet)
    cards.append(FORK)
    assert _next(client).json()["id"] == FORK["id"]
    assert _move(client, quiet.card["id"], quiet.best).status_code == 409
    assert not STEP_FIELDS & _history(quiet.card["id"])[0].keys()
    assert _call(client, FORK["id"], TACTIC).json()["phase"] == "line"
    assert _move(client, FORK["id"], "b5c7").json()["verdict"] == "line"


@pytest.mark.parametrize(("drop", "text"), [
    (5.9, "Bc4 keeps 56% win chance. The engine plays Bb5."), (6.0, "Bc4 loses 6% win chance after Nf6. The engine plays Bb5."),
])
def test_a_card_of_the_night_run_knows_what_the_step_needs(board, monkeypatch, drop, text):
    # In this game 3.Bb5 was not played, although it is the engine's move: 3.a3 cost 14 of 62. Its limit is 6.
    client, _, _ = board
    played = game(3, [*QUIET[:4], "a3"], wins={5: (62.0, 48.0)})
    (card,) = tactic_cards.decoy_pool([refute_record("scn-g3-5", "g3", 5, QUIET[:4])], [played])
    set_engine(monkeypatch, "free")
    _serve(board, card)
    assert _call(client, card["id"], NO_TACTIC).json()["phase"] == "prove"
    _judge(monkeypatch, drop, "Nf6")
    assert _move(client, card["id"], "f1c4").json()["proof_note"] == text


# --- what was played in the game -------------------------------------------------------------------

GAME_NOTE = "In the game you played Nxe5, and your win chance fell from 70% to 12%."


@pytest.fixture
def failed(board, monkeypatch):
    """The day's only card, from a game in which 3.Nxe5 failed. Calling it No tactic opens the step."""
    set_engine(monkeypatch, "free")
    played = game(3, [*QUIET[:4], "Nxe5"], wins={5: (70.0, 12.0)})
    (card,) = tactic_cards.decoy_pool([refute_record("scn-g3-5", "g3", 5, QUIET[:4])], [played])
    _serve(board, card)
    return card


def test_the_page_learns_the_game_move_only_with_the_result(board, failed):
    client, _, _ = board
    served = _next(client)
    asked = _call(client, failed["id"], NO_TACTIC)
    assert asked.json()["prompt"] == "Right, no tactic. So what do you play?"
    for before in (served, asked):
        assert before.status_code == 200
        for hidden in ("Nxe5", "you played", "win chance", "70%", '"note"', '"failed_try"', '"loss"', '"win_before"'):
            assert hidden not in before.text, hidden
    assert _show(client, failed).json()["result"]["note"] == GAME_NOTE


@pytest.mark.parametrize("end", ["ended-at-once", "best-move", "bad-move", "show-it", "false-alarm", "shown-after-tactic"])
def test_every_end_of_a_no_tactic_card_says_what_the_game_move_cost(board, failed, monkeypatch, end):
    client, _, _ = board
    if end == "ended-at-once":
        set_engine(monkeypatch, "missing")
    _judge(monkeypatch, 14.0)
    done = _call(client, failed["id"], TACTIC if end in ("false-alarm", "shown-after-tactic") else NO_TACTIC).json()
    if end in ("best-move", "bad-move"):
        done = _move(client, failed["id"], "f1b5" if end == "best-move" else "f1c4").json()
    elif end == "false-alarm":
        done = _move(client, failed["id"], "f3e5").json()["result"]
    elif end != "ended-at-once":
        done = _show(client, failed).json()["result"]
    assert (done["phase"], done["note"]) == ("done", GAME_NOTE)


@pytest.mark.parametrize("card", [MATE, DECOY], ids=["tactic", "no-real-mistake"])
def test_other_cards_say_nothing_of_the_game_move(board, card):
    client, _, _ = board
    _serve(board, card)
    assert _call(client, card["id"], NO_TACTIC).json()["note"] is None


def test_the_attempt_knows_whether_the_card_was_a_failed_try(board, failed):
    client, _, _ = board
    _call(client, failed["id"], NO_TACTIC)
    _serve(board, DECOY)
    _call(client, DECOY["id"], NO_TACTIC)
    assert [_history(card["id"])[0]["failed_try"] for card in (failed, DECOY)] == [True, False]


# --- the day, the stats and the attempt history ----------------------------------------------------

def test_a_scan_answer_before_the_day_start_counts_toward_the_previous_day():
    assert tactic_cards.attempt_day({"at": "2026-12-11T01:00:00"}, None) == datetime(2026, 12, 10).date()
    assert tactic_cards.attempt_day({"at": "2026-12-11T03:00:00"}, None) == datetime(2026, 12, 11).date()
    history = [{"id": "x@1", "at": "2026-12-11T01:00:00", "ok": True}]
    assert ps._first_today(history, datetime(2026, 12, 10).date()) == history[0]
    assert ps._first_today(history, datetime(2026, 12, 11).date()) is None


def test_no_games_means_no_cards(board):
    client, cards, _ = board
    cards.clear()
    missing = _next(client)
    assert missing.status_code == 200
    assert missing.json()["empty"] == "No Tactic or not? cards yet - analyse some of your rapid games first."
    assert "error" not in missing.json()
    assert missing.json()["day"] == {"done": 0, "total": 0, "clean": 0, "text": "Today 0/0"}
    assert puzzle_rating.load_state()[ps.QUEUE] == {}
    assert preview(client, "scan") == {"empty": True}


def test_the_day_counts_answers_and_ends_after_the_mix(board):
    client, cards, _ = board
    for card in list(cards):
        served = _next(client).json()
        _call(client, served["id"], NO_TACTIC)
    done = _next(client)
    assert done.status_code == 200
    assert done.json()["day"] == {"done": 3, "total": 3, "clean": 1, "text": "Today 3/3 · right first try 1/3"}
    assert done.json()["empty"] == "Today's 3 cards are done. Today 3/3 · right first try 1/3. New cards come tomorrow."
    assert "error" not in done.json()


def test_preview_is_the_next_card(board, tmp_path):
    client, cards, _ = board
    puzzle_rating.load_state()
    served = []
    for _ in cards:
        card = assert_preview_is_the_next_card(client, "scan", tmp_path / "puzzles" / "state.json")
        served.append(card["id"])
        _play(client, card["id"])
    assert sorted(served) == [card["id"] for card in cards]


def test_preview_is_empty_when_the_day_is_used_up(board):
    client, cards, _ = board
    for _ in cards:
        _play(client, _next(client).json()["id"])
    assert preview(client, "scan") == {"empty": True}


def test_preview_leaves_an_open_card_alone(board):
    client, _, _ = board
    card_id = client.get("/api/puzzle/next").json()["id"]
    prog = puzzle_session.get_current()
    assert prog is not None and prog.id == card_id
    assert preview(client, "scan").keys() == {"fen", "last_move", "side_to_move"}
    assert preview(client, "your_games") == {"empty": True}
    assert puzzle_session.get_current() is prog
    assert _move(client, card_id, prog.puzzle["moves"][1]).json()["correct"]


def test_ten_cards_a_day(board):
    client, cards, _ = board
    cards[:] = [dict(FORK, id=f"scn-t{n:02d}") for n in range(7)] + [dict(DECOY, id=f"scn-d{n:02d}") for n in range(7)]
    answered = 0
    while "id" in (done := _next(client)).json():
        prog = puzzle_session.get_current()
        assert prog is not None
        _call(client, prog.id, NO_TACTIC)
        answered += 1
    assert answered == 10
    assert puzzle_rating.load_state()[ps.QUEUE] == {"2026-12-10": 10}
    assert done.status_code == 200
    assert done.json()["empty"] == "Today's 10 cards are done. Today 10/10 · right first try 5/10. New cards come tomorrow."
    assert "error" not in done.json()


def test_the_cards_come_in_a_seeded_order_that_mixes_tactics_and_decoys(board):
    client, cards, _ = board
    cards[:] = [dict(FORK, id=f"scn-t{n}") for n in range(5)] + [dict(DECOY, id=f"scn-u{n}") for n in range(5)]
    puzzle_rating.update_state(lambda state: state.update(user_seed=7))
    order = []
    while "id" in (done := _next(client)).json():
        prog = puzzle_session.get_current()
        assert prog is not None
        order.append(prog.id)
        _call(client, prog.id, NO_TACTIC)
    assert done.status_code == 200
    assert done.json()["empty"] == "Today's 10 cards are done. Today 10/10 · right first try 5/10. New cards come tomorrow."
    assert "error" not in done.json()
    assert sorted(order) == sorted(card["id"] for card in cards)
    assert order != sorted(order)
    state = puzzle_rating.load_state()
    today = ps._now().date()
    again = [card["id"] for card in ps.serving_order(state, tactic_cards.daily_mix(cards, {}, today), today)]
    assert again == order


# --- missed cards come back ----------------------------------------------------------------------

def _fill(cards, count):
    # Copies of the fork, t00 up, every second one fresh, and as many copies of the decoy, d00 up.
    cards[:] = [dict(FORK, id=f"t{n:02d}", fresh=n % 2 == 0) for n in range(count)]
    cards += [dict(DECOY, id=f"d{n:02d}") for n in range(count)]


def _solve(client, card_id, ok=True):
    tactic = card_id.startswith("t")
    if ok == tactic:
        _call(client, card_id, TACTIC)
        for uci in ("b5c7", "c7a8") if tactic else ("f3e5",):
            _move(client, card_id, uci)
    else:
        _call(client, card_id, NO_TACTIC)
    assert _history(card_id)[-1]["ok"] is ok


def _tried(card_ids, day, ok=False):
    attempt = {"at": datetime(2026, 12, day, 10).astimezone().isoformat(), "ok": ok}
    return {card_id: {"history": [attempt]} for card_id in card_ids}


def _ten(state, today=None):
    return [card["id"] for card in ps.today_cards(state, today)]


def _play_day(monkeypatch, docs, day, count=10, ok=lambda minute: True):
    """Serve and answer `count` cards on a day of December 2026 and return their ids."""
    state = {"quizzes": {"scan": docs}}
    ten = None
    served = []
    for minute in range(count):
        now = datetime(2026, 12, day, 10, minute).astimezone()
        monkeypatch.setattr(ps, "_now", lambda: now)
        ten = ten or _ten(state)
        card_id = ps.next_card(state)["id"]
        ps._file(state, ps.SOURCE, card_id, {"at": now.isoformat(), "ok": ok(minute)})
        assert _ten(state) == ten
        served.append(card_id)
    return served


def test_missed_cards_come_back_until_two_right_answers(board, monkeypatch):
    client, cards, _ = board
    _fill(cards, 60)
    days = {"t01": [], "d02": []}
    for day in (1, 2, 3, 4, 5, 6, 12, 31):
        monkeypatch.setattr(ps, "_now", lambda: datetime(2026, 12, day, 10).astimezone())
        for _ in range(10):
            card_id = _next(client).json()["id"]
            if card_id in days:
                days[card_id].append(day)
            _solve(client, card_id, ok=day > 1 or card_id not in days)
    assert days == {"t01": [1, 2, 5], "d02": [1, 2, 5]}


def test_a_returning_card_is_served_like_a_new_one(board, monkeypatch):
    client, _, _ = board
    new = _serve(board, FORK)
    _call(client, FORK["id"], NO_TACTIC)
    monkeypatch.setattr(ps, "_now", lambda: datetime(2026, 12, 11, 10).astimezone())
    assert _next(client).json() == new


def test_without_a_miss_each_day_has_the_cards_and_the_order_of_the_plain_mix(board, monkeypatch):
    _, cards, _ = board
    _fill(cards, 40)
    docs = {}
    for day in (10, 14):
        today = datetime(2026, 12, day).date()
        mix = tactic_cards.daily_mix(cards, {card_id: list(doc["history"]) for card_id, doc in docs.items()}, today)
        assert _play_day(monkeypatch, docs, day) == [card["id"] for card in ps.serving_order({}, mix, today)]


@pytest.mark.parametrize(("tactics", "decoys", "returning"), [
    (8, 0, "t00 t01 t02 t03"), (0, 8, "d00 d01 d02 d03"), (8, 8, "d00 d01 t00 t01 t02 t03"), (2, 1, "d00 t00 t01"),
])
def test_the_ten_cards_with_returning_ones_stay_the_same_after_every_answer(
    board, monkeypatch, tactics, decoys, returning,
):
    # Every tactic was missed a day before the decoys, so the tactics are due first.
    _, cards, _ = board
    _fill(cards, 40)
    due = [f"t{n:02d}" for n in range(tactics)], [f"d{n:02d}" for n in range(decoys)]
    days = [_play_day(monkeypatch, _tried(due[0], 8) | _tried(due[1], 9), 10, ok=ok)
            for ok in (lambda minute: True, lambda minute: minute % 2 == 0)]
    assert days[0] == days[1]
    assert sorted(card_id for card_id in days[0] if card_id in due[0] + due[1]) == returning.split()
    assert sorted(card_id[0] for card_id in days[0]) == ["d"] * 5 + ["t"] * 5


def _add_missed(cards, quiet, others):
    # Tactics missed in the user's games, behind all other cards: q0 up start with a quiet move, c0 up do not.
    cards += [dict(FORK, id=f"q{n}", motif="quiet", missed=True, fresh=False) for n in range(quiet)]
    cards += [dict(FORK, id=f"c{n}", missed=True, fresh=False) for n in range(others)]


def _tactics(ten):
    return [card_id for card_id in ten if card_id[0] != "d"]


@pytest.mark.parametrize(("quiet", "others", "dealt"), [
    (3, 3, "q0 c0 q1 c1 q2 c2"), (1, 4, "q0 c0 c1 c2 c3"), (3, 1, "q0 c0 q1 q2"), (0, 2, "c0 c1"), (2, 0, "q0 q1"),
], ids=["in-turn", "one-quiet", "one-other", "none-quiet", "only-quiet"])
def test_new_missed_tactics_take_turns_and_a_quiet_one_is_first(board, monkeypatch, quiet, others, dealt):
    # Of the 40 cards answered wrong on the 9th four come back every day, so one place is left for a new tactic.
    _, cards, _ = board
    _fill(cards, 40)
    docs = _tried([f"t{n:02d}" for n in range(40)], 9)
    _add_missed(cards, quiet, others)
    days = [_play_day(monkeypatch, docs, day) for day in range(10, 10 + len(dealt.split()))]
    assert [[card_id for card_id in day if card_id[0] in "qc"] for day in days] == [[card_id] for card_id in dealt.split()]


@pytest.mark.parametrize(("day", "wrong", "tactics"), [
    (11, {"q0": 10}, "c0 q0 t00 t01 t02"), (12, {"q0": 10, "c0": 11}, "c0 q0 q1 t00 t01"),
], ids=["a-quiet-one", "both-sorts"])
def test_a_missed_tactic_answered_wrong_comes_back_while_the_turn_moves_on(board, day, wrong, tactics):
    # Four cards come back: q0 and c0 after their first wrong answer, and old misses for the rest.
    _, cards, _ = board
    _fill(cards, 40)
    _add_missed(cards, 3, 3)
    docs = _tried(["t00", "t01", "t02"][:4 - len(wrong)], 9)
    for card_id, answered in wrong.items():
        docs |= _tried([card_id], answered)
    assert _tactics(_ten({"quizzes": {"scan": docs}}, date(2026, 12, day))) == tactics.split()


@pytest.mark.parametrize("ok", [True, False], ids=["right", "wrong"])
@pytest.mark.parametrize(("missed", "tactics"), [
    (0, "q0 q1 t00 t02 t04"), (2, "q0 t00 t01 t02 t04"), (4, "q0 t00 t01 t02 t03"), (5, "q0 t00 t01 t02 t03"),
], ids=["none-comes-back", "two-come-back", "four-come-back", "four-of-five-come-back"])
def test_the_ten_cards_stay_whichever_tactic_is_answered_first(board, missed, tactics, ok):
    _, cards, _ = board
    _fill(cards, 8)
    _add_missed(cards, 3, 3)
    today = date(2026, 12, 10)
    due = [f"t{n:02d}" for n in range(missed)]
    ten = _ten({"quizzes": {"scan": _tried(due, 9)}}, today)
    assert _tactics(ten) == tactics.split() and len(ten) == 10
    for order in itertools.permutations(_tactics(ten)):
        state = {"quizzes": {"scan": _tried(due, 9)}}
        for card_id in order:
            ps._file(state, ps.SOURCE, card_id, _tried([card_id], 10, ok)[card_id]["history"][0])
            assert _ten(state, today) == ten


def test_a_game_reviewed_during_the_day_does_not_push_a_returning_card_out(board):
    # Four cards come back, and q0, the new missed tactic of the day, is answered. Then a game brings a dearer one.
    _, cards, _ = board
    _fill(cards, 8)
    _add_missed(cards, 1, 0)
    today, state = date(2026, 12, 10), {"quizzes": {"scan": _tried(["t00", "t01", "t02", "t03"], 9) | _tried(["q0"], 10)}}
    ten = _ten(state, today)
    assert _tactics(ten) == ["q0", "t00", "t01", "t02", "t03"]
    cards.insert(0, dict(cards[-1], id="q1"))
    assert _ten(state, today) == ten


def test_eight_weeks_of_right_and_wrong_answers_in_any_order_never_change_a_day(board):
    _, cards, _ = board
    _fill(cards, 60)
    _add_missed(cards, 25, 35)
    rng, state = random.Random(56), {"quizzes": {"scan": {}}}
    for number in range(56):
        today = date(2026, 12, 1) + timedelta(days=number)
        ten = _ten(state, today)
        assert len(ten) == 10 and len(_tactics(ten)) == 5
        for minute, card_id in enumerate(rng.sample(ten, len(ten))):
            at = datetime.combine(today, time(10, minute)).astimezone()
            ps._file(state, ps.SOURCE, card_id, {"at": at.isoformat(), "ok": rng.random() < 0.6})
            assert _ten(state, today) == ten


def test_ten_cards_answered_before_the_missed_ones_returned_stay_ten_of_ten(board):
    _, cards, _ = board
    _fill(cards, 40)
    done = [f"{kind}{n}" for kind in "dt" for n in range(20, 25)]
    state = {"quizzes": {"scan": _tried(["t00", "t01", "d00", "d01"], 9) | _tried(done, 10, ok=True)}}
    assert _ten(state) == done
    assert ps.day_status(state)["text"] == "Today 10/10 · right first try 10/10"
    assert ps.next_card(state) is None


def test_fourteen_days_of_returning_tactic_or_not_cards(board, monkeypatch):
    _, cards, _ = board
    _fill(cards, 120)
    docs = {}

    def serve(day, turn, ok):
        card_id, = _play_day(monkeypatch, docs, 1 + day, count=1, ok=lambda minute: ok)
        return card_id, card_id[0]

    play_fourteen_days(serve, "td")


def test_hints_and_resume_are_off(board):
    client, _, _ = board
    _serve(board, FORK)
    assert client.post("/api/puzzle/hint", json={"id": FORK["id"]}).status_code == 400
    assert client.get("/api/puzzle/current").json() == {"active": False}


def _play(client, card_id):
    # One answer per card: the fork's line clean, the mate card missed, the decoy as a false alarm.
    if card_id == FORK["id"]:
        _call(client, card_id, TACTIC)
        _move(client, card_id, "b5c7")
        _move(client, card_id, "c7a8")
    elif card_id == MATE["id"]:
        _call(client, card_id, NO_TACTIC)
    else:
        _call(client, card_id, TACTIC)
        _move(client, card_id, "f3e5")


def test_the_stats_report_hits_false_alarms_line_credit_motifs_and_time(board):
    client, _, _ = board
    for _ in range(3):
        _play(client, _next(client).json()["id"])
    # The fork was saved by an older version that recorded ticks.
    puzzle_rating.update_state(lambda state: state["quizzes"]["scan"][FORK["id"]]["history"][0].update(chips=["line"]))
    scan = client.get("/api/puzzle/state").json()["scan"]
    assert scan["n"] == 3
    assert scan["lines"][:3] == [
        "Hit rate: 1/2 (50%) tactic cards called a tactic",
        "False alarms: 1/1 (100%) no-tactic cards called a tactic",
        "Line credit: 2/3 (67%) moves right first time",
    ]
    assert scan["lines"][3].startswith("Time per card: median ") and scan["lines"][3].endswith("(n=3)")
    assert "chips" not in scan
    assert scan["motifs"] == "Motifs (called/seen): fork 1/1 · free piece 0/1"


def test_the_stats_count_the_first_answer_on_each_card():
    # Both cards went wrong at first and right the next day, the second time faster.
    fork = {"at": "2026-12-02T12:00:00Z", "ok": False, "expected": TACTIC, "call": NO_TACTIC, "motif": "fork",
            "moves": [], "line_moves": 2, "secs": 20.0, "call_secs": 8.0}
    decoy = {"at": "2026-12-02T12:01:00Z", "ok": False, "expected": NO_TACTIC, "call": TACTIC, "secs": 10.0, "call_secs": 4.0}
    again = {"at": "2026-12-03T12:00:00Z", "ok": True, "secs": 2.0, "call_secs": 1.0}
    docs = {"fork": {"history": [fork, {**fork, **again, "call": TACTIC, "moves": [{"ok": True}, {"ok": True}]}]},
            "decoy": {"history": [decoy, {**decoy, **again, "call": NO_TACTIC}]}}
    assert ps.stats({"quizzes": {"scan": docs}}) == {
        "n": 2,
        "lines": [
            "Hit rate: 0/1 (0%) tactic cards called a tactic",
            "False alarms: 1/1 (100%) no-tactic cards called a tactic",
            "Line credit: 0/2 (0%) moves right first time",
            "Time per card: median 15.0 s, call 6.0 s (n=2)",
        ],
        "motifs": "Motifs (called/seen): fork 0/1",
    }


@pytest.mark.parametrize(("found", "line"), [
    ([True] * 5 + [False] * 3, "No tactic, then a good move: 5/8 (62%)"),
    ([True, True, False], "No tactic, then a good move: 2/3 (67%)"),
    ([False], "No tactic, then a good move: 0/1 (0%)"),
    ([None, 1, "true", False, True], "No tactic, then a good move: 1/2 (50%)"),
    ([None], None), ([], None),
], ids=["five-of-eight", "two-of-three", "none-of-one", "only-booleans", "not-judged", "no-cards"])
def test_the_stats_say_how_often_a_good_move_followed(found, line):
    first = {"at": "2026-12-02T12:00:00Z", "ok": True, "expected": NO_TACTIC, "call": NO_TACTIC, "secs": 9.0}
    later = {**first, "at": "2026-12-03T12:00:00Z", "found": True}
    docs = {f"quiet-{n}": {"history": [{**first, "found": value}, later]} for n, value in enumerate(found)}
    # Only the first answer to a card counts, and a tactic card has no step.
    docs["again"] = {"history": [first, later]}
    docs["tactic"] = {"history": [{**first, "expected": TACTIC, "moves": [], "line_moves": 1, "motif": "fork", "found": True}]}
    lines = ps.stats({"quizzes": {"scan": docs}})["lines"]
    assert [text for text in lines if "good move" in text] == ([line] if line else [])
    assert [text.split(":")[0] for text in lines] == [
        "Hit rate", "False alarms", "Line credit", *(["No tactic, then a good move"] if line else []), "Time per card"]


@pytest.mark.parametrize(("right", "line"), [
    ([True] * 5 + [False] * 3, "Checks and captures that failed in your games: 5/8 (62%) called right"),
    ([False], "Checks and captures that failed in your games: 0/1 (0%) called right"),
    ([], None),
], ids=["five-of-eight", "none-of-one", "no-cards"])
def test_the_stats_say_how_often_a_failed_try_was_called_right(right, line):
    first = {"at": "2026-12-02T12:00:00Z", "ok": True, "expected": NO_TACTIC, "call": NO_TACTIC, "secs": 9.0}
    again = {**first, "at": "2026-12-03T12:00:00Z", "failed_try": True}
    docs = {f"try-{n}": {"history": [{**first, "failed_try": True, "ok": ok}, {**again, "ok": not ok}]} for n, ok in enumerate(right)}
    # The other cards count for the other lines only, and so do the answers from before the field existed.
    docs |= {"other": {"history": [{**first, "failed_try": False}]}, "older": {"history": [first, again]}}
    lines = ps.stats({"quizzes": {"scan": docs}})["lines"]
    assert [text for text in lines if "failed" in text] == ([line] if line else [])
    assert [text.split(":")[0] for text in lines] == [
        "Hit rate", "False alarms", "Line credit", *([line.split(":")[0]] if line else []), "Time per card"]


def test_no_attempts_means_no_stats(board):
    client, _, _ = board
    assert client.get("/api/puzzle/state").json()["scan"] == {"n": 0, "lines": [], "motifs": None}


def test_tempt_band_stats_use_each_cards_first_attempt_with_a_wilson_interval():
    first = {"expected": NO_TACTIC, "at": "2026-12-02T12:00:00Z"}
    docs = {}
    for score, ok in enumerate([False, True, False, True, False, True]):
        attempt = dict(first, tempt=score, ok=ok)
        retry = dict(attempt, at="2026-12-03T12:00:00Z", ok=not ok)
        docs[str(score)] = {"history": [retry, attempt]}
    docs["legacy"] = {"history": [dict(first, ok=False), dict(first, at="2026-12-04T12:00:00Z", tempt=2, ok=True)]}
    docs["positive"] = {"history": [dict(first, expected=TACTIC, tempt=2, ok=True)]}
    state = {"quizzes": {ps.SOURCE: docs}}
    assert [s for s in ps.stats(state)["lines"] if s.startswith("Scan decoys T")] == [
        "Scan decoys T 0–1: right first try 1/2 (50%) · 95% Wilson 9.5%–90.5%",
        "Scan decoys T 2: right first try 0/1 (0%) · 95% Wilson 0.0%–79.3%",
        "Scan decoys T 3: right first try 1/1 (100%) · 95% Wilson 20.7%–100.0%",
        "Scan decoys T 4+: right first try 1/2 (50%) · 95% Wilson 9.5%–90.5%",
    ]
    del docs["2"]
    assert not any(s.startswith("Scan decoys T 2:") for s in ps.stats(state)["lines"])


def _attempts_output(data_dir):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert insights_cli.main(["attempts", "--mode", "scan", "--data-dir", data_dir]) == 0
    return json.loads(out.getvalue())


def test_the_attempts_command_prints_the_history_for_the_daily_check_without_writing(board, tmp_path, monkeypatch):
    client, cards, _ = board
    cards[:] = [FORK, MATE, DECOY]
    for _ in range(3):
        card_id = _next(client).json()["id"]
        if card_id in (FORK["id"], DECOY["id"]):
            _call(client, card_id, NO_TACTIC)
        else:
            _call(client, card_id, TACTIC)
            _move(client, card_id, "a1a8")
    state_path = tmp_path / "puzzles" / "state.json"
    before = hashlib.sha256(state_path.read_bytes()).hexdigest()
    monkeypatch.setattr(config, "DATA_DIR", "/nowhere")
    dump = _attempts_output(str(tmp_path))
    assert hashlib.sha256(state_path.read_bytes()).hexdigest() == before
    assert dump["mode"] == "scan" and sorted(dump["docs"]) == [FORK["id"], MATE["id"], DECOY["id"]]
    doc = dump["docs"][MATE["id"]]
    assert set(doc) == {"pid", "set", "kind", "first", "last", "n", "updatedAt", "history"}
    assert (doc["pid"], doc["set"], doc["n"], doc["first"], doc["last"]) == (MATE["id"], "scan", 1, doc["history"][0], doc["history"][0])
    assert {key: doc["last"][key] for key in ("ok", "expected", "call")} == {"ok": True, "expected": TACTIC, "call": TACTIC}
    assert doc["last"]["at"].startswith("2026-12-10T10:00:00")
    assert {key: item["first"]["tempt"] for key, item in dump["docs"].items()} == {
        FORK["id"]: 1, MATE["id"]: 5, DECOY["id"]: 0,
    }
    assert dump["records"][FORK["id"]] == {
        "id": FORK["id"], "expected": TACTIC, "tempt": 1, "best": "b5c7", "best_san": "Nc7+", "motif": "fork", "motif_label": "fork"}
    assert {card_id: (record["motif"], record["motif_label"]) for card_id, record in dump["records"].items()} == {
        FORK["id"]: ("fork", "fork"), MATE["id"]: ("missed_capture_simple", "free piece"), DECOY["id"]: (None, None)}


def test_each_serve_records_the_days_queue_on_the_training_day_and_the_latest_serve_wins(board, monkeypatch):
    # At 01:00 the training day is still the previous date; a smaller mix later that day overwrites the size.
    client, cards, _ = board
    monkeypatch.setattr(ps, "_now", lambda: datetime(2026, 12, 11, 1, 0).astimezone())
    assert _next(client).json()["day"]["total"] == 3
    assert puzzle_rating.load_state()[ps.QUEUE] == {"2026-12-10": 3}
    cards[:] = [FORK, MATE]
    _next(client)
    assert puzzle_rating.load_state()[ps.QUEUE] == {"2026-12-10": 2}
    monkeypatch.setattr(ps, "_now", lambda: datetime(2026, 12, 11, 3, 0).astimezone())
    _next(client)
    assert puzzle_rating.load_state()[ps.QUEUE] == {"2026-12-10": 2, "2026-12-11": 2}


def test_a_card_dealt_as_the_day_ends_belongs_to_that_day(board, monkeypatch):
    # The clock passes 03:00 right after the card is dealt, and the new day begins with another card.
    client, cards, _ = board
    _fill(cards, 5)
    puzzle_rating.update_state(lambda state: state.update(user_seed=7))
    clock = iter([datetime(2026, 12, 11, 2, 59, 59).astimezone()])
    monkeypatch.setattr(ps, "_now", lambda: next(clock, datetime(2026, 12, 11, 3, 0).astimezone()))
    dealt = _next(client).json()["id"]
    assert puzzle_rating.load_state()[ps.QUEUE] == {"2026-12-10": 10}
    assert _next(client).json()["id"] != dealt


def test_the_attempts_command_prints_the_queue_and_an_old_state_without_it_still_loads(board, tmp_path, monkeypatch):
    client, _, _ = board
    _next(client)
    state_path = tmp_path / "puzzles" / "state.json"
    monkeypatch.setattr(config, "DATA_DIR", "/nowhere")
    dump = _attempts_output(str(tmp_path))
    assert set(dump) == {"mode", "docs", "records", "queue"} and dump["queue"] == {"2026-12-10": 3}
    old = json.loads(state_path.read_text(encoding="utf-8"))
    del old[ps.QUEUE]
    state_path.write_text(json.dumps(old), encoding="utf-8")
    assert _attempts_output(str(tmp_path))["queue"] == {}
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    assert puzzle_rating.load_state()[ps.QUEUE] == {}


def test_the_attempts_command_reads_a_missing_state_as_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path / "elsewhere"))
    assert _attempts_output(str(tmp_path)) == {"mode": "scan", "docs": {}, "records": {}, "queue": {}}
    assert not (tmp_path / "puzzles").exists()


# --- wording ---------------------------------------------------------------------------------------

def test_a_refutation_that_mates_says_so_and_the_explainer_words_the_moves():
    # 1.Ra7 leaves the back rank to 1...Rd1#.
    found = ps.refutation_words("3r2k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1", "a1a7", ["d8d1"], None)
    assert found["san"] == "Ra7" and found["why"] == "allows mate in 1 (Rd1#)"
    assert found["words"] == ["You: rook to a7 (Ra7)", "They: rook to d1 (Rd1#) · mate"]


def test_an_en_prise_piece_is_called_a_free_piece():
    puzzle = ps._puzzle(dict(MATE, free=["d4"]), ODDS)
    assert ps._free_text(puzzle) == "A free piece: knight d4"
    assert ps._free_text(ps._puzzle(FORK, ODDS)) is None


def test_each_chip_names_its_pieces_and_squares():
    board = chess.Board("6k1/7p/8/8/3n4/8/5PPP/3Q2K1 w - - 0 1")
    assert ps.chip_text(board, "open_king", [["g8", "f7", "f6", "g7", "g6"]]) == "king g8, open files f and g"
    assert ps.chip_text(board, "open_king", [["d6"]]) == "king d6 has left its home ranks"
    assert ps.chip_text(board, "loose", [["d4"]]) == "knight d4"
    lined = chess.Board("4k3/3nq3/8/1B6/8/8/8/4R1K1 w - - 0 1")
    assert ps.chip_text(lined, "line", [["e1", "e8", "e7"], ["b5", "e8", "d7"]]) == (
        "rook e1 → king e8 through e7; bishop b5 → king e8 through d7")
    loaded = chess.Board("6k1/3n1p1p/1b3n2/8/8/8/6PP/1R3RK1 w - - 0 1")
    assert ps.chip_text(loaded, "overloaded", [["d7", "b6", "f6"]]) == "knight d7 guards bishop b6 and knight f6"
    assert ps.chip_text(board, "line", []) == ""


# --- "why nothing works": checks first, then captures by the captured piece, three at a time -------

# Black's 1...Nd5 leaves the queen with checks and captures everywhere; none of them is a tactic here.
TRIES_BEFORE = "4k3/8/5n2/8/r2Q3p/2N5/6B1/4K3 b - - 0 1"


def _try(uci, san, check, capture):
    return {"uci": uci, "san": san, "check": check, "capture": capture, "recapture": False, "refutation_uci": [],
            "line_uci": [uci], "line_san": [san], "gain": 0, "wins": False}


@pytest.mark.parametrize(("before", "setup", "recapture", "why"), [
    ("3r2k1/8/8/3p4/8/8/8/3R2K1 b - - 0 1", "d5d4", None, "wins their pawn"),
    ("3r2k1/8/8/2p5/3P4/8/8/3R2K1 b - - 0 1", "c5d4", "d4", "only wins back the piece"),
])
def test_your_move_matches_the_scan_row_even_when_the_rook_can_be_taken_back(board, before, setup, recapture, why):
    client, _, _ = board
    tried = {**_try("d1d4", "Rxd4", False, True), "recapture": recapture is not None, "gain": 1}
    card = _card("scn-rook-takes-pawn", before, setup, ["g1f2"], expected=NO_TACTIC, tries=[tried])
    card["recapture"] = recapture
    _serve(board, card)
    (row,) = _call(client, card["id"], NO_TACTIC).json()["tries"]
    assert row["text"] == f"Rxd4: {why}"

    puzzle_session.set_current(ps._puzzle(card, ODDS))
    _call(client, card["id"], TACTIC)
    yours = _move(client, card["id"], "d1d4").json()["result"]["your_move"]
    assert f"{yours['san']}: {yours['why']}" == row["text"]


def test_a_decoy_try_replays_both_named_losses_through_the_sixth_ply(board):
    client, _, _ = board
    ucis = ["a7e7", "e8e7", "e1d2", "h8h5", "d2c2", "h5d1"]
    sans = ["Re7+", "Kxe7", "Kd2", "Qh5", "Kc2", "Qxd1+"]
    tried = {**_try(ucis[0], sans[0], True, False), "refutation_uci": ucis[1:] + ["c2b2"],
             "line_uci": ucis, "line_san": sans, "gain": -8}
    card = _card("scn-two-losses", "4k3/R7/7q/8/8/8/8/3NK3 b - - 0 1", "h6h8", ["d1f2"],
                 expected=NO_TACTIC, tries=[tried])
    _serve(board, card)
    (row,) = _call(client, card["id"], NO_TACTIC).json()["tries"]
    assert row["text"] == "Re7+: loses your rook and knight"
    assert row["ucis"] == ucis and row["sans"] == sans

    puzzle_session.set_current(ps._puzzle(card, ODDS))
    _call(client, card["id"], TACTIC)
    your_move = _move(client, card["id"], ucis[0]).json()["result"]["your_move"]
    assert your_move["why"] == "loses your rook and knight"
    assert your_move["ucis"] == ucis and your_move["sans"] == sans
    assert your_move["words"] == row["words"] and len(your_move["words"]) == 3


SCATTERED = [
    _try("d4h4", "Qxh4", False, True), _try("d4e4", "Qe4+", True, False), _try("g2d5", "Bxd5", False, True),
    _try("d4a4", "Qxa4+", True, True), _try("c3a4", "Nxa4", False, True), _try("c3d5", "Nxd5", False, True),
]
MANY = _card("scn-d-many", TRIES_BEFORE, "f6d5", ["e1d2"], expected=NO_TACTIC, tries=SCATTERED)


def test_the_tries_come_checks_first_then_captures_by_value_three_at_a_time(board):
    client, _, _ = board
    _serve(board, MANY)
    res = _call(client, MANY["id"], NO_TACTIC).json()
    assert [found["san"] for found in res["tries"]] == ["Qxa4+", "Qe4+", "Nxa4", "Bxd5", "Nxd5", "Qxh4"]
    assert (res["tries_shown"], res["tries_more"], res["tries_note"]) == (3, "Show all (6)", None)


def test_your_own_try_is_left_out_of_the_list_and_the_count(board):
    client, _, _ = board
    _serve(board, MANY)
    _call(client, MANY["id"], TACTIC)
    result = _move(client, MANY["id"], "d4h4").json()["result"]
    assert result["your_move"]["san"] == "Qxh4"
    assert [found["san"] for found in result["tries"]] == ["Qxa4+", "Qe4+", "Nxa4", "Bxd5", "Nxd5"]
    assert result["tries_more"] == "Show all (5)"


# --- the rating -------------------------------------------------------------------------------------

def test_a_scan_attempt_advances_the_daily_streak_and_leaves_rating_and_history_alone(board, streak_clock):
    client, cards, _ = board
    streak_clock("2026-12-11T02:59")
    before = puzzle_rating.load_state()
    rating = client.get("/api/puzzle/config").json()
    cards[:] = [FORK, DECOY]
    for _ in range(2):
        _play(client, _next(client).json()["id"])
        assert puzzle_rating.load_state()["daily_streak"] == 1
    after = puzzle_rating.load_state()
    changed = ("quizzes", ps.QUEUE, "daily_streak", "best_daily_streak", "last_active_date")
    assert {key: value for key, value in after.items() if key not in changed} == {
        key: value for key, value in before.items() if key not in changed}
    assert after["daily_streak"] == after["best_daily_streak"] == 1
    assert after["last_active_date"] == "2026-12-10"
    assert sorted(after["quizzes"]["scan"]) == [FORK["id"], DECOY["id"]]
    again = client.get("/api/puzzle/config").json()
    assert again["daily_streak"] == again["best_daily_streak"] == 1
    for key in ("your_rating", "rd", "streak", "best_streak"):
        assert again[key] == rating[key], key


# --- the night run: which positions ----------------------------------------------------------------

# Twelve half-moves that bring the start position back, so the next move is number 7.
LATE = SHUFFLE[:12]
# A loose knight on d4 tempts: the score is 4, and Nxd4 is the only check or capture.
LOOSE = [*LATE, "e4", "Nc6", "Nf3", "Nd4"]
# Nxe5 is the only check or capture, and the score is 0.
CALM = [*LATE, *QUIET[:4]]
WINS_TWO_PAWNS = ["f1b5", "g8e7", "f3e5", "h7h6", "e5f7"]
WINS_ONE_PAWN = ["f1b5", "a7a6", "b5c6", "d7c6", "f3e5"]


def night_game(number, sans, best, losses=None):
    """A game of White's. `best` maps a ply to the engine's best move there, `losses` to the win chance the move cost."""
    position, lines = chess.Board(), {}
    for ply, san in enumerate(sans, start=1):
        if ply in best:
            lines[ply] = [position.parse_san(best[ply]).uci()]
        position.push_san(san)
    drops = {ply: ("mistake", loss) for ply, loss in (losses or {}).items()}
    return game(number, sans, best=best, lines=lines, drops=drops)


def tempting_games(count):
    # Every game has a loose knight on d4, and other pawn moves before it: no position comes twice.
    pawns = itertools.product(("a3", "a4", "b3", "b4", "g3", "g4", "h3", "h4"), ("a6", "a5", "b6", "b5", "g6", "g5", "h6", "h5"))
    return [night_game(number, [*LATE, *pair, *LOOSE[12:], "d3"], {19: "c3"})
            for number, pair in enumerate(itertools.islice(pawns, count), start=1)]


def _targets(*games):
    return [(target["game_id"], target["ply"]) for target in ps.prepare_targets(games)]


def _store(*records):
    for record in records:
        ps.append_record(tactic_cards.refutations_path(), record)


def _stored(number, sans, ply, **fields):
    return {**refute_record(f"scn-g{number}-{ply}", f"g{number}", ply, sans[:ply - 1], best="c3"), **fields}


@pytest.mark.parametrize(("sans", "best", "loss", "line", "mate", "taken"), [
    pytest.param([*SHUFFLE[:8], *LOOSE[12:], "d3"], "c3", 0.0, None, None, True, id="move-7"),
    pytest.param([*SHUFFLE[:4], "a3", "a6", *LOOSE[12:], "d3"], "c3", 0.0, None, None, False, id="move-6"),
    pytest.param([*LOOSE, "d3", "Nxf3+", "Ke2"], "Ke2", 0.0, None, None, False, id="in-check"),
    pytest.param([*LOOSE, "d3"], "c3", 0.0, [], None, False, id="no-stored-line"),
    # Nxd4 c5 Qf3 cxd4 wins nothing, and neither does Bb5+ c6. But they are no quiet moves.
    pytest.param([*LOOSE, "d3"], "Nxd4", 0.0, ["f3d4", "c7c5", "d1f3", "c5d4"], None, False, id="best-is-a-capture"),
    pytest.param([*LATE, "e4", "f6", "d4", "d6", "Qh5+"], "Bb5+", 20.0, ["f1b5", "c7c6"], None, False, id="best-is-a-check"),
    pytest.param([*LATE, "e4", "f6", "d4", "d6", "Qh5+"], "Nf3", 20.0, None, None, True, id="best-is-quiet"),
    pytest.param([*LOOSE, "d3"], "c3", 0.0, None, 3, False, id="best-line-mates"),
    pytest.param([*LOOSE, "d3"], "c3", 0.0, None, -3, True, id="they-mate"),
    pytest.param([*CALM, "Nxe5"], "Bb5", 20.0, WINS_TWO_PAWNS, None, False, id="best-line-wins-two-pawns"),
    pytest.param([*CALM, "Nxe5"], "Bb5", 20.0, WINS_ONE_PAWN, None, True, id="best-line-wins-one-pawn"),
    # The knight on d4 hangs, but the e2 knight that attacks it is pinned.
    pytest.param([*SHUFFLE[:4], "e4", "d5", "exd5", "Qxd5", "Ne2", "Qe6", "a3", "Nc6", "a4", "Nd4", "h3"], "c3", 0.0, None, None,
                 False, id="no-check-or-capture"),
    pytest.param([*LATE, "e4", "Nc6", "d4", "e6", "d5", "a6", "h3"], "c4", 0.0, None, None, True, id="score-3"),
    pytest.param([*LATE, "e4", "e5", "Qh5", "Nc6", "Bc4", "Nf6", "h3"], "d3", 0.0, None, None, False, id="score-2"),
    # A check, a capture of a knight and the line to the queen on d8 give one point each.
    pytest.param([*LATE, "d4", "d5", "c4", "e6", "Nc3", "Nf6", "Bg5", "h6", "a3"], "e3", 0.0, None, None, True, id="score-3-with-a-sign"),
    # A failed check or capture needs no score, but it must have cost 12.
    pytest.param([*CALM, "Nxe5"], "Bb5", 12.0, None, None, True, id="a-capture-that-cost-12"),
    pytest.param([*CALM, "Nxe5"], "Bb5", 11.9, None, None, False, id="a-capture-that-cost-less"),
    pytest.param([*CALM, "a3"], "Bb5", 30.0, None, None, False, id="a-quiet-mistake"),
])
def test_the_night_run_takes_a_position_only_when(sans, best, loss, line, mate, taken):
    ply = len(sans)
    played = night_game(1, sans, {ply: best}, {ply: loss})
    if line is not None:
        tactic_cards.review_at(played, ply).best_line_uci = line
    if mate is not None:
        played.session.timeline[ply - 1]["mate_white"] = mate
    assert _targets(played) == ([("g1", ply)] if taken else [])


@pytest.mark.parametrize("clean", [True, False])
def test_a_position_is_taken_once_and_never_again_after_it_was_stored(clean):
    # The same position on move 7 of the older game and on move 9 of the newer one.
    games = [night_game(1, [*SHUFFLE[:8], *LOOSE[12:], "d3"], {13: "c3"}), night_game(2, [*LOOSE, "d3"], {17: "c3"})]
    assert _targets(*games) == [("g2", 17)]
    # The stored record is from a third game, which is not among the given ones.
    _store(_stored(9, LOOSE + ["d3"], 17, clean=clean))
    assert _targets(*games) == []


@pytest.mark.parametrize(("card_id", "history", "taken"), [
    ("saf-g1-17", [{"at": "2026-12-01T12:00:00Z", "ok": True}], False),
    ("saf-g1-17", [], True),
    ("saf-g1-15", [{"at": "2026-12-01T12:00:00Z", "ok": True}], True),
], ids=["answered", "not-answered", "another-ply"])
def test_a_position_answered_in_safety_is_left_out(card_id, history, taken):
    puzzle_rating.update_state(lambda state: state.update(quizzes={"safety": {card_id: {"history": history}}}))
    assert _targets(night_game(1, [*LOOSE, "d3"], {17: "c3"})) == ([("g1", 17)] if taken else [])


def test_failed_tries_come_first_whatever_their_score_and_however_many_a_game_has():
    # In g1 White tries a capture, a capture with check and a check.
    tries = [*CALM, "Nxe5", "Nxe5", "Bc4", "Nf6", "Bxf7+", "Kxf7", "Qh5+"]
    games = [
        night_game(1, tries, {17: "Bb5", 21: "d3", 23: "d3"}, {17: 12.0, 21: 30.0, 23: 15.0}),
        night_game(2, [*LATE, "e4", "f6", "d4", "d6", "Qh5+"], {17: "Nf3"}, {17: 13.0}),
        night_game(3, [*LOOSE, "d3"], {17: "c3"}),
        night_game(4, [*LATE, "b3", "b6", *LOOSE[12:], "d3"], {19: "c3"}),
    ]
    assert _targets(*games) == [("g2", 17), ("g1", 17), ("g1", 21), ("g1", 23), ("g4", 19), ("g3", 17)]


@pytest.mark.parametrize(("moves", "losses", "plies"), [
    (9, {}, [25, 17]),
    (9, {19: 6.0}, [25, 19]),
    (7, {}, [17, 19]),
    (7, {21: 6.0}, [21, 17]),
    (7, {19: 5.9, 21: 6.0}, [21, 17]),
    (7, {19: 6.0, 21: 11.0}, [19, 21]),
], ids=["score-first", "then-loss", "then-ply", "an-inaccuracy", "less-is-none", "loss-does-not-rank"])
def test_a_game_gives_its_two_best_other_positions(moves, losses, plies):
    # The knight stays loose while White moves pawns. After 24...d6 White can also give check: the score is 5.
    sans = [*LOOSE, "a3", "a6", "a4", "a5", "h3", "h6", "h4", "d6", "g3"][:16 + moves]
    best = {ply: "c3" for ply in range(17, len(sans) + 1, 2)}
    assert _targets(night_game(1, sans, best, losses)) == [("g1", ply) for ply in plies]


@pytest.mark.parametrize(("stored", "losses", "plies"), [
    ([], {}, [17, 19]),
    ([{}], {}, [17]),
    ([{"clean": False}], {}, [17]),
    ([{}, {"clean": False}], {}, []),
    ([{"id": "scn-100000000001-13", "game": "100000000001"}], {}, [17]),
    ([], {23: 12.0}, [23, 17]),
    ([{}], {23: 12.0}, [23]),
    ([{}, {}], {23: 12.0}, [23]),
], ids=["none", "a-card", "rejected", "both", "named-by-the-site", "a-failed-try", "a-card-and-a-failed-try", "two-and-a-failed-try"])
def test_a_game_has_at_most_two_records_but_every_failed_try(stored, losses, plies):
    sans = [*LOOSE, "a3", "a6", "a4", "a5", "h3", "h6", "Nxd4"]
    _store(*[_stored(1, sans, ply, **fields) for ply, fields in zip((13, 15), stored)])
    played = night_game(1, sans, {17: "c3", 19: "c3", 21: "c3", 23: "c3"}, losses)
    assert _targets(played) == [("g1", ply) for ply in plies]


def _stored_last(played, best="c3", **fields):
    # The stored record of the last position of a game.
    sans = [node["move_san"] for node in played.session.timeline[:-1]]
    return {**_stored(played.game_id[1:], sans, len(sans), **fields), "sweep_best_san": best}


def test_the_other_positions_stop_when_sixty_cards_wait():
    games = tempting_games(64)
    assert _targets(*games) == [(f"g{number}", 19) for number in range(64, 4, -1)]
    # Three of these records are waiting cards. The others are answered, rejected, not tempting, or a failed try.
    calm = night_game(65, [*CALM, "a3"], {17: "Bb5"})
    tried = night_game(66, [*LATE, "c3", "d6", *LOOSE[12:], "Nxd4"], {19: "d3"}, {19: 20.0})
    _store(*[_stored_last(played) for played in games[:4]], _stored_last(games[4], clean=False),
           _stored_last(calm, best="Bb5"), _stored_last(tried, best="d3"))
    answer = {"at": "2026-12-01T12:00:00Z", "ok": False}
    puzzle_rating.update_state(lambda state: state.update(quizzes={"scan": {"scn-g4-19": {"history": [answer]}}}))
    assert _targets(*games, calm, tried) == [(f"g{number}", 19) for number in range(64, 7, -1)]


def test_a_failed_try_is_taken_even_when_sixty_cards_wait():
    games = tempting_games(61)
    _store(*[_stored_last(played) for played in games[:60]])
    tried = night_game(62, [*CALM, "Nxe5"], {17: "Bb5"}, {17: 20.0})
    assert _targets(*games, tried) == [("g62", 17)]


# --- the night run: the engine check and the record ------------------------------------------------

QUIET_LINE = (0, None, [])


def _searches(monkeypatch, fen, tries, own=QUIET_LINE):
    """The engine's line after each check or capture of `fen`, and its line for `fen` itself."""
    answers = {_after(fen, uci): line for uci, line in tries.items()} | {fen: own}
    search = Mock(side_effect=lambda asked, **limits: engine.AnalysisResult(
        asked, limits["depth"], [engine.EngineLine(*answers[asked])]))
    monkeypatch.setattr(engine, "analyse", search)
    return search


def test_a_checked_position_is_stored_with_every_try_and_becomes_a_card(board, monkeypatch):
    client, _, _ = board
    played = night_game(1, [*CALM, "Nxe5"], {17: "Bb5"}, {17: 43.0})
    (target,) = ps.prepare_targets([played])
    fen = played.session.timeline[16]["fen"]
    reply = ["c6e5", "d2d4", "e5c6", "d4d5", "c6e7", "b1c3", "e7g6"]
    search = _searches(monkeypatch, fen, {"f3e5": (-250, None, reply)})
    with monkeypatch.context() as patch:
        patch.setattr(ps.time, "monotonic", Mock(side_effect=itertools.count(100.0, 2.5)))
        assert ps.check_target(target) is True
    # One line for the only try, then one for the position itself. Neither goes to the store of the board's searches.
    assert search.mock_calls == [
        call(_after(fen, "f3e5"), depth=config.PREPARE_DEPTH, multipv=1), call(fen, depth=config.DEFAULT_DEPTH, multipv=1)]
    (record,) = tactic_cards.read_refutations()
    assert record == {
        "seconds": 2.5, "id": "scn-g1-17", "game": "g1", "date": "2026-11-02", "ply": 17, "move_number": 9, "color": "white", "fen": fen,
        "sweep_best_san": "Bb5", "balanced": True, "clean": True, "depth": config.PREPARE_DEPTH,
        "tries": [{
            "uci": "f3e5", "san": "Nxe5", "check": False, "capture": True, "recapture": False, "refutation_uci": reply,
            "line_uci": ["f3e5", *reply[:5]], "line_san": ["Nxe5", "Nxe5", "d4", "Nc6", "d5", "Nce7"],
        }],
    }
    (card,) = tactic_cards.decoy_pool(tactic_cards.read_refutations(), [played])
    _serve(board, card)
    result = _call(client, card["id"], NO_TACTIC).json()
    assert result["phase"] == "prove"
    result = _show(client, card).json()["result"]
    assert [tried["text"] for tried in result["tries"]] == ["Nxe5: loses your knight for their pawn"]
    assert result["note"] == "In the game you played Nxe5, and your win chance fell from 55% to 12%."


def test_a_position_of_a_game_with_black_is_stored_from_blacks_side(monkeypatch):
    # After 9.Nd4 Black can take the loose knight in two ways. Both let White mate, so neither is a tactic.
    sans = [*CALM, "Nd4", "a6"]
    played = synthetic_game(1, "black", sans, best={18: "d6"})
    played.url = "https://www.chess.com/game/live/100000000001"
    played.session.all_moves[-1].best_line_uci = ["d7d6"]
    (target,) = ps.prepare_targets([played])
    fen = played.session.timeline[17]["fen"]
    _searches(monkeypatch, fen, {"c6d4": (None, 2, ["c2c3"]), "e5d4": (None, 2, ["c2c3"])}, own=(None, -3, []))
    ps.check_target(target)
    (record,) = tactic_cards.read_refutations()
    assert {key: record[key] for key in ("id", "game", "ply", "move_number", "color")} == {
        "id": "scn-100000000001-18", "game": "100000000001", "ply": 18, "move_number": 9, "color": "black"}
    assert [(tried["san"], tried["check"], tried["capture"]) for tried in record["tries"]] == [
        ("Nxd4", False, True), ("exd4", False, True)]


@pytest.mark.parametrize(("before", "now", "balanced"), [
    (55.0, 55.0, True), (75.1, 55.0, False), (24.9, 55.0, False), (55.0, 75.1, False), (55.0, 24.9, False), (75.0, 25.0, True),
])
def test_a_record_is_balanced_when_the_last_move_and_this_one_began_even(before, now, balanced):
    played = night_game(1, [*LOOSE, "d3"], {17: "c3"})
    tactic_cards.review_at(played, 15).win_after = before
    tactic_cards.review_at(played, 17).win_before = now
    (target,) = ps.prepare_targets([played])
    assert target["balanced"] is balanced


LOST_QUEEN = {"h5h7": (900, None, ["h8h7"]), "h5e5": (900, None, ["c6e5"]), "c4f7": (300, None, ["e8e7"])}
BISHOP_TOOK = [*LATE, "e4", "e5", "Nf3", "d6", "Be2", "Bg4", "O-O", "Bxf3"]


@pytest.mark.parametrize(("sans", "best", "tries", "own", "clean", "searched_itself"), [
    # Qxf7# ends the game, so the fake has no line for it: asking for one would fail the test.
    pytest.param([*LATE, "e4", "e5", "Qh5", "Nc6", "Bc4", "Nf6"], "d3", LOST_QUEEN, QUIET_LINE, False, False, id="a-try-mates"),
    pytest.param(CALM, "Bb5", {"f3e5": (None, -3, ["c6e5"])}, QUIET_LINE, False, False, id="a-try-mates-later"),
    pytest.param(CALM, "Bb5", {"f3e5": (None, 3, ["c6e5"])}, QUIET_LINE, True, True, id="a-try-gets-mated"),
    # 9.Nxd4 e5 10.Nb3 d6 11.Bb5+
    pytest.param(LOOSE, "c3", {"f3d4": (0, None, ["e7e5", "d4b3", "d7d6", "f1b5"])}, QUIET_LINE, False, False, id="a-try-wins-a-knight"),
    pytest.param(LOOSE, "c3", {"f3d4": (0, None, ["e7e5", "d2d3", "e5d4"])}, QUIET_LINE, True, True, id="the-knight-falls-too"),
    # 9.Nxd4 e5 10.Nb3 Qh4 11.a3 Bc5 12.a4 Qxf2# wins a knight and loses the game.
    pytest.param(LOOSE, "c3", {"f3d4": (None, 4, ["e7e5", "d4b3", "d8h4", "a2a3", "f8c5", "a3a4", "h4f2"])}, QUIET_LINE, True, True,
                 id="a-try-wins-a-knight-and-gets-mated"),
    pytest.param(CALM, "Bb5", {"f3e5": (0, None, ["a7a6"])}, QUIET_LINE, True, True, id="a-try-wins-one-pawn"),
    pytest.param(BISHOP_TOOK, "d3", {"e2b5": (0, None, ["c7c6"]), "e2f3": (0, None, ["a7a6"]), "g2f3": (0, None, ["a7a6"])},
                 QUIET_LINE, True, True, id="taking-back-is-no-win"),
    pytest.param(CALM, "Bb5", {"f3e5": (0, None, ["c6e5"])}, (None, 4, []), False, True, id="the-position-mates"),
    pytest.param(CALM, "Bb5", {"f3e5": (0, None, ["c6e5"])}, (None, -4, []), True, True, id="the-position-gets-mated"),
    pytest.param(CALM, "Bb5", {"f3e5": (0, None, ["c6e5"])}, (0, None, WINS_TWO_PAWNS), False, True, id="the-position-wins-two-pawns"),
    pytest.param(CALM, "Bb5", {"f3e5": (0, None, ["c6e5"])}, (0, None, WINS_ONE_PAWN), True, True, id="the-position-wins-one-pawn"),
])
def test_a_position_is_rejected_when_a_try_or_the_position_itself_wins(monkeypatch, sans, best, tries, own, clean, searched_itself):
    # The last move is a failed check or capture, so that every position is taken whatever its score.
    fen = night_game(1, [*sans, best], {}).session.timeline[len(sans)]["fen"]
    position = chess.Board(fen)
    played = night_game(1, [*sans, position.san(ps.forcing_moves(position)[0])], {len(sans) + 1: best}, {len(sans) + 1: 20.0})
    (target,) = ps.prepare_targets([played])
    search = _searches(monkeypatch, fen, tries, own)
    assert ps.check_target(target) is clean
    assert (search.call_args.args == (fen,)) is searched_itself and search.call_count == len(tries) + searched_itself
    # A rejected position is stored too. It makes no card, and no later night asks for it again.
    (record,) = tactic_cards.read_refutations()
    assert record["clean"] is clean and len(record["tries"]) == len(ps.forcing_moves(position))
    assert len(tactic_cards.decoy_pool([record], [played])) == clean
    assert ps.prepare_targets([played]) == []
    assert [tried["san"] for tried in record["tries"] if tried["recapture"]] == (["Bxf3", "gxf3"] if sans == BISHOP_TOOK else [])


def test_a_record_after_a_torn_line_starts_on_a_line_of_its_own(tmp_path):
    path = tmp_path / "puzzles" / "tactic-refutations.jsonl"
    path.parent.mkdir()
    path.write_text('{"id": "scn-g1-5", "tr', encoding="utf-8")
    _store(_stored(1, [*LOOSE, "d3"], 17), _stored(2, [*LOOSE, "d3"], 17))
    assert [record["id"] for record in tactic_cards.read_refutations()] == ["scn-g1-17", "scn-g2-17"]
    assert len(path.read_text(encoding="utf-8").splitlines()) == 3
