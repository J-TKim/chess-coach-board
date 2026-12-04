import ast
import json
from pathlib import Path
from unittest.mock import DEFAULT, Mock, call

import pytest
from fastapi.testclient import TestClient

from server import config
from server.core import analysis_cache, chesscom, engine, game_analysis, history, power
from server.insights import __main__ as cli
from server.web import jobs
from server.web.app import create_app
from test_attempts_golden import _files
from test_insights_cli import _fake_eval


def game(day, moves, side="white", speed="rapid"):
    white, black = ("ClockRook", "FileKnight") if side == "white" else ("FileKnight", "ClockRook")
    return chesscom._summary_from_pgn_game(
        f'[Site "https://www.chess.com/game/live/{1000000 + day}"]\n'
        f'[White "{white}"]\n[Black "{black}"]\n[UTCDate "2026.11.{day:02}"]\n'
        f'[TimeControl "{300 if speed == "blitz" else 600}"]\n\n{moves} *\n'
    )


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "_default_data_dir", lambda: str(tmp_path / "board"))
    monkeypatch.setattr(config, "CHESSCOM_USERNAME", "clockrook")
    monkeypatch.setattr(config, "USERNAME", "")
    monkeypatch.setattr(config, "USERNAME_ALIASES", [])
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", 2)
    monkeypatch.setattr(config, "ENGINE_THREADS", 1)
    monkeypatch.setattr(config, "ANALYSIS_CACHE_ENABLED", True)
    monkeypatch.setattr(config, "ANALYSIS_CACHE_MAX", 1000)
    monkeypatch.setattr(config, "HISTORY_ENABLED", True)
    monkeypatch.setattr(power, "on_battery", Mock(return_value=False))
    monkeypatch.setattr(engine, "shutdown", Mock())
    monkeypatch.setattr(game_analysis, "_evaluate_position", _fake_eval)
    monkeypatch.setattr(jobs, "analyze", Mock(wraps=jobs.analyze))


@pytest.fixture
def archive(monkeypatch):
    games = [
        game(1, "1. e4 e5"), game(2, "1. d4 d5", "black"), game(3, "1. Nf3 Nf6", "black"),
        game(4, "1. b3 b6", speed="blitz"), game(5, "1. c4 c5"), game(6, "1. a3 a6", speed="blitz"),
    ]

    def fetch(username, max, *, perf):
        return [g for g in reversed(games) if perf is None or g.speed == perf][:max]

    monkeypatch.setattr(chesscom, "fetch_user_games", Mock(side_effect=fetch))
    return games


@pytest.fixture
def known(archive):
    history.append_record({"game_id": "earlier", "reviewed_side": "black", "game_url": f" {archive[0].url}/ "})
    history.append_record({"game_id": analysis_cache._game_id(["d2d4", "d7d5"]), "reviewed_side": "black"})
    history.append_record({"game_id": analysis_cache._game_id(["g1f3", "g8f6"]), "reviewed_side": "white"})


def run(*flags):
    return cli.main(["sync", "--data-dir", config.DATA_DIR, *flags])


def summary(capsys):
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    result = json.loads(lines[0])
    assert result.pop("seconds") >= 0
    return result


def assert_refusal(capsys, code, message, time_class="rapid"):
    captured = capsys.readouterr()
    error = captured.err.splitlines()[-1]
    assert error.startswith("error: ") and message in error
    line, = captured.out.splitlines()
    assert json.loads(line) == {"time_class": time_class, "refused": code, "message": error}


def test_chesscom_client_does_not_import_history_or_cache():
    source = ast.parse(Path(chesscom.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(source):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [alias.name for alias in node.names]
            if isinstance(node, ast.ImportFrom) and node.module:
                names.append(node.module)
            for name in names:
                assert {"history", "analysis_cache"}.isdisjoint(name.split("."))


def test_dry_run_previews_new_games_on_battery(archive, known, tmp_path, capsys, monkeypatch):
    power.on_battery.return_value = True
    monkeypatch.setattr(config, "ENGINE_THREADS", 2)
    monkeypatch.setattr(config, "move_legacy_data_dir", Mock(side_effect=AssertionError))
    before = _files(tmp_path)
    assert cli.main(["sync", "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "time_class": "rapid", "fetched": 4, "already": 2,
        "would_analyse": [
            {"date": archive[2].date, "url": archive[2].url, "side": "black"},
            {"date": archive[4].date, "url": archive[4].url, "side": "white"},
        ],
    }
    chesscom.fetch_user_games.assert_called_once_with("clockrook", max=15, perf="rapid")
    jobs.analyze.assert_not_called()
    engine.shutdown.assert_not_called()
    power.on_battery.assert_not_called()
    assert _files(tmp_path) == before


def test_sync_records_only_new_games_oldest_first_and_skips_them_on_rerun(archive, known, tmp_path, capsys):
    assert run() == 0
    assert summary(capsys) == {"time_class": "rapid", "fetched": 4, "already": 2,
                               "analysed": 2, "from_cache": 0, "failed": [], "stopped": None}
    assert jobs.analyze.call_args_list == [call(archive[2].pgn, player="black"), call(archive[4].pgn, player="white")]
    lines = [json.loads(line) for line in Path(history._history_path()).read_text().splitlines()]
    assert len(lines) == 5
    assert [r["game_url"] for r in lines[-2:]] == [archive[2].url, archive[4].url]
    for record in lines[-2:]:
        cached = analysis_cache.read(record["game_id"], record["reviewed_side"])
        assert cached.headers["Site"] == record["game_url"]
    engine.shutdown.assert_called_once_with()

    before = _files(tmp_path)
    jobs.analyze.reset_mock()
    assert run() == 0
    assert summary(capsys) == {"time_class": "rapid", "fetched": 4, "already": 4,
                               "analysed": 0, "from_cache": 0, "failed": [], "stopped": None}
    jobs.analyze.assert_not_called()
    assert _files(tmp_path) == before


@pytest.mark.parametrize(("time_class", "perf", "indices"), [("blitz", "blitz", [3, 5]), ("all", None, [4, 5])])
def test_options_limit_the_fetch_window(archive, time_class, perf, indices, capsys, monkeypatch):
    monkeypatch.setattr(config, "CHESSCOM_USERNAME", "ElsewherePawn")
    assert run("--time-class", time_class, "--max", "2", "--user", "FileKnight") == 0
    assert summary(capsys)["analysed"] == 2
    chesscom.fetch_user_games.assert_called_once_with("FileKnight", max=2, perf=perf)
    assert jobs.analyze.call_args_list == [call(archive[i].pgn, player="black") for i in indices]


@pytest.mark.parametrize(("battery", "threads", "pool", "folder", "code", "message"), [
    (True, 1, 2, "copy", "battery", "sync requires AC power"),
    (None, 1, 2, "copy", "unknown_power", "sync requires AC power"),
    (False, 2, 2, "copy", "engine_budget", "CHESS_ENGINE_THREADS"),
    (False, 1, 3, "copy", "engine_budget", "CHESS_ENGINE_POOL_SIZE"),
    (False, 1, 2, None, "missing_data_dir", "--data-dir"),
    (False, 1, 2, "board", "board_requires_yes", "--yes"),
])
def test_refusal_precedes_fetch_and_engine(archive, tmp_path, battery, threads, pool, folder, code, message, monkeypatch, capsys):
    power.on_battery.return_value = battery
    monkeypatch.setattr(config, "ENGINE_THREADS", threads)
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", pool)
    flags = ["--data-dir", str(tmp_path / folder)] if folder else []
    before = _files(tmp_path)
    assert cli.main(["sync", *flags]) == 2
    assert_refusal(capsys, code, message)
    chesscom.fetch_user_games.assert_not_called()
    jobs.analyze.assert_not_called()
    assert _files(tmp_path) == before


@pytest.mark.parametrize(("maximum", "message"), [("0", "--max must be at least 1"), ("-1", "--max must be zero or greater")])
def test_invalid_window_is_refused_before_fetch(archive, maximum, message, capsys):
    assert run("--max", maximum, "--time-class", "blitz") == 2
    assert_refusal(capsys, "invalid_max", message, "blitz")
    chesscom.fetch_user_games.assert_not_called()
    jobs.analyze.assert_not_called()


def test_cache_cap_counts_only_missing_entries_before_analysis(archive, known, tmp_path, monkeypatch, capsys):
    analysis_cache.store(game_analysis.analyze_game(archive[2].pgn, player="black"))
    monkeypatch.setattr(config, "ANALYSIS_CACHE_MAX", 1)
    before = _files(tmp_path)
    assert run() == 2
    assert_refusal(capsys, "cache_cap", "1 cached reviews + 1 new would pass CHESS_ANALYSIS_CACHE_MAX=1")
    jobs.analyze.assert_not_called()
    engine.shutdown.assert_called_once_with()
    assert _files(tmp_path) == before

    monkeypatch.setattr(config, "ANALYSIS_CACHE_MAX", 2)
    assert run() == 0
    assert summary(capsys) == {"time_class": "rapid", "fetched": 4, "already": 2,
                               "analysed": 1, "from_cache": 1, "failed": [], "stopped": None}
    jobs.analyze.assert_called_once_with(archive[4].pgn, player="white")


def test_power_loss_stops_before_second_game(archive, known, capsys):
    power.on_battery.side_effect = [False, False, True]
    assert run() == 2
    assert summary(capsys) == {"time_class": "rapid", "fetched": 4, "already": 2,
                               "analysed": 1, "from_cache": 0, "failed": [], "stopped": "power"}
    jobs.analyze.assert_called_once_with(archive[2].pgn, player="black")
    engine.shutdown.assert_called_once_with()


def test_failed_game_does_not_stop_the_next_analysis(archive, known, capsys):
    jobs.analyze.side_effect = [RuntimeError("engine failed"), DEFAULT]
    assert run() == 1
    assert summary(capsys) == {"time_class": "rapid", "fetched": 4, "already": 2, "analysed": 1, "from_cache": 0,
                               "failed": [{"url": archive[2].url, "error": "engine failed"}], "stopped": None}
    assert history.load_records()[-1]["game_url"] == archive[4].url
    engine.shutdown.assert_called_once_with()


def test_unrecorded_game_fails_and_is_retried_from_cache(archive, monkeypatch, capsys):
    newest = archive[4]
    failed = {"time_class": "rapid", "fetched": 1, "already": 0, "analysed": 0, "from_cache": 0,
              "failed": [{"url": newest.url, "error": "not recorded"}], "stopped": None}
    with monkeypatch.context() as patch:
        patch.setattr(history, "record_game", Mock(side_effect=OSError("disk full")))
        assert run("--max", "1") == 1
        assert summary(capsys) == failed
        jobs.analyze.assert_called_once_with(newest.pgn, player="white")
        jobs.analyze.reset_mock()
        assert run("--max", "1") == 1
        assert summary(capsys) == failed
        assert history.load_records() == []
    assert run("--max", "1") == 0
    assert summary(capsys) == {**failed, "from_cache": 1, "failed": []}
    record, = history.load_records()
    assert (record["game_id"], record["reviewed_side"]) == analysis_cache.key_from_pgn(newest.pgn, "white")
    jobs.analyze.assert_not_called()


def test_fetch_error_writes_nothing(archive, tmp_path, capsys):
    chesscom.fetch_user_games.side_effect = chesscom.ChesscomError("archive unavailable")
    before = _files(tmp_path)
    assert run() == 2
    assert_refusal(capsys, "fetch_error", "archive unavailable")
    jobs.analyze.assert_not_called()
    engine.shutdown.assert_called_once_with()
    assert _files(tmp_path) == before


def test_route_submits_new_games_newest_first(archive, known, monkeypatch):
    start = Mock()
    monkeypatch.setattr(jobs, "start_batch", start)
    client = TestClient(create_app())
    response = client.post("/api/sync/chesscom", json={"max": 6})
    assert response.status_code == 200
    assert response.json() == {"status": "pending", "total_checked": 6, "new_games": 4,
                               "first_pgn": archive[5].pgn, "first_side": "white", "self_handle": "clockrook"}
    start.assert_called_once_with([archive[i].pgn for i in (5, 4, 3, 2)], ["white", "white", "white", "black"],
                                  self_handle="clockrook", platform="chesscom")
    chesscom.fetch_user_games.assert_called_once_with("clockrook", max=6, perf=None)
