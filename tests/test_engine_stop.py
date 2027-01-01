"""A search that nobody waits for any more: `engine.analyse(stop=...)` leaves it as soon as `stop` is set, and the two
routes behind the board's arrows set it when their client has gone. The engines are stand-ins without a process, the
server is a real one on a free port (a TestClient cannot leave), and the positions are made up."""
from __future__ import annotations

import asyncio
import http.client
import json
import logging
import os
import threading
import time
from queue import Queue
from unittest.mock import AsyncMock, Mock

import chess
import chess.engine
import pytest
import uvicorn
from fastapi import Request

from server import config
from server.core import engine, lines
from server.insights import critical
from server.web import app as app_module
from server.web import routes_board
from test_engine_sweep import DEPTH, ELSEWHERE, PATIENCE, Crew, StandIn, assert_full_pool, fresh_pool, in_background

FEN = "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3"
TRADE = "6k1/8/p7/Pn6/8/N7/4B3/6K1 w - - 0 1"  # Nxb5 axb5 leaves a trade that has to be settled


class Search:
    """A running search as `SimpleEngine.analysis` gives it: one early line, then the answer. The answer does not come
    while the position is in `crew.endless`, and asking for it then would block."""

    def __init__(self, stand_in, fen, infos):
        self.stand_in, self.crew, self.fen, self.infos = stand_in, stand_in.crew, fen, infos
        self.multipv = [{"score": chess.engine.PovScore(chess.engine.Cp(0), chess.WHITE), "pv": []}]
        self.coming = ["an early line", None]

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if not self.stand_in.alive:
            raise chess.engine.EngineTerminatedError("engine event loop dead")
        if self.coming:
            self.crew.left.put(self.fen)

    def would_block(self):
        self.crew.during_search(self.stand_in, self.fen)
        return self.coming == [None] and self.fen in self.crew.endless

    def next(self):
        assert self.coming != [None] or self.fen not in self.crew.endless, "it would wait for the engine"
        info = self.coming.pop(0)
        if info is None:
            self.multipv = self.infos
        return info


class Thinker(StandIn):
    def configure(self, options):
        self.crew.configured.append(options)

    def analyse(self, board, limit, *, multipv=None, options=None, game=None):
        self.crew.limits.append((limit.time, options))
        found = super().analyse(board, limit, multipv=multipv, game=game)
        others = sorted({*board.legal_moves} - {found[0]["pv"][0]}, key=str)[: multipv - 1]
        return found + [
            {"score": chess.engine.PovScore(chess.engine.Cp(-700 - i), board.turn), "pv": [move]} for i, move in enumerate(others)
        ]

    def analysis(self, board, limit, **options):
        return Search(self, board.fen(), self.analyse(board, limit, **options))


@pytest.fixture
def engines(monkeypatch):
    crew = Crew()
    crew.endless, crew.left, crew.searching = set(), Queue(), Queue()
    crew.configured, crew.limits = [], []
    crew.before_search = lambda stand_in, fen: crew.searching.put(fen)
    crew.during_search = lambda stand_in, fen: None

    def popen_uci(path):
        crew.append(Thinker(crew))
        return crew[-1]

    monkeypatch.setattr(chess.engine.SimpleEngine, "popen_uci", popen_uci)
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", 1)
    fresh_pool(monkeypatch)
    yield crew
    crew.endless.clear()


@pytest.fixture
def right_answer(engines, monkeypatch):
    # What `engine.analyse` gives without `stop`, from engines that are gone afterwards.
    def ask(fen, **options):
        with monkeypatch.context() as patch:
            patch.setattr(engine, "_POOL", engine._EnginePool())
            result = engine.analyse(fen, depth=DEPTH, **options)
        engines.clear()
        engines.searching.queue.clear()
        return result

    return ask


def stored():
    try:
        with open(engine.store_path(), encoding="utf-8") as fh:
            return fh.read()
    except FileNotFoundError:
        return None


def test_a_stopped_search_is_left_without_a_trace_and_its_engine_goes_on(engines, right_answer):
    expected, stop = right_answer(FEN, multipv=3), threading.Event()
    engines.endless.add(FEN)
    search = in_background(lambda: engine.analyse(FEN, depth=DEPTH, multipv=3, persist=True, stop=stop))
    assert engines.searching.get(timeout=PATIENCE) == FEN
    stop.set()
    with pytest.raises(engine.SearchStopped):
        search.result(PATIENCE)
    assert list(engines.left.queue) == [FEN]
    assert engine._POOL._cache == {} and stored() is None
    assert_full_pool(engines, 1)

    engines.endless.clear()
    assert engine.analyse(FEN, depth=DEPTH, multipv=3) == expected
    assert len(engines) == 1 and engines.asked() == [FEN, FEN]


@pytest.mark.parametrize("persist", [False, True])
@pytest.mark.parametrize("multipv", [1, 3])
def test_a_search_that_is_not_stopped_gives_the_same_as_without_stop(engines, monkeypatch, multipv, persist):
    def ask(**options):
        fresh_pool(monkeypatch)
        result = engine.analyse(FEN, depth=DEPTH, multipv=multipv, persist=persist, **options)
        kept = engine._POOL._cache, stored()
        if persist:
            os.remove(engine.store_path())
        return result, kept

    before = ask()
    assert len(before[0].lines) == multipv and (before[1][1] is not None) == persist
    assert ask(stop=threading.Event()) == before
    assert engines.left.empty() and engines[0].searches == engines[1].searches


def test_the_limits_of_a_search_stay_the_same_and_the_engine_gets_its_threads_back(engines):
    stop = threading.Event()
    engine.analyse(FEN, depth=DEPTH, seconds=3.0, threads=1, stop=stop)
    engines.endless.add(ELSEWHERE)
    engines.during_search = lambda stand_in, fen: stop.set()
    with pytest.raises(engine.SearchStopped):
        engine.analyse(ELSEWHERE, depth=DEPTH, seconds=3.0, threads=1, stop=stop)
    assert engines.limits == [(3.0, {"Threads": 1})] * 2
    assert engines.configured[1:] == [{"Threads": config.ENGINE_THREADS}] * 2


def test_a_request_that_waits_for_an_engine_gives_up_and_takes_none(engines, right_answer, monkeypatch):
    expected = right_answer(FEN)
    monkeypatch.setattr(engine, "_TAKE_POLL_SECONDS", 10 * PATIENCE)  # the wait of a request that nobody can stop
    engines.endless.add(FEN)
    first = in_background(lambda: engine.analyse(FEN, depth=DEPTH, stop=threading.Event()))
    assert engines.searching.get(timeout=PATIENCE) == FEN
    pool, waits, stop = engine._POOL._pool, threading.Event(), threading.Event()
    get = pool.get

    def tell_and_get(**options):
        waits.set()
        return get(**options)

    monkeypatch.setattr(pool, "get", tell_and_get)
    waiting = in_background(lambda: engine.analyse(ELSEWHERE, depth=DEPTH, stop=stop))
    assert waits.wait(PATIENCE)
    stop.set()
    with pytest.raises(engine.SearchStopped):
        waiting.result(PATIENCE)
    engines.endless.clear()
    assert first.result(PATIENCE) == expected
    assert engines.asked() == [FEN]
    assert_full_pool(engines, 1)


def test_a_request_without_stop_waits_for_an_engine_as_before(engines, monkeypatch):
    engine._POOL._ensure_started()
    pool = engine._POOL._pool
    monkeypatch.setattr(pool, "get", Mock(wraps=pool.get))
    engine.analyse(FEN, depth=DEPTH)
    pool.get.assert_called_once_with(timeout=engine._TAKE_POLL_SECONDS)


def test_nothing_is_searched_for_a_request_that_was_left_before(engines):
    stop = threading.Event()
    stop.set()
    with pytest.raises(engine.SearchStopped):
        engine.analyse(FEN, depth=DEPTH, stop=stop)
    assert engines.asked() == []


@pytest.mark.parametrize("on_disk", [False, True])
def test_a_known_answer_needs_no_engine_and_is_given_even_to_a_left_request(engines, monkeypatch, on_disk):
    known = engine.analyse(FEN, depth=DEPTH, persist=on_disk)
    if on_disk:
        fresh_pool(monkeypatch)
        engine._POOL._ensure_started()
    engine._POOL._pool.get_nowait()
    stop = threading.Event()
    stop.set()
    assert in_background(lambda: engine.analyse(FEN, depth=DEPTH, stop=stop)).result(PATIENCE) == known
    assert engines.asked() == [FEN]


@pytest.mark.parametrize("moment", ["before_search", "during_search"])
def test_an_engine_that_dies_in_a_stoppable_search_is_replaced_and_the_next_one_is_asked(engines, right_answer, moment):
    expected = right_answer(FEN)
    setattr(engines, moment, lambda stand_in, fen: stand_in is engines[0] and stand_in.die())
    assert engine.analyse(FEN, depth=DEPTH, stop=threading.Event()) == expected
    assert len(engines) == 2
    assert_full_pool(engines, 1)


def test_an_engine_that_dies_as_its_search_is_stopped_is_replaced_and_nobody_is_asked_again(engines):
    stop = threading.Event()

    def die(stand_in, fen):
        stop.set()
        stand_in.die()

    engines.during_search = die
    with pytest.raises(engine.SearchStopped):
        engine.analyse(FEN, depth=DEPTH, stop=stop)
    assert [len(stand_in.searches) for stand_in in engines] == [1, 0]
    assert_full_pool(engines, 1)


@pytest.mark.parametrize("stop", [None, threading.Event()], ids=["without stop", "with stop"])
def test_every_search_of_a_line_gets_stop_but_only_if_there_is_one(engines, monkeypatch, stop):
    analyse, asked = engine.analyse, []

    def as_other_programs_replace_it(fen, *, depth, multipv, persist, **more):
        asked.append(more)
        return analyse(fen, depth=depth, multipv=multipv, persist=persist)

    monkeypatch.setattr(engine, "analyse", as_other_programs_replace_it)
    options = {} if stop is None else {"stop": stop}
    lines.engine_line(TRADE, move="a3b5", settle_material=True, **options)
    assert len(asked) >= 3 and all(more == options for more in asked)


@pytest.fixture
def ask(engines, monkeypatch, caplog):
    """Sends a request to the board behind a real server and gives back its connection. The server logs no error."""
    monkeypatch.setattr(logging.getLogger("uvicorn"), "propagate", True)  # a test before this one may have turned it off
    server = uvicorn.Server(uvicorn.Config(app_module.create_app(), host="127.0.0.1", port=0, log_config=None))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    end = time.monotonic() + PATIENCE
    while not server.started and time.monotonic() < end:
        time.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]

    def send(path, fen):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=PATIENCE)
        connection.request("POST", path, json.dumps({"fen": fen, "depth": DEPTH, "multipv": 2}), {"Content-Type": "application/json"})
        return connection

    yield send
    engines.endless.clear()
    server.should_exit = True
    thread.join(PATIENCE)
    assert [record for record in caplog.get_records("call") + caplog.records if record.levelno >= logging.WARNING] == []


ROUTES = pytest.mark.parametrize(
    ("path", "searched"), [("/api/best-moves", FEN), ("/api/threats", critical.null_move_fen(FEN))], ids=["best moves", "threats"],
)


@ROUTES
@pytest.mark.parametrize("local", [True, False], ids=["this computer", "another device"])
def test_a_client_that_leaves_stops_its_search(engines, ask, monkeypatch, path, searched, local):
    monkeypatch.setattr(app_module, "is_local_client", lambda request: local)  # the answers for other devices are compressed
    engines.endless.add(searched)
    connection = ask(path, FEN)
    assert engines.searching.get(timeout=PATIENCE) == searched
    connection.close()
    assert engines.left.get(timeout=PATIENCE) == searched
    engines.endless.clear()
    assert ask(path, FEN).getresponse().status == 200
    assert_full_pool(engines, 1)


@ROUTES
def test_a_client_that_stays_gets_the_answer_while_another_one_leaves(engines, ask, monkeypatch, path, searched):
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", 2)
    engines.endless.update([searched, ELSEWHERE])
    connection = ask(path, FEN)
    assert engines.searching.get(timeout=PATIENCE) == searched
    leaving = ask("/api/best-moves", ELSEWHERE)
    assert engines.searching.get(timeout=PATIENCE) == ELSEWHERE
    leaving.close()
    assert engines.left.get(timeout=PATIENCE) == ELSEWHERE
    engines.endless.clear()
    answer = connection.getresponse()
    expected = lines.engine_line(searched, depth=DEPTH, multipv=2)
    assert answer.status == 200 and json.loads(answer.read()) == {
        "side_to_move": expected["side_to_move"], "depth": DEPTH, "moves": [
            {"uci": line["line_uci"][0], "san": line["line_san"][0], "win_percent": line["win_percent"], "eval": line["eval"]}
            for line in expected["lines"]
        ],
    }
    assert len(expected["lines"]) == 2 and engines.left.empty()


def test_the_watch_over_a_client_ends_with_its_search(engines):
    async def tasks_after_the_answer():
        client_that_stays = Request({"type": "http"}, AsyncMock(side_effect=asyncio.Event().wait))
        await routes_board.best_moves(routes_board.BestMovesBody(fen=FEN, depth=DEPTH), client_that_stays)
        await asyncio.sleep(0)
        return len(asyncio.all_tasks())

    assert asyncio.run(tasks_after_the_answer()) == 1
