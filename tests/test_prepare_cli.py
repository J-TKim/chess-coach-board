import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock

import chess
import pytest

from server import config
from server.core import engine, power, puzzle_safety, puzzle_threats
from server.insights import __main__ as cli, dataset
from test_attempts_golden import _files
from test_insights_sessions import synthetic_game
from test_safety_flow import ITALIAN, SCHOLAR, scholar_game
from test_safety_prepare import held_game


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "_default_data_dir", lambda: str(tmp_path / "board"))
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", 2)
    monkeypatch.setattr(config, "ENGINE_THREADS", 1)
    monkeypatch.setattr(power, "on_battery", Mock(return_value=False))
    monkeypatch.setattr(engine, "analyse", Mock(side_effect=AssertionError("unexpected engine call")))
    monkeypatch.setattr(engine, "shutdown", Mock())
    monkeypatch.setattr(dataset, "load_games", Mock(return_value=([], {})))
    state = tmp_path / "puzzles" / "state.json"
    state.parent.mkdir()
    original = b'{ "attempts": [] }\n'
    state.write_bytes(original)
    yield tmp_path
    assert state.read_bytes() == original


@pytest.fixture
def threats(monkeypatch):
    # Repeating the knights' opening moves puts the mate threat on Black's seventh move.
    newer = synthetic_game(3, "black", ["Nf3", "Nf6", "Ng1", "Ng8"] * 2 + SCHOLAR[:-1])
    blitz = replace(newer, game_id="g5", speed="blitz", played=newer.played + timedelta(days=2))
    games = [synthetic_game(1, "white", ITALIAN[:14]), synthetic_game(4, "white", ITALIAN),
             newer, synthetic_game(2, "white", ITALIAN[:16]), blitz]
    monkeypatch.setattr(dataset, "load_games", lambda: (games, {}))
    puzzle_threats.append_verdicts({"game_id": "g4", "side": "white", "picks": []})


@pytest.fixture
def safety(held_game, monkeypatch):
    newer = scholar_game()
    newer.session.timeline[6]["best_uci"] = "a2a3"
    newer.session.all_moves[-1].comment = "Played line: a3 a6 a4 a5 Qxf7#."
    blitz = replace(newer, game_id="g5", speed="blitz", played=newer.played + timedelta(days=2))
    games = [held_game, newer, blitz]
    monkeypatch.setattr(dataset, "load_games", lambda: (games, {}))
    return games


def test_threats_dry_run_skips_blitz_and_uses_all_timed_lines(data_dir, threats, capsys):
    args = ["prepare", "--mode", "threats", "--max", "2", "--dry-run"]
    expected = {"mode": "threats", "pending": 3, "this_run": 2, "positions": 3,
                "units": ["g3:black 2026-11-05", "g2:white 2026-11-04"], "estimate_seconds": None}
    before = _files(data_dir)
    assert cli.main(args) == 0
    assert json.loads(capsys.readouterr().out) == expected
    assert _files(data_dir) == before

    for seconds, candidates in [(4, 2), (20, 4), (90, 3), (100, 0)]:
        puzzle_threats.append_verdicts({"game_id": "g4", "side": "white", "picks": [],
                                       "seconds": seconds, "candidates": candidates})
    with open(puzzle_threats.verdicts_path(), "ab") as fh:
        fh.write(b'{"seconds":')
    before = _files(data_dir)
    assert cli.main(args) == 0
    assert json.loads(capsys.readouterr().out) == {**expected, "estimate_seconds": 15}
    assert _files(data_dir) == before
    engine.analyse.assert_not_called()
    engine.shutdown.assert_not_called()


def test_safety_dry_run_skips_held_blitz_cards_and_uses_reply_timings(data_dir, safety, capsys):
    args = ["prepare", "--mode", "safety", "--dry-run", "--data-dir", str(data_dir)]
    before = _files(data_dir)
    assert cli.main(args) == 0
    assert json.loads(capsys.readouterr().out) == {
        "mode": "safety", "pending": 2, "this_run": 2, "units": ["g2:black:6", "g1:white:17"], "estimate_seconds": None,
    }
    assert _files(data_dir) == before

    for seconds in [1, 4.5, 20]:
        puzzle_safety.append_reply({"game_id": "g3", "side": "black", "ply": 6}, [], seconds)
    before = _files(data_dir)
    assert cli.main(args) == 0
    assert json.loads(capsys.readouterr().out)["estimate_seconds"] == 9
    assert cli.main([*args, "--max", "1"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "mode": "safety", "pending": 2, "this_run": 1, "units": ["g2:black:6"], "estimate_seconds": 4.5,
    }
    assert _files(data_dir) == before
    engine.analyse.assert_not_called()
    engine.shutdown.assert_not_called()


@pytest.mark.parametrize(("mode", "limit"), [("threats", 15), ("safety", 100)])
def test_default_and_zero_max(mode, limit, held_game, monkeypatch, capsys):
    games = [replace(held_game, game_id=f"g{i}") for i in range(limit + 1)]
    monkeypatch.setattr(dataset, "load_games", lambda: (games, {}))
    args = ["prepare", "--mode", mode, "--dry-run"]
    for flags, count in [([], limit), (["--max", "0"], 0)]:
        assert cli.main([*args, *flags]) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["pending"] == limit + 1
        assert result["this_run"] == len(result["units"]) == count


@pytest.mark.parametrize("flags", [[], ["--dry-run"]])
def test_negative_max_is_refused(flags, data_dir, capsys):
    assert cli.main(["prepare", "--mode", "threats", "--data-dir", str(data_dir), "--max", "-1", *flags]) == 2
    assert "--max must be zero or greater" in capsys.readouterr().err
    dataset.load_games.assert_not_called()


@pytest.mark.parametrize("mode", ["threats", "safety"])
def test_dry_run_works_on_battery_with_two_engine_threads(mode, data_dir, monkeypatch, capsys):
    power.on_battery.return_value = True
    monkeypatch.setattr(config, "ENGINE_THREADS", 2)
    before = _files(data_dir)
    assert cli.main(["prepare", "--mode", mode, "--dry-run"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["mode"] == mode and result["units"] == []
    power.on_battery.assert_not_called()
    engine.analyse.assert_not_called()
    assert _files(data_dir) == before


@pytest.mark.parametrize(("battery", "threads", "pool", "folder", "message"), [
    (True, 1, 2, "copy", "AC power"), (None, 1, 2, "copy", "AC power"),
    (False, 2, 2, "copy", "CHESS_ENGINE_THREADS"), (False, 1, 3, "copy", "CHESS_ENGINE_POOL_SIZE"),
    (False, 1, 2, None, "--data-dir"), (False, 1, 2, "board", "--yes"),
])
def test_refusal_precedes_loading_searching_or_writing(battery, threads, pool, folder, message, data_dir, monkeypatch, capsys):
    monkeypatch.setattr(power, "on_battery", lambda: battery)
    monkeypatch.setattr(config, "ENGINE_THREADS", threads)
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", pool)
    flags = ["--data-dir", str(data_dir / folder)] if folder else []
    before = _files(data_dir)
    assert cli.main(["prepare", "--mode", "safety", *flags]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and len(captured.err.splitlines()) == 1
    assert message in captured.err
    if threads > 1 or pool > 2:
        assert "CHESS_ENGINE_THREADS" in captured.err and "CHESS_ENGINE_POOL_SIZE" in captured.err
    dataset.load_games.assert_not_called()
    engine.analyse.assert_not_called()
    assert _files(data_dir) == before


def test_prepare_leaves_the_legacy_folder_in_place(data_dir, monkeypatch, capsys):
    legacy = data_dir / "legacy"
    legacy.mkdir()
    (legacy / "settings.json").write_text("{}", encoding="utf-8")
    board = data_dir / "board" / "data"
    monkeypatch.setattr(config, "_default_data_dir", lambda: str(board))
    monkeypatch.setattr(config, "_legacy_app_dir", lambda: str(legacy))
    monkeypatch.setattr(config, "DATA_DIR", str(board))
    monkeypatch.delenv("CHESS_DATA_DIR", raising=False)
    before = _files(data_dir)
    for flags in [["--dry-run"], ["--data-dir", str(board), "--yes"]]:
        assert cli.main(["prepare", "--mode", "threats", *flags]) == 0
        assert json.loads(capsys.readouterr().out)["mode"] == "threats"
        assert _files(data_dir) == before and not board.parent.exists()


def test_threats_appends_in_pending_order_and_stops_at_max(data_dir, threats, capsys):
    def analyse(fen, *, depth, multipv, persist):
        board = chess.Board(fen)
        assert persist and depth == config.PREPARE_DEPTH
        if multipv == puzzle_threats.MULTIPV and board.turn == chess.WHITE:
            line = engine.EngineLine(None, 1, [board.parse_san("Qxf7#").uci()])
        else:
            line = engine.EngineLine(0, None, [next(iter(board.legal_moves)).uci()])
        return engine.AnalysisResult(fen, depth, [line])

    engine.analyse.side_effect = analyse
    path = Path(puzzle_threats.verdicts_path())
    before = path.read_bytes()
    assert cli.main(["prepare", "--mode", "threats", "--max", "2", "--data-dir", str(data_dir)]) == 0
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert result.pop("seconds") >= 0
    assert result == {"mode": "threats", "judged": 2, "positions": 3, "picks": {"threat": 1, "none": 2}, "stopped": None}
    assert path.read_bytes().startswith(before)
    lines = [json.loads(raw) for raw in path.read_bytes()[len(before):].splitlines()]
    assert [(line["game_id"], line["side"], line["candidates"]) for line in lines] == [("g3", "black", 1), ("g2", "white", 2)]
    assert [line.split()[-1] for line in captured.err.splitlines() if "judged" in line] == ["g3:black", "g2:white"]
    engine.shutdown.assert_called_once_with()


@pytest.mark.parametrize("mode", ["threats", "safety"])
def test_power_loss_keeps_the_first_unit_and_leaves_the_rest_pending(mode, data_dir, held_game, monkeypatch, capsys):
    newer = replace(held_game, game_id="g2", played=held_game.played + timedelta(days=1))
    monkeypatch.setattr(dataset, "load_games", lambda: ([held_game, newer], {}))
    power.on_battery.side_effect = [False, False, None]
    engine.analyse.side_effect = None
    engine.analyse.return_value = engine.AnalysisResult("", config.PREPARE_DEPTH, [engine.EngineLine(600, None, ["h6g5"])])
    args = ["prepare", "--mode", mode, "--data-dir", str(data_dir)]
    assert cli.main(args) == 2
    result = json.loads(capsys.readouterr().out)
    assert result.pop("seconds") >= 0
    if mode == "threats":
        assert result == {"mode": mode, "judged": 1, "positions": 3, "picks": {"threat": 0, "none": 0}, "stopped": "power"}
        assert list(puzzle_threats.read_verdicts()) == [("g2", "white")]
        assert engine.analyse.call_count == 3
    else:
        assert result == {"mode": mode, "checked": 1, "kept": 1, "dropped": 0, "stopped": "power"}
        assert puzzle_safety.read_replies() == {("g2", "white", 17): ["h6g5"]}
        engine.analyse.assert_called_once()
    engine.shutdown.assert_called_once_with()
    power.on_battery.side_effect = None
    assert cli.main([*args, "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["pending"] == 1


def test_safety_appends_each_reply_and_counts_the_rebuilt_card(data_dir, safety, capsys):
    engine.analyse.side_effect = [
        engine.AnalysisResult("", config.PREPARE_DEPTH, [engine.EngineLine(None, 1, ["h5f7"])]),
        engine.AnalysisResult("", config.PREPARE_DEPTH, [engine.EngineLine(0, None, [])]),
    ]
    assert cli.main(["prepare", "--mode", "safety", "--data-dir", str(data_dir)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result.pop("seconds") >= 0
    assert result == {"mode": "safety", "checked": 2, "kept": 1, "dropped": 1, "stopped": None}
    assert puzzle_safety.read_replies() == {("g2", "black", 6): ["h5f7"], ("g1", "white", 17): []}
    lines = [json.loads(raw) for raw in Path(puzzle_safety.replies_path()).read_bytes().splitlines()]
    assert [line["game_id"] for line in lines] == ["g2", "g1"]
    assert all(line["seconds"] >= 0 for line in lines)
    assert engine.analyse.call_count == 2
    engine.shutdown.assert_called_once_with()


@pytest.mark.parametrize("mode", ["threats", "safety"])
def test_runner_shuts_down_on_engine_error(mode, data_dir, safety):
    engine.analyse.side_effect = RuntimeError("engine failed")
    with pytest.raises(RuntimeError, match="engine failed"):
        cli.main(["prepare", "--mode", mode, "--data-dir", str(data_dir)])
    assert ("g1", "white") not in puzzle_threats.read_verdicts()
    assert puzzle_safety.read_replies() == {}
    engine.shutdown.assert_called_once_with()
