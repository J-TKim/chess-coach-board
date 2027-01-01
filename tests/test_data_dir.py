"""The data folder: where it lives on each OS, and the one-time move from the folder the app used
before it was renamed to Chess Coach Board. Temp folders only: every test points HOME, USERPROFILE,
APPDATA and XDG_DATA_HOME into tmp_path before anything resolves a path."""
from __future__ import annotations

import importlib
import os
import re
import tempfile
import threading

import pytest

import scripts.download_stockfish as download_stockfish
import scripts.run_web as run_web
import server.insights.__main__ as insights_cli
from server import config
from server import mcp_server
from server.core import puzzle_rating
from server.core import settings
from server.insights import tactic_cards
from server.web import runner


def _point_app_data_at(patch, tmp_path):
    home = str(tmp_path / "home")
    patch.setenv("HOME", home)
    patch.setenv("USERPROFILE", home)
    patch.setenv("APPDATA", str(tmp_path / "appdata"))
    patch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    patch.delenv("CHESS_DATA_DIR", raising=False)
    legacy = config._legacy_app_dir()
    current = os.path.dirname(config._default_data_dir())
    # Never touch a real folder: both must resolve inside this test's temp folder.
    assert legacy.startswith(str(tmp_path)) and current.startswith(str(tmp_path))
    return legacy, current


@pytest.fixture
def app_data(tmp_path, monkeypatch):
    # The move re-resolves the engine path; restore it after the test.
    monkeypatch.setattr(config, "STOCKFISH_PATH", config.STOCKFISH_PATH)
    legacy, current = _point_app_data_at(monkeypatch, tmp_path)
    # This process uses the (temp) per-OS default, and no board answers on its port.
    monkeypatch.setattr(config, "DATA_DIR", os.path.join(current, "data"))
    monkeypatch.setattr(runner, "board_port_in_use", lambda host, port: False)
    return legacy, current


def _write(path, text="kept"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _tree(root):
    return sorted(
        os.path.relpath(os.path.join(folder, name), root)
        for folder, dirs, files in os.walk(root)
        for name in dirs + files
    )


# --- where the folder is ---------------------------------------------------------------------------


def test_data_paths_use_the_tests_temp_folder(tmp_path):
    assert config.DATA_DIR == str(tmp_path)
    assert tactic_cards.refutations_path() == str(tmp_path / "puzzles" / "tactic-refutations.jsonl")


def test_a_thread_that_outlives_its_test_writes_into_a_folder_of_this_run(monkeypatch):
    ended = threading.Event()

    def save():
        if ended.wait(20):
            puzzle_rating.save_state({**puzzle_rating._default_state(), "user_seed": 20270101})

    late = threading.Thread(target=save)
    late.start()
    monkeypatch.undo()  # as at the end of a test
    # Nothing is written before this is sure, so that a missing guard can't cost the user anything here either.
    assert config.DATA_DIR == os.environ["CHESS_DATA_DIR"] != config._default_data_dir()
    assert config.DATA_DIR.startswith(tempfile.gettempdir())
    ended.set()
    late.join(20)
    assert puzzle_rating.load_state(config.DATA_DIR, read_only=True)["user_seed"] == 20270101


@pytest.mark.parametrize(
    "platform, os_name, base_env, folder, legacy_folder",
    [
        ("darwin", "posix", "HOME",
         ("Library", "Application Support", "Chess Coach Board"),
         ("Library", "Application Support", "Tintin AI Chess Analysis")),
        ("win32", "nt", "APPDATA", ("Chess Coach Board",), ("Tintin AI Chess Analysis",)),
        ("linux", "posix", "XDG_DATA_HOME", ("chess-coach-board",), ("tintin-ai-chess-analysis",)),
    ],
)
def test_each_os_keeps_the_data_in_its_own_app_folder(
    tmp_path, monkeypatch, platform, os_name, base_env, folder, legacy_folder
):
    _point_app_data_at(monkeypatch, tmp_path)
    monkeypatch.setattr(config.sys, "platform", platform)
    monkeypatch.setattr(config.os, "name", os_name)
    base = os.environ[base_env]
    assert config._default_data_dir() == os.path.join(base, *folder, "data")
    assert config._legacy_app_dir() == os.path.join(base, *legacy_folder)


@pytest.mark.parametrize(
    "platform, os_name, unset, folder",
    [
        ("win32", "nt", "APPDATA", ("AppData", "Roaming", "Chess Coach Board")),
        ("linux", "posix", "XDG_DATA_HOME", (".local", "share", "chess-coach-board")),
    ],
)
def test_without_the_os_variable_the_folder_sits_under_the_home_folder(
    tmp_path, monkeypatch, platform, os_name, unset, folder
):
    _point_app_data_at(monkeypatch, tmp_path)
    monkeypatch.delenv(unset)
    monkeypatch.setattr(config.sys, "platform", platform)
    monkeypatch.setattr(config.os, "name", os_name)
    assert config._default_data_dir() == os.path.join(os.environ["HOME"], *folder, "data")


def test_the_app_launcher_uses_the_same_folders_as_the_server(tmp_path, monkeypatch):
    # The .app exports its own CHESS_DATA_DIR, so it must agree with config or the stores split.
    with open(os.path.join(config.PROJECT_ROOT, "scripts", "build_app.sh"), encoding="utf-8") as fh:
        script = fh.read()
    support = re.search(r'^SUPPORT="\$HOME/(.+)"$', script, re.M).group(1)
    legacy = re.search(r'^LEGACY_SUPPORT="\$HOME/(.+)"$', script, re.M).group(1)
    assert re.search(r'^DATA_DIR="\$SUPPORT/data"$', script, re.M)
    _point_app_data_at(monkeypatch, tmp_path)
    monkeypatch.setattr(config.sys, "platform", "darwin")
    home = os.environ["HOME"]
    assert os.path.join(home, *support.split("/")) == os.path.dirname(config._default_data_dir())
    assert os.path.join(home, *legacy.split("/")) == config._legacy_app_dir()


# --- the one-time move -----------------------------------------------------------------------------


def test_the_old_folder_moves_to_the_new_name_once(app_data, capsys):
    legacy, current = app_data
    _write(os.path.join(legacy, "data", "settings.json"))
    _write(os.path.join(legacy, "launch.log"))
    config.move_legacy_data_dir()
    assert not os.path.exists(legacy)
    assert _read(os.path.join(current, "data", "settings.json")) == "kept"
    assert _read(os.path.join(current, "launch.log")) == "kept"
    assert f"Moved the data folder from {legacy} to {current}." in capsys.readouterr().err
    # The next start finds it already moved and says nothing.
    config.move_legacy_data_dir()
    assert capsys.readouterr().err == ""
    assert _read(os.path.join(current, "data", "settings.json")) == "kept"


def test_an_already_moved_folder_is_left_alone(app_data, capsys):
    legacy, current = app_data
    _write(os.path.join(current, "data", "settings.json"), "new")
    config.move_legacy_data_dir()
    assert _read(os.path.join(current, "data", "settings.json")) == "new"
    assert not os.path.exists(legacy)
    assert capsys.readouterr().err == ""


def test_when_both_folders_exist_neither_is_touched_and_a_warning_says_which_is_used(app_data, capsys):
    legacy, current = app_data
    _write(os.path.join(legacy, "data", "settings.json"), "old")
    _write(os.path.join(current, "data", "settings.json"), "new")
    config.move_legacy_data_dir()
    assert _read(os.path.join(legacy, "data", "settings.json")) == "old"
    assert _read(os.path.join(current, "data", "settings.json")) == "new"
    assert f"Both {legacy} and {current} exist: using {current} and leaving {legacy} as it is." in (
        capsys.readouterr().err
    )


def test_an_explicit_data_folder_turns_the_move_off(app_data, tmp_path, monkeypatch, capsys):
    legacy, current = app_data
    _write(os.path.join(legacy, "data", "settings.json"), "old")
    monkeypatch.setenv("CHESS_DATA_DIR", str(tmp_path / "mine"))
    config.move_legacy_data_dir()
    assert _read(os.path.join(legacy, "data", "settings.json")) == "old"
    assert not os.path.exists(current) and not os.path.exists(tmp_path / "mine")
    assert capsys.readouterr().err == ""


def test_a_fresh_install_creates_no_folder(app_data, tmp_path):
    before = _tree(tmp_path)
    config.move_legacy_data_dir()
    assert _tree(tmp_path) == before


def test_a_failed_move_stops_the_start_with_a_clear_line_and_keeps_the_old_folder(app_data, monkeypatch):
    legacy, current = app_data
    _write(os.path.join(legacy, "data", "settings.json"), "old")

    def refuse(src, dst):
        raise PermissionError("the folder is in use")

    monkeypatch.setattr(config.os, "rename", refuse)
    with pytest.raises(SystemExit) as stop:
        config.move_legacy_data_dir()
    assert f"Could not move {legacy} to {current}" in str(stop.value.code)
    assert _read(os.path.join(legacy, "data", "settings.json")) == "old"
    assert not os.path.exists(current)


def test_a_board_still_running_stops_the_start_without_moving(app_data, monkeypatch):
    # On macOS and Linux the rename succeeds under a running old board, and its next write would bring
    # the old folder back, so a pending move first checks that no board answers on the port.
    legacy, current = app_data
    _write(os.path.join(legacy, "data", "settings.json"), "old")
    monkeypatch.setattr(runner, "board_port_in_use", lambda host, port: True)
    with pytest.raises(SystemExit) as stop:
        config.move_legacy_data_dir()
    assert f"still running on port {config.WEB_PORT}" in str(stop.value.code)
    assert _read(os.path.join(legacy, "data", "settings.json")) == "old"
    assert not os.path.exists(current)


def test_a_running_board_does_not_stop_a_start_with_nothing_to_move(app_data, monkeypatch):
    # Already moved: the board answering is this version's own.
    legacy, current = app_data
    _write(os.path.join(current, "data", "settings.json"), "new")
    monkeypatch.setattr(runner, "board_port_in_use", lambda host, port: True)
    config.move_legacy_data_dir()
    assert _read(os.path.join(current, "data", "settings.json")) == "new"


def test_a_downloaded_engine_is_found_in_its_new_place(app_data, monkeypatch):
    # Import time looked for the engine before the move, under the new folder that did not exist yet.
    legacy, current = app_data
    name = "stockfish.exe" if os.name == "nt" else "stockfish"
    _write(os.path.join(legacy, "data", "engine", name))
    monkeypatch.delenv("STOCKFISH_PATH", raising=False)
    monkeypatch.setattr(config.shutil, "which", lambda cmd: None)
    monkeypatch.setattr(config, "_COMMON_STOCKFISH_PATHS", [])
    monkeypatch.setattr(config, "STOCKFISH_PATH", "stockfish")
    config.move_legacy_data_dir()
    assert config.STOCKFISH_PATH == os.path.join(current, "data", "engine", name)


def test_a_saved_engine_path_into_the_old_folder_follows_the_move(app_data, tmp_path):
    # The Settings form saves the engine path on every save, and settings.json wins over the
    # engine path found at startup.
    legacy, current = app_data
    name = "stockfish.exe" if os.name == "nt" else "stockfish"
    _write(os.path.join(legacy, "data", "engine", name))
    config.move_legacy_data_dir()
    old_engine = os.path.join(legacy, "data", "engine", name)
    new_engine = os.path.join(current, "data", "engine", name)
    settings.apply({"stockfish_path": old_engine})
    assert config.STOCKFISH_PATH == new_engine
    # The next save stores the new path.
    store = str(tmp_path / "store")
    settings.update({"stockfish_path": old_engine}, store)
    assert settings.load(store)["stockfish_path"] == new_engine


def test_an_exported_engine_path_into_the_old_folder_follows_the_move(app_data, monkeypatch):
    legacy, current = app_data
    name = "stockfish.exe" if os.name == "nt" else "stockfish"
    _write(os.path.join(legacy, "data", "engine", name))
    config.move_legacy_data_dir()
    monkeypatch.setenv("STOCKFISH_PATH", os.path.join(legacy, "data", "engine", name))
    assert config._resolve_stockfish() == os.path.join(current, "data", "engine", name)


def test_an_engine_path_into_an_old_folder_that_was_not_moved_is_kept(app_data):
    # Both folders exist, so nothing moved and the old engine is still where the path says.
    legacy, current = app_data
    name = "stockfish.exe" if os.name == "nt" else "stockfish"
    old_engine = os.path.join(legacy, "data", "engine", name)
    _write(old_engine)
    _write(os.path.join(current, "data", "settings.json"), "new")
    config.move_legacy_data_dir()
    settings.apply({"stockfish_path": old_engine})
    assert config.STOCKFISH_PATH == old_engine


# --- the app's other tools that write the folder move it first ------------------------------------


def test_the_engine_download_moves_the_old_folder_before_it_writes(app_data, monkeypatch):
    # install.sh downloads into the data folder when there is no system Stockfish.
    legacy, current = app_data
    _write(os.path.join(legacy, "data", "settings.json"), "old")
    monkeypatch.setenv("CHESS_FORCE_STOCKFISH_DOWNLOAD", "1")
    moved_before_download = []

    def no_download(*args, **kwargs):
        moved_before_download.append(not os.path.exists(legacy))
        return []

    monkeypatch.setattr(download_stockfish, "_candidates", no_download)
    assert download_stockfish.main() == 1
    assert moved_before_download == [True]
    assert _read(os.path.join(current, "data", "settings.json")) == "old"


def test_attempts_leaves_the_legacy_folder_in_place(app_data):
    legacy, current = app_data
    path = os.path.join(legacy, "data", "puzzles", "state.json")
    _write(path, "{}")
    assert insights_cli.main(["attempts", "--mode", "endgame"]) == 0
    assert _read(path) == "{}"
    assert not os.path.exists(current)


def test_an_insights_build_on_the_boards_folder_moves_the_old_folder_first(app_data, monkeypatch):
    legacy, current = app_data
    _write(os.path.join(legacy, "data", "history", "games.jsonl"), "old")
    moved_before_build = []
    monkeypatch.setitem(
        insights_cli.COMMANDS, "build", lambda args: moved_before_build.append(not os.path.exists(legacy)) or 0
    )
    monkeypatch.setattr(insights_cli.settings, "apply_saved", lambda: None)
    assert insights_cli.main(["build"]) == 0
    assert moved_before_build == [True]
    assert _read(os.path.join(current, "data", "history", "games.jsonl")) == "old"


def test_an_insights_run_on_its_own_data_folder_leaves_the_old_folder_alone(app_data, monkeypatch, tmp_path):
    legacy, current = app_data
    _write(os.path.join(legacy, "data", "history", "games.jsonl"), "old")
    monkeypatch.setitem(insights_cli.COMMANDS, "build", lambda args: 0)
    monkeypatch.setattr(insights_cli.settings, "apply_saved", lambda: None)
    assert insights_cli.main(["build", "--data-dir", str(tmp_path / "mine")]) == 0
    assert _read(os.path.join(legacy, "data", "history", "games.jsonl")) == "old"
    assert not os.path.exists(current)


# --- only the app's entry points move it -------------------------------------------------------------


def test_importing_config_moves_nothing_until_an_entry_point_asks(tmp_path, monkeypatch):
    # Tools that import server.* (review pages, insights) must never move or create the folder.
    monkeypatch.setattr(runner, "board_port_in_use", lambda host, port: False)
    try:
        with monkeypatch.context() as patch:
            legacy, current = _point_app_data_at(patch, tmp_path)
            _write(os.path.join(legacy, "data", "settings.json"), "old")
            before = _tree(tmp_path)
            importlib.reload(config)
            assert config.DATA_DIR == os.path.join(current, "data")
            assert _tree(tmp_path) == before
            config.move_legacy_data_dir()
            assert _read(os.path.join(current, "data", "settings.json")) == "old"
            assert not os.path.exists(legacy)
    finally:
        importlib.reload(config)


def test_importing_config_with_an_override_touches_neither_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "board_port_in_use", lambda host, port: False)
    try:
        with monkeypatch.context() as patch:
            legacy, current = _point_app_data_at(patch, tmp_path)
            _write(os.path.join(legacy, "data", "settings.json"), "old")
            mine = str(tmp_path / "mine")
            patch.setenv("CHESS_DATA_DIR", mine)
            before = _tree(tmp_path)
            importlib.reload(config)
            assert config.DATA_DIR == mine
            config.move_legacy_data_dir()
            assert _tree(tmp_path) == before
    finally:
        importlib.reload(config)


def test_the_mcp_server_moves_the_folder_before_it_reads_settings(monkeypatch):
    calls = []
    monkeypatch.setattr(config, "move_legacy_data_dir", lambda: calls.append("move"))
    monkeypatch.setattr(mcp_server.settings, "apply_saved", lambda: calls.append("settings"))
    monkeypatch.setattr(mcp_server.lifecycle, "start_watchdog", lambda: None)
    monkeypatch.setattr(config, "WEB_AUTOSTART", False)
    monkeypatch.setattr(mcp_server.mcp, "run", lambda: calls.append("serve"))
    monkeypatch.setattr(mcp_server.engine, "shutdown", lambda: None)
    mcp_server.main()
    assert calls == ["move", "settings", "serve"]


def test_the_board_moves_the_folder_before_it_reads_settings(monkeypatch):
    calls = []
    monkeypatch.setattr(config, "move_legacy_data_dir", lambda: calls.append("move"))
    monkeypatch.setattr(run_web.settings, "apply_saved", lambda: calls.append("settings"))
    monkeypatch.setattr(run_web.sys, "argv", ["run_web.py", "--serve"])
    # A busy port ends the run before the server starts.
    monkeypatch.setattr(run_web, "board_port_in_use", lambda host, port: calls.append("serve") or True)
    assert run_web.main() == 1
    assert calls == ["move", "settings", "serve"]


@pytest.mark.parametrize("entry", ["board", "mcp server"])
def test_an_entry_point_refuses_to_start_while_an_old_board_holds_the_folder(app_data, monkeypatch, entry):
    legacy, current = app_data
    _write(os.path.join(legacy, "data", "settings.json"), "old")
    monkeypatch.setattr(runner, "board_port_in_use", lambda host, port: True)
    monkeypatch.setattr(run_web, "board_port_in_use", lambda host, port: True)
    started = []
    monkeypatch.setattr(settings, "apply_saved", lambda: started.append("settings"))
    monkeypatch.setattr(run_web.sys, "argv", ["run_web.py", "--serve"])
    monkeypatch.setattr(mcp_server.lifecycle, "start_watchdog", lambda: started.append("watchdog"))
    monkeypatch.setattr(mcp_server.mcp, "run", lambda: started.append("serve"))
    with pytest.raises(SystemExit):
        run_web.main() if entry == "board" else mcp_server.main()
    assert started == []
    assert _read(os.path.join(legacy, "data", "settings.json")) == "old"
    assert not os.path.exists(current)


def test_the_app_launcher_checks_for_a_running_board_before_it_moves():
    with open(os.path.join(config.PROJECT_ROOT, "scripts", "build_app.sh"), encoding="utf-8") as fh:
        launcher = fh.read().split("<<'LAUNCHER'", 1)[1]
    move = launcher.index('mv "$LEGACY_SUPPORT" "$SUPPORT"')
    assert launcher.index('curl -fsS "${URL}/api/app-config"') < move
    assert launcher.index('STOCKFISH_PATH="$SF_MANAGED"') > move
