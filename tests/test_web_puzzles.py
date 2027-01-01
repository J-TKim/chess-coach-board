"""Puzzle HTTP API happy path on the vendored baseline (no download, no engine).

Uses the committed baseline shard, so this exercises the real selection/validation path through
FastAPI. State is redirected to a tmp DATA_DIR so the suite never touches the user's store.
"""
from __future__ import annotations

import json
from unittest.mock import Mock

import chess
import pytest
from fastapi.testclient import TestClient

from server import claude_bridge, config, mcp_server
from server.core import puzzle_endgame, puzzle_rating, puzzle_safety, puzzle_scan, puzzle_session, puzzle_storm
from server.core import puzzles as puzzles_mod
from server.web import app as app_module
from server.web import routes_puzzles
from test_deck_flow import AFTER_F3, START, _mistake, _record, interleave, preview
from test_puzzles import ONLY_CAPTURES_IN_ENDGAMES, first_of_the_shuffle, mixed_pool, rated_pool


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    # No download: this suite runs on the vendored baseline only (per the module docstring). Leaving
    # downloads on makes `/next` spawn a background shard-warm thread that hits the real GitHub
    # manifest — a hidden network call that also races on the module-global manifest cache.
    monkeypatch.setattr(config, "PUZZLE_DOWNLOAD", False)
    return TestClient(app_module.create_app())


def test_config_enabled_on_baseline(client):
    cfg = client.get("/api/puzzle/config").json()
    assert cfg["enabled"] is True
    assert cfg["your_rating"] == 1500  # fresh state seed
    assert isinstance(cfg["themes_available"], list) and cfg["themes_available"]


@pytest.mark.parametrize("setting, value, cli, shown", [
    ("LOCAL_LLM_BASE_URL", "", None, False),
    ("LOCAL_LLM_BASE_URL", "http://localhost:11434", None, True),
    ("ANTHROPIC_API_KEY", "a-key", None, True),
    ("ANTHROPIC_API_KEY", "", "/usr/local/bin/claude", True),
])
def test_every_way_to_use_the_ai_shows_its_buttons(client, monkeypatch, setting, value, cli, shown):
    monkeypatch.setattr(config, "LOCAL_LLM_BASE_URL", "")
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(config, setting, value)
    monkeypatch.setattr(routes_puzzles.shutil, "which", lambda name: cli if name == "claude" else None)
    monkeypatch.setattr(puzzle_storm, "_RUN", None)
    assert client.get("/api/puzzle/config").json()["has_llm"] is shown
    assert client.post("/api/puzzle/storm/summary").status_code == (404 if shown else 503)


@pytest.mark.parametrize("route", ["config", "state"])
@pytest.mark.parametrize("last, expected", [("2026-12-14", 0), ("2026-12-15", 4)])
def test_daily_streak_uses_the_training_day(client, streak_clock, route, last, expected):
    streak_clock("2026-12-17T02:59")
    state = puzzle_rating.load_state()
    state.update(last_active_date=last, daily_streak=4, best_daily_streak=9)
    puzzle_rating.save_state(state)
    response = client.get(f"/api/puzzle/{route}").json()
    assert response["daily_streak"] == expected and response["best_daily_streak"] == 9
    assert puzzle_rating.load_state() == state


def test_next_returns_a_solvable_puzzle_and_tells_the_right_moves_to_the_page(client):
    nx = client.get("/api/puzzle/next").json()
    assert nx["id"] and nx["fen"] and nx["side_to_move"] in ("white", "black")
    # The page shows a right move before the server has judged it. It keeps the list to itself (tests/js/ahead.mjs).
    own_moves = puzzles_mod.get_puzzle(nx["id"])["moves"][1::2]
    assert all(uci in step["moves"] for uci, step in zip(own_moves, nx["ahead"], strict=True))
    assert "moves" not in nx


def test_a_page_that_still_has_the_removed_threats_drill(client, monkeypatch):
    # It gets the puzzle of any unknown source, and its open card is not the active one after the restart.
    monkeypatch.setattr(config, "PUZZLE_MISTAKE_INTERLEAVE", False)
    monkeypatch.setattr(puzzle_session, "_CURRENT", None)
    state = puzzle_rating.load_state()
    served = []
    for params in ({}, {"source": "unknown"}, {"source": "threats"}):
        puzzle_rating.save_state(state)
        served.append(client.get("/api/puzzle/next", params=params).json())
    assert served[0] == served[1] == served[2] and served[0]["your_rating"] == 1500
    for route, body, error in (
        ("answer", {"call": "threat", "square": "d4"}, "No active Tactic or not?, Safety or Line vision card (load one first)."),
        ("move", {"uci": "f3d4"}, "No active puzzle (load one first)."),
        ("hint", {}, "No active puzzle."),
        ("giveup", {}, "No active puzzle."),
    ):
        response = client.post(f"/api/puzzle/{route}", json={"id": "thr-g0-5", **body})
        assert (response.status_code, response.json()["error"]) == (409, error)
    assert "threats" not in client.get("/api/puzzle/day").json()
    assert "threats" not in client.get("/api/puzzle/state").json()


@pytest.fixture
def rating_bands(monkeypatch):
    monkeypatch.setattr(config, "PUZZLE_MISTAKE_INTERLEAVE", False)
    monkeypatch.setattr(puzzle_session, "_CURRENT", None)
    pool = [
        {
            "id": f"{rating}-{i}", "fen": chess.STARTING_FEN, "moves": ["e2e4", "e7e5"],
            "rating": rating, "rd": 50, "themes": ["fork", "defensiveMove"],
        }
        for rating in (1220, 1480, 1650) for i in range(puzzles_mod._MIN_POOL)
    ]
    monkeypatch.setattr(puzzles_mod, "_merged_pool", lambda: pool)
    state = puzzle_rating.load_state()
    state.update(rating=1600, by_theme={"defensiveMove": {"seen": 10, "solved": 1}})
    puzzle_rating.save_state(state)


def _next(client, caller, params):
    if caller == "web":
        return client.get("/api/puzzle/next", params=params).json()
    return mcp_server.next_puzzle(**params)


@pytest.mark.parametrize("caller", ["web", "mcp"])
@pytest.mark.parametrize("params, expected", [
    pytest.param({}, 1480, id="default"),
    pytest.param({"theme": "fork"}, 1480, id="fork"),
    pytest.param({"weakness": True}, 1480, id="weakness"),
    pytest.param({"theme": "defensiveMove"}, 1480, id="defensive move"),
    pytest.param({"difficulty": "easier"}, 1220, id="easier"),
    pytest.param({"difficulty": "harder"}, 1480, id="harder"),
])
def test_next_puzzle_aims_below_stored_rating(client, rating_bands, caller, params, expected):
    served = _next(client, caller, params)
    assert served["rating"] == expected
    assert served["your_rating"] == 1600


@pytest.mark.parametrize("caller, fields", [
    pytest.param("web", {"id", "fen", "setup_move", "solve_fen", "side_to_move", "themes", "rating", "your_rating",
                         "game_url", "trained_themes"}, id="web"),
    pytest.param("mcp", {"id", "source", "fen", "side_to_move", "themes", "rating", "your_rating", "trained_themes",
                         "note"}, id="mcp"),
])
@pytest.mark.parametrize("params, rating, tag, group", [
    pytest.param({}, 1480, None, ("capture, endgame", "untagged, capture, endgame"), id="default"),
    pytest.param({"difficulty": "easier"}, 1220, None, ("capture, endgame", "untagged, capture, endgame"), id="easier"),
    pytest.param({"theme": "fork"}, 1480, "fork", "", id="fork"),
    pytest.param({"theme": "fork", "difficulty": "easier"}, 1220, "fork", "", id="easier fork"),
    pytest.param({"theme": "defensiveMove"}, 1480, "defensiveMove", "", id="defensive move"),
    pytest.param({"theme": "defensiveMove", "difficulty": "easier"}, 1220, "defensiveMove", "", id="easier defensive move"),
    pytest.param({"weakness": True}, 1480, "defensiveMove", "", id="weakness"),
])
def test_tactics_follow_their_mix_and_a_theme_follows_its_tag_only(
    client, rating_bands, monkeypatch, caller, fields, params, rating, tag, group,
):
    monkeypatch.setattr(puzzles_mod, "_MIX", ONLY_CAPTURES_IN_ENDGAMES)
    pool = [
        puzzle for band in (1220, 1480, 1650) for puzzle in (
            *mixed_pool(band, scale=5),
            *({**p, "id": f"untagged, {p['id']}"} for p in mixed_pool(band, scale=5, themes=["skewer"])),
        )
    ]
    monkeypatch.setattr(puzzles_mod, "_merged_pool", lambda: pool)
    band = [puzzle for puzzle in pool if puzzle["rating"] == rating and (tag is None or tag in puzzle["themes"])]
    seed, seen = puzzle_rating.load_state()["user_seed"], set()
    for _ in range(5):
        served = _next(client, caller, params)
        assert set(served) == fields | ({"ahead"} if caller == "web" else set())
        assert served["id"] == first_of_the_shuffle(band, seed, seen, group)
        seen.add(served["id"])


PARAMS = [
    pytest.param({}, id="tactics"), pytest.param({"theme": "fork"}, id="fork"),
    pytest.param({"weakness": True}, id="weakness"),
]


@pytest.mark.parametrize("weak", [["defensiveMove"], []])
@pytest.mark.parametrize("params", PARAMS)
def test_the_page_and_the_chat_tool_deal_the_same_puzzles(client, monkeypatch, params, weak):
    monkeypatch.setattr(config, "PUZZLE_MISTAKE_INTERLEAVE", False)
    monkeypatch.setattr(puzzles_mod, "weakness_themes", lambda state: weak)
    state = puzzle_rating.load_state()
    streams = []
    for caller, options in (("web", params), ("mcp", params), ("web", {})):
        puzzle_rating.save_state(state)
        streams.append([_next(client, caller, options)["id"] for _ in range(8)])
    assert streams[0] == streams[1] and len(set(streams[0])) == 8
    # Without a known weak theme, "Train my weaknesses" is Tactics with its mix.
    assert (streams[0] == streams[2]) is (params == {} or (params == {"weakness": True} and not weak))
    if params == {"weakness": True} and weak:
        assert all("defensiveMove" in puzzles_mod.get_puzzle(puzzle_id)["themes"] for puzzle_id in streams[0])


@pytest.mark.parametrize("caller", ["web", "mcp"])
@pytest.mark.parametrize("params", PARAMS)
def test_a_list_that_is_used_up_starts_over_in_the_same_order(client, rating_bands, monkeypatch, caller, params):
    # Eight puzzles, some far away. Two seen ones are no longer in the pool.
    pool = rated_pool(r1300=3, r1900=2, r2900=3)
    monkeypatch.setattr(puzzles_mod, "_merged_pool", lambda: pool)
    state = puzzle_rating.load_state()
    state["seen_ids"] = ["gone", "gone too"]
    puzzle_rating.save_state(state)
    first, second, third = ([_next(client, caller, params)["id"] for _ in pool] for _ in range(3))
    assert sorted(first) == sorted(puzzle["id"] for puzzle in pool)
    assert first == second == third
    assert puzzle_rating.load_state()["seen_ids"] == ["gone", "gone too", *first]


@pytest.mark.parametrize("caller", ["web", "mcp"])
@pytest.mark.parametrize("params, trained, theme", [
    pytest.param({}, [], None, id="tactics"),
    pytest.param({"theme": "fork"}, ["fork"], "fork", id="theme"),
    pytest.param({"theme": "fork, pin"}, ["fork", "pin"], "fork, pin", id="two themes"),
    pytest.param({"theme": ","}, [], None, id="only a comma"),
    pytest.param({"weakness": True}, ["defensiveMove"], None, id="weakness"),
    pytest.param({"weakness": True, "theme": "fork"}, ["defensiveMove"], None, id="weakness before a theme"),
])
def test_an_answer_to_a_theme_is_in_the_history_and_does_not_count_for_tactics(
    client, rating_bands, caller, params, trained, theme,
):
    served = _next(client, caller, params)
    assert served["trained_themes"] == trained
    if caller == "web":
        assert client.post("/api/puzzle/move", json={"id": served["id"], "uci": "e7e5"}).json()["is_complete"]
    else:
        assert mcp_server.solve_puzzle("e5", explain=False)["is_complete"]
    (entry,) = puzzle_rating.load_state()["history"]
    assert entry["id"] == served["id"] and entry.get("theme") == theme
    day = client.get("/api/puzzle/day").json()
    assert day["daily_streak"] == 1
    if theme:
        assert "tactics" not in day and day["goals"]["tactics"] == puzzles_mod.DAILY_GOAL
    else:
        assert day["tactics"]["done"] == day["tactics"]["clean"] == 1


@pytest.mark.parametrize("caller", ["web", "mcp"])
def test_the_running_puzzle_tells_a_move_to_come_only_in_its_list(client, rating_bands, monkeypatch, caller):
    # The knight checks, then takes the rook. The first move is the opponent's.
    puzzle = {
        "id": "fork", "fen": "r4k2/8/8/3N4/8/8/8/6K1 b - - 0 1", "moves": ["f8e8", "d5c7", "e8d7", "c7a8"],
        "rating": 1300, "rd": 50, "themes": ["fork", "defensiveMove"],
    }
    monkeypatch.setattr(puzzles_mod, "_merged_pool", lambda: [puzzle])
    assert _next(client, caller, {})["id"] == "fork"
    shown = client.get("/api/puzzle/current").json()
    wrong, last = {"correct": False, "is_complete": False}, {"moves": {"c7a8": {"correct": True, "is_complete": True}}}
    check = {"moves": {"d5c7": {"correct": True, "is_complete": False, "opponent_reply_uci": "e8d7"}}}
    assert shown.pop("ahead") == [{**check, "others": wrong}, {**last, "others": wrong}]
    assert set(shown) == {
        "active", "finished", "id", "fen", "setup_move", "setup_san", "side_to_move", "themes", "rating", "your_rating",
        "failed", "hinted", "game_url",
    }
    assert (shown["setup_move"], shown["setup_san"]) == ("f8e8", "Ke8")
    assert not any(move in json.dumps(shown) for move in ("d5c7", "Nc7", "e8d7", "Kd7", "c7a8", "Nxa8"))
    for uci in ("d5f4", "d5c7"):  # a wrong move changes nothing
        assert (shown["setup_move"], shown["setup_san"]) == ("f8e8", "Ke8")
        client.post("/api/puzzle/move", json={"id": "fork", "uci": uci})
        shown = client.get("/api/puzzle/current").json()
    assert shown.pop("ahead") == [{**last, "others": wrong}]
    assert (shown["setup_move"], shown["setup_san"]) == ("e8d7", "Kd7")
    assert shown["fen"].startswith("r7/2Nk4/")
    assert not any(move in json.dumps(shown) for move in ("c7a8", "Nxa8"))


def test_a_running_puzzle_that_cannot_be_read_has_no_last_move(client):
    for moves, setup_move in (([], None), (["e2e5", "e7e5"], "e2e5"), (["e4e5", "e7e6"], "e4e5"), (["no", "e7e5"], "no")):
        puzzle_session.set_current({"id": "damaged", "fen": chess.STARTING_FEN, "moves": moves})
        shown = client.get("/api/puzzle/current").json()
        assert (shown["setup_move"], shown["setup_san"]) == (setup_move, None)


def test_storm_starts_at_its_own_level(client, rating_bands, monkeypatch):
    monkeypatch.setattr(puzzle_storm, "_RUN", None)
    view = client.post("/api/puzzle/storm/start").json()
    assert view["puzzle"]["rating"] == 1480


def test_next_when_puzzles_are_disabled(client, monkeypatch):
    monkeypatch.setattr(config, "PUZZLES_ENABLED", False)
    response = client.get("/api/puzzle/next")
    assert response.status_code == 404
    assert response.json() == {"error": "Puzzle mode is disabled."}


@pytest.mark.parametrize("source", ["lichess", "nope"])
def test_preview_shows_nothing_for_tactics_and_unknown_sources(client, source):
    puzzle_rating.load_state()
    assert preview(client, source) == {}


def test_preview_without_a_source_is_tactics(client):
    puzzle_rating.load_state()
    assert client.get("/api/puzzle/preview").json() == {}


@pytest.mark.parametrize("source", ["scan", "safety", "lines", "endgame", "your_games", "lichess"])
def test_preview_writes_no_state_on_a_new_install(client, tmp_path, source):
    assert preview(client, source) == {}
    assert not (tmp_path / "puzzles").exists()


def test_preview_leaves_a_damaged_state_file_alone(client, tmp_path):
    path = tmp_path / "puzzles" / "state.json"
    path.parent.mkdir()
    path.write_text("{", encoding="utf-8")
    preview(client, "your_games")
    assert [file.name for file in path.parent.iterdir()] == [path.name]
    assert path.read_text(encoding="utf-8") == "{"


def test_preview_when_puzzles_are_disabled(client, monkeypatch):
    puzzle_rating.load_state()
    assert preview(client, "your_games") == {"empty": True}
    monkeypatch.setattr(config, "PUZZLES_ENABLED", False)
    assert preview(client, "your_games") == {}


@pytest.mark.parametrize("drill", [puzzle_scan, puzzle_safety, puzzle_endgame], ids=lambda drill: drill.SOURCE)
def test_preview_shows_nothing_when_the_cards_cannot_be_built(client, monkeypatch, drill):
    def broken():
        raise ValueError("made-up failure")

    puzzle_rating.load_state()
    monkeypatch.setattr(drill, "pool", broken)
    assert preview(client, drill.SOURCE) == {}


@pytest.mark.parametrize("caller", ["web", "mcp"])
def test_next_when_curated_puzzles_are_missing(client, monkeypatch, tmp_path, caller):
    monkeypatch.setattr(config, "PUZZLE_MISTAKE_INTERLEAVE", False)
    monkeypatch.setattr(puzzles_mod, "_merged_pool", lambda: [])
    monkeypatch.setattr(puzzle_session, "_CURRENT", None)
    current = puzzle_session.set_current(rated_pool(r1300=1)[0])
    path = tmp_path / "puzzles" / "state.json"
    saved = json.dumps(puzzle_rating.load_state(), indent=2).encode()
    path.write_bytes(saved)
    if caller == "web":
        response = client.get("/api/puzzle/next")
        assert response.status_code == 404
        assert response.json() == {"error": "No puzzles available."}
    else:
        assert _next(client, caller, {}) == {"error": "No puzzles available."}
    assert path.read_bytes() == saved
    assert puzzle_session.get_current() is current


def test_has_engine_detects_a_windows_style_managed_path(monkeypatch):
    """On Windows the managed engine is C:\\...\\stockfish.exe (backslashes); the old '/'-only check
    read that as "no engine" and disabled From-your-games + interleave. Simulate a Windows path."""
    from server.web import routes_puzzles as rp

    win_path = r"C:\Users\me\AppData\Roaming\Chess Coach Board\data\engine\stockfish.exe"
    monkeypatch.setattr(rp.shutil, "which", lambda p: None)  # not resolvable on PATH
    monkeypatch.setattr(rp.os, "sep", "\\")
    monkeypatch.setattr(rp.os, "altsep", "/")
    monkeypatch.setattr(rp.os.path, "exists", lambda p: p == win_path)
    monkeypatch.setattr(rp.config, "STOCKFISH_PATH", win_path)
    assert rp._has_engine() is True


def test_has_engine_falls_back_to_existing_path_on_this_os(monkeypatch, tmp_path):
    from server.web import routes_puzzles as rp

    engine = tmp_path / "stockfish"
    engine.write_text("")  # exists but not executable / not on PATH
    monkeypatch.setattr(rp.shutil, "which", lambda p: None)
    monkeypatch.setattr(rp.config, "STOCKFISH_PATH", str(engine))
    assert rp._has_engine() is True


@pytest.fixture
def waiting_tactic(monkeypatch):
    interleave(monkeypatch, START)
    monkeypatch.setattr(routes_puzzles, "_has_engine", lambda: True)
    records = [_record("plain", [_mistake(3, "a2a3", AFTER_F3)]),
               _record("fork", [{**_mistake(1, "e2e4", drop=12.3), "san": "e4", "best_uci": "d2d4"}])]
    monkeypatch.setattr(routes_puzzles.puzzle_mistakes.history, "my_records", lambda *a: records)


def test_interleave_can_swap_in_a_mistake_puzzle(client, waiting_tactic, monkeypatch):
    deck = routes_puzzles.puzzle_mistakes
    build = Mock(wraps=deck.build_deck)
    monkeypatch.setattr(deck, "build_deck", build)
    monkeypatch.setitem(puzzle_scan._POOL, "building", True)
    nx = client.get("/api/puzzle/next?weakness=1").json()
    assert nx["source"] == "your_games"
    assert nx["played_uci"] == "e2e4"  # surfaced for the grey played-move arrow
    assert nx["win_drop"] == 12.3  # the original mistake's win% cost, for the badge
    build.assert_called_once()


def test_interleave_uses_the_stale_pool_and_requests_a_refresh(client, waiting_tactic, monkeypatch):
    monkeypatch.setattr(puzzle_scan, "_build_pool", lambda: pytest.fail("rebuilt the pool in the request"))
    assert client.get("/api/puzzle/next").json()["game_id"] == "fork"
    puzzle_scan.pool_refresher.assert_called_once_with(puzzle_scan.SOURCE)


@pytest.mark.parametrize("condition", ["theme", "difficulty", "off", "no-engine"])
def test_interleave_leaves_curated_requests_alone(client, waiting_tactic, monkeypatch, condition):
    assert client.get("/api/puzzle/next").json()["game_id"] == "fork"
    params = {"theme": {"theme": "fork"}, "difficulty": {"difficulty": "easier"}}
    monkeypatch.setattr(config, "PUZZLE_MISTAKE_INTERLEAVE", condition != "off")
    monkeypatch.setattr(routes_puzzles, "_has_engine", lambda: condition != "no-engine")
    nx = client.get("/api/puzzle/next", params=params.get(condition)).json()
    assert nx["id"] and "rating" in nx and "empty" not in nx
    if condition == "theme":
        assert "fork" in nx["themes"] and nx["trained_themes"] == ["fork"]


def test_interleave_draws_before_any_lookup(client, waiting_tactic, monkeypatch):
    monkeypatch.setattr(config, "PUZZLE_MISTAKE_INTERLEAVE_PROB", 0)
    monkeypatch.setattr(routes_puzzles, "_has_engine", lambda: pytest.fail("checked the engine"))
    monkeypatch.setattr(routes_puzzles.puzzle_mistakes, "build_deck", lambda *a: pytest.fail("built the deck"))
    monkeypatch.setattr(puzzle_scan, "pool", lambda: pytest.fail("asked for the pool"))
    monkeypatch.setattr(puzzle_scan, "_POOL", None)
    assert "rating" in client.get("/api/puzzle/next").json()


@pytest.mark.parametrize("cache", [{}, {"building": True}])
def test_interleave_never_waits_for_the_first_pool(client, waiting_tactic, monkeypatch, cache):
    monkeypatch.setattr(puzzle_scan, "_POOL", cache)
    monkeypatch.setattr(puzzle_scan, "pool", lambda: pytest.fail("asked for the first pool"))
    monkeypatch.setattr(routes_puzzles.puzzle_mistakes, "build_deck", lambda *a: pytest.fail("built the deck"))
    nx = client.get("/api/puzzle/next").json()
    assert nx["id"] and "rating" in nx and "empty" not in nx


@pytest.mark.parametrize("outcome", ["solve", "hint", "miss", "reveal"])
def test_curated_result_keeps_the_request_theme_after_resume(client, monkeypatch, outcome):
    monkeypatch.setattr(config, "PUZZLE_MISTAKE_INTERLEAVE", False)
    monkeypatch.setattr(puzzle_session, "_CURRENT", None)
    puzzle = {
        "id": "both", "fen": chess.STARTING_FEN, "moves": ["e2e4", "e7e5", "g1f3", "b8c6"],
        "rating": 1500, "rd": 50, "themes": ["fork", "pin"],
    }
    monkeypatch.setattr(puzzles_mod, "_merged_pool", lambda: [puzzle])
    card = client.get("/api/puzzle/next?theme=fork").json()
    body = {"id": card["id"]}
    assert client.post("/api/puzzle/move", json={**body, "uci": "e7e5"}).json()["correct"]
    if outcome == "hint":
        assert client.post("/api/puzzle/hint", json=body).json()["from_square"] == "b8"
    current = client.get("/api/puzzle/current").json()
    assert current["active"] and current["id"] == card["id"] and current["hinted"] == (outcome == "hint")
    assert not puzzle_rating.load_state()["history"]
    if outcome == "reveal":
        assert client.post("/api/puzzle/giveup", json=body).json()["solution_uci"] == ["b8c6"]
    else:
        uci = "g8f6" if outcome == "miss" else "b8c6"
        assert client.post("/api/puzzle/move", json={**body, "uci": uci}).json()["correct"] == (outcome != "miss")
    (entry,) = puzzle_rating.load_state()["history"]
    assert entry["theme"] == "fork" and entry["result"] == int(outcome == "solve")

    # The same position can also come from Tactics, even with a weakness filter.
    monkeypatch.setattr(puzzles_mod, "weakness_themes", lambda state: ["pin"])
    for query in ("", "?weakness=1&theme=fork"):
        assert client.get("/api/puzzle/next" + query).json()["id"] == card["id"]
        assert client.post("/api/puzzle/giveup", json=body).status_code == 200
        assert set(puzzle_rating.load_state()["history"][-1]) == {
            "id", "puzzle_rating", "result", "rated", "rating_after", "date",
        }


def test_interleave_toggle_roundtrips_through_settings_route(client):
    """Guards the whole toggle path: the SettingsPatch field, KEYS persistence, and live apply
    (a missing SettingsPatch field would silently drop the toggle)."""
    assert "puzzle_mistake_interleave" in client.get("/api/settings").json()["settings"]
    r = client.post("/api/settings", json={"puzzle_mistake_interleave": False}).json()
    assert r["settings"]["puzzle_mistake_interleave"] is False
    assert config.PUZZLE_MISTAKE_INTERLEAVE is False
    r = client.post("/api/settings", json={"puzzle_mistake_interleave": True}).json()
    assert r["settings"]["puzzle_mistake_interleave"] is True


def test_solve_flow_updates_rating(client, monkeypatch):
    # The fresh state uses a RANDOM user_seed, so the picked puzzle varies run-to-run; a small slice
    # of the baseline has rd>=PUZZLE_MAX_RD (unrated). Force every solved puzzle to count so this
    # exercises the Glicko path deterministically.
    monkeypatch.setattr(config, "PUZZLE_MAX_RD", 9999)
    nx = client.get("/api/puzzle/next").json()
    puzzle = puzzles_mod.get_puzzle(nx["id"])
    moves = puzzle["moves"]
    idx = 1
    last = None
    while True:
        last = client.post("/api/puzzle/move", json={"id": nx["id"], "uci": moves[idx]}).json()
        if last.get("is_complete") or not last.get("correct"):
            break
        idx += 2
    assert last["correct"] and last["is_complete"]
    assert last["rating"]["rating_after"] != last["rating"]["rating_before"]
    # State persisted: the streak shows in /state.
    assert client.get("/api/puzzle/state").json()["streak"] >= 1


def test_wrong_move_allows_retry_without_revealing_solution(client):
    nx = client.get("/api/puzzle/next").json()
    # A deliberately wrong UCI (not the solution move).
    r = client.post("/api/puzzle/move", json={"id": nx["id"], "uci": "a1a1"}).json()
    assert r["correct"] is False
    assert r["can_retry"] is True
    # The solution is NOT handed over on a miss — the user keeps trying or presses Show solution.
    assert "expected_uci" not in r and "solution_uci" not in r


def test_wrong_move_retry_then_giveup_scores_only_once(client, monkeypatch):
    monkeypatch.setattr(config, "PUZZLE_MAX_RD", 9999)
    prog = puzzle_session.set_current(puzzles_mod.get_puzzle("mHeaR"))
    wrong = client.post("/api/puzzle/move", json={"id": prog.id, "uci": "g1f3"}).json()
    assert wrong["can_retry"] and wrong["rating"]["rating_after"] == 1297.1
    assert (prog.scored, prog.failed, prog.finished, prog.attempts) == (True, True, False, 1)
    state = puzzle_rating.load_state()
    assert state["rating"] == pytest.approx(1297.06244875015, abs=1e-10)
    (entry,) = state["history"]
    assert (entry["id"], entry["result"], entry["rated"], entry["rating_after"]) == ("mHeaR", 0, True, 1297.1)

    retry = client.post("/api/puzzle/move", json={"id": prog.id, "uci": "c1e3"}).json()
    assert retry["can_retry"] and retry["rating"] is None
    assert (prog.scored, prog.failed, prog.finished, prog.attempts) == (True, True, False, 2)
    tries = {"tries": 2, "tried": ["g1f3", "c1e3"]}
    assert puzzle_rating.load_state() == {**state, "history": [{**entry, **tries}]}

    shown = client.post("/api/puzzle/giveup", json={"id": prog.id}).json()
    assert shown["solution_uci"] == ["c4f7", "e8f7", "d1d8"]
    assert (prog.scored, prog.failed, prog.finished, prog.attempts) == (True, True, True, 2)
    assert puzzle_rating.load_state() == {**state, "history": [{**entry, **tries, "solved": False}]}


def test_show_solution_reveals_line(client):
    nx = client.get("/api/puzzle/next").json()
    r = client.post("/api/puzzle/giveup", json={"id": nx["id"]}).json()
    assert r["solution_uci"] and r["solution_san"]
    # After showing the solution the puzzle is finished, so resume reports nothing to resume.
    assert client.get("/api/puzzle/current").json()["finished"] is True


def test_current_resumes_in_progress_puzzle(client):
    nx = client.get("/api/puzzle/next").json()
    cur = client.get("/api/puzzle/current").json()
    assert cur["active"] is True and cur["finished"] is False
    assert cur["id"] == nx["id"]
    assert cur["side_to_move"] in ("white", "black")
    assert cur["ahead"] == nx["ahead"] and "moves" not in cur


def test_move_without_active_puzzle_is_a_conflict(client):
    r = client.post("/api/puzzle/move", json={"id": "nope", "uci": "e2e4"})
    assert r.status_code == 409


# --- Puzzle storm (timed rush) over the HTTP surface -------------------------------------------

def test_storm_start_serves_a_puzzle_and_scoreboard(client):
    view = client.post("/api/puzzle/storm/start").json()
    assert view["active"] is True and view["ended"] is False
    assert view["score"] == 0 and view["remaining"] > 0
    assert view["puzzle"]["id"] and view["puzzle"]["side_to_move"] in ("white", "black")
    assert "moves" not in view["puzzle"] and "ahead" not in view["puzzle"]  # never leak the solution
    st = client.get("/api/puzzle/storm/state").json()
    assert st["active"] is True and "high" in st


def test_storm_full_solve_scores_then_next(client):
    view = client.post("/api/puzzle/storm/start").json()
    moves = puzzles_mod.get_puzzle(view["puzzle"]["id"])["moves"]
    last = None
    for i in range(1, len(moves), 2):
        last = client.post("/api/puzzle/storm/move", json={"uci": moves[i]}).json()
        if last.get("puzzle_done"):
            break
    assert last["solved"] is True and last["score"] == 1
    nxt = client.post("/api/puzzle/storm/start")  # a fresh run resets the score
    assert nxt.json()["score"] == 0


def test_storm_wrong_move_records_a_miss(client):
    client.post("/api/puzzle/storm/start")
    res = client.post("/api/puzzle/storm/move", json={"uci": "a1a1"}).json()
    assert res["correct"] is False and res["misses"] == 1


def _ended_storm(client, monkeypatch):
    """Solves one made-up puzzle, ends the run with the next one open and returns what that answers."""
    monkeypatch.setattr(puzzles_mod, "_merged_pool", lambda: rated_pool(r1350=20))
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "a-key")
    state = puzzle_rating.load_state()
    state.update(storm_high=0, storm_best_combo=4)
    puzzle_rating.save_state(state)
    client.post("/api/puzzle/storm/start")
    client.post("/api/puzzle/storm/move", json={"uci": "b5c6"})
    client.get("/api/puzzle/storm/next")
    return client.post("/api/puzzle/storm/end").json()


def test_storm_end_answers_with_the_result_and_saves_the_bests(client, monkeypatch):
    result = _ended_storm(client, monkeypatch)
    assert {**result, "log": [entry["solved"] for entry in result["log"]]} == {
        "active": False, "ended": True, "score": 1, "combo": 1, "best_combo": 1, "misses": 0, "remaining": 0.0,
        "high": 1, "new_high": True, "previous_high": 0, "results": [True], "log": [True],
    }
    state = client.get("/api/puzzle/storm/state").json()
    assert (state["active"], state["high"], state["best_combo_ever"]) == (False, 1, 4)
    assert client.get("/api/puzzle/current").json() == {"active": False}


def test_an_ended_storm_can_be_reviewed_until_the_next_start(client, monkeypatch):
    view = _ended_storm(client, monkeypatch)
    for _ in range(2):
        assert client.get("/api/puzzle/storm/review").json() == {"log": view["log"]}
        assert "all 1 solved" in client.post("/api/puzzle/storm/summary").json()["answer"]
        assert client.post("/api/puzzle/storm/end").json() == view
    client.post("/api/puzzle/storm/start")
    assert client.get("/api/puzzle/storm/review").json() == {"log": []}
    assert client.post("/api/puzzle/storm/summary").status_code == 404


def test_looking_at_an_ended_storm_is_no_training(client, monkeypatch, streak_clock):
    streak_clock("2026-12-16T12:00")
    [entry] = _ended_storm(client, monkeypatch)["log"]
    streak_clock("2026-12-17T12:00")
    saved, day = puzzle_rating.load_state(), client.get("/api/puzzle/day").json()
    for method, look in (
        ("GET", "storm/review"), ("POST", "storm/summary"), ("GET", f"solution?id={entry['id']}"), ("GET", "storm/state"),
        ("GET", "storm/next"), ("POST", "storm/end"),
    ):
        assert client.request(method, f"/api/puzzle/{look}").status_code == 200
        assert puzzle_rating.load_state() == saved
        assert client.get("/api/puzzle/day").json() == day
    assert (saved["last_active_date"], saved["daily_streak"]) == ("2026-12-16", 1)


def test_ending_no_storm(client, monkeypatch):
    monkeypatch.setattr(puzzle_storm, "_RUN", None)
    assert client.post("/api/puzzle/storm/end").json() == {"ended": True}
    assert client.get("/api/puzzle/storm/state").json()["active"] is False


def test_ending_a_storm_when_puzzles_are_disabled(client, monkeypatch):
    monkeypatch.setattr(config, "PUZZLES_ENABLED", False)
    response = client.post("/api/puzzle/storm/end")
    assert (response.status_code, response.json()) == (404, {"error": "Puzzle mode is disabled."})


def test_storm_review_logs_a_missed_puzzle(client):
    view = client.post("/api/puzzle/storm/start").json()
    pid = view["puzzle"]["id"]
    client.post("/api/puzzle/storm/move", json={"uci": "a1a1"})  # a wrong move resolves the puzzle
    log = client.get("/api/puzzle/storm/review").json()["log"]
    assert len(log) == 1
    entry = log[0]
    assert entry["id"] == pid and entry["solved"] is False and entry["your_move"] == "a1a1"
    assert entry["fen"] and isinstance(entry["themes"], list)


def test_storm_review_logs_a_solved_puzzle(client):
    view = client.post("/api/puzzle/storm/start").json()
    moves = puzzles_mod.get_puzzle(view["puzzle"]["id"])["moves"]
    for i in range(1, len(moves), 2):
        if client.post("/api/puzzle/storm/move", json={"uci": moves[i]}).json().get("puzzle_done"):
            break
    log = client.get("/api/puzzle/storm/review").json()["log"]
    assert log and log[-1]["solved"] is True


_FORK = {
    "id": "fork", "fen": "r4k2/8/8/3N4/8/8/8/6K1 b - - 0 1", "moves": ["f8e8", "d5c7", "e8d7", "c7a8"],
    "rating": 1350, "rd": 50, "themes": ["fork", "endgame"],
}
_FORK_START, _FORK_AFTER_THE_CHECK = "r3k3/8/8/3N4/8/8/8/6K1 w - - 1 2", "r7/2Nk4/8/8/8/8/8/6K1 w - - 3 3"


@pytest.mark.parametrize("line, tried, chat_fen", [
    (["d5b4"], [("d5b4", _FORK_START, False, 1)], _FORK_START),
    (["d5c7", "c7b5"], [("d5c7", _FORK_START, True, 1), ("c7b5", _FORK_AFTER_THE_CHECK, False, 3)], _FORK_AFTER_THE_CHECK),
], ids=["first move", "later move"])
def test_the_coach_sees_a_storm_miss_in_the_position_it_was_played_in(client, monkeypatch, line, tried, chat_fen):
    monkeypatch.setattr(puzzles_mod, "_merged_pool", lambda: [_FORK])
    explained = []
    monkeypatch.setattr(claude_bridge, "explain_puzzle", lambda puzzle, outcome, **facts: (
        explained.append((puzzle["id"], outcome, facts["tried"])) or {"answer": "The knight leaves the fork.", "session_id": "one"}
    ))
    client.post("/api/puzzle/storm/start")
    for uci in line:
        client.post("/api/puzzle/storm/move", json={"uci": uci})
    [missed] = client.post("/api/puzzle/storm/end").json()["log"]
    asked = {"id": missed["id"], "outcome": "failed", "your_move": missed["your_move"], "ply_index": missed["ply_index"]}
    assert client.post("/api/puzzle/explain", json=asked).json() == {
        "answer": "The knight leaves the fork.", "session_id": "one", "chat_fen": chat_fen,
    }
    assert explained == [("fork", "failed", [dict(zip(("uci", "fen_before", "correct", "ply_index"), move)) for move in tried])]


@pytest.mark.parametrize("asked", [
    {"outcome": "solved_first_try", "your_move": "c7a8", "ply_index": 3}, {"outcome": "failed", "ply_index": 3},
    {"outcome": "failed", "your_move": "c7b5"},
], ids=["solved", "no move", "no place"])
def test_without_a_miss_and_its_place_the_coach_starts_from_the_puzzle(client, monkeypatch, asked):
    monkeypatch.setattr(puzzles_mod, "_merged_pool", lambda: [_FORK])
    monkeypatch.setattr(claude_bridge, "explain_puzzle", lambda puzzle, outcome, *, your_move, tried: {"answer": [your_move, tried]})
    answer = client.post("/api/puzzle/explain", json={"id": "fork", **asked}).json()
    assert (answer["answer"], answer["chat_fen"]) == ([asked.get("your_move"), None], _FORK_START)


def test_a_miss_with_its_place_is_not_the_try_of_an_exercise_with_the_same_puzzle(client, monkeypatch):
    monkeypatch.setattr(puzzles_mod, "_merged_pool", lambda: [_FORK])
    puzzle_session.set_current(_FORK)
    client.post("/api/puzzle/move", json={"id": "fork", "uci": "d5b4"})
    monkeypatch.setattr(claude_bridge, "explain_puzzle", lambda puzzle, outcome, *, your_move, tried: {"answer": [move["uci"] for move in tried]})
    asked = {"id": "fork", "outcome": "failed", "your_move": "d5b4"}
    assert client.post("/api/puzzle/explain", json=asked).json()["answer"] == ["d5b4"]
    of_the_run = client.post("/api/puzzle/explain", json={**asked, "your_move": "c7b5", "ply_index": 3}).json()
    assert (of_the_run["answer"], of_the_run["chat_fen"]) == (["d5c7", "c7b5"], _FORK_AFTER_THE_CHECK)


def test_the_coach_can_be_asked_about_a_puzzle_without_a_line(client, monkeypatch):
    damaged = {"id": "damaged", "fen": _FORK_START, "moves": [], "rating": 1350, "rd": 50, "themes": []}
    monkeypatch.setattr(puzzles_mod, "_merged_pool", lambda: [damaged])
    monkeypatch.setattr(claude_bridge, "explain_puzzle", lambda puzzle, outcome, *, your_move, tried: {"answer": [your_move, tried]})
    answer = client.post("/api/puzzle/explain", json={"id": "damaged", "outcome": "failed", "your_move": "d5b4", "ply_index": 1}).json()
    assert (answer["answer"], answer["chat_fen"]) == (["d5b4", []], _FORK_START)


def test_puzzle_solution_reveals_the_line_for_review(client):
    view = client.post("/api/puzzle/storm/start").json()
    pid = view["puzzle"]["id"]
    sol = client.get("/api/puzzle/solution", params={"id": pid}).json()
    full = puzzles_mod.get_puzzle(pid)["moves"]
    assert sol["solution_uci"] == full[1:]  # setup move omitted; solver's line only
    assert len(sol["solution_san"]) == len(full) - 1 and sol["solve_fen"]


@pytest.mark.parametrize(("fen", "moves", "scenes", "story"), [
    ("5rk1/6pp/7N/8/8/1Q6/8/6K1 b - - 0 21", "g8h8 b3g8 f8g8 h6f7", ["Queen to g8", "Checkmate"],
     ["Your queen goes to g8 with check.", "Black takes your queen on g8.", "Your knight goes to f7. Checkmate."]),
    ("6k1/8/1q6/8/8/7n/6PP/5RK1 w - - 0 21", "g1h1 b6g1 f1g1 h3f2", ["Queen to g1", "Checkmate"],
     ["Your queen goes to g1 with check.", "White takes your queen on g1.", "Your knight goes to f2. Checkmate."]),
], ids=["white", "black"])
def test_the_solution_of_a_puzzle_comes_with_scenes_and_sentences(client, monkeypatch, fen, moves, scenes, story):
    monkeypatch.setattr(puzzles_mod, "_merged_pool", lambda: [{"id": "made-up", "fen": fen, "moves": moves.split()}])
    solution = client.get("/api/puzzle/solution", params={"id": "made-up"}).json()
    assert solution["show"] == {
        "base": solution["solve_fen"], "ucis": moves.split()[1:], "sans": solution["solution_san"],
        "scenes": [{"label": label, "plies": plies} for label, plies in zip(scenes, (1, 3))], "story": story,
    }


def test_puzzle_solution_unknown_id_404s(client):
    assert client.get("/api/puzzle/solution", params={"id": "nope"}).status_code == 404
