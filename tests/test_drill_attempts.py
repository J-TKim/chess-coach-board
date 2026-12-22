import json
from datetime import date, datetime
from unittest.mock import Mock

import pytest

from server import config
from server.core import analysis_cache, engine, puzzle_endgame, puzzle_lines, puzzle_mistakes as pm
from server.core import puzzle_rating, puzzle_safety, puzzle_scan
from server.insights.__main__ import ATTEMPT_MODES
from test_attempts_golden import _files
from test_endgame import _record
from test_safety_flow import _attempts_output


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


# Endgames has one card here. The goal of Line vision is the same on every day.
@pytest.mark.parametrize("mode, goal", [("endgame", 1), ("lines", 10)])
def test_unopened_drill_uses_the_full_deck_attempt_span(tmp_path, monkeypatch, mode, goal):
    monkeypatch.setattr(config, "ANALYSIS_CACHE_ENABLED", True)
    monkeypatch.setattr(config, "USERNAME", "")
    monkeypatch.setattr(config, "USERNAME_ALIASES", [])
    analysis_cache.store(_record(monkeypatch, line="b2b3", scores=(80, 80)))
    puzzle_rating.save_state({
        pm.QUEUE: {"2026-11-30": {"due": 0, "new": 1}},
        "practiced": {"deck-card": {"history": [{"at": "2026-12-02T02:59", "ok": True}]}},
    })

    monkeypatch.setattr(engine, "analyse", lambda *a, **kw: pytest.fail("unexpected engine analysis"))
    before = _files(tmp_path)
    dump = _attempts_output(str(tmp_path), mode)
    assert _files(tmp_path) == before
    assert dump["docs"] == dump["records"] == {}
    assert dump["queue"] == {f"2026-12-0{day}": goal for day in range(1, 6)}


def test_drill_queue_at_the_start_of_each_day(monkeypatch):
    monkeypatch.setattr(puzzle_endgame, "pool", lambda: {"cards": [{"id": "a"}, {"id": "b"}]})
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
        "2026-12-03": 2,
        "2026-12-04": 0,
        "2026-12-05": 2,
    }
    assert pm.deck_plan.call_count == 5
    for call in pm.deck_plan.call_args_list:
        _, histories, day = call.args
        assert all(pm._day(a["at"]) < day for history in histories.values() for a in history)


@pytest.mark.parametrize("drill", [puzzle_endgame, puzzle_lines], ids=["endgame", "lines"])
def test_drill_can_start_before_deck_and_use_its_own_goal(monkeypatch, drill):
    monkeypatch.setattr(puzzle_endgame, "pool", lambda: {"cards": [{"id": str(i)} for i in range(12)]})
    state = {"practiced": {"deck-card": {"history": [{"at": "2026-12-05T12:00", "ok": True}]}}}
    puzzle_scan._file(state, drill.SOURCE, "0", {"at": "2026-12-04T12:00", "ok": True})
    assert ATTEMPT_MODES[drill.SOURCE](state)["queue"] == {"2026-12-04": 10, "2026-12-05": 10}
    monkeypatch.setattr(drill, "daily_goal", lambda: 7)
    assert ATTEMPT_MODES[drill.SOURCE](state)["queue"] == {"2026-12-04": 7, "2026-12-05": 7}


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
