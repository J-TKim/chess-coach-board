import json
from datetime import date

import pytest

from server.core import puzzle_scan
from server.insights.__main__ import ATTEMPT_MODES
from test_attempts_golden import _files
from test_safety_flow import _attempts_output


@pytest.mark.parametrize("mode", ["endgame", "lines"])
def test_drill_attempts_without_state(tmp_path, mode):
    assert _attempts_output(str(tmp_path), mode) == {"mode": mode, "docs": {}, "records": {}, "queue": {}}
    assert not (tmp_path / "puzzles").exists()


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


@pytest.mark.parametrize("mode, kind, expected, miss, hit", [
    ("endgame", "win", "win", {
        "goal": "win", "moves": [{"uci": "g6f7", "san": "Qf7", "secs": 4}],
        "slip": {"move_number": 31, "san": "Qf7", "better_san": "Qg7#", "better_uci": "g6g7"},
    }, {"goal": "win", "moves": [{"uci": "g6g7", "san": "Qg7#", "secs": 4}]}),
    ("lines", "hanging", "d4",
     {"kind": "hanging", "answer": "a1", "expected": "d4"},
     {"kind": "hanging", "answer": "e5", "expected": "d4"}),
])
def test_drill_attempts_preserve_each_days_first_try(tmp_path, mode, kind, expected, miss, hit):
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
    assert dump["mode"] == mode and dump["queue"] == {}
    assert dump["records"] == {"test-card": {"id": "test-card", "kind": kind, "expected": expected}}
    assert list(dump["docs"]) == ["test-card"]
    doc = dump["docs"]["test-card"]
    assert doc.keys() == scan["docs"]["other"].keys()
    assert (doc["pid"], doc["set"], doc["kind"], doc["n"]) == ("test-card", mode, kind, 3)
    assert doc["first"] == first and doc["last"] == next_day and doc["updatedAt"] == next_day["at"]
    assert doc["history"] == [first, retry, next_day]
    assert puzzle_scan._first_today(doc["history"], date(2026, 12, 1)) == first
    assert puzzle_scan._first_today(doc["history"], date(2026, 12, 2)) == next_day
