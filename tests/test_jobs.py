"""The one analyse -> cache -> record path (`jobs.analyze`, and `jobs.save` for its record half),
shared by the board's analysis job, the batch upload, the MCP `analyze_game` tool and the Cloud-tab
open. Engine-free: the position evaluator is faked; names are made up."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from unittest.mock import Mock

import pytest

from server import config
from server import mcp_server
from server.core import analysis_cache, game_analysis, history
from server.core import session as session_mod
from server.web import jobs

PGN = (
    '[Event "Rated Rapid game"]\n[White "alice"]\n[Black "bob"]\n[Result "0-1"]\n[TimeControl "600"]\n'
    '[UTCDate "2026.11.30"]\n[UTCTime "12:00:00"]\n\n1. f3 e5 2. g4 Qh4# 0-1\n'
)


def _fake_eval(board, *, depth):
    if board.is_checkmate():
        return game_analysis._PosEval(win_stm=0.0, cp_stm=-10000.0, best_pv_uci=[], is_terminal=True)
    win = 90.0 if board.ply() == 3 else 50.0
    pv = ["d8h4"] if board.ply() == 3 else [sorted(m.uci() for m in board.legal_moves)[0]]
    return game_analysis._PosEval(win_stm=win, cp_stm=0.0, best_pv_uci=pv, is_terminal=False,
                                  mate=1 if board.ply() == 3 else None)


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "USERNAME", "alice")
    monkeypatch.setattr(config, "USERNAME_ALIASES", [])
    monkeypatch.setattr(config, "PLAYER_ELO", None)
    monkeypatch.setattr(config, "HISTORY_ENABLED", True)
    monkeypatch.setattr(config, "ANALYSIS_CACHE_ENABLED", True)
    monkeypatch.setattr(game_analysis, "_evaluate_position", _fake_eval)
    session_mod.clear_session()
    yield
    session_mod.clear_session()


def _history_lines() -> int:
    path = os.path.join(config.DATA_DIR, "history", "games.jsonl")
    if not os.path.exists(path):
        return 0
    with open(path, encoding="utf-8") as fh:
        return sum(1 for line in fh if line.strip())


def test_analyze_caches_the_session_and_records_the_game_with_engine_tags():
    sess, record = jobs.analyze(PGN, player="white")
    assert analysis_cache.read(history._game_id(sess), "white") is not None
    assert record["game_id"] == history._game_id(sess) and record["player_id"] == "alice"
    assert record["schema_version"] == history.SCHEMA_VERSION
    assert [m["tag"] for m in record["mistakes"]][-1] == "allowed_mate"
    assert _history_lines() == 1


@pytest.mark.parametrize("headers", [
    '[UTCDate "2026.11.30"]\n[UTCTime "12:00:00"]',
    '[Date "2026.11.30"]',
    '[EndDate "2026.11.30"]\n[StartTime "12:00:00"]',
    '[Date "2026.11.30"]\n[EndTime "12:15:00"]',
])
def test_end_time_requires_both_end_headers(headers):
    pgn = PGN.replace('[UTCDate "2026.11.30"]\n[UTCTime "12:00:00"]', headers)
    jobs.analyze(pgn, player="white")
    record, = history.load_records()
    assert record.get("end_time") is None


def test_save_if_missing_never_appends_a_second_line():
    sess, _ = jobs.analyze(PGN, player="white")
    assert jobs.save(sess, if_missing=True) is None
    assert _history_lines() == 1
    assert jobs.save(sess)["game_id"] == history._game_id(sess)  # a fresh analysis replaces it
    assert _history_lines() == 2 and len(history.load_records()) == 1


def test_save_if_missing_keeps_an_existing_cache_entry():
    sess, _ = jobs.analyze(PGN, player="white")
    sess.coach_ai_text = "written on this board"
    analysis_cache.store(sess)
    other = sess.model_copy(update={"coach_ai_text": None})
    jobs.save(other, if_missing=True)
    assert analysis_cache.read(history._game_id(sess), "white").coach_ai_text == "written on this board"


def test_with_history_off_the_session_is_still_cached(monkeypatch):
    monkeypatch.setattr(config, "HISTORY_ENABLED", False)
    sess, record = jobs.analyze(PGN, player="white")
    assert record is None and _history_lines() == 0
    assert analysis_cache.read(history._game_id(sess), "white") is not None


def test_a_history_failure_is_logged_and_never_breaks_the_analysis(monkeypatch, capsys):
    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(history, "record_game", boom)
    sess, record = jobs.analyze(PGN, player="white")
    assert record is None and sess.mistakes
    assert "[chess-history] could not record game: disk full" in capsys.readouterr().err


def test_the_board_job_records_through_the_shared_save(monkeypatch):
    saved = []
    monkeypatch.setattr(jobs, "save", lambda sess, **kwargs: saved.append((sess, kwargs)))
    with jobs._lock:
        jobs._state["token"] += 1
        token = jobs._state["token"]
    jobs._run(PGN, "white", token)
    assert jobs.status()["status"] == "ready"
    assert [kwargs for _, kwargs in saved] == [{}]
    assert session_mod.get_session() is saved[0][0]


@pytest.mark.parametrize("superseded", [False, True])
def test_batch_shows_a_cache_hit_before_recording_it_only_if_still_current(superseded, monkeypatch):
    cached = game_analysis.analyze_game(PGN, player="white")
    other = cached.model_copy(update={"player": "black"})
    token = jobs.status()["token"]
    monkeypatch.setattr(jobs, "_state", dict(jobs.status(), status="pending", done_games=0))

    def load(pgn, side):
        if superseded:
            jobs.show(other)
        return cached

    recorded = []

    def record(sess, *, if_missing, metadata):
        assert metadata is None
        recorded.append((sess, session_mod.get_session(), if_missing))

    monkeypatch.setattr(analysis_cache, "load", load)
    monkeypatch.setattr(jobs, "record", record)
    jobs._run_batch([PGN], ["white"], None, None, token)
    assert jobs.status()["status"] == "ready"
    if superseded:
        assert recorded == [] and session_mod.get_session() is other
    else:
        assert recorded == [(cached, cached, True)]
        assert jobs.status()["done_games"] == 1


def _tagged_game(game_id: str, moves: int) -> dict:
    # An earlier game of the user's, recorded with engine tags: `moves` allowed_mate blunders.
    return {
        "schema_version": history.SCHEMA_VERSION, "game_id": game_id, "reviewed_side": "white",
        "analyzed_at": "2026-11-01T12:00:00Z", "player_id": "alice", "player_name": "alice", "date": "2026-11-01",
        "accuracy": 80.0, "counts": {"inaccuracy": 0, "mistake": 0, "blunder": moves},
        "phase_loss": {"opening": 0.0, "middlegame": 40.0 * moves, "endgame": 0.0},
        "phase_loss_all": {"opening": 0.0, "middlegame": 40.0 * moves, "endgame": 0.0},
        "phase_moves": {"opening": 10, "middlegame": 20, "endgame": 0},
        "mistakes": [
            {"ply": 2 * i + 1, "win_before": 50.0, "win_after": 10.0, "loss": 40.0, "motifs": [],
             "tag": "allowed_mate", "sub": None, "thrown_win": False}
            for i in range(moves)
        ],
    }


@pytest.mark.parametrize("others, recurring", [((6, 6, 6, 6, 5), False), ((6, 6, 6, 6, 6), True)])
def test_mcp_analyze_game_never_counts_the_game_it_just_recorded(monkeypatch, others, recurring):
    # Five other games hold 29 allowed_mate moves, one short of the 30-move floor. analyze_game records
    # this game (whose 2.g4 allows mate) before it builds the summary, so if the current game were
    # counted it would lift the theme to 30 and call it recurring. With 30 in the other games it is.
    monkeypatch.setattr(mcp_server.web_runner, "open_board_once", lambda: None)
    for i, moves in enumerate(others):
        history.append_record(_tagged_game(f"g{i}", moves))
    coach = Mock(wraps=history.coach_summary)
    monkeypatch.setattr(history, "coach_summary", coach)
    pgn = PGN.replace('[UTCDate', '[EndDate "2026.12.01"]\n[EndTime "00:15:00"]\n[UTCDate')
    summary = mcp_server.analyze_game(pgn, player="white")
    coach.assert_called_once()
    assert summary["player_id"] == "alice"
    assert _history_lines() == len(others) + 1
    sess = session_mod.get_session()
    # save_coach_note takes this id and needs the analysis stored under it
    assert analysis_cache.read(summary["game_id"], "white") is not None
    assert "The thread to watch: allowing forced mate" in summary["coach_summary"]
    assert ("recurring" in summary["coach_summary"]) is recurring
    record = next(r for r in history.load_records() if r["game_id"] == history._game_id(sess))
    assert record["end_time"] == datetime(2026, 12, 1, 0, 15, tzinfo=timezone.utc).timestamp()
    assert record["coach_summary"] == summary["coach_summary"]
    assert {"rated", "accuracies", "time_class"}.isdisjoint(record)
