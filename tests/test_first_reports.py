"""What the Insights and Openings pages ask for first is counted before they are opened: `GET /api/history` starts one
background thread when the games or the day have changed. On a served board only, as with the card pools (`jobs`).
Engine-free: every game is made up."""
from __future__ import annotations

import datetime
import json
import shutil
import subprocess
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from server.core import analysis_cache, history, puzzle_endgame, puzzle_safety, puzzle_scan
from server.insights import dataset, progress
from server.web import jobs, routes_insights
from test_insights_routes import _add_game, client, data  # noqa: F401
from test_puzzle_pools import join_workers, workers  # noqa: F401

WEDNESDAY, THURSDAY = datetime.date(2027, 1, 6), datetime.date(2027, 1, 7)
BUILDERS = ((routes_insights, "_build"), (progress, "game_progress"), (history, "_rank_themes"))


@pytest.fixture
def served(client, workers, monkeypatch):  # noqa: F811
    monkeypatch.setattr(puzzle_scan, "pool_refresher", jobs._start_pool)
    monkeypatch.setattr(jobs, "_reports_key", None)
    monkeypatch.setattr(jobs, "_PAUSE_SECONDS", 0)
    monkeypatch.setattr(history, "_THEMES_CACHE", {})
    _today(monkeypatch, WEDNESDAY)
    return client


def _today(monkeypatch, day):
    monkeypatch.setattr(jobs, "datetime", SimpleNamespace(date=SimpleNamespace(today=lambda: day)))


@pytest.fixture
def built(monkeypatch):
    # Every report that is counted, and the thread that did it.
    found = []
    for module, name in BUILDERS:
        def counted(*args, name=name, real=getattr(module, name)):
            found.append((name, threading.current_thread()))
            return real(*args)

        monkeypatch.setattr(module, name, counted)
    return found


@pytest.fixture(params=BUILDERS[:1], ids=["_build"])
def held(request, monkeypatch):
    # One report waits half done until the test lets it go on.
    module, name = request.param
    half, release, build = threading.Event(), threading.Event(), getattr(module, name)

    def wait(*args):
        half.set()
        assert release.wait(30)  # longer than a test waits for an answer
        return build(*args)

    monkeypatch.setattr(module, name, wait)
    yield SimpleNamespace(half=half, release=release)
    release.set()


def _listed(client, workers):  # noqa: F811
    assert client.get("/api/history").json()["games"]
    join_workers(workers)


def test_a_new_game_or_a_new_day_starts_the_count_and_nothing_else_does(served, workers, built, monkeypatch):  # noqa: F811
    _listed(served, workers)
    assert [worker.name for worker in workers] == ["chess-pool-reports"] and workers[0].daemon
    assert Counter(built) == {("_build", workers[0]): 2, ("game_progress", workers[0]): 1, ("_rank_themes", workers[0]): 1}

    def changed():
        _listed(served, workers)
        started = len(workers)
        _listed(served, workers)
        assert len(workers) == started
        return started

    assert changed() == 1
    _add_game(8)
    assert changed() == 2
    record = history.load_records()[0]
    history.append_record({**record, "game_url": "https://www.chess.com/game/live/123456789"})  # the link comes later
    assert changed() == 3
    analysis_cache.store(analysis_cache.read(record["game_id"], record["reviewed_side"]))  # a second analysis
    assert changed() == 4
    _today(monkeypatch, THURSDAY)
    assert changed() == 5


def test_the_page_gets_its_other_answers_before_the_count_starts(served, workers, built, monkeypatch):  # noqa: F811
    pauses = []
    monkeypatch.setattr(jobs, "_PAUSE_SECONDS", 12)
    monkeypatch.setattr(jobs, "time", SimpleNamespace(sleep=lambda seconds: pauses.append((seconds, list(built)))))
    _listed(served, workers)
    assert pauses == [(12, [])] and built


def test_a_list_without_news_looks_at_no_single_game(served, workers, monkeypatch):  # noqa: F811
    _listed(served, workers)
    monkeypatch.setattr(dataset, "_record_key", lambda record: pytest.fail("the list takes longer with every game"))
    _listed(served, workers)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_what_the_pages_ask_for_first_is_ready(served, workers, built):  # noqa: F811
    script = Path(__file__).parent / "js/first_reports.mjs"
    asked = json.loads(subprocess.run(["node", script], check=True, timeout=30, capture_output=True, text=True).stdout)
    assert len(asked) == 4
    counted = {url: served.get(url).json() for url in asked}
    for store in (routes_insights._REPORTS, dataset._DERIVED, history._THEMES_CACHE):
        store.clear()
    _listed(served, workers)
    built.clear()
    assert {url: served.get(url).json() for url in asked} == counted
    assert built == []


@pytest.mark.parametrize(("held", "url"), [
    (BUILDERS[0], "/api/insights/importance?days=30&time_class=all"),
    (BUILDERS[1], "/api/insights/progress?days=30&time_class=all"),
    (BUILDERS[2], "/api/insights?days=30&time_class=all"),
], ids=[name for _, name in BUILDERS], indirect=["held"])
def test_one_thread_counts_and_a_page_waits_for_it(served, workers, built, held, url):  # noqa: F811
    with ThreadPoolExecutor() as callers:
        assert served.get("/api/history").json()["games"]
        assert held.half.wait(10)
        for _ in range(3):  # The list of games waits for nothing.
            assert callers.submit(served.get, "/api/history").result(timeout=10).json()["games"]
        page = callers.submit(served.get, url)
        with pytest.raises(TimeoutError):
            page.result(timeout=0.2)
        held.release.set()
        assert page.result(timeout=10).status_code == 200
    join_workers(workers)
    assert len(workers) == 1
    assert Counter(name for name, _ in built) == {"_build": 2, "game_progress": 1, "_rank_themes": 1}


def test_a_game_that_comes_during_the_count_is_counted_without_another_request(served, workers, held, built):  # noqa: F811
    assert served.get("/api/history").json()["games"]
    assert held.half.wait(10)
    _add_game(8)
    held.release.set()
    join_workers(workers)
    join_workers(workers)  # the first thread has started the second one
    assert [worker.name for worker in workers] == 2 * ["chess-pool-reports"]
    built.clear()
    assert served.get("/api/insights/openings?days=0&time_class=rapid").json()["games"] == 7
    assert built == []


def test_a_ready_report_does_not_wait_for_the_count_of_another(served, workers, held):  # noqa: F811
    ready = served.get("/api/insights/progress?days=30&time_class=all").json()
    assert served.get("/api/history").json()["games"]
    assert held.half.wait(10)
    with ThreadPoolExecutor() as callers:
        again = callers.submit(served.get, "/api/insights/progress?days=30&time_class=all")
        assert again.result(timeout=10).json() == ready
        assert not held.release.is_set()


def test_a_failure_is_printed_and_the_next_list_tries_again(served, workers, monkeypatch, capsys):  # noqa: F811
    with monkeypatch.context() as patch:
        patch.setattr(routes_insights, "_build", lambda wanted, as_of: 1 / 0)
        _listed(served, workers)
    assert capsys.readouterr().err.splitlines() == ["[chess-pool] could not refresh reports: division by zero"]
    _listed(served, workers)
    assert len(workers) == 2 and len(routes_insights._REPORTS) == 3
    assert capsys.readouterr().err == ""


def test_a_board_that_is_not_served_counts_nothing(served, workers, built, monkeypatch):  # noqa: F811
    monkeypatch.setattr(puzzle_scan, "pool_refresher", None)
    _listed(served, workers)
    assert not workers and built == []


def test_after_a_start_the_card_pools_come_first(served, workers, monkeypatch):  # noqa: F811
    order, half, release = [], threading.Event(), threading.Event()

    def pool(name):
        order.append(name)
        half.set()
        assert release.wait(10)
        return {"cards": []}

    for mode in (puzzle_scan, puzzle_safety, puzzle_endgame):
        monkeypatch.setattr(mode, "_build_pool", lambda mode=mode: pool(mode.SOURCE))
    first = routes_insights.build_first_reports
    monkeypatch.setattr(routes_insights, "build_first_reports", lambda: order.append("reports") or first())
    jobs.warm_pools()
    try:
        assert half.wait(10)
        assert served.get("/api/history").json()["games"]  # The page asks for its list while the pools are built.
    finally:
        release.set()
    join_workers(workers)
    assert order == ["scan", "safety", "endgame", "reports"]
    assert [worker.name for worker in workers] == ["chess-pool-warmup"] and len(routes_insights._REPORTS) == 3


def test_two_thousand_games_fit_into_what_is_kept(served, workers):  # noqa: F811
    for mode in (puzzle_scan, puzzle_safety, puzzle_endgame):
        mode._build_pool()
    _listed(served, workers)
    per_game = Counter(stamp for _, stamp, *_ in dataset._DERIVED)
    assert max(per_game.values()) * 2000 <= dataset._DERIVED_MAX
