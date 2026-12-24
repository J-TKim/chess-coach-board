import json
from datetime import date, datetime
from unittest.mock import Mock

import pytest

from server import config
from server.core import analysis_cache, engine, history, puzzle_endgame, puzzle_lines, puzzle_mistakes as pm
from server.core import puzzle_rating, puzzle_safety, puzzle_scan
from server.insights.__main__ import ATTEMPT_MODES
from test_attempts_golden import _files
from test_endgame import _record
from test_safety_flow import _attempts_output
from test_today_drills import _utc


@pytest.fixture(autouse=True)
def drill_days(monkeypatch):
    monkeypatch.setattr(pm, "_now", lambda: datetime(2026, 12, 6, 2, 59).astimezone())
    for drill in (puzzle_endgame, puzzle_safety):
        monkeypatch.setattr(drill, "_POOL", {})
    monkeypatch.setattr(puzzle_scan, "pool_refresher", None)


@pytest.mark.parametrize("mode", ["endgame", "lines"])
def test_drill_attempts_without_state(tmp_path, mode):
    assert _attempts_output(str(tmp_path), mode) == {"mode": mode, "docs": {}, "records": {}, "queue": {}}
    assert not (tmp_path / "puzzles").exists()


@pytest.mark.parametrize("mode", ["endgame", "lines"])
def test_no_drill_span_from_a_deck_serve_or_another_quiz(mode):
    state = {pm.QUEUE: {"2026-12-01": {"due": 1, "new": 0}}}
    puzzle_scan._file(state, "scan", "other", {"at": "2026-12-02T12:00", "ok": True})
    assert ATTEMPT_MODES[mode](state)["queue"] == {}


# Endgames has one card here, from a game played on 1 December at 00:00 UTC. It counts from the training day after the
# analysis of that game, and 02:59 still belongs to the day before. The goal of Line vision is the same on every day.
@pytest.mark.parametrize("drill, analyzed, goals", [
    (puzzle_endgame, "2026-12-01T12:00", [0, 1, 1, 1, 1]),
    (puzzle_endgame, "2026-12-05T02:59", [0, 0, 0, 0, 1]),
    (puzzle_endgame, "2026-12-05T03:00", [0, 0, 0, 0, 0]),
    (puzzle_lines, "2026-12-05T03:00", [10, 10, 10, 10, 10]),
], ids=["endgame", "endgame-before-today", "endgame-today", "lines"])
def test_unopened_drill_uses_the_full_deck_attempt_span(tmp_path, monkeypatch, drill, analyzed, goals):
    monkeypatch.setattr(config, "ANALYSIS_CACHE_ENABLED", True)
    monkeypatch.setattr(config, "USERNAME", "")
    monkeypatch.setattr(config, "USERNAME_ALIASES", [])
    monkeypatch.setattr(history, "_now_iso", lambda: _utc(analyzed))
    analysis_cache.store(_record(monkeypatch, line="b2b3", scores=(80, 80)))
    puzzle_rating.save_state({
        pm.QUEUE: {"2026-11-30": {"due": 0, "new": 1}},
        "practiced": {"deck-card": {"history": [{"at": "2026-12-02T02:59", "ok": True}]}},
    })

    monkeypatch.setattr(engine, "analyse", lambda *a, **kw: pytest.fail("unexpected engine analysis"))
    before = _files(tmp_path)
    dump = _attempts_output(str(tmp_path), drill.SOURCE)
    assert _files(tmp_path) == before
    assert dump["docs"] == dump["records"] == {}
    assert dump["queue"] == {f"2026-12-0{day}": goal for day, goal in enumerate(goals, 1)}
    state = puzzle_rating.load_state(read_only=True)
    assert [drill.day_status(state, date(2026, 12, day))["goal"] for day in range(1, 6)] == goals


@pytest.mark.parametrize("due, new, goal", [
    (0, 0, 0), (0, 3, 3), (0, 12, 10), (3, 0, 3), (3, 4, 7), (4, 8, 10), (12, 0, 10), (31, 5, 10),
])
def test_endgame_goal_is_the_ready_cards_up_to_ten(monkeypatch, due, new, goal):
    cards = {"due": due, "new": new, "resting": 2, "done": 2}
    monkeypatch.setattr(puzzle_endgame, "pool", lambda: {"cards": [
        {"id": f"{kind}-{i}", "analyzed": "2026-11-30"} for kind, n in cards.items() for i in range(n)
    ]})
    answers = {
        "due": [("2026-12-04", False)], "new": [], "resting": [("2026-12-04", True)],
        "done": [("2026-12-01", True), ("2026-12-04", True)],
    }
    state = {}
    for kind, n in cards.items():
        for i in range(n):
            for day, ok in answers[kind]:
                puzzle_scan._file(state, "endgame", f"{kind}-{i}", {"at": f"{day}T12:00", "ok": ok})
    status = puzzle_endgame.day_status(state, date(2026, 12, 5))
    assert status == {"done": 0, "goal": goal, "clean": 0, "text": f"Today 0/{goal}"}
    assert ATTEMPT_MODES["endgame"](state)["queue"]["2026-12-05"] == goal


def test_drill_queue_at_the_start_of_each_day(monkeypatch):
    analyzed = {"a": "2026-11-30", "b": "2026-11-30", "c": "2026-12-04"}
    cards = [{"id": key, "analyzed": day} for key, day in analyzed.items()]
    monkeypatch.setattr(puzzle_endgame, "pool", lambda: {"cards": cards})
    state = {"practiced": {"deck-card": {"last": "2026-12-01T10:00", "successes": 1}}}
    for key, at in [
        ("a", "2026-12-05T09:00"), ("a", "2026-12-02T03:00"),
        ("b", "2026-12-04T02:59"), ("b", "2026-12-06T03:00"),
    ]:
        for mode in ("endgame", "lines"):
            puzzle_scan._file(state, mode, key, {"at": at, "ok": True})
    assert ATTEMPT_MODES["lines"](state)["queue"] == {f"2026-12-0{day}": 10 for day in range(1, 6)}
    monkeypatch.setattr(pm, "deck_plan", Mock(wraps=pm.deck_plan))
    assert ATTEMPT_MODES["endgame"](state)["queue"] == {
        "2026-12-01": 2,
        "2026-12-02": 2,
        "2026-12-03": 1,
        "2026-12-04": 0,
        "2026-12-05": 2,
    }
    assert pm.deck_plan.call_count == 5
    for call in pm.deck_plan.call_args_list:
        _, histories, day = call.args
        assert all(pm._day(a["at"]) < day for history in histories.values() for a in history)
    # One cache for the whole walk: a long history would make every day read every timestamp again.
    day_of, = {call.kwargs["day_of"] for call in pm.deck_plan.call_args_list}
    assert day_of.cache_info().misses == 5


@pytest.mark.parametrize("drill, first, second", [(puzzle_endgame, 9, 8), (puzzle_lines, 7, 7)], ids=["endgame", "lines"])
def test_drill_can_start_before_deck_and_use_its_own_goal(monkeypatch, drill, first, second):
    cards = [{"id": str(i), "analyzed": "2026-12-03"} for i in range(9)]
    monkeypatch.setattr(puzzle_endgame, "pool", lambda: {"cards": cards})
    monkeypatch.setattr(puzzle_lines, "daily_goal", lambda: 7)
    state = {"practiced": {"deck-card": {"history": [{"at": "2026-12-05T12:00", "ok": True}]}}}
    puzzle_scan._file(state, drill.SOURCE, "0", {"at": "2026-12-04T12:00", "ok": True})
    assert ATTEMPT_MODES[drill.SOURCE](state)["queue"] == {"2026-12-04": first, "2026-12-05": second}


@pytest.mark.parametrize("mode, answer", [
    ("endgame", {"goal": "draw", "moves": [{"uci": "e1e2", "san": "Kxe2", "secs": 2}]}),
    ("lines", {"kind": "reply", "answer": "g6g7", "expected": "g6h6"}),
])
def test_drill_attempts_accept_a_held_draw_or_alternative_reply(mode, answer):
    attempt = {"at": "2026-12-01T12:00:00", "ok": True, **answer, "secs": 2}
    state = {}
    puzzle_scan._file(state, mode, "test-card", attempt)
    doc = ATTEMPT_MODES[mode](state)["docs"]["test-card"]
    assert doc["first"] == doc["last"] == attempt
    assert doc["first"]["ok"] is True


@pytest.mark.parametrize("mode, goal, kind, expected, miss, hit", [
    ("endgame", 0, "win", "win", {
        "goal": "win", "moves": [{"uci": "g6f7", "san": "Qf7", "secs": 4}],
        "slip": {"move_number": 31, "san": "Qf7", "better_san": "Qg7#", "better_uci": "g6g7"},
    }, {"goal": "win", "moves": [{"uci": "g6g7", "san": "Qg7#", "secs": 4}]}),
    # The answers to the old cards from the player's games stay in the export.
    ("lines", 10, "hanging", "d4",
     {"kind": "hanging", "answer": "a1", "expected": "d4"},
     {"kind": "hanging", "answer": "e5", "expected": "d4"}),
    ("lines", 10, "reply", "c1e1",
     {"kind": "reply", "answer": "c1a1", "expected": "c1e1", "plies": 4},
     {"kind": "reply", "answer": "c1e1", "expected": "c1e1", "plies": 4}),
])
def test_drill_attempts_preserve_each_days_first_try(tmp_path, mode, goal, kind, expected, miss, hit):
    first = {"at": "2026-12-01T12:00:00", "ok": False, "secs": 4, **miss}
    retry = {"at": "2026-12-01T12:05:00", "ok": True, "secs": 4, **hit}
    next_day = {**retry, "at": "2026-12-02T12:00:00"}
    state = {"quizzes": {
        mode: {"test-card": {"history": [next_day, first, retry]}},
        "scan": {"other": {"history": [{"at": first["at"], "ok": True}]}},
    }}
    path = tmp_path / "puzzles" / "state.json"
    path.parent.mkdir()
    path.write_text(json.dumps(state), encoding="utf-8")
    before = _files(tmp_path)
    dump = _attempts_output(str(tmp_path), mode)
    assert _files(tmp_path) == before

    scan = puzzle_scan.attempt_docs(state)
    assert dump.keys() == scan.keys()
    assert dump["mode"] == mode
    assert dump["queue"] == {f"2026-12-0{day}": goal for day in range(1, 6)}
    assert dump["records"] == {"test-card": {"id": "test-card", "kind": kind, "expected": expected}}
    assert list(dump["docs"]) == ["test-card"]
    doc = dump["docs"]["test-card"]
    assert doc.keys() == scan["docs"]["other"].keys()
    assert (doc["pid"], doc["set"], doc["kind"], doc["n"]) == ("test-card", mode, kind, 3)
    assert doc["first"] == first and doc["last"] == next_day and doc["updatedAt"] == next_day["at"]
    assert doc["history"] == [first, retry, next_day]
    assert puzzle_scan._first_today(doc["history"], date(2026, 12, 1)) == first
    assert puzzle_scan._first_today(doc["history"], date(2026, 12, 2)) == next_day
