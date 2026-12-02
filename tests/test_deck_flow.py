"""The mistake deck through the board's routes and the MCP tool: serving, the attempt history,
the accept cache (stored verdicts check a move without the engine) and the optional external file.
History is faked and the engine is a fake `lines.engine_line`: no network, no Stockfish."""
from __future__ import annotations

import json
from datetime import datetime

import chess
import pytest
from fastapi.testclient import TestClient

from server import config
from server import mcp_server
from server.core import puzzle_flow
from server.core import puzzle_mistakes as pm
from server.core import puzzle_rating
from server.core import puzzle_session
from server.web import app as app_module
from server.web import routes_puzzles as rp

START = chess.STARTING_FEN


def _mistake(ply, uci, fen=START, drop=30.0, cls="mistake"):
    return {"ply": ply, "fen_before": fen, "uci": uci, "san": uci, "best_uci": "e2e4", "best_san": "e4",
            "win_drop": drop, "classification": cls, "color": "white", "motifs": [], "tag": None}


def _record(game_id, mistakes, date="2026.11.20"):
    return {"game_id": game_id, "reviewed_side": "white", "thresholds": [5, 10, 15], "white": "me",
            "black": "opp", "speed": "blitz", "date": date, "game_url": None, "mistakes": mistakes}


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "PUZZLE_DOWNLOAD", False)
    monkeypatch.setattr(pm.history, "my_player_id", lambda *a, **k: "me")
    monkeypatch.setattr(pm.history, "get_my_profile", lambda *a, **k: {})
    monkeypatch.setattr(pm.history, "identity_configured", lambda *a, **k: False)
    monkeypatch.setattr(pm, "_now", lambda: datetime(2026, 12, 10, 10, 0).astimezone())
    monkeypatch.setattr(rp, "_has_engine", lambda: True)
    puzzle_session.clear_current()
    calls = []

    def engine_line(fen, move=None, **kwargs):
        calls.append(move)
        swing = 2.0 if move == "e2e4" else 40.0
        return {"move": {"win_swing": swing, "better_move_san": "e4", "is_engine_best": move == "e2e4",
                         "refutation_line_san": ["e5"], "refutation_line_uci": ["e7e5"]}}

    monkeypatch.setattr(puzzle_flow.lines, "engine_line", engine_line)
    yield TestClient(app_module.create_app()), calls
    puzzle_session.clear_current()


def _history(monkeypatch, *records):
    monkeypatch.setattr(pm.history, "load_records", lambda **k: list(records))


def _next(client):
    return client.get("/api/puzzle/next", params={"source": "your_games"})


def _practiced(key):
    return puzzle_rating.load_state()["practiced"][key]["history"]


def test_next_serves_a_canonical_card_with_games_dates_and_the_deck_counts(board, monkeypatch):
    client, _ = board
    _history(monkeypatch,
             _record("g1", [_mistake(1, "a2a3")], date="2026.11.01"),
             _record("g2", [_mistake(1, "a2a3", fen=START.replace(" 0 1", " 4 9"))], date="2026.11.20"),
             _record("g3", [_mistake(1, "b2b3")], date="2026.11.05"))
    first = _next(client).json()
    assert first["source"] == "your_games" and first["games"] == 2
    assert first["id"] == "g2:white:1" and first["dates"] == ["2026-11-01", "2026-11-20"]
    assert first["deck"] == {"due": 0, "new": 2}
    assert client.get("/api/puzzle/config").json()["deck"]["cards"] == 2


def test_nothing_due_says_when_the_next_card_comes_back(board, monkeypatch):
    client, _ = board
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]))
    card = _next(client).json()
    client.post("/api/puzzle/giveup", json={"id": card["id"]})
    res = _next(client)
    assert res.status_code == 404
    assert res.json()["error"] == "Nothing is due today. The next card comes back on 2026-12-11."
    assert res.json()["deck"]["next_due"] == "2026-12-11"


def test_no_history_says_to_analyse_a_game(board, monkeypatch):
    client, _ = board
    _history(monkeypatch)
    assert "analyse some of your games" in _next(client).json()["error"]


def test_a_first_try_solve_is_filed_as_a_correct_attempt(board, monkeypatch):
    client, calls = board
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]))
    card = _next(client).json()
    res = client.post("/api/puzzle/move", json={"id": card["id"], "uci": "e2e4"}).json()
    assert res["correct"] and res["is_complete"]
    entry = _practiced("g1:white:1")
    assert [(a["ok"], a["played"]) for a in entry] == [(True, "e2e4")]
    assert pm.deck_state(entry)["due"] == "2026-12-13"


def test_a_retry_a_hint_and_a_reveal_each_file_a_miss(board, monkeypatch):
    client, _ = board
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]), _record("g2", [_mistake(1, "b2b3")]),
             _record("g3", [_mistake(1, "c2c3")]))
    seen = {}
    for how in ("retry", "hint", "reveal"):
        card = _next(client).json()
        pid = card["id"]
        if how == "retry":
            assert client.post("/api/puzzle/move", json={"id": pid, "uci": "a2a3"}).json()["correct"] is False
            assert client.post("/api/puzzle/move", json={"id": pid, "uci": "e2e4"}).json()["is_complete"]
        elif how == "hint":
            client.post("/api/puzzle/hint", json={"id": pid})
            assert client.post("/api/puzzle/move", json={"id": pid, "uci": "e2e4"}).json()["is_complete"]
        else:
            client.post("/api/puzzle/giveup", json={"id": pid})
        seen[how] = [a["ok"] for a in _practiced(pid)]
    assert seen == {"retry": [False], "hint": [False], "reveal": [False]}


def test_a_cached_verdict_checks_the_move_without_the_engine(board, monkeypatch):
    client, calls = board
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]))
    card = _next(client).json()
    assert client.post("/api/puzzle/move", json={"id": card["id"], "uci": "e2e4"}).json()["is_complete"]
    assert calls == ["e2e4"]
    state = puzzle_rating.load_state()
    assert state["accepts"][pm.position_key(START)]["moves"]["e2e4"]["win_swing"] == 2.0

    puzzle_session.clear_current()
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]))
    monkeypatch.setattr(puzzle_flow.lines, "engine_line", lambda *a, **k: pytest.fail("the engine was asked"))
    again = pm.next_mistake_puzzle(puzzle_rating.load_state(), today="2026-12-20")
    puzzle_session.set_current(again)
    done = client.post("/api/puzzle/move", json={"id": again["id"], "uci": "e2e4"}).json()
    assert done["correct"] and done["is_complete"]


def test_a_cached_wrong_move_returns_its_stored_refutation(board, monkeypatch):
    client, calls = board
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]))
    card = _next(client).json()
    first = client.post("/api/puzzle/move", json={"id": card["id"], "uci": "a2a4"}).json()
    assert not first["correct"] and first["refutation_uci"] == ["e7e5"]
    monkeypatch.setattr(puzzle_flow.lines, "engine_line", lambda *a, **k: pytest.fail("the engine was asked"))
    second = client.post("/api/puzzle/move", json={"id": card["id"], "uci": "a2a4"}).json()
    assert second["refutation_uci"] == ["e7e5"] and second["win_swing"] == 40.0


def test_a_complete_entry_rejects_an_unlisted_move_without_the_engine(board, monkeypatch):
    client, _ = board
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]))
    card = _next(client).json()
    state = puzzle_rating.load_state()
    pm.remember_verdict(state, {"fen": START, "accept_swing": 5.0}, "e2e4",
                        {"win_swing": 0.0, "better_move_san": "e4", "is_engine_best": True})
    state["accepts"][pm.position_key(START)]["complete"] = True
    puzzle_rating.save_state(state)
    monkeypatch.setattr(puzzle_flow.lines, "engine_line", lambda *a, **k: pytest.fail("the engine was asked"))
    res = client.post("/api/puzzle/move", json={"id": card["id"], "uci": "h2h3"}).json()
    assert res["correct"] is False and res["can_retry"] and res["refutation_uci"] == []
    assert client.post("/api/puzzle/move", json={"id": card["id"], "uci": "e2e4"}).json()["is_complete"]


def test_a_changed_threshold_invalidates_the_stored_verdicts(board, monkeypatch):
    client, calls = board
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]))
    state = puzzle_rating.load_state()
    pm.remember_verdict(state, {"fen": START, "accept_swing": 9.0}, "e2e4", {"win_swing": 2.0})
    state["accepts"][pm.position_key(START)]["complete"] = True
    puzzle_rating.save_state(state)
    card = _next(client).json()
    client.post("/api/puzzle/move", json={"id": card["id"], "uci": "e2e4"})
    assert calls == ["e2e4"]


def test_a_move_that_needs_the_engine_says_so_when_there_is_none(board, monkeypatch):
    client, calls = board
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]))
    card = _next(client).json()
    monkeypatch.setattr(rp, "_has_engine", lambda: False)
    res = client.post("/api/puzzle/move", json={"id": card["id"], "uci": "e2e4"})
    assert res.status_code == 409 and res.json()["needs_engine"] is True
    assert calls == []
    assert puzzle_rating.load_state()["practiced"] == {}


def test_mcp_your_games_serves_only_canonicals_and_follows_the_deck(board, monkeypatch):
    _, _ = board
    monkeypatch.setattr(mcp_server, "_has_engine", lambda: True)
    _history(monkeypatch,
             _record("g1", [_mistake(1, "a2a3")], date="2026.11.01"),
             _record("g2", [_mistake(1, "a2a3", fen=START.replace(" 0 1", " 4 9"))], date="2026.11.20"))
    served = mcp_server.next_puzzle(source="your_games")
    assert served["id"] == "g2:white:1" and served["games"] == 2
    assert mcp_server.solve_puzzle("e4")["correct"] is True
    again = mcp_server.next_puzzle(source="your_games")
    assert again["error"] == "Nothing is due today." and again["deck"]["cards"] == 1


def _external(**over):
    card = {"id": "ck-1", "fen": START, "moves": ["e2e4", "e7e5", "g1f3"], "themes": ["fork"], "progress": 3}
    card.update(over)
    return json.dumps(card)


def test_the_external_file_is_validated_with_validate_step(board, monkeypatch, tmp_path):
    _history(monkeypatch)
    (tmp_path / "puzzles").mkdir(exist_ok=True)
    bad_solution = _external(id="bad", moves=["e2e4", "e7e5", "g1f3", "a1a5"])
    lines = [_external(), bad_solution, "not json", _external(id="short", moves=["e2e4"]),
             _external(id="nofen", fen="nonsense"), json.dumps([1])]
    (tmp_path / "puzzles" / "external.jsonl").write_text("\n".join(lines), encoding="utf-8")
    cards = pm.external_cards()
    assert [c["key"] for c in cards] == ["external:ck-1"]
    assert cards[0]["setup_uci"] == "e2e4" and cards[0]["best_uci"] == "e7e5"
    assert cards[0]["fen"].startswith("rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b")


def test_an_external_card_is_served_first_and_checked_by_its_solution(board, monkeypatch, tmp_path):
    client, calls = board
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]))
    (tmp_path / "puzzles").mkdir(exist_ok=True)
    (tmp_path / "puzzles" / "external.jsonl").write_text(
        _external(moves=["e2e4", "e7e5", "g1f3", "b8c6"]) + "\n", encoding="utf-8")
    card = _next(client).json()
    assert card["id"] == "external:ck-1" and card["setup_move"] == "e2e4" and card["themes"] == ["fork"]
    assert card["solve_fen"].split()[1] == "b" and card["fen"] == START
    wrong = client.post("/api/puzzle/move", json={"id": card["id"], "uci": "d7d5"}).json()
    assert wrong["correct"] is False
    right = client.post("/api/puzzle/move", json={"id": card["id"], "uci": "e7e5"}).json()
    assert right["correct"] and right["is_complete"]
    assert calls == []
    assert [a["ok"] for a in _practiced("external:ck-1")] == [False]


AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"


def test_an_external_card_without_a_setup_move_starts_at_its_solve_position(board, monkeypatch, tmp_path):
    # A study position that has no move before it: `solve_fen` instead of `fen`, and the solver moves first.
    client, calls = board
    _history(monkeypatch)
    (tmp_path / "puzzles").mkdir(exist_ok=True)
    lines = [
        json.dumps({"id": "ck-2", "solve_fen": AFTER_E4, "moves": ["e7e5", "g1f3"], "themes": ["pin"], "label": "Study list"}),
        json.dumps({"id": "illegal", "solve_fen": AFTER_E4, "moves": ["e2e4"]}),
        json.dumps({"id": "empty", "solve_fen": AFTER_E4, "moves": []}),
        json.dumps({"id": "nofen", "moves": ["e7e5"]}),
    ]
    (tmp_path / "puzzles" / "external.jsonl").write_text("\n".join(lines), encoding="utf-8")
    cards = pm.external_cards()
    assert [c["key"] for c in cards] == ["external:ck-2"]
    found = cards[0]
    assert (found["setup_uci"], found["setup_san"], found["prev_fen"]) == (None, None, None)
    assert (found["fen"], found["side_to_move"], found["best_uci"], found["best_san"]) == (AFTER_E4, "black", "e7e5", "e5")
    assert found["label"] == "Study list"
    card = _next(client).json()
    assert card["id"] == "external:ck-2" and card["setup_move"] is None and card["setup_san"] is None
    assert card["label"] == "Study list"
    assert card["fen"] == card["solve_fen"] == AFTER_E4 and card["side_to_move"] == "black"
    wrong = client.post("/api/puzzle/move", json={"id": card["id"], "uci": "d7d5"}).json()
    assert wrong["correct"] is False
    right = client.post("/api/puzzle/move", json={"id": card["id"], "uci": "e7e5"}).json()
    assert right["correct"] and right["is_complete"]
    assert calls == []
    assert [a["ok"] for a in _practiced("external:ck-2")] == [False]


def test_the_deck_records_the_queue_it_first_showed_each_day(board, monkeypatch, tmp_path):
    # An older state file has no queue record; it still loads, and the first serve of the day adds one.
    client, _ = board
    state = puzzle_rating.load_state()
    del state["deck_queue"]
    (tmp_path / "puzzles" / "state.json").write_text(json.dumps(state), encoding="utf-8")
    assert puzzle_rating.load_state()["deck_queue"] == {}
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]), _record("g3", [_mistake(1, "b2b3")], date="2026.11.05"))
    first = _next(client).json()
    assert first["deck"] == {"due": 0, "new": 2}
    client.post("/api/puzzle/move", json={"id": first["id"], "uci": "e2e4"})
    assert _next(client).json()["deck"] == {"due": 0, "new": 1}
    assert puzzle_rating.load_state()["deck_queue"] == {"2026-12-10": {"due": 0, "new": 2}}


def test_the_training_day_starts_at_the_day_start_hour():
    assert config.DAY_START_HOUR == 3
    assert config.training_day(datetime(2026, 12, 11, 1, 0)) == datetime(2026, 12, 10).date()
    assert config.training_day(datetime(2026, 12, 11, 3, 0)) == datetime(2026, 12, 11).date()
    assert pm._day("2026-12-11T02:59:00") == "2026-12-10" and pm._day("2026-12-11T03:00:00") == "2026-12-11"


def test_a_late_session_keeps_its_new_card_allowance_and_queue_past_midnight(board, monkeypatch):
    # New cards answered at 23:30 and 00:30 belong to one training day, so the allowance doesn't reset at
    # midnight; the first serve at 00:20 still records the previous day's queue. After 03:00 a new day starts.
    client, _ = board
    _history(monkeypatch, *[_record(f"g{n}", [_mistake(1, uci)]) for n, uci in enumerate(("a2a3", "b2b3", "c2c3"), 1)])
    monkeypatch.setattr(pm, "_now", lambda: datetime(2026, 12, 10, 23, 30).astimezone())
    late = puzzle_rating.load_state()
    late["practiced"] = {"g1:white:1": {"history": [{"id": "x@1", "at": "2026-12-10T23:30:00", "ok": True}]}}
    puzzle_rating.save_state(late)
    monkeypatch.setattr(pm, "_now", lambda: datetime(2026, 12, 11, 0, 20).astimezone())
    plan = pm.build_deck(puzzle_rating.load_state())["plan"]
    assert plan["introduced"] == ["g1:white:1"] and len(plan["fresh"]) == 2
    assert pm.deck_plan(["a", "b", "c"], {"a": [{"at": "2026-12-10T23:30:00", "ok": True}]}, "2026-12-10", cap=2)["fresh"] == ["b"]
    assert _next(client).json()["deck"] == {"due": 0, "new": 2}
    assert puzzle_rating.load_state()["deck_queue"] == {"2026-12-10": {"due": 0, "new": 2}}
    monkeypatch.setattr(pm, "_now", lambda: datetime(2026, 12, 11, 3, 30).astimezone())
    plan = pm.build_deck(puzzle_rating.load_state())["plan"]
    assert plan["introduced"] == [] and len(plan["fresh"]) == 2


def test_a_legacy_entry_keeps_the_day_it_was_practised():
    history = pm._legacy_history("g1:white:1", {"successes": 0, "last": "2026-12-10T20:00:00"})
    assert [pm._day(attempt["at"]) for attempt in history] == ["2026-12-10"]
    assert pm.deck_state(history)["due"] == "2026-12-11"


def test_a_missing_external_file_is_no_cards(board, monkeypatch):
    _history(monkeypatch)
    assert pm.external_cards() == []


def test_an_attempt_saved_while_the_engine_checks_a_move_is_kept(board, monkeypatch):
    client, _ = board
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]))
    card = _next(client).json()

    def engine_line(fen, move=None, **kwargs):
        state = puzzle_rating.load_state()
        pm.record_practice_result(state, "other:white:1", solved=True)
        puzzle_rating.save_state(state)
        return {"move": {"win_swing": 2.0, "better_move_san": "e4", "is_engine_best": True,
                         "refutation_line_san": [], "refutation_line_uci": []}}

    monkeypatch.setattr(puzzle_flow.lines, "engine_line", engine_line)
    assert client.post("/api/puzzle/move", json={"id": card["id"], "uci": "e2e4"}).json()["is_complete"]
    practiced = puzzle_rating.load_state()["practiced"]
    assert set(practiced) == {"other:white:1", "g1:white:1"}


def test_a_miss_followed_by_skip_is_filed_once(board, monkeypatch):
    client, _ = board
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]), _record("g2", [_mistake(1, "b2b3")]))
    card = _next(client).json()
    assert client.post("/api/puzzle/move", json={"id": card["id"], "uci": "a2a4"}).json()["correct"] is False
    assert [a["ok"] for a in _practiced(card["id"])] == [False]
    assert pm.deck_state(_practiced(card["id"]))["due"] == "2026-12-11"
    _next(client)
    assert [a["ok"] for a in _practiced(card["id"])] == [False]


def test_a_miss_then_a_solve_or_a_reveal_adds_no_second_attempt(board, monkeypatch):
    client, _ = board
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]), _record("g2", [_mistake(1, "b2b3")]))
    first = _next(client).json()
    client.post("/api/puzzle/move", json={"id": first["id"], "uci": "a2a4"})
    assert client.post("/api/puzzle/move", json={"id": first["id"], "uci": "e2e4"}).json()["is_complete"]
    second = _next(client).json()
    client.post("/api/puzzle/move", json={"id": second["id"], "uci": "a2a4"})
    client.post("/api/puzzle/giveup", json={"id": second["id"]})
    assert [len(_practiced(k)) for k in (first["id"], second["id"])] == [1, 1]
