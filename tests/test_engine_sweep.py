"""One game analysed by several engines at once: `engine.sweep` cuts the positions into blocks of neighbours, one
per engine, and leaves the answers in the pool's cache, where the one-by-one loop of `analyze_game` finds them.
The engines are stand-ins without a process whose answer depends only on the position; the games are made up."""
from __future__ import annotations

import io
import itertools
import threading
import zlib
from concurrent.futures import Future, wait
from unittest.mock import Mock

import chess
import chess.engine
import chess.pgn
import pytest

from server import config
from server.core import engine, game_analysis

DEPTH = 7
PATIENCE = 20  # seconds until a wait that should be short counts as a hang


def made_up_game(plies: int, seed: int = 3) -> str:
    board = chess.Board()
    for i in range(plies):
        moves = sorted(board.legal_moves, key=lambda move: move.uci())
        board.push(moves[(seed * 7 + i * 13) % len(moves)])
    game = chess.pgn.Game.from_board(board)
    game.headers.update({"White": "ClockRook", "Black": "FileKnight", "TimeControl": "600"})
    return str(game)


GAME = made_up_game(40)
MATE = "1. f3 e5 2. g4 Qh4# 0-1"
STALEMATE = '[SetUp "1"]\n[FEN "k7/8/8/1K6/8/8/8/2Q5 w - - 0 1"]\n\n1. Kb6 Kb8 2. Qc3 Ka8 3. Qc7 1/2-1/2'
BACK_AND_FORTH = "1. Nf3 Nf6 2. Ng1 Ng8 3. Nf3 Nf6 4. Ng1 Ng8 1/2-1/2"
ELSEWHERE = "4k3/8/8/8/8/8/4P3/4K3 w - - 0 1"
ENDING = (
    '[SetUp "1"]\n[FEN "4k3/2p2p2/8/8/3p4/4P3/P1P2P2/4K3 w - - 0 1"]\n\n'
    "1. Kd2 Ke7 2. exd4 Kd6 3. c4 c5 4. dxc5+ Kxc5 *"
)


def answer(board):
    number = zlib.crc32(board.fen().encode())
    moves = sorted(board.legal_moves, key=lambda move: move.uci())
    score = chess.engine.Cp(number % 1200 - 600) if number % 9 else chess.engine.Mate(number % 5 - 7)
    return score, moves[number % len(moves)]


class StandIn:
    def __init__(self, crew):
        self.crew = crew
        self.id = {"name": "Stand-in 1"}
        self.alive = True
        self.searches: list[tuple] = []

    def configure(self, options):
        pass

    def analyse(self, board, limit, *, multipv=None, game=None):
        if not self.alive:
            raise chess.engine.EngineTerminatedError("engine process dead")
        self.crew.before_search(self, board.fen())
        self.searches.append((board.fen(), limit.depth, multipv, game))
        score, move = answer(board)
        return [{"score": chess.engine.PovScore(score, board.turn), "pv": [move]}]

    def die(self):
        self.alive = False
        raise chess.engine.EngineTerminatedError("engine process died unexpectedly (exit code: -9)")

    def quit(self):
        if not self.alive:
            raise chess.engine.EngineTerminatedError("engine event loop dead")
        self.alive = False


class Crew(list):
    """Every stand-in that was started, in order."""

    can_start = True

    def before_search(self, stand_in, fen):
        pass

    def alive(self):
        return [stand_in for stand_in in self if stand_in.alive]

    def asked(self):
        return [fen for stand_in in self for fen, *_ in stand_in.searches]


@pytest.fixture
def engines(monkeypatch):
    crew = Crew()

    def popen_uci(path):
        if not crew.can_start:
            raise FileNotFoundError("no such file")
        stand_in = StandIn(crew)
        crew.append(stand_in)
        return stand_in

    monkeypatch.setattr(chess.engine.SimpleEngine, "popen_uci", popen_uci)
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", 8)
    monkeypatch.setattr(config, "ENGINE_THREADS", 1)
    monkeypatch.setattr(config, "PLAYER_ELO", None)
    fresh_pool(monkeypatch)
    return crew


@pytest.fixture
def loop_review(engines, monkeypatch):
    # The review of the one-by-one loop, made by engines that are gone afterwards.
    def review(pgn):
        session = analyse(pgn)
        engines.clear()
        fresh_pool(monkeypatch)
        return session

    return review


def fresh_pool(monkeypatch):
    monkeypatch.setattr(engine, "_POOL", engine._EnginePool())


def analyse(pgn, **options):
    return game_analysis.analyze_game(pgn, player="white", depth=DEPTH, **options)


def fens_of(session):
    return [node["fen"] for node in session.timeline]


def in_background(work) -> Future:
    done: Future = Future()

    def run():
        try:
            done.set_result(work())
        except BaseException as exc:
            done.set_exception(exc)

    threading.Thread(target=run, daemon=True).start()
    return done


def assert_full_pool(engines, size=8):
    assert len(engines.alive()) == engine._POOL._pool.qsize() == size
    assert set(engine._POOL._pool.queue) == set(engines.alive())


@pytest.mark.parametrize("count", [2, 3, 8])
def test_several_engines_give_the_review_of_the_loop_twice_in_a_row(engines, loop_review, monkeypatch, count):
    expected = loop_review(GAME)
    assert expected.mistakes and len(expected.timeline) == 41
    for _ in range(2):
        fresh_pool(monkeypatch)
        assert analyse(GAME, engines=count) == expected


@pytest.mark.parametrize(("count", "sizes"), [(2, [20, 21]), (3, [13, 14, 14]), (8, [5] * 7 + [6]), (9, [5] * 7 + [6])])
def test_each_engine_gets_one_block_of_neighbours_in_order_and_one_game(engines, loop_review, count, sizes):
    fens = fens_of(loop_review(GAME))
    analyse(GAME, engines=count)
    blocks = [stand_in.searches for stand_in in engines if stand_in.searches]
    blocks.sort(key=lambda block: fens.index(block[0][0]))
    assert [fen for block in blocks for fen, *_ in block] == fens
    assert sorted(len(block) for block in blocks) == sizes
    assert {(depth, multipv) for block in blocks for _, depth, multipv, _ in block} == {(DEPTH, 1)}
    games = [{game for *_, game in block} for block in blocks]
    assert all(len(block_games) == 1 for block_games in games) and len(set.union(*games)) == len(blocks)
    assert None not in set.union(*games)


@pytest.mark.parametrize("options", [{}, {"engines": 1}])
def test_one_engine_is_asked_as_before(engines, monkeypatch, options):
    asked = []
    engines.before_search = lambda stand_in, fen: asked.append((engines.index(stand_in), fen))
    monkeypatch.setattr(engine, "sweep", Mock(side_effect=AssertionError))
    session = analyse(GAME, **options)
    assert [fen for _, fen in asked] == fens_of(session)
    turns = [number for number, _ in asked]
    assert sorted(turns[:8]) == list(range(8)) and turns[8:] == turns[:-8]  # the engines of the pool in turn
    assert {search[1:] for stand_in in engines for search in stand_in.searches} == {(DEPTH, 1, None)}


def depths_asked(engines):
    return {fen: {depth for stand_in in engines for asked, depth, *_ in stand_in.searches if asked == fen} for fen in engines.asked()}


@pytest.mark.parametrize("count", [1, 3, 8])
def test_positions_with_at_most_seven_men_are_searched_deeper(engines, count):
    session = analyse(ENDING, engines=count)
    men = [chess.popcount(chess.Board(fen).occupied) for fen in fens_of(session)]
    assert men == [9, 9, 9, 8, 8, 8, 8, 7, 6]
    expected = {fen: {DEPTH if left > 7 else 20} for fen, left in zip(fens_of(session), men)}
    assert depths_asked(engines) == expected
    assert sorted(engines.asked()) == sorted(fens_of(session))  # each one once


def test_a_review_that_is_deeper_anyway_keeps_its_depth_in_an_ending(engines):
    game_analysis.analyze_game(ENDING, player="white", depth=21, engines=3)
    assert set().union(*depths_asked(engines).values()) == {21}


def test_the_blocks_run_at_the_same_time(engines):
    together = threading.Barrier(8, timeout=PATIENCE)
    engines.before_search = lambda stand_in, fen: together.wait()
    assert len(analyse(made_up_game(39), engines=8).timeline) == 40
    assert [len(stand_in.searches) for stand_in in engines] == [5] * 8


def test_progress_is_still_reported_position_by_position(engines):
    reports = []
    analyse(MATE, engines=8, on_progress=lambda done, total: reports.append((done, total)))
    assert reports == [(1, 5), (2, 5), (3, 5), (4, 5), (5, 5)]


@pytest.mark.parametrize(("alive", "error"), [
    (False, chess.engine.EngineTerminatedError("engine process died unexpectedly (exit code: -9)")),
    (True, chess.engine.EngineError("unexpected engine output")),
])
def test_a_broken_engine_is_replaced_and_the_loop_asks_the_rest_of_its_block(engines, loop_review, capsys, alive, error):
    expected = loop_review(GAME)
    fens = fens_of(expected)

    def break_once(stand_in, fen):
        if fen == fens[23] and len(engines) == 8:
            stand_in.alive = alive
            raise error

    engines.before_search = break_once
    assert analyse(GAME, engines=3) == expected
    assert_full_pool(engines)
    by_the_loop = [fen for stand_in in engines for fen, *_, game in stand_in.searches if game is None]
    assert len(engines) == 9 and sorted(by_the_loop, key=fens.index) == fens[23:27]
    assert sorted(engines.asked()) == sorted(fens)
    assert capsys.readouterr().err == f"[chess-engine] gave up a block of positions: {error!r}\n"


def test_all_engines_may_die_at_once(engines, loop_review):
    expected = loop_review(GAME)
    at_once = threading.Barrier(8, timeout=PATIENCE)

    def die_together(stand_in, fen):
        if stand_in in engines[:8] and len(stand_in.searches) == 1:
            at_once.wait()
            stand_in.die()

    engines.before_search = die_together
    assert analyse(GAME, engines=8) == expected
    assert_full_pool(engines)
    assert len(engines) == 16 and len(engines.asked()) == 41


@pytest.mark.parametrize("size", [1, 8])
def test_dead_engines_without_a_replacement_stop_nothing_for_good(engines, loop_review, monkeypatch, size):
    expected = loop_review(GAME)
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", size)

    def die_for_good(stand_in, fen):
        engines.can_start = False
        stand_in.die()

    engines.before_search = die_for_good
    for _ in range(2):
        with pytest.raises(RuntimeError) as failure:
            in_background(lambda: analyse(GAME, engines=8)).result(PATIENCE)
        assert str(failure.value) == config.stockfish_install_hint()
        assert engines.alive() == [] and len(engines) == engine._POOL._pool.qsize() == size
    engines.can_start = True
    del engines.before_search
    assert in_background(lambda: analyse(GAME, engines=8)).result(PATIENCE) == expected
    assert_full_pool(engines, size)


@pytest.mark.parametrize("error", [ValueError("made up"), SystemExit("made up")])
def test_an_exception_in_one_block_costs_no_engine(engines, loop_review, capsys, error):
    expected = loop_review(GAME)
    fens = fens_of(expected)
    failures = iter([error])

    def fail_once(stand_in, fen):
        if fen == fens[30]:
            for failure in failures:
                raise failure

    engines.before_search = fail_once
    assert analyse(GAME, engines=8) == expected
    assert_full_pool(engines)
    assert len(engines) == 8 and sorted(engines.asked()) == sorted(fens)
    assert capsys.readouterr().err == f"[chess-engine] gave up a block of positions: {error!r}\n"


@pytest.mark.parametrize(("pgn", "asked"), [
    (MATE, 4), (STALEMATE, 5), (BACK_AND_FORTH, 8), ("1. e4 e5 *", 3), ("*", 1),
    ('[SetUp "1"]\n[FEN "R5k1/5ppp/8/8/8/8/8/6K1 b - - 0 1"]\n\n*', 0),
], ids=["mate", "stalemate", "same position again", "three positions", "one position", "nothing to ask"])
def test_short_and_finished_games(engines, loop_review, pgn, asked):
    expected = loop_review(pgn)
    assert analyse(pgn, engines=8) == expected
    assert sorted(engines.asked()) == sorted(fens_of(expected)[:asked])
    assert all(len(stand_in.searches) <= 1 for stand_in in engines)
    assert len(engines) == (8 if asked else 0)


@pytest.mark.parametrize("swept", [False, True])
def test_both_ways_read_an_answer_from_the_side_to_move(engines, swept):
    boards = [node.board() for node in chess.pgn.read_game(io.StringIO(GAME)).mainline()]
    if swept:
        engine.sweep([board.fen() for board in boards], depth=DEPTH, engines=3)
    for board in boards:
        score, move = answer(board)
        line = engine.EngineLine(cp=score.score(), mate=score.mate(), pv_uci=[move.uci()])
        assert engine.analyse(board.fen(), depth=DEPTH) == engine.AnalysisResult(board.fen(), DEPTH, [line])
    assert {game is not None for stand_in in engines for *_, game in stand_in.searches} == {swept}
    assert {answer(board)[0].is_mate() for board in boards} == {False, True}


def test_a_position_given_twice_is_asked_once_and_no_engine_is_taken_for_nothing(engines, monkeypatch):
    engine._POOL._ensure_started()
    pool = engine._POOL._pool
    monkeypatch.setattr(pool, "get_nowait", Mock(wraps=pool.get_nowait))
    engine.sweep([chess.STARTING_FEN, ELSEWHERE, chess.STARTING_FEN], depth=DEPTH, engines=8)
    assert sorted(engines.asked()) == sorted([chess.STARTING_FEN, ELSEWHERE])
    assert pool.get_nowait.call_count == 2


@pytest.mark.parametrize("stored", [False, True])
def test_positions_already_known_are_not_asked_again(engines, loop_review, monkeypatch, stored):
    expected = loop_review(GAME)
    fens = fens_of(expected)
    for fen in fens[5:30]:
        engine.analyse(fen, depth=DEPTH, persist=stored)
    engine.analyse(fens[0], depth=DEPTH + 1)
    engine.analyse(fens[0], depth=DEPTH, multipv=2)
    if stored:
        fresh_pool(monkeypatch)
    for stand_in in engines:
        stand_in.searches.clear()
    assert analyse(GAME, engines=2) == expected
    blocks = sorted([fens.index(fen) for fen, *_ in stand_in.searches] for stand_in in engines if stand_in.searches)
    assert blocks == [[0, 1, 2, 3, 4, 30, 31, 32], [33, 34, 35, 36, 37, 38, 39, 40]]
    assert all((fen, DEPTH, 1) in engine._POOL._cache for fen in fens)


def test_the_sweep_stores_nothing_on_disk(engines, tmp_path):
    analyse(GAME, engines=8)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(("held", "counted", "blocks"), [(5, 3, 3), (7, 1, 1), (8, 0, 0), (8, 8, 0)])
def test_a_sweep_does_not_wait_for_an_engine_that_somebody_else_has(engines, loop_review, monkeypatch, held, counted, blocks):
    # In the last case the engines are taken after the sweep has counted them.
    expected = loop_review(GAME)
    engine._POOL._ensure_started()
    pool = engine._POOL._pool
    elsewhere = [pool.get() for _ in range(held)]
    with monkeypatch.context() as patch:
        patch.setattr(pool, "qsize", lambda: counted)
        in_background(lambda: engine.sweep(fens_of(expected), depth=DEPTH, engines=8)).result(PATIENCE)
    assert sum(1 for stand_in in engines if stand_in.searches) == blocks
    assert len(engines.asked()) == (41 if blocks else 0)
    for stand_in in elsewhere:
        assert stand_in.searches == []
        pool.put(stand_in)
    assert analyse(GAME, engines=8) == expected
    assert_full_pool(engines)


def test_two_sweeps_at_once_share_the_engines(engines, loop_review, monkeypatch):
    # Both see eight free engines and cut their game into eight blocks: a block that finds no engine left waits for none.
    games = [GAME, made_up_game(37, seed=5)]
    expected = [loop_review(pgn) for pgn in games]
    engine._POOL._ensure_started()
    both = threading.Barrier(2, timeout=PATIENCE)

    def eight_for_both():
        both.wait()
        return 8

    with monkeypatch.context() as patch:
        patch.setattr(engine._POOL._pool, "qsize", eight_for_both)
        reviews = [in_background(lambda pgn=pgn: analyse(pgn, engines=8)) for pgn in games]
        assert [review.result(PATIENCE) for review in reviews] == expected
    assert_full_pool(engines)
    assert len(engines) == 8


@pytest.fixture
def held_sweep(engines, loop_review):
    # A review whose eight engines are all in the middle of a search until `go_on` is set.
    expected = loop_review(GAME)
    searching, go_on = threading.Barrier(9, timeout=PATIENCE), threading.Event()

    def hold(stand_in, fen):
        if stand_in in engines[:8] and not stand_in.searches:
            searching.wait()
            go_on.wait(PATIENCE)

    engines.before_search = hold
    review = in_background(lambda: analyse(GAME, engines=8))
    searching.wait()
    yield go_on, review, expected
    go_on.set()


def test_a_shutdown_during_a_sweep_leaves_no_engine_behind(engines, held_sweep):
    go_on, review, expected = held_sweep
    in_background(engine.shutdown).result(PATIENCE)
    go_on.set()
    assert review.result(PATIENCE) == expected
    assert len(engines) == 8 and engines.alive() == []


def test_a_pool_started_again_during_a_sweep_keeps_only_its_own_engines(engines, held_sweep):
    go_on, review, expected = held_sweep
    engine.restart()
    engine.analyse(ELSEWHERE, depth=DEPTH)
    go_on.set()
    assert review.result(PATIENCE) == expected
    assert_full_pool(engines)
    assert engines.alive() == engines[8:]


def test_a_replacement_started_after_a_shutdown_is_not_left_behind(engines, held_sweep):
    go_on, review, expected = held_sweep
    engine.shutdown()
    engines[0].alive = False
    go_on.set()
    assert review.result(PATIENCE) == expected
    assert_full_pool(engines)  # the eight that the loop started for the rest of the block
    assert len(engines) == 17


@pytest.mark.parametrize("while_it_quits", [False, True])
def test_an_interrupt_in_the_loop_leaves_no_engine_behind(engines, while_it_quits):
    def interrupt(stand_in, fen):
        if not while_it_quits:
            raise KeyboardInterrupt

        def interrupted_quit():
            del stand_in.quit
            raise KeyboardInterrupt

        stand_in.quit = interrupted_quit
        raise chess.engine.EngineError("unexpected engine output")

    engines.before_search = interrupt
    with pytest.raises(KeyboardInterrupt):
        engine.analyse(chess.STARTING_FEN, depth=DEPTH)
    assert_full_pool(engines)
    engine.shutdown()
    assert engines.alive() == []


def test_an_engine_given_back_during_a_shutdown_is_quit(engines, monkeypatch):
    engine._POOL._ensure_started()
    pool = engine._POOL._pool
    put, shutdowns = pool.put, []

    def put_during_a_shutdown(stand_in):
        shutdowns.append(in_background(engine.shutdown))
        wait(shutdowns, timeout=0.2)  # it has to wait until the engine is back
        put(stand_in)

    monkeypatch.setattr(pool, "put", put_during_a_shutdown)
    engine.analyse(chess.STARTING_FEN, depth=DEPTH)
    shutdowns[0].result(PATIENCE)
    assert len(engines) == 8 and engines.alive() == []


def test_a_caller_waiting_for_an_engine_survives_a_shutdown_during_a_sweep(engines, held_sweep, monkeypatch):
    go_on, review, expected = held_sweep
    monkeypatch.setattr(engine, "_TAKE_POLL_SECONDS", 0.05)
    pool, waits = engine._POOL._pool, threading.Event()
    get = pool.get

    def tell_and_get(**options):
        waits.set()
        return get(**options)

    monkeypatch.setattr(pool, "get", tell_and_get)
    waiting = in_background(lambda: engine.analyse(ELSEWHERE, depth=DEPTH))
    assert waits.wait(PATIENCE)
    engine.shutdown()
    go_on.set()
    assert waiting.result(PATIENCE).fen == ELSEWHERE
    assert review.result(PATIENCE) == expected
    assert_full_pool(engines)
    assert engines.alive() == engines[8:]


def test_the_engines_of_the_pool_start_at_the_same_time(engines, monkeypatch):
    all_starting = threading.Barrier(8, timeout=PATIENCE)
    popen_uci = chess.engine.SimpleEngine.popen_uci

    def popen_when_all_are_starting(path):
        all_starting.wait()
        return popen_uci(path)

    monkeypatch.setattr(chess.engine.SimpleEngine, "popen_uci", popen_when_all_are_starting)
    engine.analyse(chess.STARTING_FEN, depth=DEPTH)
    assert len(engines) == 8
    assert_full_pool(engines)


def test_two_callers_at_once_start_one_pool(engines, monkeypatch):
    popen_uci = chess.engine.SimpleEngine.popen_uci
    starts = itertools.count(1)
    second: list[Future] = []

    def popen_while_another_caller_comes(path):
        if next(starts) == 1:
            second.append(in_background(lambda: engine.analyse(ELSEWHERE, depth=DEPTH)))
            wait(second, timeout=0.3)
        return popen_uci(path)

    monkeypatch.setattr(chess.engine.SimpleEngine, "popen_uci", popen_while_another_caller_comes)
    engine.analyse(chess.STARTING_FEN, depth=DEPTH)
    assert second[0].result(PATIENCE).fen == ELSEWHERE
    assert len(engines) == 8
    assert_full_pool(engines)


@pytest.mark.parametrize(("step", "error"), [
    ("popen_uci", FileNotFoundError("no such file")), ("popen_uci", TimeoutError("no answer")),
    ("popen_uci", KeyboardInterrupt()), ("configure", chess.engine.EngineError("no option Hash")),
    ("configure", KeyboardInterrupt()),
])
def test_an_engine_that_cannot_start_leaves_no_process_and_the_next_call_works(engines, monkeypatch, step, error):
    popen_uci = chess.engine.SimpleEngine.popen_uci
    starts = itertools.count(1)

    def popen_but_the_third_fails(path):
        third = next(starts) == 3
        if third and step == "popen_uci":
            raise error
        stand_in = popen_uci(path)
        if third:
            stand_in.configure = Mock(side_effect=error)
        return stand_in

    monkeypatch.setattr(chess.engine.SimpleEngine, "popen_uci", popen_but_the_third_fails)
    with pytest.raises(BaseException) as failure:
        engine.analyse(chess.STARTING_FEN, depth=DEPTH)
    if isinstance(error, FileNotFoundError):
        assert type(failure.value) is RuntimeError and str(failure.value) == config.stockfish_install_hint()
    else:
        assert failure.value is error
    assert len(engines) == (7 if step == "popen_uci" else 8) and engines.alive() == []

    engine.analyse(chess.STARTING_FEN, depth=DEPTH)
    assert_full_pool(engines)


def test_a_pool_has_at_least_one_engine(engines, monkeypatch):
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", 0)
    engine.analyse(chess.STARTING_FEN, depth=DEPTH)
    assert_full_pool(engines, 1)


def test_an_engine_that_ignores_quit_is_closed(engines, monkeypatch):
    engine.analyse(chess.STARTING_FEN, depth=DEPTH)
    stubborn = engines[3]
    stubborn.quit = Mock(side_effect=TimeoutError)
    stubborn.close = Mock()
    engine.shutdown()
    stubborn.close.assert_called_once_with()
    assert engines.alive() == [stubborn]
