import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import config
from server.core import puzzle_endgame, puzzle_lines, puzzle_rating, puzzle_safety, puzzle_scan, puzzle_session, puzzle_threats
from server.web.app import create_app


def test_day_reads_histories_without_serving(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "PUZZLES_ENABLED", True)
    monkeypatch.setattr(puzzle_threats, "daily_goal", lambda: 10)
    monkeypatch.setattr(puzzle_safety, "daily_goal", lambda: 8)
    monkeypatch.setattr(puzzle_scan, "today_cards", lambda state, today: [{"id": "a"}, {"id": "b"}])
    monkeypatch.setattr(puzzle_session, "_CURRENT", None)
    current = puzzle_session.set_current({"id": "keep"})
    client = TestClient(create_app())
    path = tmp_path / "puzzles" / "state.json"
    assert client.get("/api/puzzle/day").json()["scan"]["done"] == 0
    assert not path.exists()

    attempt = {"at": datetime.now().astimezone().isoformat(), "ok": True}
    state = puzzle_rating.load_state()
    state["quizzes"] = {
        "scan": {"a": {"history": [attempt]}, "outside-mix": {"history": [attempt]}},
        "threats": {"a": {"history": [attempt, attempt]}, "b": {"history": [attempt]}},
    }
    puzzle_rating.save_state(state)
    before = path.read_bytes()
    response = client.get("/api/puzzle/day")
    assert response.status_code == 200
    assert response.json() == {
        "day": config.training_day(datetime.fromisoformat(attempt["at"])).isoformat(),
        "threats": {"done": 2, "goal": 10, "clean": 2, "text": "Today 2/10 · right first try 2/2"},
        "scan": {"done": 1, "total": 2, "clean": 1, "text": "Today 1/2 · right first try 1/1"},
        "safety": {"done": 0, "goal": 8, "clean": 0, "text": "Today 0/8"},
    }
    assert puzzle_session.get_current() is current
    assert current.ply_index == 1 and not current.finished
    assert path.read_bytes() == before


@pytest.mark.parametrize("drill", [puzzle_endgame, puzzle_lines])
@pytest.mark.parametrize("size, goal", [(0, 0), (3, 3), (12, 10)])
def test_drill_goal_caps_at_pool_size(monkeypatch, drill, size, goal):
    monkeypatch.setattr(drill, "pool", lambda: {"cards": [{}] * size})
    assert drill.daily_goal() == goal


def test_day_adds_only_drills_answered_on_the_training_day(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "PUZZLES_ENABLED", True)
    monkeypatch.setattr(config, "DAY_START_HOUR", 4)
    monkeypatch.setattr(puzzle_threats, "daily_goal", lambda: 10)
    monkeypatch.setattr(puzzle_scan, "today_cards", lambda state, today: [])
    monkeypatch.setattr(puzzle_safety, "daily_goal", lambda: 10)
    monkeypatch.setattr(puzzle_endgame, "pool", lambda: {"cards": [{}, {}]})
    monkeypatch.setattr(puzzle_lines, "pool", lambda: {"cards": [{}] * 12})
    client = TestClient(create_app())
    url = "/api/puzzle/day?day=2026-12-01"
    original = client.get(url)
    assert original.json() == {
        "day": "2026-12-01",
        "threats": {"done": 0, "goal": 10, "clean": 0, "text": "Today 0/10"},
        "scan": {"done": 0, "total": 0, "clean": 0, "text": "Today 0/0"},
        "safety": {"done": 0, "goal": 10, "clean": 0, "text": "Today 0/10"},
    }
    state = puzzle_rating.load_state()
    yesterday = {"at": "2026-12-01T03:59:59", "ok": True}
    for mode in ("endgame", "lines"):
        puzzle_scan._file(state, mode, "a", yesterday)
    puzzle_rating.save_state(state)
    assert client.get(url).content == original.content

    miss = {"at": "2026-12-01T04:00:00", "ok": False}
    retry = {"at": "2026-12-01T04:01:00", "ok": True}
    overnight = {"at": "2026-12-02T03:59:59", "ok": True}
    puzzle_scan._file(state, "endgame", "a", retry)
    puzzle_scan._file(state, "endgame", "a", miss)
    puzzle_scan._file(state, "endgame", "b", overnight)
    puzzle_rating.save_state(state)
    endgame = {"done": 2, "goal": 2, "clean": 1, "text": "Today 2/2 done · right first try 1/2"}
    assert client.get(url).json() == {**original.json(), "endgame": endgame}

    puzzle_scan._file(state, "lines", "a", overnight)
    puzzle_scan._file(state, "lines", "a", miss)
    puzzle_rating.save_state(state)
    path = tmp_path / "puzzles" / "state.json"
    before = path.read_bytes()
    assert client.get(url).json() == {
        **original.json(), "endgame": endgame,
        "lines": {"done": 1, "goal": 10, "clean": 0, "text": "Today 1/10 · right first try 0/1"},
    }
    assert path.read_bytes() == before


def test_today_refresh_on_boot_tab_and_back():
    main = (Path(__file__).resolve().parents[1] / "frontend/main.js").read_text(encoding="utf-8")
    navigation = main.split("function initNavigation()", 1)[1].split("\n}\n", 1)[0]
    assert 'tab.addEventListener("click", () => navigate(tab.dataset.root))' in navigation
    assert '$("task-back").addEventListener("click", goBack)' in navigation
    assert "history.back()" in main.split("function goBack()", 1)[1].split("\n}\n", 1)[0]
    assert "navigate(e.state.kind, { entry: e.state, pop: true })" in navigation
    navigate = main.split("function navigate(kind", 1)[1].split("\n}\n", 1)[0]
    assert 'if (kind === "home") refreshDrillProgress();' in navigate.split("return;", 1)[0]
    assert 'if (kind === "home") {\n    refreshDate();\n    if (!opts.resume) refreshDrillProgress();' in navigate
    assert "configureTraining()" in main.split("function boot()", 1)[1].split("\n}\n", 1)[0]
    config_body = main.split("function configureTraining()", 1)[1].split("\n}\n", 1)[0]
    assert 'if (route.kind === "home") refreshDrillProgress();' in config_body


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_today_drill_badges():
    subprocess.run(["node", Path(__file__).parent / "js/today_drills.mjs"], check=True, timeout=30)


def test_explicit_day_counts_across_midnight(monkeypatch):
    monkeypatch.setattr(config, "PUZZLES_ENABLED", True)
    monkeypatch.setattr(config, "DAY_START_HOUR", 3)
    attempts = [
        ("2025-04-10T02:59", False),
        ("2025-04-10T23:59", True),
        ("2025-04-11T00:01", True),
        ("2025-04-11T02:59", True),
        ("2025-04-11T03:01", True),
    ]
    cards = {
        at: {"history": [{"at": datetime.fromisoformat(at).astimezone().isoformat(), "ok": ok}]}
        for at, ok in attempts
    }
    modes = ("threats", "scan", "safety")
    state = puzzle_rating.load_state()
    state["quizzes"] = {mode: cards for mode in modes}
    puzzle_rating.save_state(state)
    monkeypatch.setattr(puzzle_scan, "today_cards", lambda state, today: [{"id": at} for at in cards])
    monkeypatch.setattr(puzzle_threats, "daily_goal", lambda: 5)
    monkeypatch.setattr(puzzle_safety, "daily_goal", lambda: 5)
    client = TestClient(create_app())
    for day, done, clean in [("2025-04-09", 1, 0), ("2025-04-10", 3, 3), ("2025-04-11", 1, 1)]:
        response = client.get("/api/puzzle/day", params={"day": day})
        assert response.status_code == 200
        payload = response.json()
        assert payload["day"] == day
        for mode in modes:
            assert (payload[mode]["done"], payload[mode]["clean"]) == (done, clean)


@pytest.mark.parametrize("day", ["", "2025-02-30", "20250410", "2025-W15-4", "2025-4-10"])
def test_day_rejects_malformed_date(monkeypatch, day):
    monkeypatch.setattr(config, "PUZZLES_ENABLED", True)
    response = TestClient(create_app()).get("/api/puzzle/day", params={"day": day})
    assert response.status_code == 400
    assert response.json() == {"error": "Expected day in YYYY-MM-DD format."}


def test_default_day_matches_current_training_day(monkeypatch):
    monkeypatch.setattr(config, "PUZZLES_ENABLED", True)
    today = datetime(2025, 4, 10).date()
    monkeypatch.setattr(config, "training_day", lambda moment: today)
    state = puzzle_rating.load_state()
    for drill in (puzzle_endgame, puzzle_lines):
        monkeypatch.setattr(drill, "daily_goal", lambda: 10)
        puzzle_scan._file(state, drill.SOURCE, "a", {"at": "2025-04-10T12:00:00", "ok": True})
    puzzle_rating.save_state(state)
    client = TestClient(create_app())
    default = client.get("/api/puzzle/day")
    explicit = client.get("/api/puzzle/day", params={"day": today.isoformat()})
    assert default.status_code == explicit.status_code == 200
    assert default.json()["day"] == today.isoformat()
    assert default.json() == explicit.json()
    assert default.json()["endgame"]["done"] == default.json()["lines"]["done"] == 1
