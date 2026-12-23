import json
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import config
from server.core import puzzle_endgame, puzzle_lines, puzzle_rating, puzzle_safety, puzzle_scan, puzzle_session
from server.web.app import create_app


def test_day_reads_histories_without_serving(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "PUZZLES_ENABLED", True)
    monkeypatch.setattr(puzzle_safety, "daily_goal", lambda: 8)
    monkeypatch.setattr(puzzle_endgame, "pool", lambda: {"cards": []})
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
        "safety": {"a": {"history": [attempt, attempt]}, "b": {"history": [attempt]}},
    }
    puzzle_rating.save_state(state)
    before = path.read_bytes()
    response = client.get("/api/puzzle/day")
    assert response.status_code == 200
    assert response.json() == {
        "day": config.training_day(datetime.fromisoformat(attempt["at"])).isoformat(),
        "daily_streak": 0, "best_daily_streak": 0,
        "scan": {"done": 1, "total": 2, "clean": 1, "text": "Today 1/2 · right first try 1/1"},
        "safety": {"done": 2, "goal": 8, "clean": 2, "text": "Today 2/8 · right first try 2/2"},
        "goals": {"endgame": 0, "lines": 10, "tactics": 10},
        "your_games": {"done": 0, "goal": 0, "clean": 0, "text": "Today 0/0"},
    }
    assert puzzle_session.get_current() is current
    assert current.ply_index == 1 and not current.finished
    assert path.read_bytes() == before


def _utc(at):
    return datetime.fromisoformat(at).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_a_result_saved_without_theme_loads_and_counts_as_tactics(monkeypatch):
    monkeypatch.setattr(config, "PUZZLES_ENABLED", True)
    history = [
        {
            "id": "a", "puzzle_rating": 1500, "result": 0, "rated": True,
            "rating_after": 1480.0, "date": _utc("2026-12-08T12:00"),
        },
        {
            "id": "b", "puzzle_rating": 1500, "result": 1, "rated": True,
            "rating_after": 1500.0, "date": _utc("2026-12-08T12:01"), "theme": "defensiveMove",
        },
    ]
    state = puzzle_rating.load_state()
    state["history"] = history
    puzzle_rating.save_state(state)
    path = Path(puzzle_rating._state_path())
    before = path.read_bytes()
    assert set(json.loads(before)["history"][0]) == {
        "id", "puzzle_rating", "result", "rated", "rating_after", "date",
    }
    assert puzzle_rating.load_state()["history"] == history

    day = TestClient(create_app()).get("/api/puzzle/day?day=2026-12-08").json()
    assert day["tactics"] == {"done": 1, "goal": 10, "clean": 0, "text": "Today 1/10 · right first try 0/1"}
    assert set(day["goals"]) == {"endgame", "lines"}
    assert path.read_bytes() == before


@pytest.mark.parametrize("past", [False, True], ids=["today", "past day"])
def test_old_answers_of_defense_leave_tactics_its_goal_and_the_streak_as_they_are(monkeypatch, past):
    monkeypatch.setattr(config, "PUZZLES_ENABLED", True)
    at = datetime(2026, 12, 8, 12).astimezone() if past else datetime.now().astimezone()
    answered = {"date": _utc(at.isoformat()), "rated": True}
    training_day = config.training_day(at).isoformat()
    defense = [
        {**answered, "id": "once", "result": 1, "theme": "defensiveMove"},
        # First in Defense, and the same puzzle again in Tactics: only the first answer of a day counts.
        {**answered, "id": "twice", "result": 1, "theme": "defensiveMove"},
        {**answered, "id": "twice", "result": 0, "rated": False},
    ]
    tactics = [{**answered, "id": "a", "result": 0}]
    state = puzzle_rating.load_state()
    state.update(last_active_date=training_day, daily_streak=4, best_daily_streak=9)
    client = TestClient(create_app())

    def day(history):
        puzzle_rating.save_state({**state, "history": history})
        return client.get("/api/puzzle/day", params={"day": training_day} if past else {}).json()

    resting, playing = day(defense), day(defense + tactics)
    assert "tactics" not in resting and resting["goals"]["tactics"] == 10
    assert set(resting["goals"]) == {"endgame", "lines", "tactics"}
    assert playing["tactics"] == {"done": 1, "goal": 10, "clean": 0, "text": "Today 1/10 · right first try 0/1"}
    assert set(playing["goals"]) == {"endgame", "lines"}
    for shown, history in ((resting, []), (playing, tactics)):
        assert "defense" not in shown and shown == day(history)
        assert past or (shown["daily_streak"], shown["best_daily_streak"]) == (4, 9)


def test_day_counts_a_puzzle_for_tactics_after_its_first_result(monkeypatch):
    monkeypatch.setattr(config, "PUZZLES_ENABLED", True)
    first = _utc("2026-12-08T12:00")
    later = _utc("2026-12-08T12:01")
    state = puzzle_rating.load_state()
    state["history"] = [
        {"id": "a", "date": later, "result": 1, "rated": True},
        {"id": "a", "date": first, "result": 0, "rated": False},
        {"id": "b", "date": later, "result": 1, "rated": False, "theme": "fork"},
        {"id": "b", "date": first, "result": 1, "rated": True},
        {"id": "c", "date": later, "result": 1, "rated": False},
        {"id": "c", "date": first, "result": 1, "rated": True, "theme": "fork"},
    ]
    puzzle_rating.save_state(state)
    day = TestClient(create_app()).get("/api/puzzle/day?day=2026-12-08").json()
    assert day["tactics"] == {"done": 2, "goal": 10, "clean": 1, "text": "Today 2/10 · right first try 1/2"}


def test_day_counts_the_full_history_and_drops_each_played_goal(monkeypatch):
    monkeypatch.setattr(config, "PUZZLES_ENABLED", True)
    client = TestClient(create_app())
    url = "/api/puzzle/day?day=2026-12-08"
    state = puzzle_rating.load_state()
    at = _utc("2026-12-08T12:00")
    for drill in (puzzle_endgame, puzzle_lines):
        monkeypatch.setattr(drill, "daily_goal", lambda: 10)
        puzzle_scan._file(state, drill.SOURCE, "a", {"at": at, "ok": True})
    state["history"] = [{"id": "other", "date": at, "result": 1, "theme": "pin"}]
    puzzle_rating.save_state(state)
    day = client.get(url).json()
    assert "tactics" not in day and day["goals"] == {"tactics": 10}

    state["history"].extend({"id": str(i), "date": at, "result": 1} for i in range(51))
    puzzle_rating.save_state(state)
    day = client.get(url).json()
    assert day["tactics"] == {"done": 51, "goal": 10, "clean": 51, "text": "Today 51/10 done · right first try 51/51"}
    assert day["goals"] == {}


def test_curated_utc_timestamps_use_the_local_training_day(monkeypatch):
    monkeypatch.setattr(config, "PUZZLES_ENABLED", True)
    monkeypatch.setattr(config, "DAY_START_HOUR", 3)
    client = TestClient(create_app())
    state = puzzle_rating.load_state()
    state["history"] = [
        {"id": "a", "date": _utc("2025-04-10T02:59"), "result": 0},
        {"id": "a", "date": _utc("2025-04-10T03:00"), "result": 1},
        {"id": "b", "date": _utc("2025-04-11T03:00"), "result": 1},
    ]
    puzzle_rating.save_state(state)
    for day, clean in [("2025-04-09", 0), ("2025-04-10", 1), ("2025-04-11", 1)]:
        tactics = client.get("/api/puzzle/day", params={"day": day}).json()["tactics"]
        assert (tactics["done"], tactics["clean"]) == (1, clean)


def test_day_deck_mixed_offsets_at_the_training_boundary(monkeypatch):
    monkeypatch.setattr(config, "PUZZLES_ENABLED", True)
    monkeypatch.setattr(config, "DAY_START_HOUR", 3)
    plus_nine = timezone(timedelta(hours=9))
    state = puzzle_rating.load_state()
    state["practiced"] = {
        "a": {"history": [
            {"at": _utc("2025-04-10T02:59"), "ok": False},
            {"at": datetime(2025, 4, 10, 3, 0).astimezone(plus_nine).isoformat(), "ok": True},
        ]},
        "b": {"history": [
            {"at": datetime(2025, 4, 11, 2, 59).astimezone(plus_nine).isoformat(), "ok": False},
            {"at": _utc("2025-04-11T03:00"), "ok": True},
        ]},
    }
    puzzle_rating.save_state(state)
    client = TestClient(create_app())
    for day, done, clean in [("2025-04-09", 1, 0), ("2025-04-10", 2, 1), ("2025-04-11", 1, 1)]:
        status = client.get("/api/puzzle/day", params={"day": day}).json()["your_games"]
        assert (status["done"], status["clean"]) == (done, clean)


@pytest.mark.parametrize("size, goal", [(0, 0), (3, 3), (12, 10)])
def test_drill_goal_caps_at_pool_size(monkeypatch, size, goal):
    monkeypatch.setattr(puzzle_endgame, "pool", lambda: {"cards": [{}] * size})
    assert puzzle_endgame.daily_goal() == goal


def test_day_adds_only_drills_answered_on_the_training_day(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "PUZZLES_ENABLED", True)
    monkeypatch.setattr(config, "DAY_START_HOUR", 4)
    monkeypatch.setattr(puzzle_scan, "today_cards", lambda state, today: [])
    monkeypatch.setattr(puzzle_safety, "daily_goal", lambda: 10)
    monkeypatch.setattr(puzzle_endgame, "pool", lambda: {"cards": [{}, {}]})
    client = TestClient(create_app())
    url = "/api/puzzle/day?day=2026-12-01"
    original = client.get(url)
    assert original.json() == {
        "day": "2026-12-01",
        "scan": {"done": 0, "total": 0, "clean": 0, "text": "Today 0/0"},
        "safety": {"done": 0, "goal": 10, "clean": 0, "text": "Today 0/10"},
        "goals": {"endgame": 2, "lines": 10, "tactics": 10},
        "your_games": {"done": 0, "goal": 0, "clean": 0, "text": "Today 0/0"},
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
    assert client.get(url).json() == {
        **original.json(), "endgame": endgame, "goals": {"lines": 10, "tactics": 10},
    }

    puzzle_scan._file(state, "lines", "a", overnight)
    puzzle_scan._file(state, "lines", "a", miss)
    puzzle_rating.save_state(state)
    path = tmp_path / "puzzles" / "state.json"
    before = path.read_bytes()
    assert client.get(url).json() == {
        **original.json(), "endgame": endgame,
        "lines": {"done": 1, "goal": 10, "clean": 0, "text": "Today 1/10 · right first try 0/1"},
        "goals": {"tactics": 10},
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
    assert 'if (kind === "home") {\n    if (!opts.resume) refreshDrillProgress();' in navigate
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
    modes = ("scan", "safety", "lines", "endgame")
    state = puzzle_rating.load_state()
    state["quizzes"] = {mode: cards for mode in modes}
    puzzle_rating.save_state(state)
    monkeypatch.setattr(puzzle_scan, "today_cards", lambda state, today: [{"id": at} for at in cards])
    monkeypatch.setattr(puzzle_safety, "daily_goal", lambda: 5)
    monkeypatch.setattr(puzzle_lines, "daily_goal", lambda: 5)
    monkeypatch.setattr(puzzle_endgame, "daily_goal", lambda: 5)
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


@pytest.mark.parametrize("last, expected", [("2025-04-08", 0), ("2025-04-09", 4)])
def test_default_day_matches_current_training_day(monkeypatch, streak_clock, last, expected):
    monkeypatch.setattr(config, "PUZZLES_ENABLED", True)
    today = config.training_day(streak_clock("2025-04-11T02:59"))
    state = puzzle_rating.load_state()
    state["history"] = [{"id": "a", "date": _utc("2025-04-10T12:00"), "result": 1}]
    for drill in (puzzle_endgame, puzzle_lines):
        monkeypatch.setattr(drill, "daily_goal", lambda: 10)
        puzzle_scan._file(state, drill.SOURCE, "a", {"at": "2025-04-10T12:00:00", "ok": True})
    state.update(last_active_date=last, daily_streak=4, best_daily_streak=9)
    puzzle_rating.save_state(state)
    # The request starts just before 03:00. A second clock read would see tomorrow.
    tomorrow = streak_clock("2025-04-11T03:00")
    monkeypatch.setattr(config, "training_day", lambda moment: tomorrow.date() if moment is tomorrow else today)
    client = TestClient(create_app())
    default = client.get("/api/puzzle/day")
    explicit = client.get("/api/puzzle/day", params={"day": today.isoformat()})
    assert default.status_code == explicit.status_code == 200
    assert default.json()["day"] == today.isoformat()
    assert "daily_streak" not in explicit.json() and "best_daily_streak" not in explicit.json()
    assert default.json() == {**explicit.json(), "daily_streak": expected, "best_daily_streak": 9}
    assert default.json()["endgame"]["done"] == default.json()["lines"]["done"] == 1
    assert default.json()["tactics"]["done"] == 1 and default.json()["goals"] == {}
