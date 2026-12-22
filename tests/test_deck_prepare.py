"""Prepare (deck): the engine pass that stores an accept set for each deck card, in its own job slot.
The engine is a fake `engine.analyse`; power and the analysis slot are faked: no Stockfish, no
network."""
from __future__ import annotations

import threading
import time
from datetime import datetime

import chess
import pytest
from fastapi.testclient import TestClient

from server import config
from server.core import engine
from server.core import power
from server.core import puzzle_mistakes as pm
from server.core import puzzle_rating
from server.web import app as app_module
from server.web import jobs
from server.web import routes_puzzles as rp
from test_deck_flow import _mistake, _record

START = chess.STARTING_FEN


def _lines(fen, multipv, cps):
    board = chess.Board(fen)
    moves = sorted(m.uci() for m in board.legal_moves)
    chosen = [engine.EngineLine(cp=cps[i] if i < len(cps) else -300, mate=None, pv_uci=[moves[i]])
              for i in range(min(multipv, len(moves)))]
    return engine.AnalysisResult(fen=fen, depth=18, lines=chosen)


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "PUZZLE_DOWNLOAD", False)
    monkeypatch.setattr(pm.history, "my_player_id", lambda *a, **k: "me")
    monkeypatch.setattr(pm.history, "identity_configured", lambda *a, **k: False)
    monkeypatch.setattr(pm, "_now", lambda: datetime(2026, 12, 10, 10, 0).astimezone())
    monkeypatch.setattr(rp, "_has_engine", lambda: True)
    monkeypatch.setattr(power, "on_battery", lambda: False)
    monkeypatch.setattr(jobs, "_PREPARE_POLL_SECONDS", 0.01)
    records = [_record("g1", [_mistake(1, "a2a3")]), _record("g2", [_mistake(1, "b2b3")], date="2026.11.21")]
    monkeypatch.setattr(pm.history, "load_records", lambda **k: list(records))
    asked = []

    def analyse(fen, *, depth=18, multipv=1, persist=False):
        asked.append((fen, multipv, persist))
        return _lines(fen, multipv, [50, 40, 30])

    monkeypatch.setattr(engine, "analyse", analyse)
    jobs.cancel_prepare()
    yield TestClient(app_module.create_app()), asked
    jobs.cancel_prepare()
    jobs._set(status="idle")
    jobs.session_mod.clear_session()


def _wait(condition, seconds=5.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return False


def test_prepare_card_stores_every_move_inside_the_threshold_and_marks_it_complete(prepared):
    state = puzzle_rating.load_state()
    card = pm.build_deck(state)["cards"]["g1:white:1"]
    pm.prepare_card(state, card)
    entry = state["accepts"][pm.position_key(START)]
    assert entry["complete"] is True
    assert sorted(entry["moves"]) == ["a2a3", "a2a4", "b1a3"]
    assert entry["moves"]["a2a3"]["is_engine_best"] is True
    assert pm.cached_verdict(state, card, "h2h3")["win_swing"] is None
    assert pm.needs_prepare(state, card) is False


def test_a_position_with_many_good_moves_is_searched_again_over_every_move(prepared, monkeypatch):
    asked = []
    monkeypatch.setattr(engine, "analyse", lambda fen, *, depth=18, multipv=1, persist=False:
                        asked.append(multipv) or _lines(fen, multipv, [50] * 40))
    state = puzzle_rating.load_state()
    card = pm.build_deck(state)["cards"]["g1:white:1"]
    pm.prepare_card(state, card)
    assert asked == [8, 20]
    assert len(state["accepts"][pm.position_key(START)]["moves"]) == 20


def test_prepare_persists_explicit_work_to_the_engine_cache(prepared):
    _, asked = prepared
    state = puzzle_rating.load_state()
    pm.prepare_card(state, pm.build_deck(state)["cards"]["g1:white:1"])
    assert all(persist for _, _, persist in asked)


def test_the_plan_counts_positions_that_need_a_check_and_estimates_the_time(prepared):
    client, _ = prepared
    body = client.get("/api/puzzle/prepare").json()
    assert body["pending"] == 1 and body["status"] == "idle" and body["power"] == "ac"
    assert body["estimate_seconds"] == 3


def test_prepare_runs_in_its_own_slot_and_leaves_the_analysis_slot_alone(prepared):
    client, asked = prepared
    before = jobs.status()
    assert client.post("/api/puzzle/prepare").json()["status"] in ("pending", "ready")
    assert _wait(lambda: jobs.prepare_status()["status"] == "ready")
    assert jobs.prepare_status()["done"] == jobs.prepare_status()["total"] == 1
    assert jobs.status() == before
    assert client.get("/api/analysis-status").json()["status"] == before["status"]
    body = client.get("/api/puzzle/prepare").json()
    assert body["pending"] == 0 and len(asked) == 1


def test_showing_a_game_does_not_replace_a_running_prepare(prepared, monkeypatch):
    client, _ = prepared
    gate = threading.Event()
    real = engine.analyse
    monkeypatch.setattr(engine, "analyse", lambda *a, **k: (gate.wait(5), real(*a, **k))[1])
    client.post("/api/puzzle/prepare")
    assert _wait(lambda: jobs.prepare_status()["status"] == "pending")
    jobs.show(object.__new__(jobs.session_mod.ReviewSession))
    assert jobs.prepare_status()["status"] == "pending"
    gate.set()
    assert _wait(lambda: jobs.prepare_status()["status"] == "ready")


def test_prepare_refuses_on_battery(prepared, monkeypatch):
    client, asked = prepared
    monkeypatch.setattr(power, "on_battery", lambda: True)
    res = client.post("/api/puzzle/prepare")
    assert res.status_code == 409 and res.json()["power"] == "battery"
    assert jobs.prepare_status()["status"] == "idle" and asked == []
    assert client.get("/api/puzzle/prepare").json()["power"] == "battery"


def test_prepare_runs_and_says_so_when_the_power_state_is_unknown(prepared, monkeypatch):
    client, _ = prepared
    monkeypatch.setattr(power, "on_battery", lambda: None)
    assert client.post("/api/puzzle/prepare").json()["power"] == "unknown"
    assert _wait(lambda: jobs.prepare_status()["status"] == "ready")


def test_prepare_stops_when_the_charger_is_pulled_mid_run(prepared, monkeypatch):
    client, asked = prepared
    monkeypatch.setattr(pm.history, "load_records", lambda **k: [
        _record("g1", [_mistake(1, "a2a3")]), _record("g2", [_mistake(1, "b2b3", fen="4k3/8/8/8/8/8/8/4K3 w - - 0 1")])
    ])
    monkeypatch.setattr(power, "on_battery", lambda: len(asked) >= 1)
    client.post("/api/puzzle/prepare")
    assert _wait(lambda: jobs.prepare_status()["status"] == "error")
    assert jobs.prepare_status()["error"] == "Stopped: the computer is on battery power."
    assert len(asked) == 1 and jobs.prepare_status()["done"] == 1


def test_prepare_refuses_to_start_during_an_analysis(prepared):
    client, asked = prepared
    jobs._set(status="pending")
    res = client.post("/api/puzzle/prepare")
    assert res.status_code == 409 and "analysed" in res.json()["error"]
    assert asked == []


def test_prepare_pauses_for_an_analysis_and_resumes_after_it(prepared, monkeypatch):
    client, asked = prepared
    jobs._set(status="pending")
    cards = pm.prepare_targets(puzzle_rating.load_state())
    jobs.start_prepare(cards)
    assert _wait(lambda: jobs.prepare_status()["paused"] is True)
    time.sleep(0.1)
    assert asked == [] and jobs.prepare_status()["status"] == "pending"
    jobs._set(status="ready")
    assert _wait(lambda: jobs.prepare_status()["status"] == "ready")
    assert len(asked) == 1 and jobs.prepare_status()["paused"] is False


def test_cancel_stops_before_the_next_position_and_a_rerun_resumes(prepared, monkeypatch):
    client, asked = prepared
    jobs._set(status="pending")
    jobs.start_prepare(pm.prepare_targets(puzzle_rating.load_state()))
    assert _wait(lambda: jobs.prepare_status()["paused"] is True)
    assert client.delete("/api/puzzle/prepare").json()["status"] == "idle"
    jobs._set(status="ready")
    time.sleep(0.1)
    assert asked == []
    client.post("/api/puzzle/prepare")
    assert _wait(lambda: jobs.prepare_status()["status"] == "ready")
    assert len(asked) == 1


def test_a_card_that_is_done_is_not_prepared(prepared):
    # Both cards have the same position, so one stands for both until each has two right answers in a row.
    state = puzzle_rating.load_state()
    twice_right = [{"at": f"2026-12-0{day}T10:00", "ok": True} for day in (2, 5)]
    state["practiced"]["g1:white:1"] = {"history": twice_right}
    assert [card["key"] for card in pm.prepare_targets(state)] == ["g2:white:1"]
    state["practiced"]["g2:white:1"] = {"history": twice_right}
    assert pm.prepare_targets(state) == []


def test_prepare_needs_the_engine(prepared, monkeypatch):
    client, asked = prepared
    monkeypatch.setattr(rp, "_has_engine", lambda: False)
    assert client.post("/api/puzzle/prepare").status_code == 409
    assert asked == []


def test_power_reads_the_platform_answer(monkeypatch):
    import subprocess
    import sys
    monkeypatch.setattr(sys, "platform", "darwin")

    def pmset(output):
        return lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=output)

    monkeypatch.setattr(subprocess, "run", pmset("Now drawing from 'Battery Power'\n"))
    assert power.on_battery() is True
    monkeypatch.setattr(subprocess, "run", pmset("Now drawing from 'AC Power'\n"))
    assert power.on_battery() is False
    monkeypatch.setattr(subprocess, "run", pmset("no batteries\n"))
    assert power.on_battery() is None
    monkeypatch.setattr(sys, "platform", "win32")
    assert power.on_battery() is None


def _save_an_attempt(key="other:white:1"):
    state = puzzle_rating.load_state()
    pm.record_practice_result(state, key, solved=True)
    state["mistake_recent"] = [key]
    puzzle_rating.save_state(state)


def test_an_attempt_saved_while_prepare_searches_is_kept(prepared, monkeypatch):
    client, _ = prepared
    real = engine.analyse

    def analyse(*a, **k):
        _save_an_attempt()
        return real(*a, **k)

    monkeypatch.setattr(engine, "analyse", analyse)
    client.post("/api/puzzle/prepare")
    assert _wait(lambda: jobs.prepare_status()["status"] == "ready")
    state = puzzle_rating.load_state()
    assert len(state["practiced"]["other:white:1"]["history"]) == 1
    assert state["mistake_recent"] == ["other:white:1"]
    assert state["accepts"][pm.position_key(START)]["complete"] is True


def test_a_cancelled_prepare_does_not_overwrite_a_saved_attempt(prepared, monkeypatch):
    client, _ = prepared
    gate = threading.Event()
    real = engine.analyse

    def analyse(*a, **k):
        gate.wait(5)
        return real(*a, **k)

    monkeypatch.setattr(engine, "analyse", analyse)
    client.post("/api/puzzle/prepare")
    assert _wait(lambda: jobs.prepare_status()["status"] == "pending")
    client.delete("/api/puzzle/prepare")
    _save_an_attempt()
    gate.set()
    time.sleep(0.2)
    assert "other:white:1" in puzzle_rating.load_state()["practiced"]


def test_the_stored_swing_is_not_rounded_so_cache_and_live_check_agree(prepared, monkeypatch):
    best, close = engine.EngineLine(cp=100, mate=None, pv_uci=["a2a3"]), None
    for cp in range(100, -200, -1):
        line = engine.EngineLine(cp=cp, mate=None, pv_uci=["b2b3"])
        if 4.95 <= best.win_percent - line.win_percent < 5.0:
            close = line
            break
    assert close is not None
    monkeypatch.setattr(engine, "analyse", lambda fen, *, depth=18, multipv=1, persist=False:
                        engine.AnalysisResult(fen=fen, depth=depth, lines=[best, close]))
    state = puzzle_rating.load_state()
    card = pm.build_deck(state)["cards"]["g1:white:1"]
    pm.prepare_card(state, card)
    verdict = pm.cached_verdict(state, card, "b2b3")
    assert verdict["win_swing"] == best.win_percent - close.win_percent
    assert pm.is_solved(card, verdict) is True


def test_a_card_whose_search_returns_no_lines_is_skipped_and_the_job_goes_on(prepared, monkeypatch):
    client, asked = prepared
    other = "4k3/8/8/8/8/8/8/4K3 w - - 0 1"
    monkeypatch.setattr(pm.history, "load_records", lambda **k: [
        _record("g1", [_mistake(1, "a2a3")]), _record("g2", [_mistake(1, "e1e2", fen=other)])])
    real = engine.analyse
    monkeypatch.setattr(engine, "analyse", lambda fen, **k:
                        engine.AnalysisResult(fen=fen, depth=18, lines=[]) if fen == START else real(fen, **k))
    client.post("/api/puzzle/prepare")
    assert _wait(lambda: jobs.prepare_status()["status"] == "ready")
    state = puzzle_rating.load_state()
    assert pm.position_key(START) not in state.get("accepts", {})
    assert state["accepts"][pm.position_key(other)]["complete"] is True
    assert jobs.prepare_status()["done"] == 2


def test_a_failing_power_check_ends_the_job_in_an_error_state(prepared, monkeypatch):
    client, asked = prepared

    def broken():
        if asked or jobs.prepare_status()["status"] == "pending":
            raise RuntimeError("pmset exploded")
        return False

    monkeypatch.setattr(power, "on_battery", broken)
    jobs.start_prepare(pm.prepare_targets(puzzle_rating.load_state()))
    assert _wait(lambda: jobs.prepare_status()["status"] == "error")
    assert "pmset exploded" in jobs.prepare_status()["error"]
