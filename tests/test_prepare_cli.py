import json
import shutil
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest

from server import config
from server.core import engine, power, puzzle_safety
from server.insights import __main__ as cli, dataset, tactic_cards
from test_attempts_golden import _files
from test_safety_flow import scholar_game
from test_safety_prepare import held_game
from test_scan_flow import CALM, LOOSE, night_game, tempting_games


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
def safety(held_game, monkeypatch):
    newer = scholar_game()
    newer.session.timeline[6]["best_uci"] = "a2a3"
    newer.session.all_moves[-1].comment = "Played line: a3 a6 a4 a5 b3 b6 Qxf7#."
    blitz = replace(newer, game_id="g5", speed="blitz", played=newer.played + timedelta(days=2))
    games = [held_game, newer, blitz]
    monkeypatch.setattr(dataset, "load_games", lambda: (games, {}))
    return games


@pytest.fixture
def scan(monkeypatch):
    # In g1 a capture failed: it wins one pawn at most. In g2 a loose knight waits, and taking it wins the knight.
    failed = night_game(1, [*CALM, "Nxe5"], {17: "Bb5"}, {17: 20.0})
    loose = night_game(2, [*LOOSE, "d3"], {17: "c3"})
    blitz = replace(night_game(3, ["b3", "b6", *LOOSE, "d3"], {19: "c3"}), speed="blitz")
    games = [failed, loose, blitz]
    monkeypatch.setattr(dataset, "load_games", lambda: (games, {}))
    engine.analyse.side_effect = lambda fen, **limits: engine.AnalysisResult(fen, limits["depth"], [engine.EngineLine(0, None, [])])
    return games


def _scan_records(folder):
    return tactic_cards.read_refutations(str(folder / "puzzles" / "tactic-refutations.jsonl"))


def test_scan_dry_run_lists_the_positions_and_uses_its_own_timings(data_dir, scan, capsys):
    args = ["prepare", "--mode", "scan", "--dry-run", "--data-dir", str(data_dir)]
    puzzle_safety.append_reply({"game_id": "g9", "side": "white", "ply": 9}, [], 100.0)
    before = _files(data_dir)
    assert cli.main(args) == 0
    assert json.loads(capsys.readouterr().out) == {
        "mode": "scan", "pending": 2, "this_run": 2, "units": ["g1:white:17", "g2:white:17"], "estimate_seconds": None,
    }
    assert _files(data_dir) == before

    Path(tactic_cards.refutations_path()).write_text(
        "".join(json.dumps({"id": f"old-{n}", "fen": "", "seconds": seconds}) + "\n" for n, seconds in enumerate([1, 4.5, 20])),
        encoding="utf-8")
    assert cli.main([*args, "--max", "1"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "mode": "scan", "pending": 2, "this_run": 1, "units": ["g1:white:17"], "estimate_seconds": 4.5,
    }
    engine.analyse.assert_not_called()
    engine.shutdown.assert_not_called()


@pytest.mark.parametrize(("flags", "count"), [([], 40), (["--max", "0"], 0), (["--max", "41"], 41)])
def test_scan_checks_forty_positions_unless_told_otherwise(flags, count, monkeypatch, capsys):
    monkeypatch.setattr(dataset, "load_games", lambda: (tempting_games(45), {}))
    assert cli.main(["prepare", "--mode", "scan", "--dry-run", *flags]) == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["pending"], result["this_run"], len(result["units"])) == (45, count, count)


def test_a_scan_run_on_a_copy_writes_only_into_the_copy_and_asks_for_no_position_twice(data_dir, scan, capsys):
    # The folder of the process has a file of its own, as the board's has.
    Path(tactic_cards.refutations_path()).write_text('{"id": "old", "fen": ""}\n', encoding="utf-8")
    copy = data_dir / "copy"
    shutil.copytree(data_dir / "puzzles", copy / "puzzles")
    args = ["prepare", "--mode", "scan", "--data-dir", str(copy)]
    before = _files(data_dir)
    assert cli.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result.pop("seconds") >= 0
    assert result == {"mode": "scan", "checked": 2, "kept": 1, "dropped": 1, "stopped": None}
    after = _files(data_dir)
    written = str(Path("copy", "puzzles", "tactic-refutations.jsonl"))
    assert after.pop(written) != before.pop(written) and after == before
    assert [(record["id"], record.get("clean")) for record in _scan_records(copy)] == [
        ("old", None), ("scn-g1-17", True), ("scn-g2-17", False)]
    engine.shutdown.assert_called_once_with()

    searches = engine.analyse.call_count
    assert cli.main(args) == 0
    assert json.loads(capsys.readouterr().out)["checked"] == 0
    assert engine.analyse.call_count == searches


def test_power_loss_keeps_the_scan_positions_checked_so_far(data_dir, scan, capsys):
    power.on_battery.side_effect = [False, False, True]
    assert cli.main(["prepare", "--mode", "scan", "--data-dir", str(data_dir)]) == 2
    result = json.loads(capsys.readouterr().out)
    assert result.pop("seconds") >= 0
    assert result == {"mode": "scan", "checked": 1, "kept": 1, "dropped": 0, "stopped": "power"}
    assert [record["id"] for record in _scan_records(data_dir)] == ["scn-g1-17"]
    engine.shutdown.assert_called_once_with()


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
    with open(puzzle_safety.replies_path(), "ab") as fh:
        # A line without a time, three with an impossible one, and a torn one.
        fh.write(b'{"game_id": "g3"}\n{"seconds": -1}\n{"seconds": -1}\n{"seconds": Infinity}\n{"seconds":')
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


def test_default_and_zero_max(held_game, monkeypatch, capsys):
    games = [replace(held_game, game_id=f"g{i}") for i in range(101)]
    monkeypatch.setattr(dataset, "load_games", lambda: (games, {}))
    args = ["prepare", "--mode", "safety", "--dry-run"]
    for flags, count in [([], 100), (["--max", "0"], 0)]:
        assert cli.main([*args, *flags]) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["pending"] == 101
        assert result["this_run"] == len(result["units"]) == count


@pytest.mark.parametrize("command", ["attempts", "prepare"])
def test_the_removed_threats_mode_is_refused_like_any_unknown_mode(command, data_dir, capsys):
    before = _files(data_dir)
    refusals = []
    for mode in ("threats", "unknown"):
        with pytest.raises(SystemExit) as stop:
            cli.main([command, "--mode", mode, "--data-dir", str(data_dir)])
        assert stop.value.code == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        refusals.append(captured.err.replace(mode, "?"))
    assert refusals[0] == refusals[1]
    assert _files(data_dir) == before


@pytest.mark.parametrize("flags", [[], ["--dry-run"]])
@pytest.mark.parametrize("mode", ["scan", "safety"])
def test_negative_max_is_refused(mode, flags, data_dir, capsys):
    assert cli.main(["prepare", "--mode", mode, "--data-dir", str(data_dir), "--max", "-1", *flags]) == 2
    assert "--max must be zero or greater" in capsys.readouterr().err
    dataset.load_games.assert_not_called()


def test_dry_run_works_on_battery_with_two_engine_threads(data_dir, monkeypatch, capsys):
    power.on_battery.return_value = True
    monkeypatch.setattr(config, "ENGINE_THREADS", 2)
    before = _files(data_dir)
    assert cli.main(["prepare", "--mode", "safety", "--dry-run"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["mode"] == "safety" and result["units"] == []
    power.on_battery.assert_not_called()
    engine.analyse.assert_not_called()
    assert _files(data_dir) == before


@pytest.mark.parametrize(("battery", "threads", "pool", "folder", "message"), [
    (True, 1, 2, "copy", "AC power"), (None, 1, 2, "copy", "AC power"),
    (False, 2, 2, "copy", "CHESS_ENGINE_THREADS"), (False, 1, 3, "copy", "CHESS_ENGINE_POOL_SIZE"),
    (False, 1, 2, None, "--data-dir"), (False, 1, 2, "board", "--yes"),
])
@pytest.mark.parametrize("mode", ["scan", "safety"])
def test_refusal_precedes_loading_searching_or_writing(mode, battery, threads, pool, folder, message, data_dir, monkeypatch, capsys):
    monkeypatch.setattr(power, "on_battery", lambda: battery)
    monkeypatch.setattr(config, "ENGINE_THREADS", threads)
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", pool)
    flags = ["--data-dir", str(data_dir / folder)] if folder else []
    before = _files(data_dir)
    assert cli.main(["prepare", "--mode", mode, *flags]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and len(captured.err.splitlines()) == 1
    assert message in captured.err
    if threads > 1 or pool > 2:
        assert captured.err == "error: prepare requires CHESS_ENGINE_THREADS <= 1 and CHESS_ENGINE_POOL_SIZE <= 2\n"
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
        assert cli.main(["prepare", "--mode", "safety", *flags]) == 0
        assert json.loads(capsys.readouterr().out)["mode"] == "safety"
        assert _files(data_dir) == before and not board.parent.exists()


def test_power_loss_keeps_the_first_unit_and_leaves_the_rest_pending(data_dir, held_game, monkeypatch, capsys):
    older, newer = (replace(held_game, game_id=name, played=held_game.played + timedelta(days=days))
                    for name, days in (("g0", -1), ("g2", 1)))
    monkeypatch.setattr(dataset, "load_games", lambda: ([older, held_game, newer], {}))
    power.on_battery.side_effect = [False, False, None, False]  # the power is back when the run has stopped
    engine.analyse.side_effect = None
    engine.analyse.return_value = engine.AnalysisResult("", config.PREPARE_DEPTH, [engine.EngineLine(600, None, ["h6g5"])])
    args = ["prepare", "--mode", "safety", "--data-dir", str(data_dir)]
    assert cli.main(args) == 2
    result = json.loads(capsys.readouterr().out)
    assert result.pop("seconds") >= 0
    assert result == {"mode": "safety", "checked": 1, "kept": 1, "dropped": 0, "stopped": "power"}
    assert puzzle_safety.read_replies() == {("g2", "white", 17): ["h6g5"]}
    engine.analyse.assert_called_once()
    engine.shutdown.assert_called_once_with()
    power.on_battery.side_effect = None
    assert cli.main([*args, "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["pending"] == 2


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


def test_a_run_stops_at_max_and_keeps_the_stored_replies(data_dir, safety, capsys):
    puzzle_safety.append_reply({"game_id": "g3", "side": "black", "ply": 6}, [], 1.0)
    path = Path(puzzle_safety.replies_path())
    before = path.read_bytes()
    engine.analyse.side_effect = [engine.AnalysisResult("", config.PREPARE_DEPTH, [engine.EngineLine(None, 1, ["h5f7"])])]
    assert cli.main(["prepare", "--mode", "safety", "--max", "1", "--data-dir", str(data_dir)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result.pop("seconds") >= 0
    assert result == {"mode": "safety", "checked": 1, "kept": 1, "dropped": 0, "stopped": None}
    assert path.read_bytes().startswith(before)
    assert puzzle_safety.read_replies() == {("g3", "black", 6): [], ("g2", "black", 6): ["h5f7"]}


def test_a_scan_position_the_engine_fails_on_is_not_stored(data_dir, scan):
    engine.analyse.side_effect = RuntimeError("engine failed")
    with pytest.raises(RuntimeError, match="engine failed"):
        cli.main(["prepare", "--mode", "scan", "--data-dir", str(data_dir)])
    assert _scan_records(data_dir) == []
    engine.shutdown.assert_called_once_with()


def test_runner_shuts_down_on_engine_error(data_dir, safety):
    engine.analyse.side_effect = RuntimeError("engine failed")
    with pytest.raises(RuntimeError, match="engine failed"):
        cli.main(["prepare", "--mode", "safety", "--data-dir", str(data_dir)])
    assert puzzle_safety.read_replies() == {}
    engine.shutdown.assert_called_once_with()
