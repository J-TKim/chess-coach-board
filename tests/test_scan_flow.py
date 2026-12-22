"""'Tactic or not?' through the board's routes: serving a card without its answer, the call, the full line
with automatic replies, a mate or another winning move accepted, a slower win, a safe or losing miss with one
retry, decoys answered either way, the attempt history, the stats, the rating left alone and the `attempts`
command. The pool is hand-built from synthetic positions. Stockfish is a fake process behind the real engine
pool, so the engine cache and the depth and time limits are exercised: no Stockfish, no network."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
from datetime import datetime

import chess
import chess.engine
import pytest
from fastapi.testclient import TestClient

from server import config
from server.core import engine
from server.core import puzzle_rating
from server.core import puzzle_scan as ps
from server.core import puzzle_session
from server.insights import __main__ as insights_cli
from server.insights import tactic_cards
from server.insights.tactic_cards import NO_TACTIC, TACTIC
from server.insights.tagger import condition_count
from server.web import app as app_module
from server.web import routes_puzzles as rp
from test_deck_flow import play_fourteen_days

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
        "count": condition_count(chips), "free": [], "fresh": fresh, "balanced": True, "missed": False, "loss": 20.0,
        "tries": list(tries), "recapture": None, "tempt": tactic_cards.scan_tempt(board, condition_count(chips), tries),
        "plies": tactic_cards.tactic_plies(board, moves) if expected == TACTIC else 0,
        "game_id": "g-" + card_id, "reviewed_side": "white", "game_url": None, "white": "me", "black": "opp",
        "speed": "rapid", "accept_swing": 7.0,
    }


FORK = _card("scn-a-fork", FORK_BEFORE, "d8e8", ["b5c7", "e8d7", "c7a8"])
MATE = _card("scn-b-mate", MATE_BEFORE, "b5d4", ["d2d4"], motif="missed_capture_simple")
DECOY = _card("scn-c-decoy", QUIET_BEFORE, "b8c6", ["f1b5"], expected=NO_TACTIC, tries=[NXE5])


def _after(fen, uci):
    board = chess.Board(fen)
    board.push_uci(uci)
    return board.fen()


AFTER = {_after(card["fen"], uci): pv for card in (FORK, DECOY) for uci, pv in REPLIES.items()
         if chess.Move.from_uci(uci) in chess.Board(card["fen"]).legal_moves}


class FakeStockfish:
    def __init__(self, searches):
        self.id = {"name": "Fake"}
        self.searches = searches

    def configure(self, options):
        pass

    def analyse(self, board, limit, multipv=1):
        self.searches.append({"fen": board.fen(), "depth": limit.depth, "time": limit.time})
        pv = [chess.Move.from_uci(uci) for uci in AFTER[board.fen()]]
        return [{"score": chess.engine.PovScore(chess.engine.Cp(0), board.turn), "pv": pv, "depth": limit.depth}]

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
    monkeypatch.setattr(chess.engine.SimpleEngine, "popen_uci", lambda path: FakeStockfish(searches))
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
    assert res == {"phase": "line", "count": FORK["count"], "odds": tactic_cards.odds_line(ODDS, FORK["count"])}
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
    assert res["credit"] == {"right": 2, "of": 2, "text": "Line: 2 of 2 moves right first time"}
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
    assert first == {"correct": True, "is_complete": False, "verdict": "keeps", "opponent_reply_uci": "e8d8"}
    assert _move(client, FORK["id"], "b5c7").json()["opponent_reply_uci"] == "d8d7"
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
    assert wrong["verdict"] == "wrong" and len(searches) == 1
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


def test_show_line_reveals_the_rest_and_counts_the_unplayed_move_as_missed(board):
    client, _, _ = board
    _serve(board, FORK)
    _call(client, FORK["id"], TACTIC)
    _move(client, FORK["id"], "b5c7")
    shown = client.post("/api/puzzle/giveup", json={"id": FORK["id"]}).json()
    assert shown["solution_uci"] == ["c7a8"] and shown["solution_san"] == ["Nxa8"]
    assert shown["result"]["credit"]["text"] == "Line: 1 of 2 moves right first time"
    assert shown["result"]["ok"] is False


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
    assert set(unlocked) == {"phase", "count", "odds"} and unlocked["phase"] == "line"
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


def _play_day(monkeypatch, docs, day, count=10, ok=lambda minute: True):
    """Serve and answer `count` cards on a day of December 2026 and return their ids."""
    state = {"quizzes": {"scan": docs}}
    ten = None
    served = []
    for minute in range(count):
        now = datetime(2026, 12, day, 10, minute).astimezone()
        monkeypatch.setattr(ps, "_now", lambda: now)
        ten = ten or [card["id"] for card in ps.today_cards(state)]
        card_id = ps.next_card(state)["id"]
        ps._file(state, ps.SOURCE, card_id, {"at": now.isoformat(), "ok": ok(minute)})
        assert [card["id"] for card in ps.today_cards(state)] == ten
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


def test_a_new_missed_mate_comes_every_day_until_none_is_left(board, monkeypatch):
    # t90 to t93 are missed mates behind all other cards. t90 was answered wrong yesterday with three others:
    # they come back today and, answered right, once more three days later.
    _, cards, _ = board
    _fill(cards, 40)
    cards += [dict(FORK, id=f"t9{n}", fresh=False, missed_mate=True) for n in range(4)]
    docs = _tried(["t00", "t01", "t02", "t90"], 9)
    days = [_play_day(monkeypatch, docs, day) for day in (10, 11, 12, 13)]
    assert [sorted(card_id for card_id in day if card_id.startswith("t9")) for day in days] == [
        ["t90", "t91"], ["t92"], ["t93"], ["t90"]]


def test_ten_cards_answered_before_the_missed_ones_returned_stay_ten_of_ten(board):
    _, cards, _ = board
    _fill(cards, 40)
    done = [f"{kind}{n}" for kind in "dt" for n in range(20, 25)]
    state = {"quizzes": {"scan": _tried(["t00", "t01", "d00", "d01"], 9) | _tried(done, 10, ok=True)}}
    assert [card["id"] for card in ps.today_cards(state)] == done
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

