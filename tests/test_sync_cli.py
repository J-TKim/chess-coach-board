import json
import os
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import DEFAULT, Mock, call

import chess
import httpx
import pytest
from fastapi.testclient import TestClient

from server import config
from server.core import analysis_cache, chesscom, engine, game_analysis, history, power
from server.core.session import ReviewSession
from server.insights import __main__ as cli
from server.web import jobs
from server.web.app import create_app
from test_attempts_golden import _files
from test_insights_cli import _fake_eval


def game_object(day, moves, side="white", speed="rapid"):
    white, black = ("ClockRook", "FileKnight") if side == "white" else ("FileKnight", "ClockRook")
    url = f"https://www.chess.com/game/live/{1000000 + day}"
    pgn = (
        f'[Site "{url}"]\n'
        f'[White "{white}"]\n[Black "{black}"]\n[UTCDate "2026.11.{day:02}"]\n'
        f'[TimeControl "{300 if speed == "blitz" or day == 5 else 600}"]\n\n{moves} *\n'
    )
    return {
        "url": url, "pgn": pgn, "time_class": speed, "rated": day % 2 == 0,
        "white": {"username": white}, "black": {"username": black},
        "end_time": int(datetime(2026, 11, day, 12, tzinfo=timezone.utc).timestamp()),
        "accuracies": {"white": 80.25 + day, "black": 75.5 - day},
    }


def game(*args, **kwargs):
    return chesscom._summary_from_json(game_object(*args, **kwargs))


def assert_recorded_metadata(record, game):
    assert record["rated"] is game.rated
    assert record["accuracies"] == game.accuracies
    assert record["time_class"] == game.speed
    assert record["end_time"] == game.end_time
    cached = analysis_cache.read(record["game_id"], record["reviewed_side"])
    assert cached.headers["Site"] == record["game_url"]
    assert record["coach_summary"] == history.coach_summary(cached)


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
    monkeypatch.setattr(engine, "sweep", Mock())
    monkeypatch.setattr(chesscom.httpx, "get", Mock(side_effect=AssertionError("a request to Chess.com")))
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


def assert_refusal(capsys, code, message, time_class="rapid", **fields):
    captured = capsys.readouterr()
    error = captured.err.splitlines()[-1]
    assert error.startswith("error: ") and message in error
    line, = captured.out.splitlines()
    assert json.loads(line) == {"time_class": time_class, "refused": code, "message": error, **fields}


def test_dry_run_previews_new_games_on_battery(archive, known, tmp_path, capsys, monkeypatch):
    power.on_battery.return_value = True
    monkeypatch.setattr(config, "ENGINE_THREADS", 2)
    monkeypatch.setattr(config, "move_legacy_data_dir", Mock(side_effect=AssertionError))
    before = _files(tmp_path)
    assert cli.main(["sync", "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "time_class": "rapid", "fetched": 4, "already": 2, "would_fill": 2,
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


def test_allow_battery_dry_run(archive, tmp_path, capsys):
    power.on_battery.return_value = True
    flags = ["sync", "--dry-run", "--max", "1"]
    before = _files(tmp_path)
    assert cli.main(flags) == 0
    preview = json.loads(capsys.readouterr().out)
    assert cli.main([*flags, "--allow-battery"]) == 0
    assert json.loads(capsys.readouterr().out) == {**preview, "allow_battery": True}
    jobs.analyze.assert_not_called()
    assert _files(tmp_path) == before


@pytest.mark.parametrize(("battery", "reason"), [(True, "battery"), (None, "unknown_power")])
def test_allow_battery_records_one_game(archive, capsys, battery, reason):
    power.on_battery.return_value = battery
    assert run("--max", "1") == 2
    assert_refusal(capsys, reason, "sync requires AC power")

    assert run("--allow-battery", "--max", "1") == 0
    result = summary(capsys)
    assert result["allow_battery"] is True
    assert result["analysed"] == 1
    recorded, = history.load_records()
    assert recorded["game_url"] == archive[4].url
    assert_recorded_metadata(recorded, archive[4])


def test_sync_records_only_new_games_oldest_first_and_skips_them_on_rerun(archive, known, tmp_path, capsys):
    assert run() == 0
    assert summary(capsys) == {"time_class": "rapid", "fetched": 4, "already": 2, "filled": 2,
                               "analysed": 2, "from_cache": 0, "failed": [], "stopped": None}
    assert jobs.analyze.call_args_list == [
        call(archive[i].pgn, player=side, metadata=history.chesscom_metadata(vars(archive[i])), engines=2)
        for i, side in ((2, "black"), (4, "white"))
    ]
    lines = [json.loads(line) for line in Path(history._history_path()).read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 5
    for record, game in zip(lines[:2], archive[:2]):
        assert record["accuracies"] == game.accuracies
        assert record["end_time"] == game.end_time
        assert record["rated"] is game.rated
        assert record["time_class"] == game.speed
        assert "coach_summary" not in record
    assert "accuracies" not in lines[2]
    assert [r["game_url"] for r in lines[-2:]] == [archive[2].url, archive[4].url]
    for record, game in zip(lines[-2:], (archive[2], archive[4])):
        assert_recorded_metadata(record, game)
    assert lines[-1]["time_class"] != lines[-1]["speed"]
    engine.shutdown.assert_called_once_with()

    before = _files(tmp_path)
    jobs.analyze.reset_mock()
    assert run() == 0
    assert summary(capsys) == {"time_class": "rapid", "fetched": 4, "already": 4, "filled": 0,
                               "analysed": 0, "from_cache": 0, "failed": [], "stopped": None}
    jobs.analyze.assert_not_called()
    assert _files(tmp_path) == before


@pytest.mark.parametrize("has_end_date", [True, False])
def test_sync_leaves_export_time_class_empty_until_the_archive_returns(monkeypatch, capsys, has_end_date):
    source = game(5, "1. c4 c5")
    pgn = '[EndTime "12:00:00"]\n' + source.pgn
    if has_end_date:
        pgn = '[EndDate "2026.11.05"]\n' + pgn
    assert chesscom._summary_from_pgn_game(pgn).end_time == source.end_time
    index = f"{config.CHESSCOM_API_BASE}/pub/player/clockrook/games/archives"
    month = "https://archive.example/clockrook/2026/11"
    responses = {
        index: httpx.Response(200, json={"archives": [month]}),
        month: httpx.Response(404, text="Internal error"),
        f"{month}/pgn": httpx.Response(200, text=pgn),
    }
    monkeypatch.setattr(chesscom.httpx, "get", lambda url, **kwargs: responses[url])

    assert run("--time-class", "blitz") == 0
    assert summary(capsys)["analysed"] == 1
    recorded, = history.load_records()
    assert recorded["speed"] == "blitz"
    assert "time_class" not in recorded
    assert recorded.get("end_time") == (source.end_time if has_end_date else None)

    assert run("--time-class", "blitz") == 0
    assert summary(capsys)["filled"] == 0
    assert history.load_records() == [recorded]

    responses[month] = httpx.Response(200, json={"games": [{
        "url": source.url, "pgn": pgn, "rated": False, "time_class": "rapid",
        "white": {"username": source.white}, "black": {"username": source.black}, "end_time": source.end_time,
    }]})
    assert run("--time-class", "rapid") == 0
    result = summary(capsys)
    assert (result["already"], result["filled"], result["analysed"]) == (1, 1, 0)
    assert history.load_records() == [dict(recorded, rated=False, time_class="rapid", end_time=source.end_time)]
    jobs.analyze.assert_called_once()


@pytest.mark.parametrize(("time_class", "perf", "indices"), [("blitz", "blitz", [3, 5]), ("all", None, [4, 5])])
def test_options_limit_the_fetch_window(archive, time_class, perf, indices, capsys, monkeypatch):
    monkeypatch.setattr(config, "CHESSCOM_USERNAME", "ElsewherePawn")
    assert run("--time-class", time_class, "--max", "2", "--user", "FileKnight") == 0
    assert summary(capsys)["analysed"] == 2
    chesscom.fetch_user_games.assert_called_once_with("FileKnight", max=2, perf=perf)
    assert jobs.analyze.call_args_list == [
        call(archive[i].pgn, player="black", metadata=history.chesscom_metadata(vars(archive[i])), engines=2)
        for i in indices
    ]


@pytest.mark.parametrize(("battery", "threads", "folder", "code", "message"), [
    (True, 1, "copy", "battery", "sync requires AC power"),
    (None, 1, "copy", "unknown_power", "sync requires AC power"),
    (False, 2, "copy", "engine_budget", "CHESS_ENGINE_THREADS"),
    (False, 1, None, "missing_data_dir", "--data-dir"),
    (False, 1, "board", "board_requires_yes", "--yes"),
])
def test_refusal_precedes_fetch_and_engine(archive, tmp_path, battery, threads, folder, code, message, monkeypatch, capsys):
    power.on_battery.return_value = battery
    monkeypatch.setattr(config, "ENGINE_THREADS", threads)
    flags = ["--data-dir", str(tmp_path / folder)] if folder else []
    before = _files(tmp_path)
    assert cli.main(["sync", *flags]) == 2
    assert_refusal(capsys, code, message)
    chesscom.fetch_user_games.assert_not_called()
    jobs.analyze.assert_not_called()
    assert _files(tmp_path) == before


@pytest.mark.parametrize("maximum", ["0", "-1"])
def test_invalid_window_is_refused_before_fetch(archive, maximum, capsys):
    assert run("--max", maximum, "--time-class", "blitz") == 2
    assert_refusal(capsys, "invalid_max", "--max must be 1 or greater", "blitz")
    chesscom.fetch_user_games.assert_not_called()
    jobs.analyze.assert_not_called()


@pytest.mark.parametrize("flags", [[], ["--max", "2"], ["--max", "0"], ["--dry-run", "--max", "2"]])
def test_allow_battery_requires_max_one(archive, flags, capsys):
    power.on_battery.return_value = True
    assert run("--allow-battery", *flags) == 2
    assert_refusal(capsys, "invalid_max", "--allow-battery needs --max 1", allow_battery=True)
    chesscom.fetch_user_games.assert_not_called()


@pytest.mark.parametrize("flags", [[], ["--allow-battery"]])
def test_sync_limits_the_threads_of_an_engine_but_not_the_engines(archive, flags, monkeypatch, capsys):
    power.on_battery.return_value = bool(flags)
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", 8)
    monkeypatch.setattr(config, "ENGINE_THREADS", 2)
    assert run("--max", "1", *flags) == 2
    refusal = json.loads(capsys.readouterr().out)
    assert (refusal["refused"], refusal["message"]) == ("engine_budget", "error: sync requires CHESS_ENGINE_THREADS <= 1")
    chesscom.fetch_user_games.assert_not_called()

    monkeypatch.setattr(config, "ENGINE_THREADS", 1)
    assert run("--max", "1", *flags) == 0
    assert summary(capsys)["analysed"] == 1
    fens = [chess.STARTING_FEN, "rnbqkbnr/pppppppp/8/8/2P5/8/PP1PPPPP/RNBQKBNR b KQkq - 0 1",
            "rnbqkbnr/pp1ppppp/8/2p5/2P5/8/PP1PPPPP/RNBQKBNR w KQkq - 0 2"]
    engine.sweep.assert_called_once_with(fens, depth=config.SWEEP_DEPTH, engines=8)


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
    assert summary(capsys) == {"time_class": "rapid", "fetched": 4, "already": 2, "filled": 2,
                               "analysed": 1, "from_cache": 1, "failed": [], "stopped": None}
    jobs.analyze.assert_called_once_with(
        archive[4].pgn, player="white", metadata=history.chesscom_metadata(vars(archive[4])), engines=2,
    )


def test_allow_battery_enforces_cache_cap(archive, tmp_path, monkeypatch, capsys):
    power.on_battery.return_value = True
    analysis_cache.store(game_analysis.analyze_game(archive[2].pgn, player="black"))
    monkeypatch.setattr(config, "ANALYSIS_CACHE_MAX", 1)
    before = _files(tmp_path)
    assert run("--allow-battery", "--max", "1") == 2
    assert_refusal(capsys, "cache_cap", "1 cached reviews + 1 new would pass CHESS_ANALYSIS_CACHE_MAX=1",
                   allow_battery=True)
    jobs.analyze.assert_not_called()
    assert _files(tmp_path) == before


def test_power_loss_stops_before_second_game(archive, known, capsys):
    power.on_battery.side_effect = [False, False, True]
    assert run() == 2
    assert summary(capsys) == {"time_class": "rapid", "fetched": 4, "already": 2, "filled": 2,
                               "analysed": 1, "from_cache": 0, "failed": [], "stopped": "power"}
    jobs.analyze.assert_called_once_with(
        archive[2].pgn, player="black", metadata=history.chesscom_metadata(vars(archive[2])), engines=2,
    )
    engine.shutdown.assert_called_once_with()


def test_allow_battery_finishes_after_power_loss_during_fetch(archive, capsys):
    def fetch(username, max, *, perf):
        power.on_battery.return_value = True
        return [archive[4]]

    chesscom.fetch_user_games.side_effect = fetch
    assert run("--allow-battery", "--max", "1") == 0
    result = summary(capsys)
    assert result["stopped"] is None
    assert result["analysed"] == 1


def test_fill_error_preserves_power_stop_exit_code(known, monkeypatch, capsys):
    power.on_battery.side_effect = [False, False, True]
    monkeypatch.setattr(cli, "write_lines", Mock(side_effect=RuntimeError("history changed")))
    assert run() == 2
    result = summary(capsys)
    assert result["stopped"] == "power"
    assert result["fill_error"] == "history changed"


def test_failed_game_does_not_stop_the_next_analysis(archive, known, capsys):
    jobs.analyze.side_effect = [RuntimeError("engine failed"), DEFAULT]
    assert run() == 1
    assert summary(capsys) == {"time_class": "rapid", "fetched": 4, "already": 2, "filled": 2, "analysed": 1, "from_cache": 0,
                               "failed": [{"url": archive[2].url, "error": "engine failed"}], "stopped": None}
    assert history.load_records()[-1]["game_url"] == archive[4].url
    engine.shutdown.assert_called_once_with()


def test_unrecorded_game_fails_and_is_retried_from_cache(archive, monkeypatch, capsys):
    newest = archive[4]
    failed = {"time_class": "rapid", "fetched": 1, "already": 0, "filled": 0, "analysed": 0, "from_cache": 0,
              "failed": [{"url": newest.url, "error": "not recorded"}], "stopped": None}
    with monkeypatch.context() as patch:
        patch.setattr(history, "record_game", Mock(side_effect=OSError("disk full")))
        assert run("--max", "1") == 1
        assert summary(capsys) == failed
        jobs.analyze.assert_called_once_with(
            newest.pgn, player="white", metadata=history.chesscom_metadata(vars(newest)), engines=2,
        )
        jobs.analyze.reset_mock()
        assert run("--max", "1") == 1
        assert summary(capsys) == failed
        assert history.load_records() == []
    assert run("--max", "1") == 0
    assert summary(capsys) == {**failed, "from_cache": 1, "failed": []}
    record, = history.load_records()
    assert (record["game_id"], record["reviewed_side"]) == analysis_cache.key_from_pgn(newest.pgn, "white")
    assert_recorded_metadata(record, newest)
    jobs.analyze.assert_not_called()


def test_fetch_error_writes_nothing(archive, tmp_path, capsys):
    chesscom.fetch_user_games.side_effect = chesscom.ChesscomError("archive unavailable")
    before = _files(tmp_path)
    assert run() == 2
    assert_refusal(capsys, "fetch_error", "archive unavailable")
    jobs.analyze.assert_not_called()
    engine.shutdown.assert_called_once_with()
    assert _files(tmp_path) == before


def test_allow_battery_reports_fetch_error(archive, capsys):
    power.on_battery.return_value = True
    chesscom.fetch_user_games.side_effect = chesscom.ChesscomError("archive unavailable")
    assert run("--allow-battery", "--max", "1") == 2
    assert_refusal(capsys, "fetch_error", "archive unavailable", allow_battery=True)


@pytest.mark.parametrize("old_fields", [{}, {"coach_summary": None, "accuracies": None}])
def test_fill_coach_summary_from_cached_review(archive, tmp_path, capsys, old_fields):
    newest = archive[4]
    session = game_analysis.analyze_game(newest.pgn, player="white")
    analysis_cache.store(session)
    metadata = history.chesscom_metadata(vars(newest))
    record = {"game_id": history._game_id(session), "reviewed_side": session.player, **metadata, **old_fields}
    history.append_record(record)
    expected = history.coach_summary(session)
    assert isinstance(expected, str)

    before = _files(tmp_path)
    assert run("--max", "1", "--dry-run") == 0
    assert json.loads(capsys.readouterr().out) == {
        "time_class": "rapid", "fetched": 1, "already": 1, "would_fill": 1, "would_analyse": [],
    }
    assert _files(tmp_path) == before

    assert run("--max", "1") == 0
    assert summary(capsys)["filled"] == 1
    assert history.load_records() == [{**record, **metadata, "coach_summary": expected}]
    once = _files(tmp_path)
    assert run("--max", "1") == 0
    assert summary(capsys)["filled"] == 0
    assert _files(tmp_path) == once
    jobs.analyze.assert_not_called()


def test_coach_summary_failure_reports_fill_error_and_preserves_history(archive, monkeypatch, capsys):
    newest = archive[4]
    session = game_analysis.analyze_game(newest.pgn, player="white")
    analysis_cache.store(session)
    history.append_record({"game_id": history._game_id(session), "reviewed_side": session.player, "game_url": newest.url})
    path = Path(history._history_path())
    before = path.read_bytes()
    monkeypatch.setattr(history, "coach_summary", Mock(side_effect=IndexError("missing tag")))

    assert run("--max", "1") == 1
    assert summary(capsys) == {
        "time_class": "rapid", "fetched": 1, "already": 1, "analysed": 0, "from_cache": 0, "failed": [],
        "stopped": None, "filled": 0, "fill_error": f"coach summary failed for {newest.url}: missing tag",
    }
    assert path.read_bytes() == before


def test_fill_skips_missing_session_and_none_coach_summary(archive, tmp_path, capsys, monkeypatch):
    for game in (archive[3], archive[5]):
        game_id, side = analysis_cache.key_from_pgn(game.pgn, self_handle="clockrook")
        history.append_record({"game_id": game_id, "reviewed_side": side, **history.chesscom_metadata(vars(game))})
    clean = ReviewSession(pgn=archive[5].pgn, player="white", timeline=[{"move_uci": "a2a3"}, {"move_uci": "a7a6"}])
    analysis_cache.store(clean)
    coach = Mock(return_value=None)
    monkeypatch.setattr(history, "coach_summary", coach)

    before = _files(tmp_path)
    assert run("--time-class", "blitz") == 0
    assert summary(capsys)["filled"] == 0
    coach.assert_called_once_with(clean)
    assert _files(tmp_path) == before


@pytest.fixture
def timed_game(archive):
    source = archive[4]
    moves = ("1. c4 {[%clk 0:04:59]} c5 {[%clk 0:04:57]} "
             "2. Nc3 {[%clk 0:04:40]} Nc6 {[%clk 0:04:44]} 3. g3 {[%clk 0:04:35]}")
    source.pgn = source.pgn.replace("1. c4 c5", moves).replace('"300"', '"300+2"')
    return source


def cache_review(source, pgn, side="white"):
    session = game_analysis.analyze_game(pgn, player=side)
    session.current_index = 1
    session.explore_fen = session.all_moves[0].fen_after
    session.coach_ai_text = "Saved coaching note"
    analysis_cache.store(session)
    return history.build_game_record(session, metadata=history.chesscom_metadata(vars(source)),
                                     coach_summary="Saved coach summary")


def review_path(record):
    return Path(analysis_cache._path(record["game_id"], record["reviewed_side"]))


def test_cache_update_changes_only_pgn_headers_and_clocks_by_ply(timed_game, monkeypatch):
    record = cache_review(timed_game, timed_game.pgn)
    path = review_path(record)
    expected = json.loads(path.read_bytes())
    expected["extra"] = {"version": 3}
    expected["session"]["extra"] = "preserve this"
    expected["session"]["all_moves"][0]["extra"] = [1, 2]
    path.write_text(json.dumps(expected), encoding="utf-8")

    session = analysis_cache.read(record["game_id"], record["reviewed_side"])
    session.pgn = '[Timezone "UTC"]\n' + session.pgn
    session.headers["Timezone"] = "UTC"
    session.timeline.clear()
    expected["session"].update(pgn=session.pgn, headers=session.headers)
    clocks = {1: (295.0, None, 7.0), 3: (278.0, 297.0, 19.0), 5: (275.0, 284.0, 5.0)}
    for field in ("all_moves", "mistakes"):
        reviews = getattr(session, field)
        reviews.reverse()
        for review in reviews:
            review.clock_after, review.opp_clock, review.seconds_spent = clocks[review.ply]
            review.eval_after = -1234.0
        for move in expected["session"][field]:
            move["clock_after"], move["opp_clock"], move["seconds_spent"] = clocks[move["ply"]]
    monkeypatch.setattr(analysis_cache, "_prune", Mock())

    analysis_cache.update(record["game_id"], record["reviewed_side"], session)
    assert json.loads(path.read_bytes()) == expected
    analysis_cache._prune.assert_not_called()


@pytest.mark.parametrize(("archive_pgn", "unparsable"), [
    ("", False), (None, False), ("; no game\n", True), ("1. e5 *", True),
])
def test_sync_fills_metadata_and_coach_text_without_usable_archive_pgn(timed_game, archive_pgn, unparsable, capsys):
    record = cache_review(timed_game, timed_game.pgn)
    record.pop("accuracies")
    record.pop("coach_summary")
    history.append_record(record)
    before = review_path(record).read_bytes()
    coach = history.coach_summary(analysis_cache.read(record["game_id"], record["reviewed_side"]))
    assert isinstance(coach, str)
    timed_game.pgn = archive_pgn
    issues = {"archive_unparsable": [timed_game.game_id]} if unparsable else {}

    assert run("--max", "1", "--dry-run") == 0
    assert json.loads(capsys.readouterr().out) == {
        "time_class": "rapid", "fetched": 1, "already": 1, "would_fill": 1, "would_analyse": [], **issues,
    }
    assert run("--max", "1") == 0
    assert summary(capsys) == {"time_class": "rapid", "fetched": 1, "already": 1, "filled": 1, "analysed": 0,
                               "from_cache": 0, "failed": [], "stopped": None, **issues}
    assert history.load_records() == [dict(record, accuracies=timed_game.accuracies, coach_summary=coach)]
    assert review_path(record).read_bytes() == before


def test_sync_fills_headerless_paste_by_moves_and_side(timed_game, capsys):
    pasted = timed_game.pgn.split("\n\n", 1)[1]
    timed_game.pgn = '[Result "1-0"]\n' + timed_game.pgn.replace(" *\n", " 1-0\n")
    record = cache_review(timed_game, pasted)
    assert record["game_url"] is None
    metadata = history.chesscom_metadata(vars(timed_game))
    for key in (*metadata, "coach_summary"):
        del record[key]
    history.append_record(record)
    before = review_path(record).read_bytes()
    coach = history.coach_summary(analysis_cache.read(record["game_id"], record["reviewed_side"]))
    assert isinstance(coach, str)

    assert run("--max", "1") == 0
    assert summary(capsys) == {"time_class": "rapid", "fetched": 1, "already": 1, "filled": 1, "analysed": 0,
                               "from_cache": 0, "failed": [], "stopped": None}
    expected = dict(record, **metadata, coach_summary=coach)
    assert Path(history._history_path()).read_text(encoding="utf-8").splitlines() == [json.dumps(expected, ensure_ascii=False)]
    assert review_path(record).read_bytes() == before
    jobs.analyze.assert_not_called()


@pytest.mark.parametrize("placeholder", [None, "", "?", "*", "????.??.??"])
def test_sync_skips_only_the_copy_with_an_unknown_rating(timed_game, placeholder, capsys):
    stored = timed_game.pgn if placeholder is None else f'[WhiteElo "{placeholder}"]\n' + timed_game.pgn
    timed_game.pgn = '[WhiteElo "1500"]\n' + timed_game.pgn
    session_pgn = '[BlackElo "1475"]\n' + timed_game.pgn.replace("0:04:59", "0:04:53")
    record = cache_review(timed_game, session_pgn)
    record["pgn"] = stored
    history.append_record(record)

    assert run("--max", "1") == 0
    assert summary(capsys) == {"time_class": "rapid", "fetched": 1, "already": 1, "filled": 0, "analysed": 0,
                               "from_cache": 0, "failed": [], "stopped": None, "pgn_repaired": [timed_game.game_id]}
    assert history.load_records() == [record]
    session = analysis_cache.read(record["game_id"], record["reviewed_side"])
    assert session.pgn == timed_game.pgn.replace("\n\n", '\n[BlackElo "1475"]\n\n')
    assert session.headers["BlackElo"] == "1475"
    assert session.all_moves[0].clock_after == 299.0


@pytest.mark.parametrize(("old", "correct"), [("0:04:55", "0:04:59"), ("0:01:14", "0:04:44")])
def test_sync_repairs_clock_token_once(timed_game, old, correct, tmp_path, monkeypatch, capsys):
    record = cache_review(timed_game, timed_game.pgn.replace(correct, old))
    record.pop("accuracies")
    history.append_record(record)
    path = review_path(record)
    expected_cache = json.loads(path.read_bytes())
    expected_session = expected_cache["session"]
    expected_session["pgn"] = timed_game.pgn
    clocks = {1: (299.0, None, 3.0), 3: (280.0, 297.0, 21.0), 5: (275.0, 284.0, 7.0)}
    assert [m["ply"] for m in expected_session["mistakes"]] == [1, 5]
    for move in expected_session["all_moves"] + expected_session["mistakes"]:
        move["clock_after"], move["opp_clock"], move["seconds_spent"] = clocks[move["ply"]]
    expected_record = dict(deepcopy(record), pgn=timed_game.pgn, accuracies=timed_game.accuracies)
    for mistake in expected_record["mistakes"]:
        mistake["clock_after"], mistake["opp_clock"], _ = clocks[mistake["ply"]]
    monkeypatch.setattr(config, "COACH_AI_PERSIST", False)

    assert run("--max", "1") == 0
    expected = {"time_class": "rapid", "fetched": 1, "already": 1, "filled": 1, "analysed": 0,
                "from_cache": 0, "failed": [], "stopped": None}
    assert summary(capsys) == {**expected, "pgn_repaired": [timed_game.game_id]}
    assert path.read_bytes() == json.dumps(expected_cache).encode()
    assert history.load_records() == [expected_record]

    before = _files(tmp_path)
    assert run("--max", "1") == 0
    assert summary(capsys) == {**expected, "filled": 0}
    assert _files(tmp_path) == before
    jobs.analyze.assert_not_called()


@pytest.mark.parametrize("headers", [
    {"UTCDate": "2026.11.05", "UTCTime": "11:54:12", "EndDate": "2026.11.05", "EndTime": "12:00:00"},
    {"Timezone": "UTC"},
    {"ECOUrl": "https://example.org/openings/english"},
])
def test_sync_restores_archive_headers_by_moves_and_side(timed_game, headers, capsys):
    stored = timed_game.pgn.replace('[UTCDate "2026.11.05"]\n', "")
    timed_game.pgn = "".join(f'[{name}   "{value}"]\r\n' for name, value in headers.items()) + stored
    record = cache_review(timed_game, stored)
    record.pop("game_url")
    history.append_record(record)

    assert run("--max", "1") == 0
    assert summary(capsys)["pgn_repaired"] == [timed_game.game_id]
    assert history.load_records() == [dict(record, pgn=timed_game.pgn)]
    session = analysis_cache.read(record["game_id"], record["reviewed_side"])
    assert session.pgn == timed_game.pgn
    assert {name: session.headers[name] for name in headers} == headers


@pytest.mark.parametrize(("archive_tag", "stored_tag"), [
    ("", '[Timezone "UTC"]\n'),
    ('[Timezone "?"]\n', '[Timezone "UTC"]\n'),
    ('[Timezone "*"]\n', '[Timezone "?"]\n'),
    ('[Timezone "?"]\n', ""),
])
def test_sync_leaves_stored_headers_alone(timed_game, archive_tag, stored_tag, tmp_path, monkeypatch, capsys):
    history.append_record(cache_review(timed_game, stored_tag + timed_game.pgn))
    timed_game.pgn = archive_tag + timed_game.pgn
    before = _files(tmp_path)
    monkeypatch.setattr(cli, "write_lines", Mock())
    monkeypatch.setattr(analysis_cache, "update", Mock())

    assert run("--max", "1") == 0
    assert summary(capsys) == {"time_class": "rapid", "fetched": 1, "already": 1, "filled": 0, "analysed": 0,
                               "from_cache": 0, "failed": [], "stopped": None}
    cli.write_lines.assert_not_called()
    analysis_cache.update.assert_not_called()
    assert _files(tmp_path) == before


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_clock_repair_keeps_each_copys_tags_and_archive_movetext(timed_game, newline, capsys):
    stale = timed_game.pgn.replace("0:04:59", "0:04:53")
    record = cache_review(timed_game, '[Timezone "Session zone"]\n[Event "Club match"]\n' + stale)
    record["pgn"] = '[Timezone "Record zone"]\n[Event "Practice"]\n' + stale
    history.append_record(record)
    headers, moves = timed_game.pgn.split("\n\n", 1)
    headers = headers.replace("\n", newline)
    moves = moves.replace("1. c4", "1.  c4").replace("2. Nc3", "\r\n2. Nc3").rstrip() + "  \r\n"
    timed_game.pgn = headers + newline * 2 + moves

    assert run("--max", "1") == 0
    assert summary(capsys)["pgn_repaired"] == [timed_game.game_id]
    updated, = history.load_records()
    session = analysis_cache.read(record["game_id"], record["reviewed_side"])
    for pgn, zone, event in ((updated["pgn"], "Record zone", "Practice"), (session.pgn, "Session zone", "Club match")):
        block, movetext = pgn.split(newline * 2, 1)
        assert block == newline.join([headers, f'[Timezone "{zone}"]', f'[Event "{event}"]'])
        assert movetext.encode() == moves.encode()
    assert session.headers["Timezone"] == "Session zone"
    assert session.headers["Event"] == "Club match"
    assert session.all_moves[0].clock_after == 299.0


def test_clock_repair_round_trips_escaped_header_values(timed_game, capsys):
    tag = r'[Annotator "The \"Rook\" at A\\B"]'
    stored = tag + '\n[Stage "?"]\n' + timed_game.pgn.replace("0:04:59", "0:04:53")
    record = cache_review(timed_game, stored)
    history.append_record(record)
    os.utime(history._history_path(), (1700000000, 1700000000))  # the repair keeps the size, so only the time shows it
    timed_game.pgn = '[Stage "*"]\n[Annotator "?"]\n' + timed_game.pgn

    assert run("--max", "1") == 0
    assert summary(capsys)["pgn_repaired"] == [timed_game.game_id]
    updated, = history.load_records()
    assert updated["pgn"].startswith('[Stage "?"]\n' + tag + "\n")
    session = analysis_cache.read(record["game_id"], record["reviewed_side"])
    assert session.pgn == updated["pgn"]
    value = r'The "Rook" at A\B'
    assert session.headers["Annotator"] == value
    assert cli.parse_repair_pgn(updated["pgn"]).game.headers["Annotator"] == value


@pytest.mark.parametrize(("original", "formatted"), [
    ("1. c4", "1.   c4"), ("\n", "\r\n"), ("\n", "\r"), ("0:04:59", "0:04:59.000"),
    ('[White "ClockRook"]\n[Black "FileKnight"]', '[Black "FileKnight"]\n[White "ClockRook"]'),
])
def test_sync_preserves_equivalent_pgn(timed_game, original, formatted, tmp_path, monkeypatch, capsys):
    history.append_record(cache_review(timed_game, timed_game.pgn))
    timed_game.pgn = timed_game.pgn.replace(original, formatted)
    before = _files(tmp_path)
    monkeypatch.setattr(cli, "write_lines", Mock())
    monkeypatch.setattr(analysis_cache, "update", Mock())

    assert run("--max", "1") == 0
    assert summary(capsys) == {"time_class": "rapid", "fetched": 1, "already": 1, "filled": 0, "analysed": 0,
                               "from_cache": 0, "failed": [], "stopped": None}
    cli.write_lines.assert_not_called()
    analysis_cache.update.assert_not_called()
    assert _files(tmp_path) == before


@pytest.mark.parametrize(("different", "missing"), [
    ("record", None), ("session", None), ("session", "accuracies"), ("session", "coach_summary"),
])
def test_sync_repairs_only_the_affected_copy(timed_game, different, missing, tmp_path, capsys):
    timed_game.pgn = '[Timezone "UTC"]\n' + timed_game.pgn
    formatted = timed_game.pgn.rstrip()
    stale = formatted.replace('[Timezone "UTC"]', '[Timezone "GMT"]')
    record = cache_review(timed_game, stale if different == "session" else formatted)
    record["pgn"] = stale if different == "record" else formatted
    if missing:
        del record[missing]
    history.append_record(record)
    before = _files(tmp_path)
    history_dir = Path(history._history_path()).parent
    history_before = _files(history_dir)
    cache_before = review_path(record).read_bytes()
    fills = int(different == "record" or missing is not None)

    assert run("--max", "1", "--dry-run") == 0
    preview = json.loads(capsys.readouterr().out)
    assert (preview["would_fill"], preview["pgn_repaired"]) == (fills, [timed_game.game_id])
    assert _files(tmp_path) == before

    assert run("--max", "1") == 0
    result = summary(capsys)
    assert (result["filled"], result["pgn_repaired"]) == (fills, [timed_game.game_id])
    updated, = history.load_records()
    assert updated["pgn"] == (timed_game.pgn if different == "record" else formatted)
    if missing:
        assert updated[missing] is not None
    if not fills:
        assert _files(history_dir) == history_before
    if different == "record":
        assert review_path(record).read_bytes() == cache_before
    else:
        session = analysis_cache.read(record["game_id"], record["reviewed_side"])
        assert session.pgn == timed_game.pgn
        assert session.headers["Timezone"] == "UTC"


@pytest.mark.parametrize(("old", "correct", "before", "after"), [
    ("0:00:12", "0:04:35", ["hung_piece", "time_trouble", "missed_mate"], ["hung_piece", "missed_mate"]),
    ("0:04:35", "0:00:12", ["hung_piece", "missed_mate"], ["hung_piece", "missed_mate", "time_trouble"]),
    ("0:00:18", "0:00:12", ["hung_piece", "time_trouble", "missed_mate"], ["hung_piece", "time_trouble", "missed_mate"]),
    ("0:00:18", "0:00:12", ["hung_piece", "missed_mate"], ["hung_piece", "missed_mate"]),
])
def test_clock_repair_preserves_motif_order(timed_game, old, correct, before, after, capsys):
    record = cache_review(timed_game, timed_game.pgn.replace("0:04:35", old))
    timed_game.pgn = timed_game.pgn.replace("0:04:35", correct)
    record["mistakes"][-1]["motifs"] = before
    history.append_record(record)
    review_path(record).unlink()

    assert run("--max", "1") == 0
    assert summary(capsys)["filled"] == 1
    updated, = history.load_records()
    assert updated["mistakes"][-1]["motifs"] == after
    assert not review_path(record).exists()


def test_clock_repair_uses_pgn_time_control_for_both_motifs(timed_game, capsys):
    record = cache_review(timed_game, timed_game.pgn.replace("0:04:35", "0:01:30"))
    record["time_control"] = "1800"
    record["mistakes"][-1]["motifs"] = ["hung_piece"]
    history.append_record(record)
    timed_game.pgn = timed_game.pgn.replace("0:04:35", "0:00:25")

    assert run("--max", "1") == 0
    assert summary(capsys)["pgn_repaired"] == [timed_game.game_id]
    updated, = history.load_records()
    assert updated["time_control"] == "1800"
    assert updated["mistakes"][-1]["motifs"] == ["hung_piece", "time_trouble"]


@pytest.mark.parametrize("different", ["record", "session", "both"])
def test_sync_skips_different_moves_under_same_url(timed_game, different, tmp_path, capsys):
    other = timed_game.pgn.replace("3. g3", "3. e3")
    record = cache_review(timed_game, other if different == "both" else timed_game.pgn)
    if different == "record":
        record["pgn"] = other
    if different == "session":
        session = analysis_cache.read(record["game_id"], record["reviewed_side"])
        session.pgn = other
        analysis_cache.store(session)
    record.pop("coach_summary")
    record.pop("accuracies")
    record["game_url"] += "/ "
    history.append_record(record)
    before = _files(tmp_path)

    assert run("--max", "1") == 0
    assert summary(capsys) == {"time_class": "rapid", "fetched": 1, "already": 0, "filled": 0, "analysed": 0,
                               "from_cache": 0, "failed": [], "stopped": None, "pgn_mismatch": [timed_game.game_id]}
    assert _files(tmp_path) == before
    jobs.analyze.assert_not_called()


@pytest.mark.parametrize(("header", "archive_value", "stored_value"), [
    ("TimeControl", "300+2", "600+2"), ("WhiteElo", "1500", "1510"), ("BlackElo", "1450", "1475"),
    ("Result", "1-0", "1/2-1/2"), ("Variant", "Chess", "Standard"), ("White", "ClockRook", "OtherRook"),
    ("Black", "FileKnight", "OtherKnight"), ("SetUp", "1", "0"),
    ("FEN", chess.STARTING_FEN, chess.STARTING_FEN.replace("0 1", "0 2")),
])
@pytest.mark.parametrize("different", ["record", "session"])
def test_sync_flags_derived_field_headers(timed_game, header, archive_value, stored_value, different, tmp_path, capsys):
    rest = "".join(line for line in timed_game.pgn.splitlines(keepends=True) if not line.startswith(f"[{header} "))
    timed_game.pgn = f'[{header} "{archive_value}"]\n' + rest
    other = f'[{header} "{stored_value}"]\n' + rest
    if header == "White":
        other = other.replace('[TimeControl "300+2"]\n', "")
    clock_error = timed_game.pgn.replace("0:04:59", "0:04:53")
    record = cache_review(timed_game, other if different == "session" else clock_error)
    record["pgn"] = other if different == "record" else clock_error
    record.pop("accuracies")
    history.append_record(record)
    before = _files(tmp_path)

    assert run("--max", "1") == 0
    assert summary(capsys) == {"time_class": "rapid", "fetched": 1, "already": 0, "filled": 0, "analysed": 0,
                               "from_cache": 0, "failed": [], "stopped": None, "pgn_mismatch": [timed_game.game_id]}
    assert _files(tmp_path) == before
    jobs.analyze.assert_not_called()


@pytest.mark.parametrize("with_moves", [False, True])
def test_sync_flags_an_unparsable_stored_pgn(timed_game, with_moves, tmp_path, capsys):
    record = cache_review(timed_game, timed_game.pgn.replace("0:04:59", "0:04:53"))
    record["pgn"] = timed_game.pgn.replace(" *", " Ke1 *") if with_moves else "; no game\n"
    del record["accuracies"], record["coach_summary"]
    history.append_record(record)
    before = _files(tmp_path)

    assert run("--max", "1") == 0
    assert summary(capsys) == {"time_class": "rapid", "fetched": 1, "already": 0, "filled": 0, "analysed": 0,
                               "from_cache": 0, "failed": [], "stopped": None, "pgn_mismatch": [timed_game.game_id]}
    assert _files(tmp_path) == before
    jobs.analyze.assert_not_called()


def test_sync_previews_repair_and_mismatch(timed_game, archive, tmp_path, capsys):
    history.append_record(cache_review(timed_game, timed_game.pgn.replace("0:04:59", "0:04:53")))
    other = archive[2]
    history.append_record(cache_review(other, other.pgn.replace("Nf6", "d5"), side="black"))
    before = _files(tmp_path)

    assert run("--max", "2", "--dry-run") == 0
    assert json.loads(capsys.readouterr().out) == {
        "time_class": "rapid", "fetched": 2, "already": 1, "would_analyse": [], "would_fill": 1,
        "pgn_repaired": [timed_game.game_id], "pgn_mismatch": [other.game_id],
    }
    assert _files(tmp_path) == before
    jobs.analyze.assert_not_called()


def test_history_race_prevents_cache_repair(timed_game, monkeypatch, capsys):
    record = cache_review(timed_game, timed_game.pgn.replace("0:04:59", "0:04:53"))
    history.append_record(record)
    before = review_path(record).read_bytes()
    write = cli.write_lines

    def racing_write(*args):
        history.append_record({"game_id": "concurrent"})
        return write(*args)

    monkeypatch.setattr(cli, "write_lines", racing_write)
    monkeypatch.setattr(analysis_cache, "update", Mock())
    assert run("--max", "1") == 1
    result = summary(capsys)
    assert (result["fill_error"], result["filled"]) == ("history changed", 0)
    assert "pgn_repaired" not in result
    assert history.load_records()[0] == record
    assert review_path(record).read_bytes() == before
    analysis_cache.update.assert_not_called()


@pytest.mark.parametrize("power_stop", [False, True])
def test_sync_retries_half_done_repair_after_failed_cache_check(timed_game, monkeypatch, capsys, power_stop):
    record = cache_review(timed_game, timed_game.pgn.replace("0:04:59", "0:04:53"))
    history.append_record(record)
    os.utime(history._history_path(), (1700000000, 1700000000))  # the repair keeps the size, so only the time shows it
    before = review_path(record).read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(analysis_cache, "update", Mock())
        if power_stop:
            patch.setattr(power, "on_battery", Mock(side_effect=[False, True]))
        assert run("--max", "2" if power_stop else "1") == (2 if power_stop else 1)
    result = summary(capsys)
    assert result["stopped"] == ("power" if power_stop else None)
    assert timed_game.game_id in result["fill_error"]
    assert result["filled"] == 1
    assert "pgn_repaired" not in result
    updated, = history.load_records()
    assert updated["pgn"] == timed_game.pgn
    assert review_path(record).read_bytes() == before
    history_dir = Path(history._history_path()).parent
    history_before = _files(history_dir)

    assert run("--max", "1") == 0
    result = summary(capsys)
    assert (result["filled"], result["pgn_repaired"]) == (0, [timed_game.game_id])
    assert _files(history_dir) == history_before
    assert history.load_records() == [updated]
    repaired = analysis_cache.read(record["game_id"], record["reviewed_side"])
    assert repaired.pgn == timed_game.pgn
    assert repaired.all_moves[0].seconds_spent == repaired.mistakes[0].seconds_spent == 3.0
    jobs.analyze.assert_not_called()


@pytest.mark.parametrize("accuracy_field", [b"", b',  "accuracies" : null'])
def test_fill_reserializes_only_the_updated_record(archive, tmp_path, capsys, monkeypatch, accuracy_field):
    newest = archive[4]
    path = Path(history._history_path())
    path.parent.mkdir()
    first = b'  {"game_id":"outside","reviewed_side":"white"}  \r\n\r\n'
    last = b'unreadable line\n{"game_id":"last","reviewed_side":"black"}'
    record = (
        b' {"game_id":"played", "reviewed_side":"white","game_url":"' + newest.url.encode() +
        b'", "rated":true,"end_time":13,"time_class":"blitz"' + accuracy_field + b',"analyzed_at":"earlier",'
        br'"coach_summary":"Then \u2014 \"accuracies\":null","other":{"accuracies":null,"loss":1.00}}'
    )
    before = first + record + b"  \r\n" + last
    path.write_bytes(before)
    write = Mock(wraps=cli.write_lines)
    monkeypatch.setattr(cli, "write_lines", write)
    read = Mock(wraps=analysis_cache.read)
    monkeypatch.setattr(analysis_cache, "read", read)
    original = _files(tmp_path)
    accuracies = newest.accuracies
    newest.accuracies = None
    assert run("--max", "1") == 0
    assert summary(capsys)["filled"] == 0
    read.assert_called_once_with("played", "white")
    write.assert_not_called()
    assert _files(tmp_path) == original

    newest.accuracies = accuracies
    assert run("--max", "1", "--dry-run") == 0
    assert json.loads(capsys.readouterr().out) == {
        "time_class": "rapid", "fetched": 1, "already": 1, "would_fill": 1, "would_analyse": [],
    }
    write.assert_not_called()
    assert _files(tmp_path) == original

    assert run("--max", "1") == 0
    assert summary(capsys)["filled"] == 1
    updated = dict(json.loads(record), accuracies=newest.accuracies)
    assert path.read_bytes() == first + json.dumps(updated, ensure_ascii=False).encode() + b"\r\n" + last
    backup, = path.parent.glob("*.bak")
    assert backup.read_bytes() == before
    once = _files(tmp_path)
    assert run("--max", "1") == 0
    assert summary(capsys)["filled"] == 0
    write.assert_called_once()
    assert _files(tmp_path) == once
    assert chesscom.fetch_user_games.call_count == 4
    jobs.analyze.assert_not_called()


def test_fill_skips_a_different_url_with_the_same_moves_and_side(archive, capsys):
    outside = game(1, "1. c4 c5")
    fetched = archive[4]
    key = analysis_cache.key_from_pgn(outside.pgn, self_handle="clockrook")
    assert key == analysis_cache.key_from_pgn(fetched.pgn, self_handle="clockrook")
    assert outside.url != fetched.url
    analysis_cache.store(game_analysis.analyze_game(outside.pgn, player="white"))
    history.append_record({"game_id": key[0], "reviewed_side": key[1], "game_url": outside.url})
    path = Path(history._history_path())
    original = path.read_bytes()
    assert run("--max", "1") == 0
    assert summary(capsys)["filled"] == 0
    assert path.read_bytes() == original
    assert list(path.parent.glob("*.bak")) == []


def test_append_after_an_unterminated_record_then_fill(archive, capsys):
    history.append_record({"game_id": "early", "game_url": archive[2].url, "reviewed_side": "black"})
    path = Path(history._history_path())
    original = path.read_bytes().rstrip(b"\r\n")
    path.write_bytes(original)
    assert run("--max", "2") == 0
    result = summary(capsys)
    assert (result["filled"], result["analysed"]) == (1, 1)
    updated, new = [json.loads(line) for line in path.read_bytes().splitlines()]
    assert updated["game_id"] == "early" and updated["accuracies"] == archive[2].accuracies
    assert new["game_url"] == archive[4].url
    backup, = path.parent.glob("*.bak")
    assert backup.read_bytes().splitlines() == [original, path.read_bytes().splitlines()[1]]


def test_concurrent_append_refuses_fill_and_retries(archive, capsys, monkeypatch):
    history.append_record({"game_url": archive[4].url, "game_id": "previous", "reviewed_side": "white"})
    path = Path(history._history_path())
    original = path.read_bytes()
    appended = b'{"game_id":"concurrent","reviewed_side":"black"}\n'
    write = cli.write_lines

    def append_then_write(target, lines, size, changed_error):
        with path.open("ab") as fh:
            fh.write(appended)
        return write(target, lines, size, changed_error)

    with monkeypatch.context() as patch:
        patch.setattr(cli, "write_lines", append_then_write)
        assert run("--max", "3") == 1
    assert summary(capsys) == {
        "time_class": "rapid", "fetched": 3, "already": 1, "analysed": 2, "from_cache": 0, "failed": [],
        "stopped": None, "filled": 0, "fill_error": "history changed",
    }
    persisted = path.read_bytes()
    assert persisted.startswith(original) and persisted.endswith(appended)
    first, second = [json.loads(line) for line in persisted[len(original):-len(appended)].splitlines()]
    assert [first["game_url"], second["game_url"]] == [archive[1].url, archive[2].url]
    assert list(path.parent.iterdir()) == [path]
    assert run("--max", "3") == 0
    result = summary(capsys)
    assert (result["filled"], result["analysed"]) == (1, 0)
    assert path.read_bytes().endswith(appended)


@pytest.fixture
def month(monkeypatch):
    # Not in order. The newest are two games without a PGN, a variant and a blitz game. After them comes the game
    # with the lowest number: it ended last of those that count.
    # "analyzed_at" is the same in every run.
    monkeypatch.setattr(history, "_now_iso", lambda: "2026-12-01T12:00:00Z")
    games = [
        game_object(5, "1. c4 c5"), game_object(1, "1. e4 e5"), game_object(3, "1. Nf3 Nf6", "black"),
        game_object(7, "1. b3 b6", speed="blitz"), game_object(2, "1. d4 d5", "black"),
        dict(game_object(6, "1. g3 g6"), rules="chess"), dict(game_object(8, "1. a3 a6"), rules="chess960"),
        dict(game_object(9, "1. h3 h6"), pgn=""), game_object(10, "1. f3 f6"),
    ]
    games[1]["end_time"], games[5]["end_time"] = games[5]["end_time"], games[1]["end_time"]
    del games[0]["accuracies"], games[-1]["pgn"]
    return games


def games_file(folder, games):
    path = folder / "found.json"
    path.write_text(json.dumps(games), encoding="utf-8")
    return str(path)


@pytest.mark.parametrize("flags", [
    [], ["--dry-run"], ["--max", "2"], ["--max", "1", "--allow-battery"], ["--time-class", "blitz"],
    ["--time-class", "all"], ["--time-class", "bullet"], ["--user", "FileKnight"],
])
def test_games_from_a_file_are_synced_like_fetched_ones(month, flags, tmp_path, monkeypatch, capsys):
    power.on_battery.return_value = "--allow-battery" in flags
    user = "FileKnight" if "--user" in flags else "clockrook"
    source = games_file(tmp_path, month)
    index, archive = f"{config.CHESSCOM_API_BASE}/pub/player/{user}/games/archives", "https://archive.example/2026/11"
    responses = {index: httpx.Response(200, json={"archives": [archive]}),
                 archive: httpx.Response(200, json={"games": month})}

    def sync(name, *options):
        folder = tmp_path / name
        folder.mkdir()
        monkeypatch.setattr(config, "DATA_DIR", str(folder))
        for known in month[:3:2]:
            history.append_record({"game_id": known["url"], "reviewed_side": "white", "game_url": known["url"]})
        code = run(*flags, *options)
        result = json.loads(capsys.readouterr().out)
        assert ("seconds" in result) is ("--dry-run" not in flags)
        result.pop("seconds", None)
        return code, result, sorted(_files(folder).values())

    given = sync("given", "--games", source)
    monkeypatch.setattr(chesscom.httpx, "get", lambda url, **kwargs: responses[url])
    assert given == sync("fetched")
    if not flags:
        assert given[:2] == (0, {"time_class": "rapid", "fetched": 5, "already": 2, "filled": 2, "analysed": 3,
                                 "from_cache": 0, "failed": [], "stopped": None})
    if "--allow-battery" in flags:
        assert given[1]["analysed"] == 1


def test_an_empty_list_of_games_is_nothing_to_do(tmp_path, capsys):
    assert run("--games", games_file(tmp_path, [])) == 0
    assert summary(capsys) == {"time_class": "rapid", "fetched": 0, "already": 0, "filled": 0, "analysed": 0,
                               "from_cache": 0, "failed": [], "stopped": None}


NOT_GAMES = {
    "null": None, "text": "1. e4 e5", "list": [], "empty": {},
    **{name: dict(game_object(1, "1. e4 e5"), **change) for name, change in {
        "no url": {"url": None}, "url": {"url": 1000001}, "no end": {"end_time": None},
        "end": {"end_time": "2026-11-01"}, "pgn": {"pgn": ["1. e4 e5"]}, "white": {"white": None},
        "black": {"black": "FileKnight"},
    }.items()},
}
NEEDED = "--games needs a JSON list of Chess.com games: "
BAD_FILES = {
    "missing": (None, "No such file"), "empty": ("", "Expecting value"),
    "cut off": ('[{"url": "https://www', "Unterminated string"),
    "null": ("null", "got NoneType"), "one game": (json.dumps(game_object(1, "1. e4 e5")), "got dict"),
    "milliseconds": (json.dumps([dict(game_object(1, "1. e4 e5"), end_time=1793534400000)]), NEEDED),
    **{f"no game: {name}": (json.dumps([game_object(2, "1. d4 d5"), item]), "item 2 is no game")
       for name, item in NOT_GAMES.items()},
}


@pytest.mark.parametrize(("content", "message"), BAD_FILES.values(), ids=BAD_FILES)
def test_a_bad_games_file_is_refused_before_anything_is_written(content, message, tmp_path, capsys):
    path = tmp_path / "found.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    before = _files(tmp_path)
    for flags, fields in ([], {}), (["--dry-run"], {}), (["--max", "1", "--allow-battery"], {"allow_battery": True}):
        assert run("--games", str(path), *flags) == 2
        assert_refusal(capsys, "games_file", message, **fields)
    jobs.analyze.assert_not_called()
    assert _files(tmp_path) == before


def test_a_games_file_that_is_no_text_is_refused(tmp_path, capsys):
    (tmp_path / "found.json").write_bytes(b'["\xff"]')
    for path in (str(tmp_path / "found.json"), str(tmp_path), ""):
        assert run("--games", path) == 2
        assert_refusal(capsys, "games_file", NEEDED)


def test_route_submits_new_games_newest_first(archive, known, monkeypatch):
    def inline_thread(*, target, args, **kwargs):
        return Mock(start=lambda: target(*args))

    monkeypatch.setattr(jobs, "threading", Mock(Thread=inline_thread))
    monkeypatch.setattr(jobs, "_state", jobs.status())
    monkeypatch.setattr(jobs.session_mod, "_SESSION", None)
    start = Mock(wraps=jobs.start_batch)
    monkeypatch.setattr(jobs, "start_batch", start)
    client = TestClient(create_app())
    response = client.post("/api/sync/chesscom", json={"max": 6})
    assert response.status_code == 200
    assert response.json() == {"status": "pending", "total_checked": 6, "new_games": 4,
                               "first_pgn": archive[5].pgn, "first_side": "white", "self_handle": "clockrook"}
    start.assert_called_once_with([archive[i].pgn for i in (5, 4, 3, 2)], ["white", "white", "white", "black"],
                                  self_handle="clockrook", platform="chesscom",
                                  metadata=[history.chesscom_metadata(vars(archive[i])) for i in (5, 4, 3, 2)])
    chesscom.fetch_user_games.assert_called_once_with("clockrook", max=6, perf=None)
    records = [json.loads(line) for line in Path(history._history_path()).read_text(encoding="utf-8").splitlines()]
    assert len(records) == 7
    for record, index in zip(records[3:], (5, 4, 3, 2)):
        assert record["game_url"] == archive[index].url
        assert_recorded_metadata(record, archive[index])
