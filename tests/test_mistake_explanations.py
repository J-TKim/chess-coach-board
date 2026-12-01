"""Mistake explanations under the board comment: what each of the first plies of the best line and of
the played line does, from the explainer (python-chess only, no engine). Served web-only in
/api/session as `explain`, index-aligned with `mistakes`, the way `pgn` is."""
from __future__ import annotations

import chess
import pytest
from fastapi.testclient import TestClient

from server import config
from server.core import session as session_mod
from server.core.session import MoveReview, ReviewSession
from server.insights import explainer
from server.web import app as app_module

# Black to move; ...h6 lets the knight fork king and rook with Nc7+ (the engine's reply line).
FORK_DEFENDER = "r3k3/pp4pp/8/1N6/8/8/6PP/6K1 b - - 0 1"
BEST = ["e8d7", "g1f2", "d7c6", "b5c3"]
REPLY = ["b5c7", "e8d7", "c7a8", "d7c8"]


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "HISTORY_ENABLED", False)


def _session(best=BEST, reply=REPLY) -> ReviewSession:
    board = chess.Board(FORK_DEFENDER)
    after = board.copy()
    after.push(chess.Move.from_uci("h7h6"))
    reply_board, reply_san = after.copy(), []
    for uci in reply:
        move = chess.Move.from_uci(uci)
        reply_san.append(reply_board.san(move))
        reply_board.push(move)
    review = MoveReview(
        ply=1, move_number=1, color="black", move_san="h6", move_uci="h7h6", fen_before=FORK_DEFENDER,
        fen_after=after.fen(), eval_before=0.0, eval_after=-300.0, win_before=60.0, win_after=30.0,
        win_swing=30.0, classification="blunder", best_move_san="Kd7", best_line_uci=best,
        accuracy=20.0, comment=f"Win chance 60.0% → 30.0%. Played line: {' '.join(reply_san)}.",
    )
    return ReviewSession(
        pgn="", player="black", headers={"White": "alice", "Black": "bob", "TimeControl": "600"},
        all_moves=[review], mistakes=[review], thresholds=[5.0, 10.0, 15.0],
        timeline=[
            {"node": 0, "fen": FORK_DEFENDER, "mate_white": None, "move_uci": "h7h6", "best_uci": best[0] if best else None},
            {"node": 1, "fen": after.fen(), "mate_white": None, "move_uci": None, "best_uci": reply[0]},
        ],
    )


def test_each_mistake_gets_three_plies_of_the_best_and_of_the_played_line():
    (lines,) = explainer.mistake_lines(_session())
    assert lines["best"] == ["King d7 (Kd7)", "King f2 (Kf2)", "King c6 (Kc6) · attacks the knight"]
    # The played line starts with the move itself, then the opponent's reply from the comment.
    assert lines["played"] == [
        "Pawn h6 (h6)",
        "Knight c7 (Nc7+) · check + forks the king and rook",
        "King d7 (Kd7) · attacks the knight + escapes check",
    ]


def test_a_mistake_without_an_engine_line_gets_empty_lines_not_an_error():
    (lines,) = explainer.mistake_lines(_session(best=[]))
    assert lines["best"] == []
    assert lines["played"][0] == "Pawn h6 (h6)"


def test_session_route_serves_the_explanations_aligned_with_the_mistakes():
    session_mod.set_session(_session())
    try:
        summary = TestClient(app_module.create_app()).get("/api/session").json()
    finally:
        session_mod.clear_session()
    assert len(summary["explain"]) == len(summary["mistakes"]) == 1
    assert summary["explain"][0]["played"][1] == "Knight c7 (Nc7+) · check + forks the king and rook"


def test_session_route_degrades_to_no_explanations_on_an_unreadable_session():
    sess = _session()
    sess.timeline = []
    session_mod.set_session(sess)
    try:
        summary = TestClient(app_module.create_app()).get("/api/session").json()
    finally:
        session_mod.clear_session()
    assert summary["explain"] == [] and len(summary["mistakes"]) == 1
