"""From your games: the engine searches the position of a card while the user looks at it, so that the check of a move
has less to wait for. The engines are stand-ins without a process, and the positions are made up."""
from __future__ import annotations

import copy
import threading
from queue import Empty
from unittest.mock import Mock

import chess
import chess.engine
import pytest

from server import config
from server.core import engine, lines, puzzle_flow, puzzle_rating, puzzle_session
from server.web import jobs
from test_deck_flow import (
    AFTER_F3, INSIDE, START, _history, _mistake, _move, _next, _next_in, _opened, _practiced, _record, _verdict, board, set_engine,
)
from test_engine_stop import PATIENCE, assert_full_pool, engines, in_background, stored
from test_engine_sweep import fresh_pool

ENGINE_LINE, SEARCH_AHEAD = lines.engine_line, puzzle_flow.search_ahead
RIGHT, WRONG = "d2d4", "b1c3"  # as the stand-ins judge them in the starting position


def _after(fen, *moves):
    position = chess.Board(fen)
    for uci in moves:
        position.push_uci(uci)
    return position.fen()


def _searches(engines):
    return sorted(search[:3] for stand_in in engines for search in stand_in.searches)


def _search():
    return puzzle_session.get_current().search


def _over(search):
    search.join(PATIENCE)
    return not search.is_alive()


@pytest.fixture
def client(board, engines, monkeypatch):
    monkeypatch.setattr(lines, "engine_line", ENGINE_LINE)
    monkeypatch.setattr(puzzle_flow, "search_ahead", SEARCH_AHEAD)
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", 2)
    monkeypatch.setattr(config, "PUZZLE_MISTAKE_INTERLEAVE", False)
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]))
    yield board[0]
    running = [thread for thread in threading.enumerate() if thread.name == "chess-ahead"]
    puzzle_session.clear_current()
    assert all(_over(search) for search in running)


@pytest.mark.parametrize("serve", [
    pytest.param(_next, id="own-deck"),
    pytest.param(lambda client: client.get("/api/puzzle/next"), id="inside-tactics"),
    pytest.param(_next_in, id="opening-branch"),
])
def test_the_position_is_searched_while_the_user_looks_at_the_card(client, engines, monkeypatch, serve):
    monkeypatch.setattr(config, "PUZZLE_MISTAKE_INTERLEAVE", True)
    monkeypatch.setattr(config, "PUZZLE_MISTAKE_INTERLEAVE_PROB", 1.0)
    engines.endless.add(START)
    _history(monkeypatch, _opened("g1", INSIDE, "a2a3"))
    assert serve(client).json()["source"] == "your_games"
    assert engines.searching.get(timeout=PATIENCE) == START
    assert _search().daemon  # the app can quit while it runs


@pytest.mark.parametrize("uci", [RIGHT, WRONG])
def test_a_check_after_the_search_makes_the_same_searches_and_gives_the_same_answer(client, engines, monkeypatch, uci):
    clean, seen = puzzle_rating.load_state(), []
    for ahead in (False, True):
        monkeypatch.setattr(puzzle_flow, "search_ahead", SEARCH_AHEAD if ahead else lambda prog: None)
        engines.clear()
        fresh_pool(monkeypatch)
        puzzle_rating.save_state(copy.deepcopy(clean))
        card = _next(client).json()
        if ahead:
            assert _over(_search()) and _searches(engines) == [(START, config.DEFAULT_DEPTH, 1)]
        answer = _move(client, card["id"], uci)
        assert _searches(engines) == sorted((fen, config.DEFAULT_DEPTH, 1) for fen in (START, _after(START, uci)))
        seen.append((card, answer.status_code, answer.json(), puzzle_rating.load_state()["accepts"]))
    assert seen[0] == seen[1] and seen[0][2]["correct"] is (uci == RIGHT)
    assert stored() is None


@pytest.mark.parametrize("size", [1, 2])
def test_a_move_during_the_search_waits_for_it_and_starts_no_second_one(client, engines, monkeypatch, size):
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", size)
    engines.endless.add(START)
    card_id = _next(client).json()["id"]
    assert engines.searching.get(timeout=PATIENCE) == START
    waits, join = threading.Event(), _search().join
    monkeypatch.setattr(_search(), "join", lambda: (waits.set(), join())[1])
    answer = in_background(lambda: _move(client, card_id, RIGHT).json())
    assert waits.wait(PATIENCE)
    engines.endless.clear()
    assert answer.result(PATIENCE)["is_complete"]
    assert sorted(engines.asked()) == sorted([START, _after(START, RIGHT)])
    assert_full_pool(engines, size)


def test_a_try_with_a_stored_verdict_waits_for_nothing_and_the_search_goes_on(client, engines):
    engines.endless.add(START)
    _verdict(WRONG, "e7e5", "e5", fen=START)
    card_id = _next(client).json()["id"]
    assert engines.searching.get(timeout=PATIENCE) == START
    assert in_background(lambda: _move(client, card_id, WRONG).json()).result(PATIENCE)["win_swing"] == 40.0
    assert _search().is_alive() and engines.left.empty()


@pytest.mark.parametrize("way", ["next-card", "another-exercise", "no-card", "better-move", "stored-right-move", "solution"])
def test_the_search_stops_when_the_card_is_left_or_finished(client, engines, monkeypatch, capsys, way):
    engines.endless.add(START)
    _verdict(RIGHT, drop=0.0, fen=START)
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3", drop=40.0)]), _record("g2", [_mistake(3, "h2h4", fen=AFTER_F3)]))
    card_id, search = _next(client).json()["id"], _search()
    assert engines.searching.get(timeout=PATIENCE) == START
    if way == "next-card":
        assert _next(client).json()["id"] != card_id
    elif way == "another-exercise":
        assert "source" not in client.get("/api/puzzle/next").json()
    elif way == "no-card":
        puzzle_session.clear_current()
    elif way == "solution":
        assert client.post("/api/puzzle/giveup", json={"id": card_id}).status_code == 200
    else:
        assert _move(client, card_id, "e2e4" if way == "better-move" else RIGHT).json()["is_complete"]
    assert engines.left.get(timeout=PATIENCE) == START
    assert _over(search) and capsys.readouterr().err == ""


@pytest.mark.parametrize("size", [1, 2])
def test_the_next_search_waits_until_the_one_before_has_left_its_engine(client, engines, monkeypatch, size):
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", size)
    engines.endless.update([START, AFTER_F3])
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]), _record("g2", [_mistake(3, "h2h4", fen=AFTER_F3)]))
    busy, done = threading.Event(), threading.Event()
    engines.during_search = lambda stand_in, fen: (busy.set(), done.wait(PATIENCE))
    first = _next(client).json()["solve_fen"]
    assert engines.searching.get(timeout=PATIENCE) == first and busy.wait(PATIENCE)
    second = _next(client).json()["solve_fen"]
    with pytest.raises(Empty):
        engines.searching.get(timeout=0.2)
    assert second != first and _search().is_alive()
    done.set()
    assert engines.searching.get(timeout=PATIENCE) == second


def test_quick_skips_leave_one_search_for_the_card_on_the_board(client, engines, monkeypatch):
    fens = [_after(START, uci, "a7a6") for uci in ("a2a3", "a2a4", "b2b3", "b2b4", "c2c3", "c2c4")]
    engines.endless.update(fens)
    _history(monkeypatch, *(_record(f"g{n}", [_mistake(3, "h2h3", fen=fen)]) for n, fen in enumerate(fens)))
    served, started = [_next(client).json()["solve_fen"] for _ in fens], []
    assert sorted(served) == sorted(fens)
    while served[-1] not in started:
        started.append(engines.searching.get(timeout=PATIENCE))
    assert list(engines.left.queue) == started[:-1]
    assert _search().is_alive()


@pytest.mark.parametrize("why", ["missing", "analysis", "all-busy"])
def test_nothing_is_searched_ahead_while_no_engine_is_free(client, engines, monkeypatch, why):
    engine._POOL._ensure_started()
    pool, busy = engine._POOL._pool, []
    if why == "all-busy":
        busy = [pool.get_nowait() for _ in range(2)]
    else:
        set_engine(monkeypatch, why)
    card_id, search = _next(client).json()["id"], _search()
    assert _over(search) if busy else search is None
    for stand_in in busy:
        pool.put(stand_in)
    assert engines.asked() == []
    set_engine(monkeypatch, "free")
    assert _move(client, card_id, RIGHT).json()["is_complete"]


@pytest.mark.parametrize("analysis", ["ready", "error"])
def test_a_game_analysis_that_is_over_holds_nothing_up(client, engines, monkeypatch, analysis):
    monkeypatch.setattr(jobs, "status", lambda: {"status": analysis})
    card_id = _next(client).json()["id"]
    assert _over(_search()) and engines.asked() == [START]
    assert _move(client, card_id, RIGHT).json()["is_complete"]


@pytest.mark.parametrize("failure", [OSError, RuntimeError, chess.engine.EngineError, AssertionError])
def test_an_error_in_the_search_leaves_the_card_and_its_check_as_they_were(client, engines, monkeypatch, capsys, failure):
    with monkeypatch.context() as patch:
        patch.setattr(engine, "analyse", Mock(side_effect=failure))
        card_id = _next(client).json()["id"]
        assert _over(_search()) and engine.analyse.call_count == 1
    assert capsys.readouterr().err == f"[chess-engine] could not search ahead: {failure()!r}\n"
    assert _move(client, card_id, RIGHT).json()["is_complete"]
    assert [(attempt["ok"], attempt["played"]) for attempt in _practiced(card_id)] == [(True, RIGHT)]


def test_an_engine_that_dies_in_the_search_is_replaced_before_the_check(client, engines):
    engines.before_search = lambda stand_in, fen: stand_in is engines[0] and stand_in.die()
    card_id = _next(client).json()["id"]
    assert _over(_search())
    assert_full_pool(engines, 2)
    assert _move(client, card_id, RIGHT).json()["is_complete"]
    assert sorted(engines.asked()) == sorted([START, _after(START, RIGHT)])


def test_a_computer_without_room_for_a_thread_still_gives_and_checks_the_card(client, engines, monkeypatch, capsys):
    start = threading.Thread.start

    def refuse(thread):
        if thread.name == "chess-ahead":
            raise RuntimeError("can't start new thread")
        start(thread)

    monkeypatch.setattr(threading.Thread, "start", refuse)
    card_id = _next(client).json()["id"]
    assert _search() is None and engines.asked() == []
    assert capsys.readouterr().err == "[chess-engine] could not search ahead: RuntimeError(\"can't start new thread\")\n"
    assert _move(client, card_id, RIGHT).json()["is_complete"]
