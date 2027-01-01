"""While the user looks at a card, the engine looks at the position and at every move that it would have to judge, so that
the verdict on a move is there at once: From your games and its reply step, the quiet move and the lines of Tactic or
not?, the reply of Safety, Endgames. Nothing else waits for these searches, and nothing of them is stored. The engines are
stand-ins without a process, and the positions are made up."""
from __future__ import annotations

import contextlib
import copy
import json
import os
import threading
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from queue import Empty
from typing import Callable
from unittest.mock import Mock, patch

import chess
import chess.engine
import httpx
import pytest

from server import config
from server.core import engine, lines, puzzle_ahead, puzzle_endgame, puzzle_flow, puzzle_rating, puzzle_safety
from server.core import puzzle_scan, puzzle_session, tablebase
from server.insights.tactic_cards import NO_TACTIC, TACTIC
from server.web import jobs
from test_deck_flow import (
    AFTER_F3, INSIDE, START, _history, _mistake, _move, _next, _next_in, _opened, _practiced, _record, _verdict, board,
    interleave, set_engine,
)
from test_endgame import ROOK, _card as endgame_card
from test_engine_ahead import until
from test_engine_stop import PATIENCE, Search, Thinker, assert_full_pool, engines, in_background, stored
from test_engine_sweep import ELSEWHERE, answer as stand_ins_answer, fresh_pool
from test_safety_flow import _answer, italian_game, scholar_game
from test_scan_flow import DECOY, FORK, MATE_IN_ONE, MATE_IN_TWO, ODDS, _call
from test_tablebase import Watched

ENGINE_LINE, SEARCH_AHEAD, ANALYSE = lines.engine_line, puzzle_flow.search_ahead, Thinker.analyse
RIGHT, WRONG = "d2d4", "b1c3"  # as the stand-ins judge them in the starting position
NOON = datetime(2026, 12, 9, 12).astimezone()
SAFETY_DAY = datetime(2026, 12, 13, 10).astimezone()  # it begins with a place for an unsafe card
CORNER = "k7/2P5/1K6/8/8/8/7P/8 w - - 0 1"  # four promotions, two of them mate, and Ka6 is stalemate
ONLY_MOVE = "7k/7p/8/8/8/8/1q6/K7 w - - 0 1"
FULL, LINE, ENDING = (config.DEFAULT_DEPTH, None, None), (config.SWEEP_DEPTH, 3.0, None), (config.DEFAULT_DEPTH, 0.3, 1)


class AllBut:
    """Every position is endless but these, until it is cleared."""

    def __init__(self, *fens):
        self.fens, self.cleared = fens, False

    def __contains__(self, fen):
        return not self.cleared and fen not in self.fens

    def clear(self):
        self.cleared = True


def _after(fen, *moves):
    position = chess.Board(fen)
    for uci in moves:
        position.push_uci(uci)
    return position.fen()


def _legal(fen):
    return [move.uci() for move in chess.Board(fen).legal_moves]


def _stand_ins_move(fen):
    return stand_ins_answer(chess.Board(fen))[1].uci()


def _deal(client, source):
    return client.get("/api/puzzle/next", params={"source": source}).json()["id"]


def _reply_step(client):
    _verdict("d2d4", "e5d4", "exd4", fen=AFTER_F3)
    card_id = _deal(client, "your_games")
    assert _move(client, card_id, "d2d4").json()["phase"] == "prove"
    return card_id


def _called(call, *, dealt="ready"):
    # A card that is dealt while a game is analysed is looked at from its call on.
    def deal(client):
        with patch.object(jobs, "status", lambda: {"status": dealt}):
            card_id = _deal(client, "scan")
        assert _call(client, card_id, call).status_code == 200
        return card_id

    return deal


def _missed_safety(client):
    card_id = _deal(client, "safety")
    assert _answer(client, card_id, "safe").json()["phase"] == "prove"
    return card_id


@dataclass
class Drill:
    source: str
    deal: Callable
    fen: str  # the position from which the user moves
    known: tuple[str, ...] = ()  # the moves that need no engine
    over: tuple[str, ...] = ()  # the moves that end the game: at most the position itself is asked
    limits: tuple = FULL
    itself: bool = True  # the position itself is asked as well
    fields: tuple = ()
    card: dict | None = None
    compared: bool = False  # the known moves are looked at all the same: the other moves are compared with them

    @property
    def moves(self):
        return [uci for uci in _legal(self.fen) if uci not in self.over and (self.compared or uci not in self.known)]

    def asks(self, uci):
        return uci not in self.known and (uci in self.moves or (self.itself and uci in self.over))

    def play(self, client, card_id, uci):
        return _move(client, card_id, uci, **dict(self.fields))

    def searches(self, moves=None):
        depth, *_ = self.limits
        asked = [(_after(self.fen, uci), depth, 1) for uci in (self.moves if moves is None else moves)]
        return sorted(asked + [(self.fen, puzzle_ahead.QUICK_DEPTH, len(_legal(self.fen)))]
                      + ([(self.fen, depth, 1)] if self.itself else []))


PROVED = dict(DECOY, loss=14.0, win_before=62.0)
CORNER_MISTAKE = {**_mistake(3, "b6a6", fen=CORNER), "best_uci": "c7c8q", "best_san": "c8=Q#"}
DRILLS = {
    "your-games": Drill("your_games", lambda client: _deal(client, "your_games"), START, ("e2e4",)),
    "promotions": Drill(
        "your_games", lambda client: _deal(client, "your_games"), CORNER, ("c7c8q",), ("c7c8r", "b6a6", "h2h3", "h2h4"),
        card=CORNER_MISTAKE),
    "reply": Drill(
        "your_games", _reply_step, _after(AFTER_F3, "d2d4"), ("e5d4",), fields=(("reply", True),),
        card=_mistake(3, "a2a3", fen=AFTER_F3)),
    "no-tactic": Drill("scan", _called(NO_TACTIC, dealt="pending"), DECOY["fen"], ("f1b5",), card=PROVED),
    "tactic": Drill("scan", _called(TACTIC), FORK["fen"], ("b5c7",), limits=LINE, itself=False, card=FORK, compared=True),
    "mate-in-two": Drill(
        "scan", _called(TACTIC), MATE_IN_TWO["fen"], ("a2a7",), limits=LINE, itself=False, card=MATE_IN_TWO),
    "second-mate": Drill(
        "scan", _called(TACTIC), MATE_IN_ONE["fen"], ("a1a8",), ("d2d8",), limits=LINE, itself=False,
        card=MATE_IN_ONE),
    "false-alarm": Drill(
        "scan", _called(TACTIC, dealt="pending"), DECOY["fen"], ("f1b5", "f3e5"), limits=LINE, itself=False, card=PROVED),
    "safety": Drill(
        "safety", _missed_safety, "r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4", ("h5f7",)),
    "endgame": Drill(
        "endgame", lambda client: _deal(client, "endgame"), ROOK, limits=ENDING, fields=(("secs", 4),),
        card=endgame_card()),
    "endgame-promotions": Drill(
        "endgame", lambda client: _deal(client, "endgame"), CORNER, over=("c7c8q", "c7c8r", "b6a6", "h2h3", "h2h4"),
        limits=ENDING, fields=(("secs", 4),), card=endgame_card(CORNER, goal="win")),
}


def _drills(*names):
    return pytest.mark.parametrize("drill", [pytest.param(DRILLS[name], id=name) for name in names or DRILLS])


def _deck(monkeypatch, drill):
    if drill.source == "your_games":
        _history(monkeypatch, _record("g1", [drill.card or _mistake(1, "a2a3")]))
    elif drill.source == "scan":
        monkeypatch.setattr(puzzle_scan, "pool", lambda: {"cards": [drill.card], "odds": ODDS})
    elif drill.source == "safety":
        games = [italian_game(), scholar_game()]
        monkeypatch.setattr(puzzle_safety.dataset, "load_games", lambda: (games, {}))
        monkeypatch.setattr(puzzle_safety.dataset, "history_key", lambda: ("synthetic",))
        monkeypatch.setattr(puzzle_safety, "_POOL", {})
    else:
        monkeypatch.setattr(puzzle_endgame, "pool", lambda: {"cards": [drill.card]})


def _threads():
    return [thread for thread in threading.enumerate() if thread.name == puzzle_ahead.THREAD_NAME]


def _over():
    # The first thread starts the others, so one may come up while an earlier one is waited for.
    while threads := _threads():
        threads[0].join(PATIENCE)
        if threads[0].is_alive():
            return False
    return True


def _searches(engines, fen=None):
    return sorted(
        search[:3] for stand_in in engines for search in stand_in.searches if fen in (None, search[0])
    )


def _state():
    return puzzle_rating.load_state()


def _stored_searches():
    return [(item["fen"], item["depth"]) for item in map(json.loads, (stored() or "").splitlines())]


def _waited_for():
    return any(request.waiting for request in tuple(engine._POOL._requests))


@pytest.fixture
def client(board, engines, monkeypatch):
    monkeypatch.setattr(lines, "engine_line", ENGINE_LINE)
    monkeypatch.setattr(puzzle_flow, "search_ahead", SEARCH_AHEAD)
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", 2)
    monkeypatch.setattr(config, "PUZZLE_MISTAKE_INTERLEAVE", False)
    monkeypatch.setattr(time, "time", lambda: NOON.timestamp())
    monkeypatch.setattr(puzzle_scan, "_now", lambda: NOON)
    monkeypatch.setattr(puzzle_safety, "_now", lambda: SAFETY_DAY)
    engines.ahead, engines.requested = [], []

    def found(stand_in, position, limit, **options):
        # A search of 0.3 s does not get to its depth, so the engine's memory does not keep it.
        reached = {"depth": limit.depth - 6} if limit.time == 0.3 else {}
        return [{**info, **reached} for info in ANALYSE(stand_in, position, limit, **options)]

    def analyse(stand_in, position, limit, **options):
        engines.requested.append(position.fen())
        return found(stand_in, position, limit, **options)

    def analysis(stand_in, position, limit, **options):
        engines.ahead.append((position.fen(), limit.depth, limit.time, options.get("options")))
        return Search(stand_in, position.fen(), found(stand_in, position, limit, **options))

    monkeypatch.setattr(Thinker, "analyse", analyse)
    monkeypatch.setattr(Thinker, "analysis", analysis)
    _deck(monkeypatch, DRILLS["your-games"])
    yield board[0]
    engines.endless.clear()
    puzzle_session.clear_current()
    assert _over()


@_drills()
def test_every_move_that_needs_the_engine_is_looked_at_once_while_the_user_thinks(client, engines, monkeypatch, drill):
    _deck(monkeypatch, drill)
    drill.deal(client)
    assert all(thread.daemon for thread in _threads())  # the app can quit while they run
    assert _over()
    assert set(drill.searches()) <= set(_searches(engines))
    # Only a look that was broken off, when the reply step was offered, begins a second time.
    left = Counter(engines.left.queue)
    assert all(count <= 1 + left[search[0]] for search, count in Counter(_searches(engines)).items())
    assert not {_after(drill.fen, uci) for uci in _legal(drill.fen) if uci not in drill.moves} & set(engines.asked())
    depth, seconds, threads = drill.limits
    asked = [search[1:] for search in engines.ahead if search[0] in {_after(drill.fen, uci) for uci in drill.moves}]
    assert all(search == (depth, seconds, threads and {"Threads": threads}) for search in asked) and engines.requested == []
    assert_full_pool(engines, 2)


@_drills()
def test_a_move_after_the_search_ahead_asks_nothing_more_and_gives_the_same_answer(client, engines, monkeypatch, drill):
    clean = _state()
    for uci in _legal(drill.fen):
        seen = []
        for ahead in (False, True):
            monkeypatch.setattr(puzzle_flow, "search_ahead", SEARCH_AHEAD if ahead else lambda *args, **options: None)
            engines.clear()
            engines.requested.clear()
            fresh_pool(monkeypatch)
            if stored() is not None:
                os.remove(engine.store_path())
            puzzle_rating.save_state(copy.deepcopy(clean))
            _deck(monkeypatch, drill)
            card_id = drill.deal(client)
            before = _state()
            assert _over() and _state() == before and stored() is None
            answer = drill.play(client, card_id, uci)
            assert bool(engines.requested) == (not ahead and drill.asks(uci)), (uci, ahead)
            seen.append((answer.status_code, answer.json(), _state(), _stored_searches()))
            puzzle_session.clear_current()
            assert _over()
        assert seen[0] == seen[1] and seen[0][0] == 200, uci


def _looks(engines, drill):
    # The moves of the drill that were looked at so far, in order.
    moves = {_after(drill.fen, uci): uci for uci in drill.moves}
    return [moves[fen] for fen, *_ in engines.ahead if fen in moves]


def _left(engines, drill, busy):
    # Those of two running looks that were broken off. Which one began first is not seen from outside.
    return [uci for uci in busy if _after(drill.fen, uci) in engines.left.queue]


def _late_move(drill):
    # One that comes late in the order of the quick look: the stand-ins name their own move and then the alphabet.
    return max(uci for uci in drill.moves if uci != _stand_ins_move(drill.fen))


@pytest.mark.parametrize("size", [1, 2])
@_drills()
def test_a_move_during_its_own_look_waits_for_it_and_starts_no_second_one(client, engines, monkeypatch, drill, size):
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", size)
    _deck(monkeypatch, drill)
    uci = _late_move(drill)
    held = _after(drill.fen, uci)
    engines.endless.add(held)
    card_id = drill.deal(client)
    until(lambda: held in engines.asked())
    answer = in_background(lambda: drill.play(client, card_id, uci))
    until(_waited_for)
    engines.endless.clear()
    assert answer.result(PATIENCE).status_code == 200
    assert engines.asked().count(held) == 1 and engines.requested == []


@pytest.mark.parametrize("size", [1, 2])
@_drills("your-games", "reply", "no-tactic", "safety", "endgame")
def test_a_move_during_the_look_at_the_position_waits_for_it_as_well(client, engines, monkeypatch, drill, size):
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", size)
    _deck(monkeypatch, drill)
    engines.endless.add(drill.fen)
    card_id, position = drill.deal(client), (drill.fen, drill.limits[0])
    until(lambda: position in [search[:2] for search in engines.ahead])
    answer = in_background(lambda: drill.play(client, card_id, _late_move(drill)))
    until(_waited_for)
    engines.endless.clear()
    assert answer.result(PATIENCE).status_code == 200 and drill.fen not in engines.requested
    assert [search[:2] for search in engines.ahead].count(position) == 1


@pytest.mark.parametrize("size", [1, 2])
@_drills()
def test_a_move_that_was_not_looked_at_yet_is_searched_at_once(client, engines, monkeypatch, drill, size):
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", size)
    _deck(monkeypatch, drill)
    uci = _late_move(drill)
    engines.endless = AllBut(drill.fen)
    card_id = drill.deal(client)
    until(lambda: len(_looks(engines, drill)) == size)
    busy = _looks(engines, drill)
    assert uci not in busy
    answer = in_background(lambda: drill.play(client, card_id, uci)).result(PATIENCE)
    assert answer.status_code == 200 and engines.requested == [_after(drill.fen, uci)]
    assert _searches(engines, _after(drill.fen, uci)) == [(_after(drill.fen, uci), drill.limits[0], 1)]
    assert _left(engines, drill, busy)


@_drills()
def test_a_search_from_elsewhere_gets_an_engine_at_once_and_the_look_that_made_room_is_done_later(
    client, engines, monkeypatch, drill,
):
    _deck(monkeypatch, drill)
    engines.endless = AllBut(drill.fen)
    drill.deal(client)
    until(lambda: len(_looks(engines, drill)) == 2)
    busy = _looks(engines, drill)
    evaluate = {"fen": ELSEWHERE, "move": "e2e4"}
    assert in_background(lambda: client.post("/api/evaluate", json=evaluate)).result(PATIENCE).status_code == 200
    gone, = _left(engines, drill, busy)
    until(lambda: _looks(engines, drill).count(gone) > 1)
    assert _looks(engines, drill).count(next(uci for uci in busy if uci != gone)) == 1
    engines.endless.clear()
    assert _over() and set(drill.searches()) <= set(_searches(engines))
    assert_full_pool(engines, 2)


def _leave(client, card_id, way):
    if way == "another-exercise":
        assert "source" not in client.get("/api/puzzle/next").json()
    elif way == "no-card":
        puzzle_session.clear_current()
    elif way == "solution":
        assert client.post("/api/puzzle/giveup", json={"id": card_id}).status_code == 200
    else:
        engine.shutdown()


@pytest.mark.parametrize("way", ["another-exercise", "no-card", "solution", "end-of-the-app"])
@_drills()
def test_everything_stops_when_the_card_is_left_or_shown_or_the_app_ends(client, engines, monkeypatch, capsys, drill, way):
    if way == "solution" and drill.source == "endgame":
        pytest.skip("Endgames have no solution to show")
    _deck(monkeypatch, drill)
    engines.endless = AllBut(drill.fen)
    card_id = drill.deal(client)
    until(lambda: len(_looks(engines, drill)) == 2)
    begun = len(engines.asked())
    _leave(client, card_id, way)
    assert _over() and len(engines.asked()) == begun and capsys.readouterr().err == ""
    assert_full_pool(engines, 0 if way == "end-of-the-app" else 2)


@pytest.mark.parametrize("why", ["missing", "analysis"])
@pytest.mark.parametrize("source", ["your_games", "scan", "safety"])
def test_nothing_is_searched_ahead_without_an_engine_or_while_a_game_is_analysed(client, engines, monkeypatch, source, why):
    for drill in DRILLS.values():
        if drill.source == source:
            _deck(monkeypatch, drill)
    set_engine(monkeypatch, why)
    _deal(client, source)
    assert puzzle_session.get_current().search is None and not _threads() and engines.asked() == []


@_drills()
def test_the_looks_wait_while_all_engines_are_in_real_use(client, engines, monkeypatch, drill):
    _deck(monkeypatch, drill)
    engine._POOL._ensure_started()
    busy = [engine._POOL._pool.get_nowait() for _ in range(2)]
    drill.deal(client)
    with pytest.raises(Empty):
        engines.searching.get(timeout=0.2)
    assert len(_threads()) == 2
    for stand_in in busy:
        engine._POOL._pool.put(stand_in)
    assert _over() and set(drill.searches()) <= set(_searches(engines))


@pytest.mark.parametrize("size", [1, 2])
def test_the_next_card_waits_until_the_one_before_has_left_its_engines(client, engines, monkeypatch, size):
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", size)
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]), _record("g2", [_mistake(3, "h2h4", fen=AFTER_F3)]))
    done = threading.Event()
    engines.during_search = lambda stand_in, fen: done.wait(PATIENCE)
    first = _next(client).json()["solve_fen"]
    assert [engines.searching.get(timeout=PATIENCE) for _ in range(size)] == [first] * size
    second = _next(client).json()["solve_fen"]
    with pytest.raises(Empty):
        engines.searching.get(timeout=0.2)
    done.set()
    assert second != first and engines.searching.get(timeout=PATIENCE) == second
    assert _over() and engines.asked().count(first) == size
    assert_full_pool(engines, size)


@pytest.mark.parametrize("end", ["ready", "error"])
@_drills("your-games")
def test_the_analysis_of_a_game_pauses_the_looks_and_they_go_on_after_it(client, engines, monkeypatch, drill, end):
    monkeypatch.setattr(puzzle_ahead, "_PAUSE_SECONDS", 0.01)
    engines.endless = AllBut(START)
    drill.deal(client)
    until(lambda: len(_looks(engines, drill)) == 2)
    status = Mock(return_value={"status": "pending"})
    monkeypatch.setattr(jobs, "status", status)
    engines.endless.clear()
    until(lambda: status.call_count > 10)
    assert len(_looks(engines, drill)) == 2 and len(_threads()) == 2
    monkeypatch.setattr(jobs, "status", lambda: {"status": end})
    assert _over() and _searches(engines) == drill.searches()


@_drills("your-games")
def test_a_card_that_is_left_during_the_analysis_of_a_game_leaves_no_thread(client, engines, monkeypatch, drill):
    monkeypatch.setattr(puzzle_ahead, "_PAUSE_SECONDS", 10 * PATIENCE)
    engines.endless = AllBut(START)
    drill.deal(client)
    until(lambda: len(_looks(engines, drill)) == 2)
    monkeypatch.setattr(jobs, "status", lambda: {"status": "pending"})
    engines.endless.clear()
    until(lambda: not engine._POOL._requests)
    puzzle_session.clear_current()
    assert _over()


@pytest.mark.parametrize("serve", [
    pytest.param(_next, id="own-deck"),
    pytest.param(lambda client: client.get("/api/puzzle/next"), id="inside-tactics"),
    pytest.param(_next_in, id="opening-branch"),
])
def test_a_card_from_your_games_is_looked_at_wherever_it_is_dealt(client, engines, monkeypatch, serve):
    interleave(monkeypatch, START)
    _history(monkeypatch, _opened("g1", INSIDE, "a2a3"))
    assert serve(client).json()["source"] == "your_games"
    assert _over() and _searches(engines) == DRILLS["your-games"].searches()


def test_the_position_comes_first_and_then_the_moves_from_the_best_of_the_quick_look_down(client, engines, monkeypatch):
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", 1)
    _deal(client, "your_games")
    assert _over()
    best = _stand_ins_move(START)
    order = [best, *sorted(set(DRILLS["your-games"].moves) - {best})]
    quick = (START, puzzle_ahead.QUICK_DEPTH)
    assert [search[:2] for search in engines.ahead] == [
        (START, config.DEFAULT_DEPTH), quick, *((_after(START, uci), config.DEFAULT_DEPTH) for uci in order)]


def test_moves_with_a_stored_verdict_are_left_out_and_a_try_with_one_waits_for_nothing(client, engines):
    engines.endless = AllBut()
    _verdict(WRONG, "e7e5", "e5", fen=START)
    card_id = _deal(client, "your_games")
    until(lambda: engines.asked() == [START, START])  # the position and the quick look
    assert in_background(lambda: _move(client, card_id, WRONG).json()).result(PATIENCE)["win_swing"] == 40.0
    assert engines.requested == [] and len(_threads()) == 2
    engines.endless.clear()
    assert _over()
    assert _searches(engines) == DRILLS["your-games"].searches(
        [uci for uci in DRILLS["your-games"].moves if uci != WRONG])


@pytest.mark.parametrize("uci", ["e2e4", RIGHT])
def test_everything_stops_when_the_card_is_solved(client, engines, uci):
    _verdict(RIGHT, drop=0.0, fen=START)
    engines.endless = AllBut()
    card_id = _deal(client, "your_games")
    until(lambda: engines.asked() == [START, START])
    assert _move(client, card_id, uci).json()["is_complete"] and _over()


def test_the_rest_is_looked_at_after_a_wrong_move(client, engines):
    drill = DRILLS["your-games"]
    engines.endless = AllBut(START)
    card_id = _deal(client, "your_games")
    until(lambda: len(_looks(engines, drill)) == 2)
    assert WRONG not in _looks(engines, drill)
    answer = in_background(lambda: _move(client, card_id, WRONG).json()).result(PATIENCE)
    assert answer["can_retry"] and not answer["correct"]
    engines.endless.clear()
    assert _over() and set(drill.searches()) <= set(_searches(engines))
    assert engines.asked().count(_after(START, WRONG)) == 1


def test_the_moves_of_the_card_go_on_when_its_reply_step_is_answered(client, engines, monkeypatch):
    step, card = DRILLS["reply"], Drill("your_games", None, AFTER_F3, ("e2e4", "d2d4"))
    _deck(monkeypatch, step)
    engines.endless = AllBut(AFTER_F3, step.fen)
    card_id = _reply_step(client)
    until(lambda: len(_looks(engines, step)) == 2)  # the reply goes before the rest of the card
    before = len(_looks(engines, card))  # the card itself was looked at until the step was offered
    assert step.play(client, card_id, "e5d4").json()["found"]
    until(lambda: len(_looks(engines, card)) == before + 2)
    assert len(_looks(engines, step)) == 2
    engines.endless.clear()
    assert _over() and set(card.searches()) <= set(_searches(engines))


def test_the_rest_of_the_card_is_looked_at_while_its_reply_step_is_open(client, engines, monkeypatch):
    step, card = DRILLS["reply"], Drill("your_games", None, AFTER_F3, ("e2e4", "d2d4"))
    _deck(monkeypatch, step)
    engines.endless = AllBut(AFTER_F3, step.fen)
    _reply_step(client)
    until(lambda: len(_looks(engines, step)) == 2)
    engines.endless.clear()
    assert _over() and set(step.searches()) | set(card.searches()) <= set(_searches(engines))


def test_quick_skips_leave_looks_only_for_the_card_on_the_board(client, engines, monkeypatch):
    fens = [_after(START, uci, "a7a6") for uci in ("a2a3", "a2a4", "b2b3", "b2b4", "c2c3", "c2c4")]
    engines.endless.update(fens)
    _history(monkeypatch, *(_record(f"g{n}", [_mistake(3, "h2h3", fen=fen)]) for n, fen in enumerate(fens)))
    served = [_next(client).json()["solve_fen"] for _ in fens]
    assert sorted(served) == sorted(fens)
    until(lambda: engines.asked().count(served[-1]) == 2 and len(_threads()) == 2)
    assert {request.asked[0] for request in engine._POOL._requests} == {served[-1]}
    engines.endless.clear()
    assert _over()
    assert_full_pool(engines, 2)


@pytest.mark.parametrize("failure", [OSError, RuntimeError, chess.engine.EngineError, AssertionError])
def test_an_error_in_a_look_is_told_once_and_leaves_the_card_and_its_check_as_they_were(
    client, engines, monkeypatch, capsys, failure,
):
    both = threading.Barrier(2, timeout=PATIENCE)

    def fail(*args, **options):
        both.wait()
        raise failure

    with monkeypatch.context() as patched:
        patched.setattr(engine, "analyse", Mock(side_effect=fail))
        card_id = _deal(client, "your_games")
        assert _over() and engine.analyse.call_count == 2
    assert capsys.readouterr().err == f"[chess-engine] could not search ahead: {failure()!r}\n"
    assert _move(client, card_id, RIGHT).json()["is_complete"]
    assert [(attempt["ok"], attempt["played"]) for attempt in _practiced(card_id)] == [(True, RIGHT)]


def test_an_engine_that_dies_in_a_look_is_replaced(client, engines):
    engines.before_search = lambda stand_in, fen: stand_in is engines[0] and stand_in.die()
    card_id = _deal(client, "your_games")
    assert _over() and _searches(engines) == DRILLS["your-games"].searches()
    assert_full_pool(engines, 2)
    assert _move(client, card_id, RIGHT).json()["is_complete"] and engines.requested == []


@pytest.mark.parametrize("started", [0, 1])
def test_a_computer_without_room_for_a_thread_still_gives_and_checks_the_card(client, engines, monkeypatch, capsys, started):
    start, room = threading.Thread.start, [True] * started

    def refuse(thread):
        if thread.name == puzzle_ahead.THREAD_NAME and not (room and room.pop()):
            raise RuntimeError("can't start new thread")
        start(thread)

    monkeypatch.setattr(threading.Thread, "start", refuse)
    card_id = _deal(client, "your_games")
    assert _over() and (puzzle_session.get_current().search is None) == (not started)
    assert capsys.readouterr().err == "[chess-engine] could not search ahead: RuntimeError(\"can't start new thread\")\n"
    assert _move(client, card_id, RIGHT).json()["is_complete"]


def test_a_card_whose_only_move_is_the_best_one_asks_nothing(client, engines, monkeypatch):
    only = {**_mistake(3, "a1b2", fen=ONLY_MOVE), "best_uci": "a1b2", "best_san": "Kxb2"}
    _history(monkeypatch, _record("g1", [only]))
    card_id = _deal(client, "your_games")
    assert _over() and engines.asked() == []
    assert _move(client, card_id, "a1b2").json()["is_complete"] and engines.asked() == []


def test_the_only_move_of_a_position_is_looked_at_without_the_quick_look(client, engines, monkeypatch):
    _history(monkeypatch, _record("g1", [_mistake(3, "a1b2", fen=ONLY_MOVE)]))  # its best move belongs to no legal move
    _deal(client, "your_games")
    assert _over()
    assert _searches(engines) == sorted((fen, config.DEFAULT_DEPTH, 1) for fen in (ONLY_MOVE, _after(ONLY_MOVE, "a1b2")))


def _dropped(client, card_id, uci):
    return client.post("/api/puzzle/dropped", json={"id": card_id, "uci": uci})


@pytest.mark.parametrize("size", [1, 2])
@_drills()
def test_the_move_that_was_dropped_on_the_board_is_looked_at_next(client, engines, monkeypatch, drill, size):
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", size)
    _deck(monkeypatch, drill)
    uci = _late_move(drill)
    engines.endless = AllBut(drill.fen)
    card_id = drill.deal(client)
    until(lambda: len(_looks(engines, drill)) == size)
    busy = _looks(engines, drill)
    answer = _dropped(client, card_id, uci)
    assert (answer.status_code, answer.json()) == (200, {})
    until(lambda: len(_looks(engines, drill)) == size + 1)
    assert _looks(engines, drill)[-1] == uci and len(_left(engines, drill, busy)) == 1
    engines.endless.clear()
    assert _over() and set(drill.searches()) <= set(_searches(engines))
    assert drill.play(client, card_id, uci).status_code == 200 and engines.requested == []


@_drills()
def test_a_drop_tells_nothing_and_leaves_no_trace(client, engines, monkeypatch, drill):
    _deck(monkeypatch, drill)
    card_id = drill.deal(client)
    assert _over()
    before, tried, asked = _state(), list(puzzle_session.get_current().tried), len(engines.asked())
    words = [*_legal(drill.fen), "a1a1", "e9e5", "", "Nf3", "h7h8q"]
    answers = {(answer.status_code, answer.content) for uci in words if (answer := _dropped(client, card_id, uci))}
    answers.add((lambda answer: (answer.status_code, answer.content))(_dropped(client, "another-card", drill.moves[0])))
    assert answers == {(200, b"{}")}
    assert (_state(), puzzle_session.get_current().tried, len(engines.asked())) == (before, tried, asked)


def test_a_drop_on_a_card_that_is_not_the_current_one_moves_nothing_up(client, engines):
    drill = DRILLS["your-games"]
    engines.endless = AllBut(START)
    _deal(client, "your_games")
    until(lambda: len(_looks(engines, drill)) == 2)
    assert _dropped(client, "another-card", _late_move(drill)).json() == {} and _undisturbed(engines)


def _running_looks(engines, drill, size=2):
    until(lambda: len(_looks(engines, drill)) == size)
    engines.left.queue.clear()  # the looks at the step before this one were broken off
    return _looks(engines, drill)


def _undisturbed(engines):
    return engines.left.empty() and not any(request.aside.is_set() for request in engine._POOL._requests)


@_drills()
def test_a_drop_of_a_move_that_waits_for_no_look_sends_nothing_away(client, engines, monkeypatch, drill):
    _deck(monkeypatch, drill)
    engines.endless = AllBut(drill.fen)
    card_id = drill.deal(client)
    for uci in [*_running_looks(engines, drill), *(uci for uci in _legal(drill.fen) if uci not in drill.moves), "a1a1"]:
        assert _dropped(client, card_id, uci).json() == {} and _undisturbed(engines), uci


# The page does not wait until a drop has arrived, so it can come later than the move that was sent after it.
@pytest.mark.parametrize("size", [1, 2])
@_drills()
def test_a_drop_that_comes_later_than_the_next_move_sends_nothing_away(client, engines, monkeypatch, drill, size):
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", size)
    _deck(monkeypatch, drill)
    engines.endless = AllBut(drill.fen)
    card_id = drill.deal(client)
    *_, uci = filter(drill.asks, _running_looks(engines, drill, size))
    answer = in_background(lambda: _move(client, card_id, uci, sent=1, **dict(drill.fields)))
    until(_waited_for)
    assert _dropped(client, card_id, _late_move(drill)).json() == {} and _undisturbed(engines)
    engines.endless.clear()
    # Which looks run first changes, so the move to compare with can be without one.
    compared = {_after(drill.fen, known) for known in drill.known} if drill.compared else set()
    assert answer.result(PATIENCE).status_code == 200 and set(engines.requested) <= compared


@pytest.mark.parametrize("why", ["no-card", "no-look", "switched-off"])
def test_a_drop_without_a_search_ahead_is_answered_as_well(client, engines, monkeypatch, why):
    card_id = _deal(client, "your_games")
    if why == "no-card":
        puzzle_session.clear_current()
    elif why == "no-look":
        puzzle_session.get_current().search = None
    else:
        monkeypatch.setattr(config, "PUZZLES_ENABLED", False)
    answer = _dropped(client, card_id, RIGHT)
    assert (answer.status_code, answer.json()) == (
        (404, {"error": "Puzzle mode is disabled."}) if why == "switched-off" else (200, {}))


def test_a_drop_before_the_order_of_the_moves_is_known_counts_as_well(client, engines, monkeypatch):
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", 1)
    drill = DRILLS["your-games"]
    engines.endless = AllBut()
    card_id = _deal(client, "your_games")
    until(lambda: engines.asked() == [START])
    uci = _late_move(drill)
    assert _dropped(client, card_id, uci).json() == {}
    engines.endless.clear()
    assert _over() and _looks(engines, drill)[0] == uci


@pytest.mark.parametrize(("card", "names"), [
    pytest.param(FORK, ["tactic"], id="tactic"),
    pytest.param(PROVED, ["no-tactic", "false-alarm"], id="no-tactic"),
    pytest.param(DECOY, ["false-alarm"], id="no-tactic-without-a-second-question"),
])
def test_a_card_of_tactic_or_not_is_looked_at_before_its_call(client, engines, monkeypatch, card, names):
    monkeypatch.setattr(puzzle_scan, "pool", lambda: {"cards": [card], "odds": ODDS})
    _deal(client, "scan")
    assert _over()
    wanted = {search for name in names for search in DRILLS[name].searches()}
    if card is FORK:
        # Two own moves: after the stored fork and the king's step the same again.
        second = _after(FORK["fen"], *FORK["line"][:2])
        wanted |= set(Drill("scan", None, second, (FORK["line"][2],), limits=LINE, itself=False).searches())
    assert set(_searches(engines)) == wanted and len(_searches(engines)) == len(wanted)


@pytest.mark.parametrize(("name", "moves"), [
    ("promotions", ["c7c8q"]), ("no-tactic", ["f1b5"]), ("tactic", ["b5c7", "c7a8"]), ("false-alarm", ["f1b5"]),
    ("safety", ["h5f7"]), ("endgame-promotions", ["c7c8q"]),
])
def test_everything_stops_when_the_card_is_finished(client, engines, monkeypatch, name, moves):
    drill = DRILLS[name]
    _deck(monkeypatch, drill)
    engines.endless = AllBut(drill.fen)
    card_id = drill.deal(client)
    until(lambda: len(_looks(engines, drill)) == 2)
    for uci in moves:
        assert drill.play(client, card_id, uci).status_code == 200
    assert puzzle_session.get_current().finished and _over()
    assert_full_pool(engines, 2)


@pytest.mark.parametrize("size", [1, 2])
@_drills("your-games")
def test_no_look_begins_after_the_end_of_the_card(client, engines, monkeypatch, drill, size):
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", size)
    engines.endless = AllBut(START)
    card_id = drill.deal(client)
    until(lambda: len(_looks(engines, drill)) == size)
    analyse, asked = engine.analyse, []
    monkeypatch.setattr(engine, "analyse", lambda fen, **options: (asked.append(fen), analyse(fen, **options))[1])
    assert _move(client, card_id, "e2e4").json()["is_complete"] and _over()
    assert asked == []


def test_two_answers_at_once_leave_one_search_ahead(client, engines, monkeypatch):
    both, start, begun = threading.Barrier(2), puzzle_ahead.SearchAhead.start, []

    def start_together(search):
        begun.append(search)
        with contextlib.suppress(threading.BrokenBarrierError):
            both.wait(0.2)
        start(search)

    def answer():
        SEARCH_AHEAD(prog, puzzle_flow.mistake_places, free=engine.any_free)

    engines.endless = AllBut(START)
    _deal(client, "your_games")
    monkeypatch.setattr(puzzle_ahead.SearchAhead, "start", start_together)
    prog = puzzle_session.get_current()
    for given in [in_background(answer) for _ in range(2)]:
        given.result(PATIENCE)
    assert len(begun) == 2 and [search for search in begun if not search._over] == [prog.search]


def test_a_card_that_is_called_wrong_stops_everything(client, engines, monkeypatch):
    drill = DRILLS["tactic"]
    _deck(monkeypatch, drill)
    engines.endless = AllBut(drill.fen)
    card_id = _deal(client, "scan")
    until(lambda: len(_looks(engines, drill)) == 2)
    assert _call(client, card_id, NO_TACTIC).status_code == 200 and _over()


def test_the_call_of_a_tactic_card_leaves_the_running_looks_alone(client, engines, monkeypatch):
    drill = DRILLS["tactic"]
    _deck(monkeypatch, drill)
    engines.endless = AllBut(drill.fen)
    drill.deal(client)
    until(lambda: len(_looks(engines, drill)) == 2)
    assert _undisturbed(engines)


@pytest.mark.parametrize(("call", "depth"), [(NO_TACTIC, config.DEFAULT_DEPTH), (TACTIC, config.SWEEP_DEPTH)])
def test_the_call_of_a_card_without_a_tactic_says_which_moves_matter(client, engines, monkeypatch, call, depth):
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", 1)
    _deck(monkeypatch, DRILLS["no-tactic"])
    engines.endless = AllBut(DECOY["fen"])
    card_id = _deal(client, "scan")
    until(lambda: len(_looks(engines, DRILLS["no-tactic"])) == 1)
    assert engines.ahead[-1][1] == config.DEFAULT_DEPTH  # until the call the question after "No tactic" goes first
    before = len(engines.ahead)
    assert _call(client, card_id, call).status_code == 200
    engines.endless.clear()
    assert _over()
    assert {search[1] for search in engines.ahead[before:] if search[0] != DECOY["fen"]} == {depth}


@pytest.mark.parametrize("uci", ["c7e6", "c7d5"])
def test_the_second_move_of_a_line_is_looked_at_as_well(client, engines, monkeypatch, uci):
    drill = DRILLS["tactic"]
    _deck(monkeypatch, drill)
    card_id = drill.deal(client)
    assert drill.play(client, card_id, "b5c7").json()["opponent_reply_uci"] == "e8d7"
    assert _over() and drill.play(client, card_id, uci).status_code == 200 and engines.requested == []


def test_the_looks_go_to_the_next_move_of_a_line_at_once(client, engines, monkeypatch):
    drill, second = DRILLS["tactic"], _after(FORK["fen"], *FORK["line"][:2])
    _deck(monkeypatch, drill)
    engines.endless = AllBut(drill.fen, second)
    card_id = drill.deal(client)
    until(lambda: len(_looks(engines, drill)) == 2)
    assert drill.play(client, card_id, "b5c7").json()["correct"]
    until(lambda: len(_looks(engines, Drill("scan", None, second, ("c7a8",)))) == 2)
    assert len(_looks(engines, drill)) == 2


def test_the_last_answer_of_a_card_starts_no_more_looks(client, engines, monkeypatch):
    monkeypatch.setattr(puzzle_scan, "pool", lambda: {"cards": [DECOY], "odds": ODDS})
    card_id = _deal(client, "scan")
    assert _over() and _call(client, card_id, NO_TACTIC).status_code == 200
    assert puzzle_session.get_current().finished and puzzle_session.get_current().search is None


@pytest.mark.parametrize("known", [None, "b1b8"])
def test_an_endgame_position_is_looked_at_itself_only_while_its_best_move_is_unknown(client, engines, monkeypatch, known):
    drill = DRILLS["endgame"]
    _deck(monkeypatch, drill)
    with monkeypatch.context() as patched:
        patched.setattr(puzzle_flow, "search_ahead", lambda *args, **options: None)
        drill.deal(client)
    prog = puzzle_session.get_current()
    prog.puzzle["best_uci"] = known
    puzzle_flow.search_ahead(prog, puzzle_endgame.places, free=lambda: True)
    assert _over() and ((ROOK, config.DEFAULT_DEPTH, 1) in _searches(engines)) == (known is None)


def test_the_first_place_of_a_line_is_looked_at_before_the_second_one(client, engines, monkeypatch):
    drill = DRILLS["tactic"]
    _deck(monkeypatch, drill)
    drill.deal(client)
    assert _over()
    second = _after(FORK["fen"], *FORK["line"][:2])
    asked = [fen for fen, *_ in engines.ahead]
    assert asked[0] == FORK["fen"] and asked.index(second) >= len(drill.moves) - 1


def test_the_next_moves_of_an_endgame_are_looked_at_after_each_reply(client, engines, monkeypatch):
    drill = DRILLS["endgame"]
    _deck(monkeypatch, drill)
    card_id = drill.deal(client)
    for step in range(2, puzzle_endgame.MOVE_LIMIT + 1):
        assert _over()
        position = puzzle_session.get_current().puzzle["board"]
        answer = drill.play(client, card_id, next(iter(position.legal_moves)).uci()).json()
        assert answer.get("move_index") == step, answer
        assert engines.requested == []


@_drills("your-games", "no-tactic", "tactic", "safety", "endgame")
def test_the_page_is_told_nothing_of_the_looks(client, engines, monkeypatch, drill):
    _deck(monkeypatch, drill)
    clean, seen = _state(), []
    for ahead in (False, True):
        monkeypatch.setattr(puzzle_flow, "search_ahead", SEARCH_AHEAD if ahead else lambda *args, **options: None)
        puzzle_rating.save_state(copy.deepcopy(clean))
        card = client.get("/api/puzzle/next", params={"source": drill.source})
        assert card.status_code == 200 and _over() and bool(engines.asked()) == ahead
        seen.append([card.content, *(client.get(f"/api/puzzle/{name}").content for name in ("current", "state"))])
    assert seen[0] == seen[1]


@pytest.mark.parametrize("change", [{"expected": "safe"}, {"line": None}, {"held": True}])
def test_a_safety_card_without_a_question_for_the_reply_is_not_looked_at(client, engines, monkeypatch, change):
    _deck(monkeypatch, DRILLS["safety"])
    next_card = puzzle_safety.next_card
    monkeypatch.setattr(puzzle_safety, "next_card", lambda *args: {**next_card(*args), **change})
    _deal(client, "safety")
    assert _over() and engines.asked() == []


def _tables(monkeypatch, drill, classes, during=lambda fen: None):
    # A stand-in for the tablebase server. Like the real one it says how a position ends for the side to move, and with it
    # how the position after each move ends for the other side.
    after, asked = {_after(drill.fen, uci): category for uci, category in classes.items()}, []

    def get(url, params, **options):
        fen = params["fen"]
        asked.append(fen)
        during(fen)
        moves = classes.items() if fen == drill.fen else ()
        named = [{"uci": uci, "category": category} for uci, category in moves]
        return Mock(json=lambda: {"category": after.get(fen, "unknown"), "moves": named})

    monkeypatch.setattr(config, "TABLEBASE_ENABLED", True)
    monkeypatch.setattr(tablebase, "_cache", {})
    monkeypatch.setattr(tablebase, "_client", lambda: Mock(get=get))
    _deck(monkeypatch, drill)
    return asked


def test_one_question_to_the_tablebase_while_the_user_thinks_answers_for_every_move(client, engines, monkeypatch):
    drill, clean = DRILLS["endgame-promotions"], _state()
    classes = dict(zip(drill.moves, ("loss", "draw", "win", "blessed-loss", "unknown", "cursed-win"), strict=True))
    for uci, category in classes.items():
        seen = []
        for ahead in (False, True):
            monkeypatch.setattr(puzzle_flow, "search_ahead", SEARCH_AHEAD if ahead else lambda *args, **options: None)
            asked = _tables(monkeypatch, drill, classes)
            puzzle_rating.save_state(copy.deepcopy(clean))
            card_id = drill.deal(client)
            assert _over() and asked == [drill.fen] * ahead
            seen.append((drill.play(client, card_id, uci).json(), _state()))
            assert asked[:1] == [drill.fen] and asked.count(drill.fen) == 1 and _after(drill.fen, uci) not in asked
            puzzle_session.clear_current()
            assert _over()
        assert seen[0] == seen[1], uci
        exact = {"loss": "win", "win": "loss", "unknown": None}.get(category, "draw")
        assert exact in (None, seen[0][0]["class_after"]), uci


def test_the_tablebase_is_asked_again_after_each_reply(client, engines, monkeypatch):
    drill = DRILLS["endgame-promotions"]
    asked = _tables(monkeypatch, drill, {"b6c6": "loss"})
    card_id = drill.deal(client)
    assert _over()
    assert drill.play(client, card_id, "b6c6").json()["move_index"] == 2 and _over()
    assert asked == [drill.fen, puzzle_session.get_current().puzzle["board"].fen()]


@pytest.mark.parametrize("answered", [True, False])
def test_a_move_waits_for_the_answer_that_is_on_its_way_and_the_engine_does_not(client, engines, monkeypatch, answered):
    drill, arrives, asking = DRILLS["endgame-promotions"], threading.Event(), defaultdict(Watched)

    def during(fen):
        arrives.wait(2 * PATIENCE)
        if not answered:
            raise httpx.ReadTimeout("no answer")

    asked = _tables(monkeypatch, drill, {"b6c6": "win"}, during)
    monkeypatch.setattr(tablebase, "_asking", asking)
    card_id = drill.deal(client)
    until(lambda: asked == [drill.fen] and set(drill.searches()) <= set(_searches(engines)))
    assert _threads() and all(thread.daemon for thread in _threads())  # the app can quit as well
    move = in_background(lambda: drill.play(client, card_id, "b6c6"))
    until(lambda: asking[drill.fen].refused)
    arrives.set()
    # Without an answer the engine judges, as ever. In both cases nobody asks a second time.
    assert (move.result(PATIENCE).json()["class_after"] == "loss") == answered
    assert asked[:1] == [drill.fen] and asked.count(drill.fen) == 1 and _after(drill.fen, "b6c6") not in asked


def test_a_position_that_is_too_large_for_the_tablebase_is_not_asked_for(client, engines, monkeypatch):
    drill = DRILLS["endgame"]
    asked = _tables(monkeypatch, drill, {})
    drill.deal(client)
    assert _over() and asked == []
