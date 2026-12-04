import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import DEFAULT, Mock, call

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


def game(day, moves, side="white", speed="rapid"):
    white, black = ("ClockRook", "FileKnight") if side == "white" else ("FileKnight", "ClockRook")
    url = f"https://www.chess.com/game/live/{1000000 + day}"
    pgn = (
        f'[Site "{url}"]\n'
        f'[White "{white}"]\n[Black "{black}"]\n[UTCDate "2026.11.{day:02}"]\n'
        f'[TimeControl "{300 if speed == "blitz" or day == 5 else 600}"]\n\n{moves} *\n'
    )
    return chesscom._summary_from_json({
        "url": url, "pgn": pgn, "time_class": speed, "rated": day % 2 == 0,
        "white": {"username": white}, "black": {"username": black},
        "end_time": int(datetime(2026, 11, day, 12, tzinfo=timezone.utc).timestamp()),
        "accuracies": {"white": 80.25 + day, "black": 75.5 - day},
    })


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
        call(archive[i].pgn, player=side, metadata=history.chesscom_metadata(vars(archive[i])))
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
        call(archive[i].pgn, player="black", metadata=history.chesscom_metadata(vars(archive[i]))) for i in indices
    ]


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


@pytest.mark.parametrize(("setting", "value"), [("ENGINE_THREADS", 2), ("ENGINE_POOL_SIZE", 3)])
def test_allow_battery_enforces_engine_budget(archive, setting, value, monkeypatch, capsys):
    power.on_battery.return_value = True
    monkeypatch.setattr(config, setting, value)
    assert run("--allow-battery", "--max", "1") == 2
    assert_refusal(capsys, "engine_budget", f"CHESS_{setting}", allow_battery=True)
    chesscom.fetch_user_games.assert_not_called()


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
    jobs.analyze.assert_called_once_with(archive[4].pgn, player="white", metadata=history.chesscom_metadata(vars(archive[4])))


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
    jobs.analyze.assert_called_once_with(archive[2].pgn, player="black", metadata=history.chesscom_metadata(vars(archive[2])))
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
        jobs.analyze.assert_called_once_with(newest.pgn, player="white", metadata=history.chesscom_metadata(vars(newest)))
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
    monkeypatch.setattr(analysis_cache, "read", Mock(side_effect=AssertionError))
    original = _files(tmp_path)
    accuracies = newest.accuracies
    newest.accuracies = None
    assert run("--max", "1") == 0
    assert summary(capsys)["filled"] == 0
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
