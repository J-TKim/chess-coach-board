"""The mistake deck through the board's routes and the MCP tool: serving, the attempt history
and the accept cache (stored verdicts check a move without the engine).
History is faked and the engine is a fake `lines.engine_line`: no network, no Stockfish."""
from __future__ import annotations

import copy
import json
import math
import os
import random
from collections import Counter
from datetime import date, datetime, timedelta
from functools import partial
from unittest.mock import Mock, call

import chess
import chess.engine
import pytest
from fastapi.testclient import TestClient

from server import config
from server import mcp_server
from server.core import analysis_cache
from server.core import history
from server.core import puzzle_flow
from server.core import puzzle_mistakes as pm
from server.core import puzzle_rating
from server.core import puzzle_scan
from server.core import puzzle_session
from server.core import puzzles
from server.insights import __main__ as insights_cli
from server.insights import dataset
from server.web import app as app_module
from server.web import routes_puzzles as rp
from test_insights_openings import ITALIAN, synthetic_game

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
    monkeypatch.setattr(pm.history, "identity_configured", lambda *a, **k: False)
    monkeypatch.setattr(pm, "_now", lambda: datetime(2026, 12, 10, 10, 0).astimezone())
    monkeypatch.setattr(rp, "_has_engine", lambda: True)
    puzzle_session.clear_current()
    calls = []

    def engine_line(fen, move=None, **kwargs):
        calls.append(move)
        swing = 2.0 if move in ("e2e4", "d2d4") else 40.0
        return {"move": {"win_swing": swing, "better_move_san": "e4", "is_engine_best": move == "e2e4",
                         "refutation_line_san": ["e5"], "refutation_line_uci": ["e7e5"]}}

    monkeypatch.setattr(puzzle_flow.lines, "engine_line", engine_line)
    yield TestClient(app_module.create_app()), calls
    puzzle_session.clear_current()


def _history(monkeypatch, *records):
    monkeypatch.setattr(pm.history, "load_records", lambda **k: list(records))


def interleave(monkeypatch, *fens):
    monkeypatch.setattr(config, "PUZZLE_MISTAKE_INTERLEAVE", True)
    monkeypatch.setattr(config, "PUZZLE_MISTAKE_INTERLEAVE_PROB", 1.0)
    cards = [{"fen": fen, "expected": puzzle_scan.TACTIC} for fen in fens]
    monkeypatch.setattr(puzzle_scan, "_POOL", {"value": {"cards": cards}} if cards else {})
    monkeypatch.setattr(puzzle_scan, "pool_refresher", Mock())


def _next(client):
    return client.get("/api/puzzle/next", params={"source": "your_games"})


def _practiced(key):
    return puzzle_rating.load_state()["practiced"][key]["history"]


def set_engine(monkeypatch, state):
    monkeypatch.setattr(rp, "_has_engine", lambda: state != "missing")
    monkeypatch.setattr(rp.jobs, "status", lambda: {"status": "pending" if state == "analysis" else "idle"})


def preview(client, source):
    return client.get("/api/puzzle/preview", params={"source": source}).json()


def assert_preview_is_the_next_card(client, source, state_file):
    """The preview shows the card that is served right after it and changes nothing itself. Returns that card."""
    before, current = state_file.read_bytes(), puzzle_session.get_current()
    shown = preview(client, source)
    assert state_file.read_bytes() == before
    assert puzzle_session.get_current() is current
    card = client.get("/api/puzzle/next", params={"source": source}).json()
    assert shown == {
        "fen": card.get("solve_fen") or card["fen"],
        "last_move": card.get("setup_move"),
        "side_to_move": card["side_to_move"],
    }
    return card


def test_position_and_merge_keys_keep_castling_rights_and_en_passant():
    fen = "r3k2r/8/8/3pP3/8/8/8/R3K2R w KQkq - 0 12"
    for other in (fen.replace("KQkq", "KQk"), fen.replace(" - ", " d6 ")):
        assert pm.position_key(fen) != pm.position_key(other)
        assert pm.merge_key(fen, "e5e6") != pm.merge_key(other, "e5e6")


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
    assert res.status_code == 200
    assert res.json()["empty"] == "Nothing is due today. The next card comes back on 2026-12-11."
    assert "error" not in res.json()
    assert res.json()["deck"]["next_due"] == "2026-12-11"


def test_no_history_says_to_analyse_a_game(board, monkeypatch):
    client, _ = board
    _history(monkeypatch)
    res = _next(client)
    assert res.status_code == 200
    assert res.json()["empty"] == "No mistake puzzles yet - analyse some of your games first."
    assert "error" not in res.json()
    assert res.json()["deck"]["cards"] == 0


def test_a_first_try_solve_is_filed_as_a_correct_attempt(board, monkeypatch):
    client, calls = board
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]))
    card = _next(client).json()
    res = client.post("/api/puzzle/move", json={"id": card["id"], "uci": "e2e4"}).json()
    assert res["correct"] and res["is_complete"]
    entry = _practiced("g1:white:1")
    assert [(a["ok"], a["played"]) for a in entry] == [(True, "e2e4")]
    assert pm.deck_state(entry)["due"] == "2026-12-13"


def test_a_retry_a_hint_and_a_reveal_each_file_a_miss(board, monkeypatch, streak_clock):
    client, _ = board
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]), _record("g2", [_mistake(1, "b2b3")]),
             _record("g3", [_mistake(1, "c2c3")]))
    seen = {}
    for how, at, day, count in [
        ("retry", "02:59", "2026-12-10", 1),
        ("hint", "03:00", "2026-12-11", 2),
        ("reveal", "09:00", "2026-12-11", 2),
    ]:
        streak_clock(f"2026-12-11T{at}")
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
        state = puzzle_rating.load_state()
        assert state["daily_streak"] == state["best_daily_streak"] == count
        assert state["last_active_date"] == day
    assert seen == {"retry": [False], "hint": [False], "reveal": [False]}


def test_a_cached_verdict_checks_the_move_without_the_engine(board, monkeypatch):
    client, calls = board
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]))
    card = _next(client).json()
    assert client.post("/api/puzzle/move", json={"id": card["id"], "uci": "d2d4"}).json()["is_complete"]
    assert calls == ["d2d4"]
    state = puzzle_rating.load_state()
    assert state["accepts"][pm.position_key(START)]["moves"]["d2d4"]["win_swing"] == 2.0

    puzzle_session.clear_current()
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]))
    monkeypatch.setattr(puzzle_flow.lines, "engine_line", lambda *a, **k: pytest.fail("the engine was asked"))
    again = pm.next_mistake_puzzle(puzzle_rating.load_state(), today="2026-12-20")
    puzzle_session.set_current(again)
    done = client.post("/api/puzzle/move", json={"id": again["id"], "uci": "d2d4"}).json()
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


def test_a_changed_threshold_invalidates_the_stored_verdicts(board, monkeypatch):
    client, calls = board
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]))
    state = puzzle_rating.load_state()
    pm.remember_verdict(state, {"fen": START, "accept_swing": 9.0}, "d2d4", {"win_swing": 2.0})
    puzzle_rating.save_state(state)
    card = _next(client).json()
    client.post("/api/puzzle/move", json={"id": card["id"], "uci": "d2d4"})
    assert calls == ["d2d4"]


def test_a_move_that_needs_the_engine_says_so_when_there_is_none(board, monkeypatch):
    client, calls = board
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]))
    card = _next(client).json()
    monkeypatch.setattr(rp, "_has_engine", lambda: False)
    res = client.post("/api/puzzle/move", json={"id": card["id"], "uci": "d2d4"})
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
    assert served["from_game"]["vs"] == "opp"
    assert mcp_server.solve_puzzle("e4")["correct"] is True
    again = mcp_server.next_puzzle(source="your_games")
    assert again["error"] == "Nothing is due today." and again["deck"]["cards"] == 1


def test_deck_and_theme_consumers_leave_cached_objects_unchanged(board, monkeypatch):
    client, _ = board
    history.append_record(_record("g1", [_mistake(1, "a2a3")]))
    history.append_record(_record("g2", [_mistake(1, "b2b3")], date="2026.11.05"))
    for name in ("_deck_candidates", "merge_cards"):
        monkeypatch.setattr(pm, name, Mock(wraps=getattr(pm, name)))

    cards = pm.build_deck({})["cards"]
    themes = puzzles.available_themes()
    snapshot = copy.deepcopy((cards, themes))
    state = {}
    assert pm.deck_status(state)["new"] == 2
    assert pm.build_deck(state)["cards"]["g1:white:1"] is cards["g1:white:1"]
    assert pm.next_mistake_puzzle(state)["id"] == "g1:white:1"
    pm.mark_mistake_served(state, "g1:white:1")
    assert pm.next_mistake_puzzle(state)["id"] == "g2:white:1"
    assert pm.attempt_docs(state)["records"].keys() == cards.keys()
    assert client.get("/api/puzzle/config").json()["themes_available"] == themes
    assert mcp_server.next_puzzle(source="your_games")["id"] == "g1:white:1"
    assert puzzles.next_puzzle(1500, themes=themes)
    assert "fork" in client.get("/api/puzzle/next?theme=fork").json()["themes"]
    assert "fork" in mcp_server.next_puzzle(theme="fork")["themes"]
    assert (cards, themes) == snapshot
    assert puzzles.available_themes() is themes
    pm._deck_candidates.assert_called_once()
    pm.merge_cards.assert_called_once()


def test_cached_deck_applies_aliases_to_each_state(board):
    for game in ("g1", "g2"):
        history.append_record(_record(game, [_mistake(1, "a2a3")]))
    pm.build_deck({})
    head = "g2:white:1"
    for read, field in ((pm.build_deck, "states"), (pm.attempt_docs, "docs")):
        attempt = {"at": "2026-12-10T10:00:00", "ok": True}
        state = {"aliases": {"old": head}, "practiced": {"old": {"history": [attempt]}}}
        assert read(state)[field][head]["n"] == 1
        assert state["aliases"] == {"old": head, "g1:white:1": head}


def test_deck_rebuilds_on_history_and_identity_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "USERNAME", "alice")
    monkeypatch.setattr(config, "USERNAME_ALIASES", [])
    ids = tmp_path / "identities.json"
    ids.write_text("{}", encoding="utf-8")
    history.append_record(dict(_record("g1", [_mistake(1, "a2a3")]), player_id="alice"))
    history.append_record(dict(_record("g2", [_mistake(1, "b2b3")]), player_id="bob"))
    assert pm.build_deck({})["cards"]["g1:white:1"]["played_uci"] == "a2a3"
    history.append_record(dict(_record("g1", [_mistake(1, "c2c3")]), player_id="alice"))
    assert pm.build_deck({})["cards"]["g1:white:1"]["played_uci"] == "c2c3"
    ids.write_text(json.dumps({"alice": {"aliases": [{"name": "bob"}]}}), encoding="utf-8")
    assert set(pm.build_deck({})["cards"]) == {"g1:white:1", "g2:white:1"}
    monkeypatch.setattr(config, "USERNAME", "carol")
    assert pm.build_deck({})["cards"] == {}
    config.USERNAME_ALIASES.append((None, "bob"))
    assert list(pm.build_deck({})["cards"]) == ["g2:white:1"]


def test_deck_paths_distinguish_equal_file_stamps(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "USERNAME", "owner")
    monkeypatch.setattr(config, "USERNAME_ALIASES", [])
    left, right = tmp_path / "aa", tmp_path / "bb"
    for root in (left, right):
        record = dict(_record(root.name, [_mistake(1, "a2a3")]), player_id="aa")
        history.append_record(record, str(root))
        ids = {"owner": {"aliases": [{"name": root.name}]}}
        (root / "identities.json").write_text(json.dumps(ids), encoding="utf-8")
    for path in (history._history_path, history._identities_path):
        a, b = path(str(left)), path(str(right))
        for file in (a, b):
            os.utime(file, (1700000000, 1700000000))
        assert dataset._file_key(a) == dataset._file_key(b)

    assert list(pm.attempt_docs({}, str(left))["records"]) == ["aa:white:1"]
    # Switch the two history paths independently, so neither can mask the other.
    with monkeypatch.context() as patch:
        patch.setattr(history, "_identities_path", lambda data_dir: str(left / "identities.json"))
        assert list(pm.attempt_docs({}, str(right))["records"]) == ["bb:white:1"]
    assert list(pm.attempt_docs({}, str(right))["records"]) == []


def test_answer_and_training_day_change_status_without_history_writes(board, tmp_path, monkeypatch):
    client, _ = board
    history.append_record(_record("g1", [_mistake(1, "a2a3")]))
    (tmp_path / "identities.json").write_text("{}", encoding="utf-8")
    paths = history._history_path(), history._identities_path()
    stamps = tuple(map(dataset._file_key, paths))
    assert pm.deck_status(puzzle_rating.load_state())["new"] == 1
    card = _next(client).json()
    answer = client.post("/api/puzzle/move", json={"id": card["id"], "uci": "e2e4"})
    assert answer.json()["correct"]
    state = puzzle_rating.load_state()
    assert pm.deck_status(state) == {"due": 0, "new": 0, "cards": 1, "retired": 0, "next_due": "2026-12-13"}
    assert tuple(map(dataset._file_key, paths)) == stamps
    saved = dataset._file_key(puzzle_rating._state_path())
    monkeypatch.setattr(pm, "_now", lambda: datetime(2026, 12, 13, 3, 0).astimezone())
    assert pm.deck_status(state)["due"] == 1
    assert dataset._file_key(puzzle_rating._state_path()) == saved
    assert tuple(map(dataset._file_key, paths)) == stamps


@pytest.mark.parametrize(("fen", "token"), [
    (START, "Bh3"),
    ("4k3/8/8/8/8/5N2/8/1N2K3 w - - 0 1", "Nd2"),
    (START, "--"),
], ids=["illegal", "ambiguous", "null-move"])
def test_a_token_that_is_not_one_legal_move_is_no_move(fen, token):
    assert puzzles.to_uci(fen, token) is None


def _own_and_external(monkeypatch, tries):
    # The player's own cards g1 to g3. An "external:..." key in `tries` is a study-list card: the deck once dealt
    # those too, and a state file still holds their answers.
    _history(monkeypatch, *(_record(f"g{i}", [_mistake(1, f"{f}2{f}3")]) for i, f in enumerate("abc", 1)))
    state = puzzle_rating.load_state()
    state["practiced"] = {key: {"history": _tries(*marks.split())} for key, marks in tries.items()}
    puzzle_rating.save_state(state)
    return state


@pytest.mark.parametrize("tool", [False, True], ids=["page", "tool"])
def test_external_cards_are_never_dealt(board, monkeypatch, tool):
    client, _ = board
    monkeypatch.setattr(mcp_server, "_has_engine", lambda: True)
    # ck-1 was missed and ck-2 was right once, so both would be due before g1.
    _own_and_external(monkeypatch, {"g1:white:1": "08-", "external:ck-1": "05-", "external:ck-2": "04+"})

    def deal():
        return mcp_server.next_puzzle(source="your_games") if tool else _next(client).json()

    own = ["g1:white:1", "g3:white:1", "g2:white:1"]
    first = deal()
    assert (first["id"], first["deck"]) == (own[0], {"due": 1, "new": 2})
    # Skip goes through the own cards and starts again with the first one.
    assert [deal()["id"] for _ in own] == [*own[1:], own[0]]
    for key in own:
        assert deal()["id"] == key
        assert client.post("/api/puzzle/giveup", json={"id": key}).status_code == 200
    assert "id" not in deal()


def test_the_goal_before_the_first_card_counts_own_cards_only_and_is_the_one_stored(board, monkeypatch):
    client, _ = board
    _own_and_external(monkeypatch, {"g1:white:1": "08-", "external:ck-1": "05-"})
    before = _deck_day(client)
    planned = pm.deck_attempts(puzzle_rating.load_state())["queue"]["2026-12-10"]
    assert _next(client).json()["deck"] == {"due": 1, "new": 2}
    assert planned == puzzle_rating.load_state()[pm.QUEUE]["2026-12-10"] == {"due": 1, "new": 2}
    assert before == _deck_day(client) == {"done": 0, "goal": 3, "clean": 0, "text": "Today 0/3"}


def test_external_answers_of_the_same_day_count_and_stay_in_the_export(board, monkeypatch):
    client, _ = board
    # Today ck-1 was solved and ck-2 missed, before the deck held own cards only.
    state = _own_and_external(monkeypatch, {"external:ck-1": "05- 10+", "external:ck-2": "10-"})
    state[pm.QUEUE] = {"2026-12-10": {"due": 1, "new": 5}}
    puzzle_rating.save_state(state)
    assert _deck_day(client) == {"done": 2, "goal": 6, "clean": 1, "text": "Today 2/6 · right first try 1/2"}
    for deck in (pm.attempt_docs(state), pm.deck_attempts(state)):
        assert {key: [attempt["ok"] for attempt in doc["history"]] for key, doc in deck["docs"].items()} == {
            "external:ck-1": [False, True], "external:ck-2": [False],
        }
        assert deck["records"].keys() == {"g1:white:1", "g2:white:1", "g3:white:1"}
    # The queue starts with the day of the first answer, the 5th. That day has answers and no stored goal, so it has
    # no entry. On the days without an answer only the three own cards were waiting.
    assert pm.deck_attempts(state)["queue"] == {
        **{f"2026-12-0{day}": {"due": 0, "new": 3} for day in (6, 7, 8, 9)}, "2026-12-10": {"due": 1, "new": 5},
    }


def test_external_answers_survive_a_load_a_save_and_answers_in_two_drills(board, monkeypatch):
    client, _ = board
    state = _own_and_external(monkeypatch, {"external:ck-1": "05- 10+", "external:ck-2": "10-", "external:ck-3": "04+"})
    state["practiced"]["external:ck-4"] = {"successes": 0, "last": "2026-11-20T09:00:00"}
    old = copy.deepcopy(state["practiced"])
    puzzle_rating.save_state(state)
    puzzle_rating.save_state(puzzle_rating.load_state())
    exported = pm.deck_attempts(puzzle_rating.load_state())
    for params in ({"source": "your_games"}, {"theme": "fork"}):
        card = client.get("/api/puzzle/next", params=params).json()
        assert client.post("/api/puzzle/giveup", json={"id": card["id"]}).status_code == 200
    state = puzzle_rating.load_state()
    assert len(state["history"]) == 1 and state["practiced"].pop("g3:white:1")["history"]
    assert state["practiced"] == old
    answered = pm.deck_attempts(state)
    assert answered["docs"] == exported["docs"] and answered["docs"].keys() == old.keys()
    assert answered["records"] == exported["records"] and not answered["records"].keys() & old.keys()


@pytest.mark.parametrize("tries", [{}, {"g1:white:1": "08-", "external:ck-1": "05-"}], ids=["no-answers", "answers"])
def test_an_external_file_in_the_folder_changes_nothing(board, monkeypatch, tmp_path, tries):
    client, _ = board
    _own_and_external(monkeypatch, tries)

    def shown():
        state = puzzle_rating.load_state()
        return (
            pm.build_deck(state), pm.deck_status(state), pm.deck_attempts(state),
            _deck_day(client), client.get("/api/puzzle/state").json()["deck"],
        )

    before = shown()
    file = tmp_path / "puzzles" / "external.jsonl"
    line = json.dumps({"id": "ck-1", "fen": START, "moves": ["e2e4", "e7e5", "g1f3"], "label": "Study list"})
    file.write_text(line + "\n", encoding="utf-8")
    assert shown() == before
    card = _next(client).json()
    assert client.post("/api/puzzle/giveup", json={"id": card["id"]}).status_code == 200
    assert file.read_text(encoding="utf-8") == line + "\n"


@pytest.mark.parametrize("key", ["external:ck-{}", "gone{}:white:1"], ids=["external", "gone"])
def test_a_day_that_began_with_cards_that_left_the_deck_ends_at_its_goal(board, monkeypatch, key):
    # The goal was 20 reviews and 10 new cards. The 5 reviews answered first are no longer in the deck.
    state, _, _ = _deck_with_reviews(monkeypatch, due=15, unseen=20)
    state[pm.QUEUE] = {"2026-12-10": {"due": 20, "new": 10}}
    for i in range(5):
        pm.record_practice_result(state, key.format(i), solved=True)
    for left in range(25, 0, -1):
        card = pm.next_mistake_puzzle(state)
        assert sum(card["deck"].values()) == left
        pm.record_practice_result(state, card["id"], solved=True)
    assert pm.next_mistake_puzzle(state) is None
    assert pm.day_status(state)["text"] == "Today 30/30 done · right first try 30/30"


# --- the three lists of new own cards -------------------------------------------------------------

def _reviewed(side="white", *, last=(60.0, 60.0), before=60.0, mate=None):
    # A made-up review whose mistake is the player's third move. `last` is the win% before and after the
    # player's move before it, `before` the win% when they made the mistake, and `mate` in how many moves the
    # opponent mates after it (below zero: the player mates).
    review = synthetic_game(1, side, ITALIAN[:6]).session
    _, previous, mistake = review.all_moves
    previous.win_before, previous.win_after = last
    mistake.win_before = before
    review.timeline[mistake.ply]["mate_white"] = mate and (mate if side == "black" else -mate)
    return review


def _card_of(monkeypatch, review):
    # Store the review like an analysed game and return the deck's card for its mistake.
    analysis_cache.store(review)
    game_id, ply = history._game_id(review), 5 if review.player == "white" else 6
    _history(monkeypatch, {**_record(game_id, [_mistake(ply, "a2a3")]), "reviewed_side": review.player})
    return pm.build_deck({})["cards"][pm.practice_key(game_id, review.player, ply)]


def _three_lists(monkeypatch):
    # The first letter of a game tells the list of its card: m... a mate the player allowed, c... a chance the
    # opponent had just given. The other games have no stored review.
    reviews = {"m": _reviewed(mate=1), "c": _reviewed(last=(40.0, 40.0))}
    monkeypatch.setattr(analysis_cache, "read", lambda game_id, side: reviews.get(game_id[0]))


@pytest.mark.parametrize("side", ["white", "black"])
@pytest.mark.parametrize(("last", "before", "mate", "kind", "turned"), [
    pytest.param((60.0, 60.0), 60.0, 1, "mate", None, id="mate-in-1"),
    pytest.param((60.0, 60.0), 60.0, 3, "mate", None, id="mate-in-3"),
    pytest.param((60.0, 60.0), 60.0, 4, "rest", None, id="mate-in-4"),
    pytest.param((60.0, 60.0), 60.0, -1, "rest", None, id="the-player-mates"),
    pytest.param((45.0, 45.0), 45.0, 1, "mate", None, id="mate-from-45"),
    pytest.param((44.9, 44.9), 44.9, 1, "rest", None, id="mate-from-44.9"),
    pytest.param((45.0, 45.0), 60.0, None, "chance", "their last move gave you +15.", id="15-by-them"),
    pytest.param((45.1, 45.1), 60.0, None, "rest", None, id="14.9-by-them"),
    pytest.param((80.0, 60.0), 60.0, None, "rest", "your last move cost 20.", id="20-by-the-player"),
    pytest.param((79.9, 60.0), 60.0, None, "rest", None, id="19.9-by-the-player"),
    # In floating point 42.3 - 27.3 is less than 15 and 42.3 - 22.3 less than 20.
    pytest.param((27.3, 27.3), 42.3, None, "chance", "their last move gave you +15.", id="15-in-decimals"),
    pytest.param((42.3, 22.3), 22.3, None, "rest", "your last move cost 20.", id="20-in-decimals"),
    pytest.param((41.4, 41.4), 60.0, None, "chance", "their last move gave you +19.", id="18.6-is-19"),
    pytest.param((84.4, 60.0), 60.0, None, "rest", "your last move cost 24.", id="24.4-is-24"),
    pytest.param((80.0, 45.0), 60.0, None, "chance", "their last move gave you +15.", id="both-at-once"),
    pytest.param((40.0, 40.0), 60.0, 2, "mate", "their last move gave you +20.", id="mate-and-chance-at-once"),
])
def test_a_card_knows_its_list_and_what_had_just_turned(board, monkeypatch, side, last, before, mate, kind, turned):
    card = _card_of(monkeypatch, _reviewed(side, last=last, before=before, mate=mate))
    assert (card["kind"], card["turned"]) == (kind, turned and f"The game just turned: {turned}")


@pytest.mark.parametrize(("field", "part", "mate", "kind"), [
    pytest.param("all_moves", slice(2), None, "rest", id="no-such-move"),
    pytest.param("timeline", slice(5), 1, "rest", id="the-timeline-is-too-short"),
    pytest.param("all_moves", slice(2, None), None, "rest", id="no-move-before"),
    pytest.param("all_moves", slice(2, None), 1, "mate", id="no-move-before-an-allowed-mate"),
])
def test_a_review_without_a_fact_gives_no_line(board, monkeypatch, field, part, mate, kind):
    # The whole review has a line: their last move gave the player 20.
    review = _reviewed(last=(40.0, 40.0), mate=mate)
    setattr(review, field, getattr(review, field)[part])
    card = _card_of(monkeypatch, review)
    assert (card["kind"], card["turned"]) == (kind, None)


def test_a_card_without_a_stored_review_is_in_the_last_list(board, monkeypatch):
    _history(monkeypatch, _record("g1", [_mistake(5, "a2a3")]))
    card = pm.build_deck({})["cards"]["g1:white:5"]
    assert (card["kind"], card["turned"]) == ("rest", None)


def test_the_deck_reads_one_review_per_game_of_its_merged_cards(board, monkeypatch):
    read = Mock(return_value=None)
    monkeypatch.setattr(analysis_cache, "read", read)
    second = {**_mistake(7, "b2b3"), "best_uci": "d2d4"}
    _history(monkeypatch, _record("g1", [_mistake(5, "a2a3"), second]),
             _record("copy", [_mistake(5, "a2a3")], date="2026.11.01"))
    for _ in range(2):
        assert pm.build_deck({})["cards"].keys() == {"g1:white:5", "g1:white:7"}
    assert read.call_args_list == [call("g1", "white")]


def test_new_cards_take_turns_and_the_next_day_goes_on_where_the_last_one_ended(board, monkeypatch):
    _three_lists(monkeypatch)
    monkeypatch.setattr(pm, "deck_plan", partial(pm.deck_plan, cap=4))
    games = ["r1", "r2", "c1", "c2", "m1", "m2", "m3", "r3", "r4"]
    _history(monkeypatch, *(_record(game, [_mistake(5, move.uci(), drop=90.0 - 9 * i)])
                            for i, (game, move) in enumerate(zip(games, chess.Board().legal_moves))))
    # The deck itself lists the biggest loss first, whatever list a card is in.
    assert [key.split(":")[0] for key in pm.build_deck({})["cards"]] == games
    state = {}
    for day, served in {
        "2026-12-10": ["m1:white:5", "c1:white:5", "r1:white:5", "m2:white:5"],
        "2026-12-11": ["c2:white:5", "r2:white:5", "m3:white:5", "r3:white:5"],
        "2026-12-12": ["r4:white:5"],
    }.items():
        assert pm.build_deck(state, today=day)["plan"]["fresh"] == served
        for minute, key in enumerate(served):
            monkeypatch.setattr(pm, "_now", lambda: datetime.fromisoformat(f"{day}T10:0{minute}").astimezone())
            assert pm.next_mistake_puzzle(state)["id"] == key
            pm.record_practice_result(state, key, solved=True)
        assert pm.next_mistake_puzzle(state) is None


def test_a_skipped_card_does_not_move_the_turn(board, monkeypatch):
    client, _ = board
    _three_lists(monkeypatch)
    games = [("r1", "a2a3", 40.0), ("c1", "b2b3", 30.0), ("m1", "c2c3", 20.0), ("m2", "d2d3", 10.0)]
    _history(monkeypatch, *(_record(game, [_mistake(5, uci, drop=drop)]) for game, uci, drop in games))

    def fresh():
        return [key.split(":")[0] for key in pm.build_deck(puzzle_rating.load_state())["plan"]["fresh"]]

    assert fresh() == ["m1", "c1", "r1", "m2"]
    assert _next(client).json()["id"] == "m1:white:5"
    assert _next(client).json()["id"] == "c1:white:5"
    assert fresh() == ["m1", "c1", "r1", "m2"]
    # The answered c1 moves the turn on to the rest, and the skipped m1 is still the first of its list.
    assert client.post("/api/puzzle/giveup", json={"id": "c1:white:5"}).status_code == 200
    assert fresh() == ["r1", "m1", "m2"]


def test_the_last_7_days_come_first_by_loss_and_older_games_from_the_newest_day(board, monkeypatch):
    games = [("no_date", None, 99.0), ("day_8", "2026.12.03", 60.0), ("same_day_small", "2026.11.20", 12.0),
             ("today", "2026.12.10", 11.0), ("oldest", "2026.10.01", 90.0), ("same_day_big", "2026.11.20", 50.0),
             ("day_7", "2026.12.04", 40.0), ("this_week", "2026.12.08", 25.0)]
    _history(monkeypatch, *(_record(game, [_mistake(1, move.uci(), drop=drop)], date)
                            for (game, date, drop), move in zip(games, chess.Board().legal_moves)))
    deck = pm.build_deck({})
    assert [key.split(":")[0] for key in deck["cards"]] == [
        "day_7", "this_week", "today", "day_8", "same_day_big", "same_day_small", "oldest", "no_date",
    ]
    assert deck["plan"]["fresh"] == [*deck["cards"]]


# One rule for the deck, Endgames and Line vision: the day of an answer, right or wrong, and the day the card
# comes back. Two right answers in a row and it is done.
REVIEW_DAYS = [(1, True, 4), (4, False, 5), (5, True, 8), (8, True, None)]


def test_a_card_comes_back_after_3_days_and_is_done_after_two_right_answers_in_a_row(board, monkeypatch):
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]))
    state = {}
    for day, ok, due in REVIEW_DAYS:
        monkeypatch.setattr(pm, "_now", lambda: datetime(2026, 12, day, 12).astimezone())
        assert pm.next_mistake_puzzle(state)["id"] == "g1:white:1"
        pm.record_practice_result(state, "g1:white:1", solved=ok)
        assert pm.next_mistake_puzzle(state, today=f"2026-12-{(due or 32) - 1:02d}") is None
    assert pm.deck_status(state)["retired"] == 1


def _deck_with_reviews(monkeypatch, due, unseen, *records):
    # Castling rights tell the positions apart: every move is a card of its own, and none is a copy of one from START.
    fens = [START.replace("KQkq", rights) for rights in ("KQk", "KQq", "KQ")]
    spots = [(fen, move.uci()) for fen in fens for move in chess.Board().legal_moves]
    games = [_record(f"g{i}", [_mistake(1, uci, fen, drop=90.0 - i)]) for i, (fen, uci) in enumerate(spots[:due + unseen])]
    _history(monkeypatch, *games, *records)
    keys = [f"{game['game_id']}:white:1" for game in games]
    state = puzzle_rating.load_state()
    # Leave yesterday unopened and put the oldest reviews last in the deck.
    for days, key in enumerate(keys[:due], 2):
        at = datetime(2026, 12, 10, 10) - timedelta(days=days)
        state["practiced"][key] = {"history": [{"at": at.isoformat(), "ok": False}]}
    return state, list(reversed(keys[:due])), keys[due:]


def test_oldest_30_reviews_today_and_deferred_reviews_first_tomorrow(board, monkeypatch):
    state, reviews, _ = _deck_with_reviews(monkeypatch, due=35, unseen=12)
    plan = pm.build_deck(state)["plan"]
    assert plan["due"] == reviews[:30]
    assert plan["fresh"] == []
    assert pm.deck_status(state)["next_due"] == "2026-12-11"

    for i, key in enumerate(reviews[:30]):
        card = pm.next_mistake_puzzle(state)
        assert card["id"] == key
        assert card["deck"] == {"due": 30 - i, "new": 0}
        pm.record_practice_result(state, key, solved=i % 2 == 0)

    assert pm.next_mistake_puzzle(state) is None
    monkeypatch.setattr(pm, "_now", Mock(side_effect=[datetime(2026, 12, 11, 2, 59), datetime(2026, 12, 11, 3)]))
    assert pm.deck_status(state) == {"due": 0, "new": 0, "cards": 47, "retired": 0, "next_due": "2026-12-11"}
    tomorrow = pm.build_deck(state, today="2026-12-11")["plan"]
    assert tomorrow["due"][:5] == reviews[30:]
    assert set(tomorrow["due"][5:]) == set(reviews[1:30:2])


@pytest.mark.parametrize("due, new", [(25, 5), (12, 10)])
def test_reviews_leave_room_for_at_most_ten_new_cards(board, monkeypatch, due, new):
    state, reviews, unseen = _deck_with_reviews(monkeypatch, due, unseen=12)
    plan = pm.build_deck(state)["plan"]
    assert plan["due"] == reviews
    assert plan["fresh"] == unseen[:new]
    for key in reviews + unseen[:new]:
        assert pm.next_mistake_puzzle(state)["id"] == key
        pm.record_practice_result(state, key, solved=True)
    assert pm.next_mistake_puzzle(state) is None


def test_answering_a_card_before_it_is_due_uses_a_daily_slot(board, monkeypatch):
    state, reviews, _ = _deck_with_reviews(monkeypatch, due=31, unseen=12)
    early = reviews.pop()
    state["practiced"][early]["history"][0]["ok"] = True
    pm.record_practice_result(state, "gone:white:1", solved=True)
    assert pm.build_deck(state)["plan"]["due"] == reviews
    pm.record_practice_result(state, early, solved=True)
    assert pm.build_deck(state)["plan"]["due"] == reviews[:29]

    for key in reviews:
        pm.record_practice_result(state, key, solved=True)
    assert pm.next_mistake_puzzle(state) is None


def test_deck_plan_without_a_total_keeps_all_40_reviews():
    ids = [str(i) for i in range(40)]
    histories = {key: [{"at": "2026-12-09T10:00", "ok": False}] for key in ids}
    assert pm.deck_plan(ids, histories, "2026-12-10")["due"] == ids


@pytest.mark.parametrize(("tries", "n", "lines"), [
    ({"g1:white:1": "01+ 02- 03+", "g2:white:1": "04+", "external:ck-1": "01- 02+ 03+"}, 4, ["right first try 3/4"]),
    # The game of an answered card can leave the history. Its answers still count.
    ({"g1:white:1": "01+", "gone:white:1": "02-"}, 2, ["right first try 1/2"]),
    ({"external:ck-1": "01- 02+"}, 0, []),
], ids=["both", "own", "external"])
def test_board_deck_stats_count_own_games_only(board, monkeypatch, tries, n, lines):
    client, _ = board
    _own_and_external(monkeypatch, tries)
    assert client.get("/api/puzzle/state").json()["deck"] == {"n": n, "lines": lines}


def _deck_day(client, day="2026-12-10"):
    return client.get("/api/puzzle/day", params={"day": day}).json()["your_games"]


@pytest.mark.parametrize("size, goal", [(3, 3), (12, 10)])
def test_day_new_cards_only(board, monkeypatch, size, goal):
    client, _ = board
    moves = list(chess.Board().legal_moves)[:size]
    _history(monkeypatch, *(_record(f"g{i}", [_mistake(1, move.uci())]) for i, move in enumerate(moves, 1)))
    assert _deck_day(client) == {"done": 0, "goal": goal, "clean": 0, "text": f"Today 0/{goal}"}


def test_day_rebuild_matches_first_serve(board, monkeypatch):
    client, calls = board
    _history(monkeypatch, *(_record(f"g{i}", [_mistake(1, f"{f}2{f}3")]) for i, f in enumerate("abcde", 1)))
    state = puzzle_rating.load_state()
    state["practiced"] = {
        "g1:white:1": {"history": [{"at": "2026-12-07T10:00", "ok": False}]},  # overdue
        "g2:white:1": {"history": [{"at": "2026-12-07T10:00", "ok": True}]},   # due today
        "g3:white:1": {"history": [{"at": "2026-12-09T10:00", "ok": True}]},   # due later
        "g4:white:1": {"history": [{"at": f"{d}T10:00", "ok": True}
                                   for d in ("2026-11-20", "2026-11-23", "2026-11-30")]},  # retired
    }
    puzzle_rating.save_state(state)
    before = _deck_day(client)
    assert before == {"done": 0, "goal": 3, "clean": 0, "text": "Today 0/3"}
    assert puzzle_rating.load_state() == state
    first = _next(client).json()
    assert first["id"] == "g1:white:1"
    queue = puzzle_rating.load_state()[pm.QUEUE]["2026-12-10"]
    assert first["deck"] == queue == {"due": 2, "new": 1}
    assert before["goal"] == queue["due"] + queue["new"]
    assert _deck_day(client) == before
    assert calls == []


def test_day_queue_wins_after_a_card_is_added(board):
    client, _ = board
    history.append_record(_record("g1", [_mistake(1, "a2a3")]))
    assert _next(client).json()["deck"] == {"due": 0, "new": 1}
    history.append_record(_record("g2", [_mistake(1, "b2b3")]))
    assert pm.deck_status(puzzle_rating.load_state())["new"] == 2
    assert _deck_day(client)["goal"] == 1


def test_day_counts_only_the_first_attempt(board, monkeypatch):
    client, _ = board
    _history(monkeypatch, _record("g", [_mistake(1, "a2a3")]))
    state = puzzle_rating.load_state()
    state["practiced"]["g:white:1"] = {"history": [
        {"at": "2026-12-10T10:01", "ok": True},
        {"at": "2026-12-10T10:00", "ok": False},
    ]}
    puzzle_rating.save_state(state)
    assert _deck_day(client) == {"done": 1, "goal": 1, "clean": 0, "text": "Today 1/1 done · right first try 0/1"}


def test_day_ignores_a_skip_and_counts_a_reveal_as_a_miss(board, monkeypatch):
    client, _ = board
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]), _record("g2", [_mistake(1, "b2b3")]))
    skipped = _next(client).json()
    card = _next(client).json()
    assert card["id"] != skipped["id"]
    assert _deck_day(client)["done"] == 0
    assert client.post("/api/puzzle/giveup", json={"id": card["id"]}).status_code == 200
    assert _deck_day(client) == {"done": 1, "goal": 2, "clean": 0, "text": "Today 1/2 · right first try 0/1"}


def test_day_merges_aliases_without_changing_state(board, monkeypatch):
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]), _record("g2", [_mistake(1, "a2a3")]))
    state = puzzle_rating.load_state()
    state["aliases"] = {"old": "g2:white:1"}
    state["practiced"] = {
        "g2:white:1": {"history": [{"at": "2026-12-10T11:00", "ok": True}]},
        "g1:white:1": {"history": [{"at": "2026-12-10T10:00", "ok": False}]},
        "old": {"history": [{"at": "2026-12-10T12:00", "ok": True}]},
    }
    before = copy.deepcopy(state)
    assert pm.day_status(state) == {"done": 1, "goal": 1, "clean": 0, "text": "Today 1/1 done · right first try 0/1"}
    assert state == before


def test_day_counts_an_interleaved_review_and_a_new_card(board, monkeypatch):
    client, _ = board
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]), _record("g2", [_mistake(1, "b2b3")]))
    state = puzzle_rating.load_state()
    state["practiced"]["g1:white:1"] = {"history": [{"at": "2026-12-09T10:00", "ok": False}]}
    puzzle_rating.save_state(state)
    assert _deck_day(client)["goal"] == 2
    with monkeypatch.context() as swap:
        interleave(swap, START)
        review = client.get("/api/puzzle/next").json()
    assert review["source"] == "your_games" and review["id"] == "g1:white:1"
    assert puzzle_rating.load_state()[pm.QUEUE] == {"2026-12-10": {"due": 1, "new": 1}}
    assert client.post("/api/puzzle/move", json={"id": review["id"], "uci": "e2e4"}).json()["correct"]
    day = client.get("/api/puzzle/day?day=2026-12-10").json()
    assert day["your_games"]["done"] == 1
    assert "tactics" not in day and day["goals"]["tactics"] == 10
    new = _next(client).json()
    assert new["id"] == "g2:white:1"
    assert client.post("/api/puzzle/move", json={"id": new["id"], "uci": "e2e4"}).json()["correct"]
    assert _deck_day(client) == {"done": 2, "goal": 2, "clean": 2, "text": "Today 2/2 done · right first try 2/2"}


def test_interleave_still_serves_due_and_new_tactics_after_30_answers(board, monkeypatch):
    client, _ = board
    state, reviews, unseen = _deck_with_reviews(monkeypatch, due=31, unseen=1)
    interleave(monkeypatch, START.replace("KQkq", "KQk"), START.replace("KQkq", "KQq"))
    for key in reviews[:30]:
        pm.record_practice_result(state, key, solved=True)
    puzzle_rating.save_state(state)
    assert "empty" in _next(client).json()
    for key in [reviews[-1], *unseen]:
        card = client.get("/api/puzzle/next").json()
        assert card["id"] == key and card["deck"] == {"due": 0, "new": 0}
        assert client.post("/api/puzzle/giveup", json={"id": key}).status_code == 200
    assert "rating" in client.get("/api/puzzle/next").json()


def test_interleave_beyond_the_ten_new_cards_leaves_their_order_and_goal_alone(board, monkeypatch):
    client, _ = board
    _, _, unseen = _deck_with_reviews(monkeypatch, due=0, unseen=42)
    interleave(monkeypatch, START.replace("KQkq", "KQ").replace("0 1", "4 9"))
    assert client.get("/api/puzzle/next").json()["id"] == unseen[40]
    assert puzzle_rating.load_state()[pm.QUEUE] == {"2026-12-10": {"due": 0, "new": 10}}
    for key in unseen[:10]:
        assert _next(client).json()["id"] == key
        assert client.post("/api/puzzle/giveup", json={"id": key}).status_code == 200
    assert "empty" in _next(client).json()
    assert client.get("/api/puzzle/next").json()["id"] == unseen[41]
    assert client.post("/api/puzzle/giveup", json={"id": unseen[41]}).status_code == 200
    day = pm.day_status(puzzle_rating.load_state())
    assert (day["done"], day["goal"]) == (11, 10)


def test_interleave_skips_recent_cards_in_due_then_deck_order_and_merges_copies(board, monkeypatch):
    client, _ = board
    interleave(monkeypatch, START)
    _three_lists(monkeypatch)
    _history(monkeypatch, _record("rest", [_mistake(5, "a2a3", drop=50)]),
             _record("mate", [_mistake(5, "b2b3", drop=40)]),
             _record("due", [_mistake(5, "c2c3", drop=30)]),
             _record("oldest", [_mistake(5, "d2d3", drop=20)]),
             _record("copy", [_mistake(5, "d2d3")], date="2026.11.01"))
    state = puzzle_rating.load_state()
    state["practiced"] = {
        "due:white:5": {"history": [{"at": "2026-12-09T10:00", "ok": False}]},
        "copy:white:5": {"history": [{"at": "2026-12-07T10:00", "ok": False}]},
    }
    puzzle_rating.save_state(state)
    assert [_next(client).json()["game_id"] for _ in range(4)] == ["oldest", "due", "mate", "rest"]
    puzzle_rating.save_state(state)
    cards = [client.get("/api/puzzle/next").json() for _ in range(5)]
    assert [card["game_id"] for card in cards] == ["oldest", "due", "rest", "mate", "oldest"]
    assert cards[0]["games"] == 2
    assert puzzle_rating.load_state()["aliases"]["copy:white:5"] == "oldest:white:5"


@pytest.mark.parametrize("only_decoys", [False, True], ids=["not-due", "only-decoys"])
def test_interleave_with_only_a_decoy_and_retired_or_later_tactics_changes_no_deck_state(board, monkeypatch, only_decoys):
    client, _ = board
    interleave(monkeypatch, START)
    cards = puzzle_scan._POOL["value"]["cards"]
    if only_decoys:
        cards.clear()
    cards.append({"fen": AFTER_F3, "expected": puzzle_scan.NO_TACTIC})
    _history(monkeypatch, _record("later", [_mistake(1, "a2a3")]), _record("retired", [_mistake(1, "b2b3")]),
             _record("plain", [_mistake(3, "c2c3", AFTER_F3)]), _record("copy", [_mistake(3, "c2c3", AFTER_F3)]))
    state = puzzle_rating.load_state()
    state["mistake_recent"] = ["earlier"]
    state["practiced"] = {
        "later:white:1": {"history": [{"at": "2026-12-09T10:00", "ok": True}]},
        "retired:white:1": {"history": [{"at": f"2026-11-{day}T10:00", "ok": True} for day in (20, 23)]},
    }
    puzzle_rating.save_state(state)
    normal = client.get("/api/puzzle/next").json()
    assert "rating" in normal and "empty" not in normal
    assert puzzle_rating.load_state() == {**state, "seen_ids": [normal["id"]], "aliases": {"copy:white:3": "plain:white:3"}}


def test_day_counts_a_card_without_a_record(board, monkeypatch):
    client, _ = board
    _history(monkeypatch)
    state = puzzle_rating.load_state()
    pm.record_practice_result(state, "gone:white:1", solved=True)
    puzzle_rating.save_state(state)
    assert _deck_day(client) == {"done": 1, "goal": 0, "clean": 1, "text": "Today 1/0 · right first try 1/1"}


def _day_close(answer, day):
    docs, records = answer["docs"], answer["records"]
    aliases = {key: record["alias_of"] for key, record in records.items() if record.get("alias_of")}
    groups = {}
    for key in sorted(set(records) | set(docs)):
        canonical = aliases.get(key, key)
        members = groups.setdefault(canonical, [canonical])
        if key != canonical:
            members.append(key)
    answers = {}
    for canonical, members in groups.items():
        firsts = []
        for key in members:
            attempts = docs.get(key, {}).get("history") or []
            first = next((a for a in attempts if pm._day(a["at"]) == day), None)
            if first:
                firsts.append(first)
        if firsts:
            answers[canonical] = min(firsts, key=lambda a: a.get("at") or "")
    queue = answer["queue"].get(day)
    return answers, queue["due"] + queue["new"] if queue else None


def test_day_matches_the_day_close_and_ignores_later_attempts(board, monkeypatch):
    client, _ = board
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]), _record("g2", [_mistake(1, "b2b3")]),
             _record("g3", [_mistake(1, "c2c3")]), _record("copy", [_mistake(1, "b2b3")], date="2026.11.01"))
    state = puzzle_rating.load_state()
    state["practiced"] = {
        "g1:white:1": {"history": [{"at": "2026-12-07T10:00", "ok": True}, {"at": "2026-12-10T10:00", "ok": True}]},
        "g2:white:1": {"history": [{"at": "2026-12-08T10:00", "ok": False}, {"at": "2026-12-09T10:00", "ok": True}]},
        "copy:white:1": {"history": [{"at": "2026-12-08T10:01", "ok": True}]},
        "g3:white:1": {"history": [{"at": "2026-12-10T10:01", "ok": True}]},
    }
    state[pm.QUEUE] = {"2026-12-07": {"due": 0, "new": 2}, "2026-12-09": {"due": 1, "new": 1}}
    puzzle_rating.save_state(state)
    deck = pm.attempt_docs(state)
    days = {day: _deck_day(client, day) for day in ("2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10")}
    for day, status in days.items():
        answers, wanted = _day_close(deck, day)
        assert status["done"] == len(answers)
        assert status["clean"] == sum(a["ok"] for a in answers.values())
        if wanted is not None:
            assert status["goal"] == wanted
    # On the 8th g1 is still waiting, and g2 and g3 are both new at the opening.
    assert days["2026-12-08"] == {
        "done": 1, "goal": 2, "clean": 0, "text": "Today 1/2 · right first try 0/1",
    }
    assert days["2026-12-10"] == {
        "done": 2, "goal": 2, "clean": 2, "text": "Today 2/2 done · right first try 2/2",
    }


def test_day_needs_all_25_reviews_and_5_new_cards_with_or_without_a_queue(board, monkeypatch):
    client, _ = board
    day = "2026-12-10"
    unserved, reviews, new = _deck_with_reviews(monkeypatch, due=25, unseen=15)
    served = copy.deepcopy(unserved)
    assert pm.next_mistake_puzzle(served)["id"] in reviews
    assert served[pm.QUEUE][day] == {"due": 25, "new": 5}
    exported = pm.deck_attempts(unserved)["queue"]
    assert exported["2026-12-09"] == exported[day] == served[pm.QUEUE][day]

    for cards, count, complete in (([], 0, False), (reviews, 25, False), (new[:4], 29, False), (new[4:5], 30, True)):
        for key in cards:
            assert pm.next_mistake_puzzle(served)["id"] == key
            for state in (served, unserved):
                pm.record_practice_result(state, key, solved=True)
        assert pm.day_status(served)["goal"] == pm.day_status(unserved)["goal"] == 30
        answers, wanted = _day_close(pm.attempt_docs(served), day)
        assert (len(answers), wanted) == (count, 30)
        assert (len(answers) >= wanted) is complete
        assert _day_close(pm.attempt_docs(unserved), day) == (answers, None)
        puzzle_rating.save_state(served)
        status = _deck_day(client, day)
        puzzle_rating.save_state(unserved)
        assert _deck_day(client, day) == status
        assert (status["done"], status["goal"]) == (count, 30)
        assert ("done" in status["text"]) is complete


@pytest.mark.parametrize("answered", [0, 5])
def test_the_goal_of_a_day_stays_reachable_when_the_rule_changes_during_it(board, monkeypatch, answered):
    # The goal was stored while a card needed three right answers in a row. 12 of its 28 due cards have two, so
    # they are done now, and new cards take their places.
    state, reviews, _ = _deck_with_reviews(monkeypatch, due=28, unseen=20)
    for key in reviews[-12:]:
        state["practiced"][key] = {"history": [{"at": f"2026-{day}T10:00", "ok": True} for day in ("11-28", "12-01")]}
    state[pm.QUEUE] = {"2026-12-10": {"due": 28, "new": 2}}
    for key in reviews[:answered]:
        pm.record_practice_result(state, key, solved=True)

    for left in range(30 - answered, 0, -1):
        card = pm.next_mistake_puzzle(state)
        assert sum(card["deck"].values()) == left
        pm.record_practice_result(state, card["id"], solved=True)
    assert pm.next_mistake_puzzle(state) is None
    assert pm.day_status(state)["text"] == "Today 30/30 done · right first try 30/30"


def test_deck_attempts_fill_only_days_without_a_queue_or_an_attempt(board, monkeypatch, tmp_path, capsys):
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]))
    state = puzzle_rating.load_state()
    state["practiced"]["g1:white:1"] = {"history": [
        {"at": "2026-12-07T02:59", "ok": True},
        {"at": "2026-12-10T03:00", "ok": True},
    ]}
    state[pm.QUEUE] = {"2026-12-12": {"due": 0, "new": 3}, "2026-12-08": {"due": 2, "new": 1}}
    puzzle_rating.save_state(state)

    monkeypatch.setattr(pm, "deck_plan", Mock(wraps=pm.deck_plan))
    deck = pm.attempt_docs(state)
    assert deck["queue"] == state[pm.QUEUE]
    assert pm.day_status(state, today="2026-12-08")["goal"] == 3
    pm.deck_plan.assert_not_called()
    goal = pm.day_status(state, today="2026-12-09")["goal"]
    assert goal == 1
    pm.deck_plan.assert_called_once()

    assert insights_cli.main(["attempts", "--mode", "deck", "--data-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    answer = json.loads(out)
    assert _day_close(answer, "2026-12-07") == ({}, 0)
    assert _day_close(answer, "2026-12-09") == ({}, goal)
    deck["queue"] = {
        "2026-12-07": {"due": 0, "new": 0},
        "2026-12-08": {"due": 2, "new": 1},
        "2026-12-09": {"due": 1, "new": 0},
        "2026-12-12": {"due": 0, "new": 3},
    }
    assert out == json.dumps(deck, ensure_ascii=False, indent=1) + "\n"


def test_deck_attempts_recompute_today_without_writing_state(board, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(pm, "_now", lambda: datetime(2026, 12, 11, 2, 59).astimezone())
    history.append_record(_record("g1", [_mistake(1, "a2a3")]))
    state = puzzle_rating.load_state()
    assert insights_cli.ATTEMPT_MODES[pm.DECK](state)["queue"] == {}
    state[pm.QUEUE] = {"2026-12-09": {"due": 3, "new": 0}}
    puzzle_rating.save_state(state)
    path = tmp_path / "puzzles" / "state.json"
    before = path.read_bytes()
    for new in (1, 2):
        if new == 2:
            history.append_record(_record("g2", [_mistake(1, "b2b3")]))
        assert insights_cli.main(["attempts", "--mode", "deck", "--data-dir", str(tmp_path)]) == 0
        assert path.read_bytes() == before
        assert json.loads(capsys.readouterr().out)["queue"] == {
            "2026-12-09": {"due": 3, "new": 0},
            "2026-12-10": {"due": 0, "new": new},
        }


def test_deck_attempts_recompute_today_when_a_review_comes_due(board, monkeypatch, tmp_path, capsys):
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]))
    state = puzzle_rating.load_state()
    state["practiced"]["g1:white:1"] = {"history": [{"at": "2026-12-06T10:00", "ok": True}]}
    puzzle_rating.save_state(state)
    path = tmp_path / "puzzles" / "state.json"
    before = path.read_bytes()

    monkeypatch.setattr(pm, "_now", lambda: datetime(2026, 12, 8, 10, 0).astimezone())
    assert insights_cli.main(["attempts", "--mode", "deck", "--data-dir", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out)["queue"] == {
        "2026-12-07": {"due": 0, "new": 0},
        "2026-12-08": {"due": 0, "new": 0},
    }

    monkeypatch.setattr(pm, "_now", lambda: datetime(2026, 12, 9, 10, 0).astimezone())
    assert insights_cli.main(["attempts", "--mode", "deck", "--data-dir", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out)["queue"] == {
        "2026-12-07": {"due": 0, "new": 0},
        "2026-12-08": {"due": 0, "new": 0},
        "2026-12-09": {"due": 1, "new": 0},
    }
    assert path.read_bytes() == before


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
    assert client.post("/api/puzzle/move", json={"id": card["id"], "uci": "d2d4"}).json()["is_complete"]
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


IN_THE_GAME = "You played this in the game too."


@pytest.mark.parametrize(("tries", "move", "repeat"), [
    pytest.param({}, "h2h3", None, id="tried-today-only"),
    pytest.param({}, "a2a3", IN_THE_GAME, id="the-move-of-the-game"),
    pytest.param({"g2:white:1": ["12-09T10:00 h2h3"]}, "h2h3",
                 "You tried this on 9 Dec too.", id="tried-yesterday"),
    # 02:30 still belongs to the training day before.
    pytest.param({"g2:white:1": ["12-10T02:30 h2h3"]}, "h2h3",
                 "You tried this on 9 Dec too.", id="tried-last-night"),
    pytest.param({"g2:white:1": ["11-30T10:00 h2h3", "11-28T10:00 h2h3"]}, "h2h3",
                 "You tried this on 30 Nov too.", id="tried-on-two-days"),
    pytest.param({"g2:white:1": ["12-09T10:00 g2g3"]}, "h2h3", None, id="tried-another-move"),
    pytest.param({"g2:white:1": ["12-05T10:00 h2h3 right"]}, "h2h3", None, id="solved-with-it"),
    pytest.param({"g1:white:1": ["12-09T10:00 h2h3"]}, "h2h3",
                 "You tried this on 9 Dec too.", id="filed-under-a-copy"),
    pytest.param({"g2:white:1": ["12-09T10:00 a2a3"]}, "a2a3", IN_THE_GAME,
                 id="the-move-of-the-game-tried-too"),
])
def test_a_wrong_try_says_when_it_was_played_before(board, monkeypatch, tries, move, repeat):
    client, _ = board
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")], date="2026.11.01"), _record("g2", [_mistake(1, "a2a3")]))
    state = puzzle_rating.load_state()
    for key, attempts in tries.items():
        state["practiced"][key] = {"history": [
            {"at": f"2026-{at}", "ok": bool(right), "played": played}
            for at, played, *right in map(str.split, attempts)
        ]}
    card_id = "g2:white:1"
    card = pm.build_deck(state)["cards"][card_id]
    puzzle_rating.save_state(state)
    puzzle_session.set_current({**card, "id": card_id, "source": "your_games"})
    # The first try is filed at once. It is of today, so the second one gets the same answer.
    for _ in range(2):
        answer = client.post("/api/puzzle/move", json={"id": card_id, "uci": move}).json()
        assert (answer["correct"], answer["repeat"]) == (False, repeat)


# The fields of a card before it is answered. Nothing about the list of a card may join them. `ahead` has the better move for the
# page, which shows that move as right before the server has judged it. The chat tool gets none of it.
NEXT_FIELDS = {
    "id", "source", "fen", "solve_fen", "setup_move", "setup_san", "side_to_move", "themes", "your_rating",
    "game_url", "played_uci", "played_san", "game_id", "reviewed_side", "ply", "win_drop", "games", "dates",
    "deck", "badge", "ahead",
}
CURRENT_FIELDS = NEXT_FIELDS - {"solve_fen", "deck"} | {"active", "finished", "failed", "hinted"}
TOOL_FIELDS = {
    "id", "source", "fen", "side_to_move", "motifs", "your_rating", "unrated", "games", "deck", "from_game", "note",
}


def test_what_had_just_turned_comes_after_the_answer_and_never_before(board, monkeypatch):
    client, _ = board
    monkeypatch.setattr(mcp_server, "_has_engine", lambda: True)
    monkeypatch.setattr(analysis_cache, "read", lambda game_id, side: _reviewed(last=(40.0, 40.0), mate=1))
    _history(monkeypatch, _record("m1", [_mistake(5, "a2a3")]), _record("m2", [_mistake(5, "b2b3")]))

    assert _next(client).json().keys() == NEXT_FIELDS
    assert client.get("/api/puzzle/current").json().keys() == CURRENT_FIELDS
    card = mcp_server.next_puzzle(source="your_games")
    assert card.keys() == TOOL_FIELDS
    missed = client.post("/api/puzzle/move", json={"id": card["id"], "uci": "h2h3"}).json()
    assert missed.keys() == {"correct", "is_complete", "can_retry", "source", "win_swing", "refutation_san",
                             "refutation_uci", "repeat"}
    assert client.get("/api/puzzle/current").json().keys() == CURRENT_FIELDS

    solved = client.post("/api/puzzle/move", json={"id": card["id"], "uci": "e2e4"}).json()
    shown = client.post("/api/puzzle/giveup", json={"id": _next(client).json()["id"]}).json()
    assert solved.keys() == {"correct", "is_complete", "source", "win_swing", "better_move_san", "is_engine_best",
                             "turned", "story", "lesson"}
    assert shown.keys() == {"solution_uci", "solution_san", "turned", "story", "lesson"}
    assert solved["turned"] == shown["turned"] == "The game just turned: their last move gave you +20."


LESSON = "Castle before you attack"


@pytest.mark.parametrize("how", ["solved", "shown"])
@pytest.mark.parametrize(("notes", "lesson"), [
    pytest.param([("g1", "white", 5, "An older title"), ("g1", "white", 5, LESSON)], LESSON, id="the-newest"),
    pytest.param([("g1", "white", 5, LESSON), ("g1", "white", 5, "")], None, id="removed"),
    pytest.param([("g1", "white", 7, LESSON), ("g1", "black", 5, LESSON), ("g2", "white", 5, LESSON)], None, id="on-other-moves"),
    pytest.param([], None, id="none"),
])
def test_a_finished_card_names_the_coachs_lesson_on_its_move_and_an_open_one_does_not(board, monkeypatch, how, notes, lesson):
    client, _ = board
    for game_id, side, ply, title in notes:
        note = {"key": pm.practice_key(game_id, side, ply), "title": title, "steps": [{"text": title}] if title else []}
        puzzle_scan.append_record(os.path.join(config.DATA_DIR, "coach-notes.jsonl"), note)
    _history(monkeypatch, _record("g1", [_mistake(5, "a2a3")]))
    served = _next(client)
    card_id = served.json()["id"]
    missed = _move(client, card_id, "h2h3")
    assert missed.json()["is_complete"] is False
    for open_card in (served, missed, client.get("/api/puzzle/current")):
        assert "lesson" not in open_card.json() and LESSON not in open_card.text
    if how == "shown":
        finished = client.post("/api/puzzle/giveup", json={"id": card_id}).json()
    else:
        finished = _move(client, card_id, "e2e4").json()
    assert finished["lesson"] == lesson


def _own_card(client, monkeypatch, moves, best, pgn=True):
    """The id of the card for the move after `moves`, where the player missed `best`."""
    position = chess.Board()
    for san in moves.split():
        position.push_san(san)
    side = chess.COLOR_NAMES[position.turn]
    mistake = {
        **_mistake(position.ply() + 1, next(iter(position.legal_moves)).uci(), fen=position.fen()), "color": side,
        "best_uci": best and position.parse_san(best).uci(), "best_san": best,
    }
    _history(monkeypatch, {**_record("g1", [mistake]), "reviewed_side": side, "pgn": f"{moves} *" if pgn else None})
    return _next(client).json()["id"], position


@pytest.mark.parametrize(("moves", "best", "pgn", "story"), [
    pytest.param("e4 e5", "Nf3", True, "Your knight goes to f3.", id="quiet"),
    pytest.param("e4 d5", "exd5", True, "You take the pawn on d5.", id="takes"),
    pytest.param("e4 e5 Nf3 d6 d4 exd4", "Nxd4", True, "You take back on d4.", id="takes-back"),
    pytest.param("e4 d5 exd5", "Qxd5", True, "You take back on d5.", id="takes-back-with-black"),
    pytest.param("e4 e5 Nf3 d6 d4 exd4", "Nxd4", False, "You take the pawn on d4.", id="their-move-is-not-known"),
    pytest.param("e4 e5 Nf3 d6 d4 exd4", "Bc4", True, "Your bishop goes to c4.", id="on-another-square"),
    # A queen for a pawn is no trade, so the sentence names the queen.
    pytest.param("d4 e5 dxe5 d6 exd6 Qxd6", "Qxd6", True, "You take the queen on d6.", id="their-queen-took-a-pawn"),
])
def test_an_answered_own_card_says_what_the_move_does(board, monkeypatch, moves, best, pgn, story):
    client, _ = board
    card_id, position = _own_card(client, monkeypatch, moves, best, pgn)
    shown = client.post("/api/puzzle/giveup", json={"id": card_id}).json()
    assert shown["solution_san"] == [best] and shown["story"] == [story]
    puzzle_rating.save_state({**puzzle_rating.load_state(), "practiced": {}})
    card_id, _ = _own_card(client, monkeypatch, moves, best, pgn)
    uci = position.parse_san(best).uci()
    solved = _move(client, card_id, uci).json()
    assert solved["is_complete"] and solved["story"] == [story]


def test_another_good_move_gets_its_own_sentence(board, monkeypatch):
    client, _ = board
    card_id, position = _own_card(client, monkeypatch, "e4 e5 Nf3 d6 d4 exd4", "Nxd4")
    _verdict("f1c4", drop=2.0, fen=position.fen())
    _verdict("d1d4", "b8c6", "Nc6", fen=position.fen())
    assert "story" not in _move(client, card_id, "d1d4").json()
    solved = _move(client, card_id, "f1c4").json()
    assert solved["is_complete"] and solved["story"] == ["Your bishop goes to c4."]


@pytest.mark.parametrize("best_uci", [None, "e4e5"], ids=["unknown", "not-legal"])
def test_a_card_without_a_playable_best_move_has_no_sentence(board, monkeypatch, best_uci):
    client, _ = board
    card_id, _ = _own_card(client, monkeypatch, "e4 e5", None)
    puzzle_session.get_current().puzzle["best_uci"] = best_uci
    shown = client.post("/api/puzzle/giveup", json={"id": card_id}).json()
    assert shown == {"solution_uci": [best_uci] if best_uci else [], "solution_san": [], "turned": None, "story": [],
                     "lesson": None}


# --- the better move of the card -----------------------------------------------------------------

# The review names the better move. A check of the same move is another search and may rate it lower.
@pytest.mark.parametrize("check", ["refused-it-before", "would-refuse-it", "has-no-engine"])
def test_the_better_move_a_card_shows_is_right_whatever_a_check_says(board, monkeypatch, check):
    client, calls = board
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]))
    card_id = _next(client).json()["id"]
    if check == "refused-it-before":
        _verdict("e2e4", drop=9.2, fen=START)
    elif check == "would-refuse-it":
        monkeypatch.setattr(puzzle_flow.lines, "engine_line", lambda fen, move: {"move": {
            "win_swing": 9.2, "better_move_san": "d4", "is_engine_best": False,
            "refutation_line_san": ["e5"], "refutation_line_uci": ["e7e5"]}})
    else:
        set_engine(monkeypatch, "missing")
    stored = puzzle_rating.load_state()["accepts"]
    answer = _move(client, card_id, "e2e4")
    assert (answer.status_code, answer.json()) == (200, {
        "correct": True, "is_complete": True, "source": "your_games", "win_swing": 0.0, "better_move_san": "e4",
        "is_engine_best": True, "turned": None, "story": ["Your pawn goes to e4."], "lesson": None,
    })
    assert [(attempt["ok"], attempt["played"]) for attempt in _practiced(card_id)] == [(True, "e2e4")]
    assert puzzle_rating.load_state()["accepts"] == stored
    assert calls == []


@pytest.mark.parametrize("place", ["tactics", "opening", "mcp"])
def test_the_better_move_is_right_wherever_the_card_is_served(board, monkeypatch, place):
    client, _ = board
    interleave(monkeypatch, START)
    monkeypatch.setattr(mcp_server, "_has_engine", lambda: True)
    _history(monkeypatch, _opened("g1", INSIDE, "a2a3"))
    _verdict("e2e4", drop=9.2, fen=START)
    puzzle_rating.update_state(lambda state: state["practiced"].update(
        {"g1:white:5": {"history": [{"at": "2026-12-09T10:00", "ok": False}]}}))
    if place == "mcp":
        assert mcp_server.next_puzzle(source="your_games")["id"] == "g1:white:5"
        answer = mcp_server.solve_puzzle("e4")
        assert answer["outcome"] == "solved_first_try"
    else:
        card = (client.get("/api/puzzle/next") if place == "tactics" else _next_in(client)).json()
        assert (card["source"], card["id"]) == ("your_games", "g1:white:5")
        answer = _move(client, card["id"], "e2e4").json()
    assert answer["correct"] and answer["is_complete"]
    assert _practiced("g1:white:5")[-1]["ok"] is True


def test_a_card_that_knows_no_better_move_leaves_every_move_to_the_check(board, monkeypatch):
    client, calls = board
    _history(monkeypatch, _record("g1", [{**_mistake(1, "a2a3"), "best_uci": None, "best_san": None}]))
    card_id = _next(client).json()["id"]
    assert [_move(client, card_id, uci).json()["correct"] for uci in ("h2h3", "e2e4")] == [False, True]
    assert calls == ["h2h3", "e2e4"]


# --- the reply that punishes a wrong try ---------------------------------------------------------

AFTER_F3 = "rnbqkbnr/pppp1ppp/8/4p3/8/5P2/PPPPP1PP/RNBQKBNR w KQkq - 0 2"
# After 1.a3 both rooks mate, on b1 and on c1.
BACK_RANK = "1rr3k1/5ppp/8/8/8/8/P4PPP/6K1 w - - 0 1"
PUNISH = "You are the opponent now: punish it."
TAKEN = {"correct": False, "is_complete": False, "can_retry": True, "source": "your_games", "win_swing": 40.0,
         "refutation_san": ["exd4"], "refutation_uci": ["e5d4"], "repeat": None}


def _verdict(uci="d2d4", reply="e5d4", san="exd4", drop=40.0, fen=AFTER_F3):
    # What the engine said about a move before: the win% it drops and their best reply.
    state = puzzle_rating.load_state()
    pm.remember_verdict(state, {"fen": fen, "accept_swing": 5.0}, uci, {
        "win_swing": drop, "better_move_san": "e4", "is_engine_best": False,
        "refutation_line_uci": [reply], "refutation_line_san": [san]})
    puzzle_rating.save_state(state)


def _serve(client, monkeypatch, fen=AFTER_F3, played="h2h4"):
    _history(monkeypatch, _record("g1", [_mistake(3, played, fen=fen)]))
    return _next(client).json()["id"]


def _move(client, card_id, uci, **fields):
    return client.post("/api/puzzle/move", json={"id": card_id, "uci": uci, **fields})


def _refuses(client, card_id, uci="e5d4", error="This card is not waiting for a reply."):
    state = puzzle_rating.load_state()
    answer = _move(client, card_id, uci, reply=True)
    assert (answer.status_code, answer.json()) == (400, {"error": error})
    assert puzzle_rating.load_state() == state


@pytest.mark.parametrize(("uci", "reply", "san", "drop", "asked"), [
    pytest.param("d2d4", "e5d4", "exd4", 40.0, True, id="capture"),
    pytest.param("a2a3", "d8h4", "Qh4+", 40.0, True, id="check"),
    pytest.param("g2g4", "d8h4", "Qh4#", 40.0, True, id="mate"),
    pytest.param("a2a3", "b8c6", "Nc6", 40.0, False, id="quiet"),
    pytest.param("d2d4", "e5d4", "exd4", 10.0, True, id="ten"),
    pytest.param("d2d4", "e5d4", "exd4", 9.9, False, id="below-ten"),
])
def test_a_try_that_costs_ten_asks_for_their_reply_if_it_takes_or_checks(
        board, monkeypatch, uci, reply, san, drop, asked):
    client, calls = board
    _verdict(uci, reply, san, drop)
    card_id = _serve(client, monkeypatch)
    after = chess.Board(AFTER_F3)
    after.push_uci(uci)
    step = {"phase": "prove", "fen": after.fen(), "legal_moves": [move.uci() for move in after.legal_moves],
            "prompt": PUNISH}
    before = {**TAKEN, "win_swing": drop, "refutation_san": [san], "refutation_uci": [reply]}
    assert _move(client, card_id, uci).json() == (before | step if asked else before)
    assert _move(client, card_id, reply, reply=True).status_code == (200 if asked else 400)
    assert calls == []


@pytest.mark.parametrize(("how", "asked"), [
    ("first-try", True), ("after-a-hint", True), ("second-try", False), ("no-stored-reply", False),
    ("after-the-solution", False),
])
def test_only_the_first_wrong_try_on_an_own_card_asks_for_their_reply(board, monkeypatch, how, asked):
    client, _ = board
    _verdict()
    _verdict("a2a3", "b8c6", "Nc6")
    card_id = _serve(client, monkeypatch)
    if how == "after-a-hint":
        assert client.post("/api/puzzle/hint", json={"id": card_id}).status_code == 200
    elif how == "second-try":
        assert _move(client, card_id, "a2a3").json()["refutation_uci"] == ["b8c6"]
    elif how == "no-stored-reply":
        state = puzzle_rating.load_state()
        state["accepts"][pm.position_key(AFTER_F3)]["moves"]["d2d4"]["refutation_uci"] = []
        puzzle_rating.save_state(state)
    elif how == "after-the-solution":
        client.post("/api/puzzle/giveup", json={"id": card_id})
    answer = _move(client, card_id, "d2d4").json()
    assert answer["correct"] is False and ("phase" in answer) is asked
    assert _move(client, card_id, "e5d4", reply=True).status_code == (200 if asked else 400)
    assert ("found" in _practiced(card_id)[0]) is asked


@pytest.mark.parametrize("engine", ["free", "missing", "analysis"])
def test_a_wrong_try_asks_for_their_reply_only_while_the_engine_is_free(board, monkeypatch, engine):
    client, _ = board
    _verdict()
    card_id = _serve(client, monkeypatch)
    set_engine(monkeypatch, engine)
    answer = _move(client, card_id, "d2d4")
    assert answer.status_code == 200 and answer.json().items() >= TAKEN.items()
    assert ("phase" in answer.json()) is (engine == "free")
    assert _move(client, card_id, "e5d4", reply=True).status_code == (200 if engine == "free" else 400)


@pytest.mark.parametrize(("played", "tried", "repeat"), [
    ("h2h4", "a2a3", None),
    ("d2d4", "a2a3", IN_THE_GAME),
    ("h2h4", "d2d4", "You tried this on 9 Dec too."),
], ids=["new", "the-move-of-the-game", "tried-before"])
def test_the_step_says_when_the_move_was_played_before_next_to_its_prompt(board, monkeypatch, played, tried, repeat):
    client, _ = board
    _verdict()
    state = puzzle_rating.load_state()
    state["practiced"]["g1:white:3"] = {"history": [{"at": "2026-12-09T10:00:00", "ok": False, "played": tried}]}
    puzzle_rating.save_state(state)
    answer = _move(client, _serve(client, monkeypatch, played=played), "d2d4").json()
    assert (answer["repeat"], answer["prompt"]) == (repeat, PUNISH)


@pytest.mark.parametrize(("uci", "drop", "found"), [
    pytest.param("b8b1", None, True, id="the-stored-reply"),
    pytest.param("c8c1", None, True, id="another-mate"),
    pytest.param("b8b2", 4.9, True, id="the-engine-accepts-it"),
    pytest.param("b8a8", 5.0, False, id="not-found"),
])
def test_a_reply_is_judged_once_and_stored_on_the_attempt_of_the_wrong_try(board, monkeypatch, uci, drop, found):
    client, _ = board
    _verdict("a2a3", "b8b1", "Rb1#", fen=BACK_RANK)
    key = "g1:white:3"
    earlier = [
        {"id": "right", "at": "2026-12-01T10:00:00", "ok": True, "played": "h2h3", "secs": 5.0},
        {"id": "wrong", "at": "2026-12-07T10:00:00", "ok": False, "played": "f2f4", "secs": 6.0},
    ]
    state = puzzle_rating.load_state()
    state["practiced"][key] = {"history": earlier}
    puzzle_rating.save_state(state)
    assert _serve(client, monkeypatch, BACK_RANK) == key
    clock = Mock()
    monkeypatch.setattr(puzzle_flow, "time", clock)
    clock.time.return_value = puzzle_session.get_current().started_at + 4.26
    fen = _move(client, key, "a2a3").json()["fen"]
    at = pm._now().isoformat(timespec="seconds")
    filed = {"id": f"{key}@{at}", "at": at, "ok": False, "played": "a2a3", "secs": 4.3}
    assert _practiced(key) == [*earlier, filed]

    state = puzzle_rating.load_state()
    later = {**filed, "id": "later", "at": "2026-12-10T10:01:00"}
    state["practiced"][key]["history"].append(later)
    puzzle_rating.save_state(state)
    day = _deck_day(client)
    engine = Mock(return_value={"move": {"win_swing": drop}})
    monkeypatch.setattr(puzzle_flow.lines, "engine_line", engine)
    clock.time.return_value += 2.64
    answer = _move(client, key, uci, reply=True)
    assert answer.status_code == 200 and answer.json() == ({"found": True, "headline": "Found it."} if found else {
        "found": False, "headline": "Their reply was Rb1#.", "expected_uci": "b8b1", "expected_san": "Rb1#"})
    assert engine.call_args_list == ([] if drop is None else [call(fen, move=uci)])
    assert _practiced(key) == [*earlier, {**filed, "found": found, "proof_uci": uci, "proof_secs": 2.6}, later]
    assert _deck_day(client) == day
    _refuses(client, key, "b8b1")


@pytest.mark.parametrize(("engine", "error"), [
    ("missing", None), ("analysis", None),
    ("free", OSError), ("free", RuntimeError), ("free", chess.engine.EngineError),
])
def test_a_reply_that_the_engine_cannot_judge_is_not_found(board, monkeypatch, engine, error):
    client, _ = board
    _verdict()
    card_id = _serve(client, monkeypatch)
    assert _move(client, card_id, "d2d4").json()["phase"] == "prove"
    check = Mock(side_effect=error)
    monkeypatch.setattr(puzzle_flow.lines, "engine_line", check)
    set_engine(monkeypatch, engine)
    answer = _move(client, card_id, "d7d5", reply=True)
    assert answer.status_code == 200 and answer.json() == {
        "found": False, "headline": "Their reply was exd4.", "expected_uci": "e5d4", "expected_san": "exd4"}
    assert _practiced(card_id)[0]["found"] is False and check.call_count == int(engine == "free")


@pytest.mark.parametrize("reply", ["e5d4", "d7d5", None], ids=["found", "not-found", "show-it"])
def test_after_the_step_the_tries_go_on_as_before(board, monkeypatch, reply):
    client, _ = board
    _verdict()
    card_id = _serve(client, monkeypatch)
    assert _move(client, card_id, "d2d4").json()["phase"] == "prove"
    if reply:
        assert _move(client, card_id, reply, reply=True).json()["found"] is (reply == "e5d4")
    stored = _practiced(card_id)
    assert _move(client, card_id, "d2d4").json() == TAKEN
    assert _move(client, card_id, "e2e4").json() == {
        "correct": True, "is_complete": True, "source": "your_games", "win_swing": 0.0, "better_move_san": "e4",
        "is_engine_best": True, "turned": None, "story": ["Your pawn goes to e4."], "lesson": None}
    assert _practiced(card_id) == stored and len(stored) == 1 and stored[0]["ok"] is False
    # A missed card comes back tomorrow, so the step comes at most once a day.
    assert _next(client).json()["empty"] == "Nothing is due today. The next card comes back on 2026-12-11."


@pytest.mark.parametrize(("how", "correct"), [("solve", True), ("another-try", False), ("tool", True), ("solution", None)])
def test_a_move_that_is_no_reply_closes_the_step_and_is_judged_as_before(board, monkeypatch, how, correct):
    client, _ = board
    monkeypatch.setattr(mcp_server, "_has_engine", lambda: True)
    _verdict()
    _verdict("g2g4", "d8h4", "Qh4#")
    card_id = _serve(client, monkeypatch)
    assert _move(client, card_id, "d2d4").json()["phase"] == "prove"
    stored = _practiced(card_id)
    # The page was loaded again: the card stands at its own position.
    assert client.get("/api/puzzle/current").json()["fen"] == AFTER_F3
    if how == "solution":
        shown = client.post("/api/puzzle/giveup", json={"id": card_id}).json()
        assert shown == {
            "solution_uci": ["e2e4"], "solution_san": ["e4"], "turned": None, "story": ["Your pawn goes to e4."], "lesson": None}
    else:
        answer = mcp_server.solve_puzzle("e4") if how == "tool" else _move(client, card_id, "e2e4" if correct else "g2g4").json()
        assert answer["correct"] is correct and "phase" not in answer
    _refuses(client, card_id)
    assert _practiced(card_id) == stored


def test_a_reply_without_an_open_step_is_refused_and_stores_nothing(board, monkeypatch):
    client, _ = board
    _verdict()
    card_id = _serve(client, monkeypatch)
    _refuses(client, card_id)
    assert _move(client, card_id, "d2d4").json()["phase"] == "prove"
    for illegal in ("d4e5", "0000", "bad"):
        _refuses(client, card_id, illegal, "Illegal or unparseable move.")
    assert _move(client, card_id, "e5d4", reply=True).json()["found"] is True
    _refuses(client, card_id)


def test_the_tool_answers_the_same_wrong_try_as_before_and_opens_no_step(board, monkeypatch):
    client, _ = board
    monkeypatch.setattr(mcp_server, "_has_engine", lambda: True)
    _verdict()
    card_id = _serve(client, monkeypatch)
    assert mcp_server.solve_puzzle("d4") == TAKEN
    _refuses(client, card_id)


# --- one opening branch --------------------------------------------------------------------------

BRANCH = ["e2e4", "e7e5", "g1f3", "d7d6"]
INSIDE = "1. e4 e5 2. Nf3 d6 3. d4"
OUTSIDE = "1. e4 e5 2. Nf3 Nc6 3. d4"


def _opened(game_id, line, uci, *, ply=5, side="white", speed="rapid", date="2026.11.20", drop=30.0, fen=START):
    # A made-up game that opens with `line`; `uci` tells its one mistake apart from the other games'.
    record = _record(game_id, [{**_mistake(ply, uci, fen, drop), "color": side}], date)
    return {**record, "reviewed_side": side, "speed": speed, "pgn": line and f"{line} *"}


def _next_in(client, moves=BRANCH, side="white"):
    return client.get("/api/puzzle/next", params={"source": "your_games", "side": side, "moves": ",".join(moves)})


def _drain(client, moves=BRANCH, side="white"):
    # Every card the branch serves until it says it has none left; an answered card must not come back.
    served = []
    while "id" in (card := _next_in(client, moves, side).json()):
        assert card["id"] not in served
        served.append(card["id"])
        assert client.post("/api/puzzle/giveup", json={"id": card["id"]}).status_code == 200
    return served, card


def test_a_branch_serves_only_the_cards_of_its_games(board, monkeypatch):
    client, _ = board
    # The colour of the branch that serves the card (None: neither colour's), then its game.
    table = [
        ("white", _opened("same_side", INSIDE, "a2a3")),
        ("black", _opened("other_side", INSIDE, "b2b3", side="black", ply=6)),
        # The opening is the first 12 moves of both colours: plies 23 and 24 are the two 12th moves.
        ("white", _opened("ply_23", INSIDE, "c2c3", ply=23)),
        ("black", _opened("ply_24", INSIDE, "d2d3", side="black", ply=24)),
        (None, _opened("ply_25", INSIDE, "e2e3", ply=25)),
        (None, _opened("ply_0", INSIDE, "f2f3", ply=0)),
        (None, _opened("no_ply", INSIDE, "g2g3", ply=None)),
        (None, _opened("other_branch", OUTSIDE, "h2h3")),
        (None, _opened("transposed", "1. Nf3 d6 2. e4 e5 3. d4", "a2a4")),
        (None, _opened("too_short", "1. e4 e5 2. Nf3", "b2b4")),
        (None, _opened("blitz", INSIDE, "c2c4", speed="blitz")),
        (None, _opened("unknown_speed", INSIDE, "d2d4", speed=None)),
        (None, _opened("no_pgn", None, "f2f4")),
        (None, _opened("empty_pgn", "", "g2g4")),
        # The same mistake in two games is one card, filed under the newest game: its opening counts.
        ("white", _opened("copy_new_inside", INSIDE, "h2h4", date="2026.11.25")),
        (None, _opened("copy_old_outside", OUTSIDE, "h2h4", date="2026.11.01")),
        (None, _opened("copy_new_outside", OUTSIDE, "g1h3", date="2026.11.25")),
        (None, _opened("copy_old_inside", INSIDE, "g1h3", date="2026.11.01")),
    ]
    _history(monkeypatch, *(record for _, record in table))
    for side in ("white", "black"):
        served, empty = _drain(client, side=side)
        assert sorted(served) == sorted(
            pm.practice_key(record["game_id"], side, record["mistakes"][0]["ply"])
            for branch, record in table if branch == side
        )
        assert empty == {"empty": "No positions left in this branch today.",
                         "deck": pm.deck_status(puzzle_rating.load_state())}


def test_a_branch_serves_the_oldest_due_card_first_and_new_cards_in_the_decks_order(board, monkeypatch):
    client, _ = board
    dates = {"c": "2026.11.22", "a": "2026.11.20", "z": "2026.11.24", "k": "2026.11.23", "m": "2026.11.21",
             "later": "2026.11.26", "retired": "2026.11.25"}
    _history(monkeypatch, *(_opened(game, INSIDE, f"{file}2{file}3", date=date)
                            for file, (game, date) in zip("abcdefg", dates.items())))
    state = puzzle_rating.load_state()
    state["practiced"] = {f"{game}:white:5": {"history": [{"at": f"{day}T10:00", "ok": ok} for day in days]}
                          for game, ok, days in (
        ("k", False, ["2026-12-09"]), ("a", False, ["2026-12-09"]), ("m", False, ["2026-12-07"]),
        ("later", True, ["2026-12-09"]), ("retired", True, ["2026-11-20", "2026-11-23", "2026-11-30"]))}
    puzzle_rating.save_state(state)
    # The deck lists the newest game first: neither the due dates, the names nor the history's order.
    assert [key.split(":")[0] for key in pm.build_deck(state)["cards"]] == ["later", "retired", "z", "k", "c", "m", "a"]
    # m was due on the 8th, k and a are due today, z and c are new. Skip walks through them.
    assert [_next_in(client).json()["id"].split(":")[0] for _ in range(5)] == ["m", "k", "a", "z", "c"]
    assert sorted(_drain(client)[0]) == [f"{game}:white:5" for game in "ackmz"]


def test_a_branch_follows_the_decks_order_of_the_moment(board, monkeypatch):
    # The deck puts the big blunder first while both games are of the last week, and the newer game first
    # later. The moves of the games are read once, in the order the deck had then.
    _history(monkeypatch, _opened("big", INSIDE, "a2a3", date="2026.11.20", drop=50.0),
             _opened("small", INSIDE, "b2b3", date="2026.11.25", drop=11.0))
    for today, first in (("2026-11-26", "big"), ("2026-12-10", "small")):
        assert pm.next_mistake_puzzle({}, today=today, branch=("white", BRANCH))["id"] == f"{first}:white:5"


def test_the_first_branch_card_stores_the_same_day_queue_as_the_first_normal_card(board, monkeypatch):
    client, _ = board
    day = "2026-12-10"
    _history(monkeypatch, _opened("due_in", INSIDE, "a2a3"), _opened("new_in", INSIDE, "b2b3"),
             _opened("due_out", OUTSIDE, "c2c3"), _opened("new_out", OUTSIDE, "d2d3"), _opened("new_too", OUTSIDE, "e2e3"))
    state = puzzle_rating.load_state()
    state["practiced"] = {f"{game}:white:5": {"history": [{"at": f"{at}T10:00", "ok": False}]}
                          for game, at in (("due_in", "2026-12-06"), ("due_out", "2026-12-08"))}
    puzzle_rating.save_state(state)
    normal = _next(client).json()
    queue = puzzle_rating.load_state()[pm.QUEUE]
    assert queue == {day: {"due": 2, "new": 3}} and normal["deck"] == queue[day]
    # The same state again, as it was before the first card. The same card comes with the same fields.
    puzzle_rating.save_state(state)
    assert _next_in(client).json() == normal
    assert puzzle_rating.load_state()[pm.QUEUE] == queue
    assert _drain(client)[0] == ["new_in:white:5", "due_in:white:5"]
    after = puzzle_rating.load_state()
    assert after[pm.QUEUE] == queue
    assert pm.deck_attempts(after)["queue"][day] == queue[day]
    assert _deck_day(client) == {"done": 2, "goal": 5, "clean": 0, "text": "Today 2/5 · right first try 0/2"}


def test_a_branch_without_cards_still_stores_the_day_queue(board, monkeypatch):
    client, _ = board
    _history(monkeypatch, _opened("g1", OUTSIDE, "a2a3"))
    empty = _next_in(client).json()
    assert empty == {"empty": "No positions left in this branch today.",
                     "deck": {"due": 0, "new": 1, "cards": 1, "retired": 0, "next_due": None}}
    assert puzzle_rating.load_state()[pm.QUEUE] == {"2026-12-10": {"due": 0, "new": 1}}


def test_a_branch_still_serves_after_the_days_30_cards(board, monkeypatch):
    client, _ = board
    branch = _opened("due", INSIDE, "a2a3"), _opened("new", INSIDE, "b2b3")
    state, reviews, _ = _deck_with_reviews(monkeypatch, 30, 0, *branch)
    state["practiced"]["due:white:5"] = {"history": [{"at": "2026-12-09T10:00", "ok": False}]}
    for key in reviews:
        pm.record_practice_result(state, key, solved=True)
    puzzle_rating.save_state(state)
    assert _next(client).json()["empty"].startswith("Nothing is due today.")
    card = _next_in(client).json()
    assert (card["id"], card["deck"]) == ("due:white:5", {"due": 0, "new": 0})
    assert _drain(client)[0] == ["new:white:5", "due:white:5"]
    assert _next(client).json()["empty"].startswith("Nothing is due today.")


def test_an_answered_branch_card_counts_for_the_day_and_a_skipped_one_stays_in_the_branch(board, monkeypatch):
    client, _ = board
    cards = [f"g{i}:white:5" for i in range(1, 4)]
    _history(monkeypatch, *(_opened(key.split(":")[0], INSIDE, f"{file}2{file}3") for key, file in zip(cards, "abc")),
             _opened("out", OUTSIDE, "d2d3"))

    def counts():
        found = pm.branch_counts(puzzle_rating.load_state())
        return found[("white", *BRANCH)], found[("white", *BRANCH[:3])], _deck_day(client)["done"]

    assert counts() == (3, 4, 0)
    skipped = _next_in(client).json()["id"]
    card = _next_in(client).json()["id"]
    assert card != skipped and {card, skipped} < set(cards)
    assert counts() == (3, 4, 0)
    assert client.post("/api/puzzle/giveup", json={"id": card}).status_code == 200
    assert counts() == (2, 3, 1)
    assert sorted(_drain(client)[0]) == sorted(set(cards) - {card})
    assert counts() == (0, 1, 3)


def test_branch_counts_has_a_count_for_every_beginning_of_every_line(board, monkeypatch):
    long = "1. e4 e5 2. Nf3 d6 3. d4 exd4 4. Nxd4 Nf6 5. Nc3 Be7"
    _history(monkeypatch, _opened("g1", long, "a2a3"), _opened("g2", INSIDE, "b2b3"),
             _opened("g3", "1. e4 c5", "c2c3", side="black", ply=6), _opened("g4", None, "d2d3"),
             _opened("g5", INSIDE, "e2e3", speed="blitz"), _opened("g6", INSIDE, "f2f3", ply=25))
    moves = [*BRANCH, "d2d4", "e5d4", "f3d4", "g8f6"]
    assert pm.branch_counts({}) == {
        **{("white", *moves[:plies]): 2 if plies <= 5 else 1 for plies in range(1, 9)},
        ("black", "e2e4"): 1, ("black", "e2e4", "c7c5"): 1,
    }


@pytest.mark.parametrize("params", [{}, {"side": "white"}, {"side": "white", "moves": ""}])
def test_without_moves_the_deck_serves_the_cards_it_always_did(board, monkeypatch, params):
    # What the deck served before branches: the due cards, then the new ones.
    client, _ = board
    _history(monkeypatch, _opened("g1", INSIDE, "a2a3", date="2026.11.01"),
             _opened("g2", OUTSIDE, "b2b3", date="2026.11.02"), _opened("g3", INSIDE, "c2c3", speed="blitz", date="2026.11.03"),
             _opened("g4", None, "d2d3", ply=31, date="2026.11.04"), _opened("g5", INSIDE, "e2e3", side="black", ply=6))
    state = puzzle_rating.load_state()
    state["practiced"] = {key: {"history": [{"at": f"{at}T10:00", "ok": False}]}
                          for key, at in (("g1:white:5", "2026-12-08"), ("g3:white:5", "2026-12-06"))}
    puzzle_rating.save_state(state)
    served = []
    while "id" in (card := client.get("/api/puzzle/next", params={"source": "your_games", **params}).json()):
        served.append((card["id"], card["deck"]["due"], card["deck"]["new"]))
        assert client.post("/api/puzzle/giveup", json={"id": card["id"]}).status_code == 200
    assert served == [
        ("g3:white:5", 2, 3), ("g1:white:5", 1, 3), ("g5:black:6", 0, 3), ("g4:white:31", 0, 2), ("g2:white:5", 0, 1),
    ]
    assert card["empty"] == "Nothing is due today. The next card comes back on 2026-12-11."


# --- the next card on the Today page --------------------------------------------------------------

AFTER_NF3 = "rnbqkbnr/pp1ppppp/8/2p5/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 1 2"


def _three_cards(monkeypatch):
    # In the order they are served. The moves of the third game are not stored, so its last move is unknown.
    _history(monkeypatch,
             _opened("white", "1. f3 e5 2. h4", "h2h4", ply=3, fen=AFTER_F3, date="2026.11.22"),
             _opened("black", "1. e4 c5 2. Nf3 a6", "a7a6", ply=4, side="black", fen=AFTER_NF3, date="2026.11.21"),
             _opened("no_moves", None, "a2a3", date="2026.11.20"))


def test_preview_is_the_next_card(board, monkeypatch, tmp_path):
    client, _ = board
    _three_cards(monkeypatch)
    puzzle_rating.load_state()
    served = []
    for _ in range(3):
        card = assert_preview_is_the_next_card(client, "your_games", tmp_path / "puzzles" / "state.json")
        served.append((card["id"], card["setup_move"]))
        assert client.post("/api/puzzle/giveup", json={"id": card["id"]}).status_code == 200
    assert served == [("white:white:3", "e7e5"), ("black:black:4", "g1f3"), ("no_moves:white:5", None)]
    assert preview(client, "your_games") == {"empty": True}


def test_preview_of_an_open_own_game_card_is_that_card(board, monkeypatch, tmp_path):
    client, _ = board
    _verdict("a2a3", "b8c6", "Nc6")
    _three_cards(monkeypatch)
    card = _next(client).json()
    here = {"fen": AFTER_F3, "last_move": "e7e5", "side_to_move": "white"}
    assert preview(client, "your_games") == here
    assert _move(client, card["id"], "a2a3").json()["can_retry"]
    assert preview(client, "your_games") == here
    assert _move(client, card["id"], "e2e4").json()["is_complete"]
    following = assert_preview_is_the_next_card(client, "your_games", tmp_path / "puzzles" / "state.json")
    assert following["id"] == "black:black:4"


@pytest.mark.parametrize(("line", "start", "last_move"), [
    pytest.param(
        "1. f3 e5 2. h4", "rnbqkbnr/pppppppp/8/8/8/5P2/PPPPP1PP/RNBQKBNR b KQkq - 0 1", ("e7e5", "e5"), id="known"),
    pytest.param(None, AFTER_F3, (None, None), id="unknown"),
])
def test_a_resumed_own_game_card_has_the_last_move(board, monkeypatch, line, start, last_move):
    client, _ = board
    _history(monkeypatch, _opened("g1", line, "h2h4", ply=3, fen=AFTER_F3))
    served, resumed = _next(client).json(), client.get("/api/puzzle/current").json()
    assert served["fen"] == start
    assert resumed["fen"] == served["solve_fen"] == AFTER_F3
    for card in (served, resumed):
        assert (card["setup_move"], card["setup_san"]) == last_move


@pytest.mark.parametrize("missing", ["prev_fen", "setup_uci"])
def test_the_last_move_is_known_only_together_with_the_position_before_it(missing):
    puzzle = {"prev_fen": START, "setup_uci": "e2e4", "setup_san": "e4"}
    assert rp._setup(puzzle) == {"setup_move": "e2e4", "setup_san": "e4"}
    del puzzle[missing]
    assert rp._setup(puzzle) == {"setup_move": None, "setup_san": None}


def _tries(*marks):
    # "10-" is a miss on 10 December and "11+" a right answer on the 11th.
    return [{"at": f"2026-12-{mark[:2]}T12:00:00", "ok": mark[2] == "+"} for mark in marks]


@pytest.mark.parametrize(("marks", "listed"), [
    pytest.param([], [], id="never-tried"),
    pytest.param(["10+"], [], id="never-missed"),
    pytest.param(["10-"], range(11, 31), id="missed-is-listed-from-the-next-day"),
    pytest.param(["10-", "11+"], [11, *range(14, 31)], id="right-once-waits-three-days"),
    pytest.param(["10-", "11+", "14+"], [11, 14], id="right-twice-in-a-row-is-done"),
    pytest.param(["10+", "13-", "14+"], [14, *range(17, 31)], id="one-right-answer-after-the-miss-is-not-enough"),
    pytest.param(["10-", "11+", "11+"], [11, *range(14, 31)], id="right-twice-on-one-day-counts-once"),
    pytest.param(["10-", "11+", "14-", "15+"], [11, 14, 15, *range(18, 31)], id="a-second-miss-starts-again"),
])
def test_a_missed_card_is_due_until_two_right_answers_in_a_row(marks, listed):
    histories = {"card": _tries(*marks)}
    assert [day for day in range(10, 31) if pm.missed_due(["card"], histories, f"2026-12-{day}")] == [*listed]


def test_missed_due_starts_with_the_oldest_due_date_and_ignores_todays_answers():
    ids = ["late", "b", "a", "old", "unseen"]
    histories = {key: _tries(mark) for key, mark in
                 {"a": "10-", "b": "10-", "late": "11-", "old": "09-", "not-in-ids": "09-"}.items()}
    due = ["old", "b", "a", "late"]
    assert pm.missed_due(ids, histories, "2026-12-12") == due
    for key, mark in {"old": "12+", "b": "12-", "late": "12+", "unseen": "12-"}.items():
        histories.setdefault(key, []).extend(_tries(mark))
        assert pm.missed_due(ids, histories, "2026-12-12") == due
    assert pm.missed_due(ids, histories, "2026-12-13") == ["a", "b", "unseen"]


@pytest.mark.parametrize(("due", "taken"), [
    ("n1 t1 t2", "n1 t1 t2"),
    ("t1 n1 t2 n2 t3 n3 t4 n4", "t1 n1 t2 n2 t3 n3"),
    ("t1 t2 t3 t4 t5", "t1 t2 t3 t4"),
    ("t1 t2 t3 t4 t5 n1 n2 n3", "t1 t2 t3 t4 n1 n2"),
], ids=["few", "six-in-all", "four-of-one-kind", "the-other-kind-fills-up"])
def test_a_day_takes_six_returning_cards_and_four_of_one_kind(due, taken):
    kinds = {key: key[0] for key in due.split()}
    found = pm.missed_today(due.split(), kinds)
    assert list(found.items()) == [(key, key[0]) for key in taken.split()]


@pytest.mark.parametrize(("turn", "unseen", "answered", "order"), [
    pytest.param("abc", "a1 a2 b1 b2 c1 c2", {}, "a1 b1 c1 a2 b2 c2", id="nothing-answered-yet"),
    pytest.param("abc", "a1 b1 c1", {"a0": ["09T12:00:00"]}, "b1 c1 a1", id="after-an-a"),
    pytest.param("abc", "a1 b1 c1", {"b0": ["09T12:00:00"]}, "c1 a1 b1", id="after-a-b"),
    pytest.param("abc", "a1 b1 c1", {"c0": ["09T12:00:00"]}, "a1 b1 c1", id="after-a-c"),
    # b0 is the last by time, not in the ids: 02:00 in London is 11:00 in Seoul. c0 has the time of a legacy
    # entry, without an offset.
    pytest.param("abc", "a1 b1 c1", {"b0": ["09T02:00:00+00:00"], "a0": ["09T10:00:00+09:00"], "c0": ["07T03:00:00"]},
                 "c1 a1 b1", id="the-last-by-time"),
    # a0 was answered before b0. That it came back later and was answered again changes nothing.
    pytest.param("abc", "a1 b1 c1", {"a0": ["09T12:00:00", "05T12:00:00"], "b0": ["06T12:00:00"]},
                 "c1 a1 b1", id="only-the-first-attempt"),
    pytest.param("abc", "c1 b1 b2", {}, "b1 c1 b2", id="an-empty-list-at-the-start"),
    pytest.param("abc", "a1 a2 c1", {"a0": ["09T12:00:00"]}, "c1 a1 a2", id="an-empty-list-in-the-middle"),
    # There was no b at the time, so c0 came right after a0.
    pytest.param("abc", "a1 b1 c1", {"a0": ["08T12:00:00"], "c0": ["09T12:00:00"]}, "a1 b1 c1",
                 id="an-empty-list-back-then"),
    pytest.param("abb", "a1 a2 b1 b2 b3 b4", {}, "a1 b1 b2 a2 b3 b4", id="twice-in-a-turn"),
    pytest.param("abb", "a1 b1 b2 b3", {"a0": ["05T12:00:00"]}, "b1 b2 a1 b3", id="twice-in-a-turn-after-a"),
    pytest.param("abb", "a1 b1 b2 b3", {"b8": ["06T12:00:00"], "a0": ["05T12:00:00"]},
                 "b1 a1 b2 b3", id="twice-in-a-turn-after-a-b"),
    pytest.param("abb", "a1 b1 b2 b3", {"b8": ["06T12:00:00"], "b9": ["07T12:00:00"], "a0": ["05T12:00:00"]},
                 "a1 b1 b2 b3", id="twice-in-a-turn-after-a-b-b"),
    pytest.param("abc", "", {"a0": ["05T12:00:00"], "b0": ["06T12:00:00"]}, "", id="all-answered"),
])
def test_unseen_cards_take_turns_from_the_last_one_answered(turn, unseen, answered, order):
    ids = [*answered, *unseen.split()]
    histories = {key: [{"at": f"2026-12-{at}", "ok": True} for at in times] for key, times in answered.items()}
    assert list(pm.in_turn(ids, {key: key[0] for key in ids}, tuple(turn), histories)) == order.split()


SIX = {"t1": "t", "n1": "n", "t2": "t", "t3": "t", "n2": "n", "t4": "t"}


def _places(count=10, *, source="safety", sides=("t", "n"), missed=SIX, today="2026-12-10", histories=()):
    """What next_place says before each of `count` cards, when every card is answered."""
    histories = dict(histories)
    places = []
    for _ in range(count):
        kind, key = found = pm.next_place(source, sides, missed, histories, today)
        assert pm.next_place(source, sides, missed, histories, today) == found
        assert key is None or missed[key] == kind
        places.append(found)
        histories[key or f"new-{len(histories)}"] = [{"at": f"{today}T12:00:00", "ok": True}]
    return places


def _order(count=10, **options):
    return "".join(kind for kind, _ in _places(count, **options))


def test_the_order_of_the_kinds_is_drawn_from_the_day_and_the_drill_alone():
    order = "nntnnttntt"
    # Written out, because a restart must not change the day. Every next ten cards have a draw of their own.
    assert _order(30) == order + "ttntntnntn" + "nnnnnttttt"
    assert _order(missed={}) == _order(missed={"t1": "t", "n1": "n"}) == order
    assert _order(source="scan") != order
    assert _order(today="2026-12-11") != order


def test_returning_cards_come_once_within_the_first_ten_oldest_first():
    back = [key for _, key in _places() if key]
    assert [key for key in back if SIX[key] == "t"] == ["t1", "t2", "t3", "t4"]
    assert [key for key in back if SIX[key] == "n"] == ["n1", "n2"]
    today = _tries("10+")
    assert {key for _, key in _places(9, histories={"t1": today}) if key} <= SIX.keys() - {"t1"}
    # Ten other cards were answered before these six were known: the next ten are all new.
    assert not any(key for _, key in _places(histories={f"done-{n}": today for n in range(10)}))


def test_over_sixty_days_every_place_gets_each_kind_and_both_new_and_returning_cards():
    days = [_places(today=(date(2026, 12, 1) + timedelta(days=n)).isoformat()) for n in range(60)]
    assert all(Counter(kind for kind, _ in day) == {"t": 5, "n": 5} for day in days)
    for place in zip(*days):
        assert {kind for kind, _ in place} == {"t", "n"}
        assert {key is None for _, key in place} == {True, False}


@pytest.mark.parametrize(("source", "today", "sides", "back", "order"), [
    # What the code gave before a side could stand several times. A capital is a card that comes back.
    ("safety", "2026-12-10", "ab", "aaaabb", "bbabBAABAA" "aabababbab" "bbbbbaaaaa"),
    ("safety", "2026-12-11", "ba", "abab", "AbaabABbBa" "bbababbaaa" "baabbabaab"),
    ("scan", "2027-01-19", "ab", "bbbb", "BaBabaaBaB" "baabababab" "abbbbabaaa"),
    ("lines", "2026-10-15", "a", "aaaaaa", "aAAAAAAaaa" + "a" * 20),
    ("endgame", "2027-01-19", "a", "a", "aaaaaaaaAa" + "a" * 20),
])
def test_sides_that_stand_once_keep_the_places_they_had(source, today, sides, back, order):
    missed = {f"{kind}{n}": kind for n, kind in enumerate(back)}
    places = _places(30, source=source, sides=tuple(sides), missed=missed, today=today)
    assert "".join(kind.upper() if key else kind for kind, key in places) == order


def test_a_side_that_stands_several_times_has_that_many_shares_of_the_ten():
    options = {"sides": ("t", "t", "t", "n", "n"), "missed": {"t1": "t", "n1": "n", "t2": "t", "n2": "n", "t3": "t"}}
    days = [_places(20, today=(date(2026, 12, 1) + timedelta(days=n)).isoformat(), **options) for n in range(60)]
    for day in days:
        assert [Counter(kind for kind, _ in ten) for ten in (day[:10], day[10:])] == [{"t": 6, "n": 4}] * 2
        assert [key for kind, key in day if key and kind == "t"] == ["t1", "t2", "t3"]
        assert [key for kind, key in day if key and kind == "n"] == ["n1", "n2"]
        assert not any(key for _, key in day[10:])
    # A returning card can stand at every place, also at the last one of its side.
    for place in list(zip(*days))[:10]:
        assert {kind for kind, _ in place} == {"t", "n"}
        assert {key is None for _, key in place} == {True, False}


def play_fourteen_days(serve, sides, *, most_per_side=None):
    """Play ten cards a day, right or wrong from a fixed seed, and check what comes back and when.

    `serve(day, turn, ok)` serves the next card, answers it right or wrong and returns its id and kind."""
    rng = random.Random(14)
    kinds, missed, streak, due = {}, set(), Counter(), {}
    most, most_by_side = 0, Counter()
    for day in range(14):
        answers = {}
        for turn in range(10):
            ok = rng.random() < 0.6
            key, kind = serve(day, turn, ok)
            assert key not in answers
            answers[key], kinds[key] = ok, kind
        assert Counter(kinds[key] for key in answers) == dict.fromkeys(sides, 10 // len(sides))
        back = [key for key in answers if key in due]
        assert all(due[key] <= day for key in back)
        most = max(most, len(back))
        most_by_side |= Counter(kinds[key] for key in back)
        for key, ok in answers.items():
            if not ok:
                missed.add(key)
            streak[key] = streak[key] + 1 if ok else 0
            due[key] = day + (3 if ok else 1) if key in missed and streak[key] < 2 else math.inf
    if most_per_side is None:
        assert (most, max(most_by_side.values())) == (6 if len(sides) > 1 else 4, 4)
    else:
        assert most_by_side == most_per_side
