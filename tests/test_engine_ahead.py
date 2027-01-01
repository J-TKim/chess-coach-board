"""Searches made ahead, `engine.analyse(aside=...)`: whoever else wants an engine goes first, and a request for the very
search that runs ahead waits for it instead of starting a second one. The engines are stand-ins without a process, and
the positions are made up."""
from __future__ import annotations

import threading
import time
from queue import Empty

import pytest

from server import config
from server.core import engine
from test_engine_stop import FEN, TRADE, Thinker, engines, right_answer, stored
from test_engine_sweep import DEPTH, ELSEWHERE, PATIENCE, assert_full_pool, in_background

SWEPT = [f"4k3/8/8/8/8/8/4P3/4K3 {turn} - - {clock} 1" for turn in "wb" for clock in (3, 4)]


def until(holds):
    # Waits for a state that no event tells about. It proves nothing by itself: what follows does.
    end = time.monotonic() + PATIENCE
    while not holds():
        assert time.monotonic() < end, "it never came to that"
        time.sleep(0.005)


def _ask(fen, **options):
    return in_background(lambda: engine.analyse(fen, depth=DEPTH, **options))


def _ahead(fen, **options):
    return _ask(fen, **{"stop": threading.Event(), "aside": threading.Event(), **options})


def _running(engines, *fens, ask=lambda fen, **options: _ask(fen, stop=threading.Event(), **options), **options):
    engines.endless.update(fens)
    searches = []
    for fen in fens:
        searches.append(ask(fen, **options))
        assert engines.searching.get(timeout=PATIENCE) == fen
    return searches


def _running_ahead(engines, *fens, **options):
    return _running(engines, *fens, ask=_ahead, **options)


def _stopped(search):
    with pytest.raises(engine.SearchStopped):
        search.result(PATIENCE)
    return True


def test_a_search_ahead_that_nobody_disturbs_gives_the_usual_answer_and_writes_no_file(engines, right_answer):
    expected = right_answer(FEN)
    assert _ahead(FEN).result(PATIENCE) == expected
    assert engine._POOL._cache == {(FEN, DEPTH, 1): expected} and stored() is None
    assert_full_pool(engines, 1)


def test_a_search_ahead_gives_its_engine_to_the_next_request_and_leaves_no_trace(engines, right_answer):
    expected = right_answer(ELSEWHERE)
    search, = _running_ahead(engines, FEN)
    assert _ask(ELSEWHERE).result(PATIENCE) == expected
    assert _stopped(search) and list(engines.left.queue) == [FEN]
    assert engine._POOL._cache == {(ELSEWHERE, DEPTH, 1): expected} and stored() is None
    assert_full_pool(engines, 1)


def test_of_two_searches_ahead_the_later_one_steps_aside_and_the_first_goes_on(engines, monkeypatch):
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", 2)
    first, second = _running_ahead(engines, FEN, TRADE)
    assert _ask(ELSEWHERE).result(PATIENCE).fen == ELSEWHERE
    assert _stopped(second) and list(engines.left.queue) == [TRADE]
    engines.endless.clear()
    assert first.result(PATIENCE).fen == FEN
    assert_full_pool(engines, 2)


def test_nobody_else_is_sent_away_while_a_search_ahead_is_still_leaving(engines, monkeypatch):
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", 2)
    monkeypatch.setattr(engine, "_TAKE_POLL_SECONDS", 0.01)
    first, second = _running_ahead(engines, FEN, TRADE)
    held, leaves, rounds = threading.Event(), threading.Event(), []
    engines.during_search = lambda stand_in, fen: fen == TRADE and (held.set(), leaves.wait(PATIENCE))
    assert held.wait(PATIENCE)
    make_room = engine._POOL._make_room
    monkeypatch.setattr(engine._POOL, "_make_room", lambda: (make_room(), rounds.append(1)))
    request = _ask(ELSEWHERE)
    until(lambda: len(rounds) > 3)  # it asks again and again until it has an engine
    leaves.set()
    assert request.result(PATIENCE).fen == ELSEWHERE and _stopped(second)
    assert list(engines.left.queue) == [TRADE] and not first.done()


def test_two_requests_at_once_get_both_engines(engines, monkeypatch):
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", 2)
    searches = _running_ahead(engines, FEN, TRADE)
    together = threading.Barrier(2, timeout=PATIENCE)
    engines.before_search = lambda stand_in, fen: together.wait()
    asked = [_ask(ELSEWHERE, multipv=lines) for lines in (1, 2)]
    assert [len(found.result(PATIENCE).lines) for found in asked] == [1, 2]
    assert all(_stopped(search) for search in searches)
    assert_full_pool(engines, 2)


@pytest.mark.parametrize("ahead", [True, False])
def test_only_an_engine_that_searches_ahead_counts_as_free(engines, ahead):
    engines.endless.add(FEN)
    _ask(FEN, stop=threading.Event(), **({"aside": threading.Event()} if ahead else {}))
    assert engines.searching.get(timeout=PATIENCE) == FEN
    assert engine.any_free() is ahead


@pytest.mark.parametrize("persist", [False, True])
def test_a_request_for_the_search_that_runs_ahead_waits_for_it_and_starts_no_second_one(
    engines, right_answer, persist,
):
    expected = right_answer(FEN)
    search, = _running_ahead(engines, FEN)
    waiting = _ask(FEN, persist=persist)
    until(lambda: not engine.any_free())  # somebody waits for it now
    engines.endless.clear()
    assert waiting.result(PATIENCE) == search.result(PATIENCE) == expected
    assert engines.asked() == [FEN] and (stored() is not None) == persist
    assert_full_pool(engines, 1)


def test_a_search_ahead_that_somebody_waits_for_steps_aside_for_nobody(engines):
    _running_ahead(engines, FEN)
    waiting = _ask(FEN)
    until(lambda: not engine.any_free())
    other = _ask(ELSEWHERE)
    with pytest.raises(TimeoutError):
        other.result(0.2)
    engines.endless.clear()
    assert waiting.result(PATIENCE).fen == FEN and other.result(PATIENCE).fen == ELSEWHERE
    assert engines.asked() == [FEN, ELSEWHERE] and engines.left.empty()


@pytest.mark.parametrize("limits", [{"multipv": 2}, {"seconds": 3.0}, {"threads": 1}])
def test_a_request_with_other_limits_is_another_search(engines, limits):
    search, = _running_ahead(engines, FEN)
    assert _ask(FEN, **limits).result(PATIENCE).fen == FEN
    assert _stopped(search) and engines.asked() == [FEN, FEN]


def test_whoever_waits_gets_what_a_search_with_little_time_found_and_it_is_kept_nowhere(engines, monkeypatch):
    analyse = Thinker.analyse
    monkeypatch.setattr(Thinker, "analyse", lambda self, *args, **options: [
        {**info, "depth": DEPTH - 2} for info in analyse(self, *args, **options)
    ])
    limits = {"seconds": 0.3, "threads": 1}
    search, = _running_ahead(engines, FEN, **limits)
    waiting = _ask(FEN, persist=True, **limits)
    until(lambda: not engine.any_free())
    engines.endless.clear()
    assert waiting.result(PATIENCE) == search.result(PATIENCE) and waiting.result().depth == DEPTH - 2
    assert engines.asked() == [FEN] and engine._POOL._cache == {} and stored() is None


def test_a_request_searches_itself_when_the_search_it_waited_for_is_stopped(engines, right_answer):
    expected, stop = right_answer(FEN), threading.Event()
    search, = _running_ahead(engines, FEN, stop=stop)
    waiting = _ask(FEN)
    until(lambda: not engine.any_free())
    stop.set()
    assert _stopped(search) and waiting.result(PATIENCE) == expected
    assert engines.asked() == [FEN, FEN]
    assert_full_pool(engines, 1)


def test_a_waiting_request_can_be_left_and_the_search_ahead_steps_aside_again(engines):
    search, = _running_ahead(engines, FEN)
    stop = threading.Event()
    waiting = _ask(FEN, stop=stop)
    until(lambda: not engine.any_free())
    stop.set()
    assert _stopped(waiting) and engine.any_free()
    assert _ask(ELSEWHERE).result(PATIENCE).fen == ELSEWHERE
    assert _stopped(search)


def test_a_search_ahead_takes_no_engine_that_somebody_else_is_about_to_take(engines, monkeypatch):
    engine._POOL._ensure_started()
    pool, asks, go = engine._POOL._pool, threading.Event(), threading.Event()
    get = pool.get

    def ask_and_get(**options):
        asks.set()
        assert go.wait(PATIENCE)
        return get(**options)

    monkeypatch.setattr(pool, "get", ask_and_get)
    monkeypatch.setattr(pool, "get_nowait", lambda: get(block=False))
    other = _ask(ELSEWHERE)
    assert asks.wait(PATIENCE)
    search = _ahead(FEN)
    with pytest.raises(Empty):
        engines.searching.get(timeout=0.2)
    go.set()
    assert other.result(PATIENCE).fen == ELSEWHERE and search.result(PATIENCE).fen == FEN
    assert engines.asked() == [ELSEWHERE, FEN]


def test_a_request_whose_engine_died_gets_the_new_one_before_a_search_ahead(engines, monkeypatch):
    pool, asks, dies, rounds = engine._POOL, threading.Event(), threading.Event(), []
    ensure_started, take = pool._ensure_started, pool._take

    def before_search(stand_in, fen):
        if stand_in is engines[0]:
            asks.set()
            assert dies.wait(PATIENCE)
            stand_in.die()

    def take_late(request, stop):
        # The search ahead gets the first look at the new engine.
        seen = len(rounds)
        until(lambda: len(engines) < 2 or len(rounds) > seen + 2 or FEN in engines.asked())
        return take(request, stop)

    monkeypatch.setattr(pool, "_ensure_started", lambda **options: (rounds.append(1), ensure_started(**options)))
    monkeypatch.setattr(pool, "_take", take_late)
    engines.before_search = before_search
    request = _ask(ELSEWHERE)
    assert asks.wait(PATIENCE)
    search = _ahead(FEN)
    until(lambda: len(rounds) > 3)
    dies.set()
    assert request.result(PATIENCE).fen == ELSEWHERE and search.result(PATIENCE).fen == FEN
    assert engines.asked() == [ELSEWHERE, FEN]
    assert_full_pool(engines, 1)


def test_what_somebody_else_searches_already_is_not_searched_ahead_as_well(engines, monkeypatch):
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", 2)
    begun, go = threading.Event(), threading.Event()
    engines.before_search = lambda stand_in, fen: (begun.set(), go.wait(PATIENCE))
    other = _ask(FEN)
    assert begun.wait(PATIENCE)
    assert _stopped(_ahead(FEN))
    go.set()
    assert other.result(PATIENCE).fen == FEN and engines.asked() == [FEN]
    assert_full_pool(engines, 2)


def test_a_request_does_not_wait_for_a_search_ahead_that_has_no_engine_yet(engines):
    engine._POOL._ensure_started()
    pool = engine._POOL._pool
    busy = pool.get_nowait()
    search = _ahead(FEN)
    until(lambda: engine._POOL._requests)
    waiting = _ask(FEN)
    assert _stopped(search)  # the request looks itself, so nobody needs it ahead
    pool.put(busy)
    assert waiting.result(PATIENCE).fen == FEN and engines.asked() == [FEN]


def test_a_search_ahead_that_just_missed_a_change_of_the_engine_starts_the_new_one(engines, monkeypatch):
    pool, known = engine._POOL, engine._POOL._known

    def known_and_restart(key, **options):
        monkeypatch.setattr(pool, "_known", known)
        found = known(key, **options)
        engine.restart()
        return found

    monkeypatch.setattr(pool, "_known", known_and_restart)
    assert _ahead(FEN).result(PATIENCE).fen == FEN and len(engines) == 2


@pytest.mark.parametrize("event", ["stop", "aside"])
def test_a_search_ahead_that_waits_for_an_engine_can_be_called_off(engines, event):
    engine._POOL._ensure_started()
    pool = engine._POOL._pool
    busy, called_off = pool.get_nowait(), threading.Event()
    search = _ahead(FEN, **{event: called_off})
    with pytest.raises(TimeoutError):
        search.result(0.1)
    called_off.set()
    assert _stopped(search)
    pool.put(busy)
    assert engines.asked() == []


def _blocks(engines):
    # How many positions each engine got in a sweep: only its searches belong to a game.
    return sorted(len(found) for stand_in in engines if (found := [1 for *_, game in stand_in.searches if game]))


def test_a_sweep_that_starts_while_both_engines_search_ahead_uses_both(engines, monkeypatch):
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", 2)
    searches = _running_ahead(engines, FEN, TRADE)
    in_background(lambda: engine.sweep(SWEPT, depth=DEPTH, engines=2)).result(PATIENCE)
    assert all(_stopped(search) for search in searches) and _blocks(engines) == [2, 2]
    assert set(engine._POOL._cache) == {(fen, DEPTH, 1) for fen in SWEPT} and engine._POOL._requests == []
    assert_full_pool(engines, 2)


def test_a_sweep_that_starts_while_one_engine_is_in_real_use_takes_the_other_one(engines, monkeypatch):
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", 2)
    used, = _running(engines, FEN)
    search, = _running_ahead(engines, TRADE)
    in_background(lambda: engine.sweep(SWEPT, depth=DEPTH, engines=2)).result(PATIENCE)
    assert _stopped(search) and _blocks(engines) == [4] and not used.done()
    engines.endless.clear()
    assert used.result(PATIENCE).fen == FEN
    assert_full_pool(engines, 2)


def test_a_sweep_leaves_a_search_ahead_alone_that_somebody_waits_for(engines, monkeypatch):
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", 2)
    _running_ahead(engines, FEN)
    waiting = _ask(FEN)
    until(lambda: engine._POOL._requests[0].waiting)
    in_background(lambda: engine.sweep(SWEPT, depth=DEPTH, engines=2)).result(PATIENCE)
    assert _blocks(engines) == [4] and not waiting.done()
    engines.endless.clear()
    assert waiting.result(PATIENCE).fen == FEN and engines.asked().count(FEN) == 1


def test_nothing_is_searched_ahead_between_the_count_of_the_engines_and_the_sweep(engines, monkeypatch):
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", 2)
    block, counted, go = engine._POOL._sweep_block, threading.Barrier(3, timeout=PATIENCE), threading.Event()
    monkeypatch.setattr(engine._POOL, "_sweep_block", lambda *args: (counted.wait(), go.wait(PATIENCE), block(*args))[2])
    sweep = in_background(lambda: engine.sweep(SWEPT, depth=DEPTH, engines=2))
    counted.wait()
    search = _ahead(FEN)
    with pytest.raises(Empty):
        engines.searching.get(timeout=0.2)
    go.set()
    sweep.result(PATIENCE)
    assert _blocks(engines) == [2, 2] and search.result(PATIENCE).fen == FEN


def test_an_engine_that_dies_in_a_search_ahead_is_replaced_and_the_next_one_is_asked(engines, right_answer):
    expected = right_answer(FEN)
    engines.during_search = lambda stand_in, fen: stand_in is engines[0] and stand_in.die()
    assert _ahead(FEN).result(PATIENCE) == expected
    assert len(engines) == 2
    assert_full_pool(engines, 1)


def test_the_end_of_the_app_stops_a_search_ahead_and_none_starts_the_engines_again(engines):
    search, = _running_ahead(engines, FEN)
    engine.shutdown()
    assert _stopped(search) and engines.alive() == []
    assert _stopped(_ahead(ELSEWHERE)) and len(engines) == 1
    assert _ask(ELSEWHERE).result(PATIENCE).fen == ELSEWHERE and len(engines) == 2
    assert _ahead(TRADE).result(PATIENCE).fen == TRADE and len(engines) == 2


def test_after_a_change_of_the_engine_in_settings_the_searches_ahead_go_on_with_the_new_one(engines):
    search, = _running_ahead(engines, FEN)
    engine.restart()
    assert _stopped(search) and engines.alive() == []
    assert _ahead(ELSEWHERE).result(PATIENCE).fen == ELSEWHERE and len(engines) == 2
