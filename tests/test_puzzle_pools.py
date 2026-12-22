import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from server import config
from server.core import puzzle_rating, puzzle_safety, puzzle_scan, puzzle_session, puzzle_threats
from server.insights import dataset
from server.web import jobs, routes_puzzles, runner
from server.web.app import create_app
from test_safety_flow import italian_game, scholar_game
from test_tactic_cards import LOOSE_KNIGHT_TAKEN, found_mate, game, missed_knight
from test_threats_cards import mixed_games

MODES = (puzzle_scan, puzzle_threats, puzzle_safety)


def join_workers(workers):
    for worker in workers:
        worker.join(5)
        assert not worker.is_alive()


@pytest.fixture
def workers(monkeypatch):
    threads = []
    start = threading.Thread.start

    def track(thread):
        if thread.name.startswith("chess-pool-"):
            threads.append(thread)
        start(thread)

    monkeypatch.setattr(threading.Thread, "start", track)
    monkeypatch.setattr(puzzle_scan, "pool_refresher", None)
    for mode in MODES:
        monkeypatch.setattr(mode, "_POOL", {})
    yield threads
    join_workers(threads)


@pytest.mark.parametrize("mode", MODES, ids=lambda mode: mode.SOURCE)
def test_stale_readers_share_one_rebuild_and_worker_follows_a_later_key(mode, workers, monkeypatch):
    version = 1
    calls = []
    entered, release = threading.Event(), threading.Event()

    def build():
        snapshot = version
        calls.append((snapshot, threading.current_thread()))
        if snapshot == 2:
            entered.set()
            assert release.wait(5)
        return {"version": snapshot}

    monkeypatch.setattr(dataset, "history_key", lambda: version)
    monkeypatch.setattr(mode, "_build_pool", build)
    monkeypatch.setattr(puzzle_scan, "pool_refresher", jobs._start_pool)
    initial = mode.pool()
    assert initial == {"version": 1} and calls == [(1, threading.current_thread())]
    version = 2
    try:
        assert mode.pool() is initial
        assert entered.wait(5)
        with ThreadPoolExecutor(max_workers=8) as callers:
            reads = [callers.submit(mode.pool) for _ in range(16)]
            assert all(read.result(timeout=2) is initial for read in reads)
        assert len(workers) == 1 and calls[1:] == [(2, workers[0])]
        version = 3
    finally:
        release.set()
    # No further request drives the second rebuild.
    join_workers(workers)
    assert [v for v, _ in calls] == [1, 2, 3]
    assert mode.pool() == {"version": 3}


def test_failed_worker_keeps_old_pool_and_retries_on_next_stale_read(workers, monkeypatch, capsys):
    version = 1
    calls = []

    def build():
        calls.append(version)
        if len(calls) == 2:
            raise ValueError("synthetic failure")
        return {"version": version}

    monkeypatch.setattr(puzzle_scan, "pool_refresher", jobs._start_pool)
    monkeypatch.setattr(puzzle_scan, "_build_pool", build)
    monkeypatch.setattr(dataset, "history_key", lambda: version)
    initial = puzzle_scan.pool()
    version = 2
    assert puzzle_scan.pool() is initial
    join_workers(workers)
    assert calls == [1, 2]
    assert capsys.readouterr().err.splitlines() == ["[chess-pool] could not refresh scan: synthetic failure"]
    assert puzzle_scan.pool() is initial
    join_workers(workers)
    assert puzzle_scan.pool() == {"version": 2} and calls == [1, 2, 2]


def test_unhooked_pool_rebuilds_in_calling_thread(workers, monkeypatch):
    version = 1
    calls = []

    def build():
        calls.append(threading.current_thread())
        return {"version": version}

    monkeypatch.setattr(dataset, "history_key", lambda: version)
    monkeypatch.setattr(puzzle_scan, "_build_pool", build)
    assert puzzle_scan.pool() == {"version": 1}
    version = 2
    assert puzzle_scan.pool() == {"version": 2}
    assert calls == [threading.current_thread()] * 2 and not workers


@pytest.mark.parametrize(("mode", "pool_path"), [
    (puzzle_scan, lambda: config.TACTIC_REFUTATIONS),
    (puzzle_threats, puzzle_threats.verdicts_path),
    (puzzle_safety, puzzle_safety.replies_path),
], ids=["refutations", "verdicts", "replies"])
def test_pool_file_mtime_triggers_rebuild(mode, pool_path, monkeypatch):
    monkeypatch.setattr(mode, "_POOL", {})
    monkeypatch.setattr(dataset, "load_games", lambda: ([], {}))
    path = Path(pool_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    initial = mode.pool()
    assert mode.pool() is initial
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
    assert mode.pool() is not initial


def test_runner_warms_pools_in_order_and_serves_scan_as_soon_as_ready(workers, monkeypatch):
    entered = {mode: threading.Event() for mode in MODES}
    release = {mode: threading.Event() for mode in MODES}
    starts, ends = [], []
    monkeypatch.setattr(dataset, "load_games", lambda: ([missed_knight()], {}))
    scan_pool = puzzle_scan._build_pool()

    def build(mode):
        starts.append((mode, time.monotonic_ns()))
        entered[mode].set()
        assert release[mode].wait(5)
        ends.append((mode, time.monotonic_ns()))
        return scan_pool if mode is puzzle_scan else {"cards": []}

    for mode in MODES:
        monkeypatch.setattr(mode, "_build_pool", lambda mode=mode: build(mode))
    monkeypatch.setattr(dataset, "history_key", lambda: ())
    monkeypatch.setattr(puzzle_session, "_CURRENT", None)
    monkeypatch.setattr(config, "WEB_BOUND_HOST", None)
    monkeypatch.setattr(runner, "board_port_in_use", lambda host, port: False)
    clients = []
    monkeypatch.setattr(runner.uvicorn.Server, "run", lambda server: clients.append(TestClient(server.config.app)))
    with TestClient(create_app()) as client:
        assert client.get("/").status_code == 200
        assert not workers and puzzle_scan.pool_refresher is None

    try:
        runner._serve()
        assert entered[puzzle_scan].wait(2)
        assert len(workers) == 1 and workers[0].daemon
        client, = clients
        assert client.get("/").status_code == 200
        assert client.get("/api/puzzle/current").status_code == 200
        waiting = threading.Event()
        wait = puzzle_scan._POOL_LOCK.wait

        def wait_for_scan():
            waiting.set()
            return wait()

        monkeypatch.setattr(puzzle_scan._POOL_LOCK, "wait", wait_for_scan)
        with ThreadPoolExecutor() as callers:
            cold = callers.submit(client.get, "/api/puzzle/next", params={"source": "scan"})
            assert waiting.wait(2) and not cold.done()
            release[puzzle_scan].set()
            assert entered[puzzle_threats].wait(2)
            response = cold.result(timeout=2)
            assert response.status_code == 200 and response.json()["id"] == scan_pool["cards"][0]["id"]
        release[puzzle_threats].set()
        assert entered[puzzle_safety].wait(2)
    finally:
        for event in release.values():
            event.set()
    join_workers(workers)
    assert len(workers) == 1
    assert [mode for mode, _ in starts] == [mode for mode, _ in ends] == list(MODES)
    assert ends[0][1] <= starts[1][1] and ends[1][1] <= starts[2][1]


def test_stale_reads_join_startup_and_a_failed_build_releases_its_source(workers, monkeypatch, capsys):
    version = 1
    scan_started, release_scan = threading.Event(), threading.Event()
    safety_started, release_safety = threading.Event(), threading.Event()
    attempts = []

    def build(mode):
        if version == 2:
            attempts.append(mode)
            if mode is puzzle_scan and not release_scan.is_set():
                scan_started.set()
                assert release_scan.wait(5)
                raise ValueError("synthetic failure")
            if mode is puzzle_safety:
                safety_started.set()
                assert release_safety.wait(5)
        return {"version": version}

    monkeypatch.setattr(dataset, "history_key", lambda: version)
    for mode in MODES:
        monkeypatch.setattr(mode, "_build_pool", lambda mode=mode: build(mode))
    old = {mode: mode.pool() for mode in MODES}
    version = 2
    jobs.warm_pools()
    try:
        assert scan_started.wait(2)
        for mode in MODES:
            assert mode.pool() is old[mode]
        assert len(workers) == 1 and attempts == [puzzle_scan]

        release_scan.set()
        assert safety_started.wait(2) and attempts == list(MODES)
        assert capsys.readouterr().err.splitlines() == ["[chess-pool] could not refresh scan: synthetic failure"]
        assert puzzle_threats.pool() == {"version": 2}
        assert puzzle_scan.pool() is old[puzzle_scan]
        assert len(workers) == 2 and workers[1].name == "chess-pool-scan"
        join_workers(workers[1:])
        assert puzzle_scan.pool() == {"version": 2}
    finally:
        release_scan.set()
        release_safety.set()
    join_workers(workers)
    assert puzzle_safety.pool() == {"version": 2}


def extra_threat_game():
    return game(3, ["a3", "a6", *LOOSE_KNIGHT_TAKEN], lines={7: ["f3d4"]})


def test_stratification_keeps_old_attempts_and_an_in_flight_answer(mixed_games, workers, monkeypatch):
    monkeypatch.setattr(puzzle_session, "_CURRENT", None)
    client = TestClient(create_app())
    cards = puzzle_threats.threats_pool(mixed_games, puzzle_threats.read_verdicts())
    opening = [c for c in cards if c["game_id"] == mixed_games[0].game_id and c["move_number"] <= 12]
    # Start with the two opening cards that will lose their slots after the rebuild.
    old = sorted(opening, key=puzzle_safety.shuffle_key)[-2:]
    with monkeypatch.context() as earlier:
        earlier.setattr(dataset, "history_key", lambda: ("old",))
        earlier.setattr(puzzle_threats, "threats_pool", lambda games, verdicts: old)
        first = client.get("/api/puzzle/next", params={"source": "threats"}).json()["id"]
        assert client.post("/api/puzzle/answer", json={"id": first, "call": "none"}).json()["ok"]
        second = client.get("/api/puzzle/next", params={"source": "threats"}).json()["id"]
        assert first != second

    before = puzzle_rating.load_state()
    with monkeypatch.context() as rebuilding:
        rebuilding.setattr(puzzle_rating, "load_state", lambda: pytest.fail("Pool selection read attempt history"))
        rebuilt = puzzle_threats.pool(refresh=True)["cards"]
    assert len(rebuilt) == 5
    assert {first, second}.isdisjoint(c["id"] for c in rebuilt)
    assert puzzle_rating.load_state() == before
    assert client.post("/api/puzzle/answer", json={"id": second, "call": "none"}).json()["ok"]
    dump = puzzle_threats.attempt_docs(puzzle_rating.load_state())
    assert dump["docs"][first]["history"] == before["quizzes"]["threats"][first]["history"]
    assert dump["docs"][second]["first"]["ok"] is True
    records = {
        card["id"]: {
            **{key: card[key] for key in ("id", "expected", "kind", "pv", "pv_san", "missed", "tempt")},
            "kind_label": puzzle_threats.KIND_LABELS.get(card["kind"]),
        }
        for card in puzzle_threats.serving_order(cards)
    }
    assert list(dump["records"].items()) == list(records.items())


def test_threats_next_card_and_daily_goal_use_only_the_stratified_pool(mixed_games, workers):
    pool = puzzle_threats.pool()
    assert len(pool["all_cards"]) == 7
    assert puzzle_threats.daily_goal() == len(pool["cards"]) == 5
    selected = {card["id"] for card in pool["cards"]}
    state = {"quizzes": {"threats": {
        cid: {"history": [{"at": "2026-12-04T12:00:00Z", "expected": "none", "ok": True}]} for cid in selected
    }}}
    # If either excluded card were eligible, its unseen status would give it priority.
    assert puzzle_threats.next_card(state)["id"] in selected


@pytest.mark.parametrize(("mode", "first", "extra", "answer"), [
    (puzzle_scan, missed_knight, found_mate, {"call": "no_tactic"}),
    (puzzle_threats, missed_knight, extra_threat_game, {"call": "threat", "square": "d4"}),
    (puzzle_safety, scholar_game, italian_game, {"call": "safe"}),
], ids=["scan", "threats", "safety"])
def test_answer_from_old_pool_matches_no_swap(mode, first, extra, answer, workers, monkeypatch):
    now = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(mode, "_now", lambda: now)
    monkeypatch.setattr(mode, "time", SimpleNamespace(time=lambda: 107.5))
    monkeypatch.setattr(puzzle_session, "time", SimpleNamespace(time=lambda: 100.0))
    monkeypatch.setattr(puzzle_session, "_CURRENT", None)
    monkeypatch.setattr(puzzle_scan, "pool_refresher", jobs._start_pool)
    monkeypatch.setattr(routes_puzzles, "_has_engine", lambda: True)
    initial_state = puzzle_rating.load_state()
    client = TestClient(create_app())

    def run(swap):
        games = [first()]
        release = threading.Event()
        release.set()

        def load_games():
            assert release.wait(5)
            return games, {}

        monkeypatch.setattr(dataset, "load_games", load_games)
        monkeypatch.setattr(dataset, "history_key", lambda: tuple(g.game_id for g in games))
        monkeypatch.setattr(mode, "_POOL", {})
        puzzle_rating.save_state(initial_state)
        old = mode.pool()
        if swap:
            # Repair the old game's link so its served card ID disappears from the rebuilt pool.
            games[0] = replace(games[0], url="https://example.test/game/live/12345")
            games.append(extra())
            release.clear()
        try:
            served = client.get("/api/puzzle/next", params={"source": mode.SOURCE}).json()
            card_id = served["id"]
            assert card_id in {card["id"] for card in old["cards"]}
            served_state = puzzle_rating.load_state()
        finally:
            release.set()
        if swap:
            join_workers(workers)
            cards = mode.pool()["cards"]
            assert card_id not in {card["id"] for card in cards}
            assert {card["game_id"] for card in cards} == {g.game_id for g in games}

        response = client.post("/api/puzzle/answer", json={"id": card_id, **answer})
        assert response.status_code == 200
        result = response.json()
        if mode is puzzle_safety:
            assert result["phase"] == "prove"
            result = client.post("/api/puzzle/move", json={"id": card_id, "uci": "h5f7"}).json()
        assert result["phase"] == "done"
        del result["day"]
        state = puzzle_rating.load_state()
        assert len(state["quizzes"][mode.SOURCE][card_id]["history"]) == 1
        return served, served_state, result, state

    assert run(False) == run(True)
