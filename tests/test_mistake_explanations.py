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
# The same position mirrored for White: h3 lets the knight fork king and rook with ...Nc2+.
FORK_DEFENDER_WHITE = "6k1/6pp/8/8/1n6/8/PP4PP/R3K3 w - - 0 1"
BEST_WHITE = ["e1d2", "g8f7", "d2c3", "b4c6"]
REPLY_WHITE = ["b4c2", "e1d2", "c2a1", "d2c1"]


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "HISTORY_ENABLED", False)


def _session(best=BEST, reply=REPLY, fen=FORK_DEFENDER, played="h7h6", side="black") -> ReviewSession:
    board = chess.Board(fen)
    after = board.copy()
    after.push(chess.Move.from_uci(played))
    reply_board, reply_san = after.copy(), []
    for uci in reply:
        move = chess.Move.from_uci(uci)
        reply_san.append(reply_board.san(move))
        reply_board.push(move)
    review = MoveReview(
        ply=1, move_number=1, color=side, move_san=board.san(chess.Move.from_uci(played)), move_uci=played, fen_before=fen,
        fen_after=after.fen(), eval_before=0.0, eval_after=-300.0, win_before=60.0, win_after=30.0,
        win_swing=30.0, classification="blunder", best_move_san="Kd7", best_line_uci=best,
        accuracy=20.0, comment=f"Win chance 60.0% → 30.0%. Played line: {' '.join(reply_san)}.",
    )
    return ReviewSession(
        pgn="", player=side, headers={"White": "alice", "Black": "bob", "TimeControl": "600"},
        all_moves=[review], mistakes=[review], thresholds=[5.0, 10.0, 15.0],
        timeline=[
            {"node": 0, "fen": fen, "mate_white": None, "move_uci": played, "best_uci": best[0] if best else None},
            {"node": 1, "fen": after.fen(), "mate_white": None, "move_uci": None, "best_uci": reply[0]},
        ],
    )


def test_each_mistake_gets_three_plies_of_the_best_and_of_the_played_line():
    # The reviewed side (Black here) reads "You:", the opponent "They:"; a reply to check only answers it.
    (lines,) = explainer.mistake_lines(_session())
    assert lines["best"] == ["You: king to d7 (Kd7)", "They: king to f2 (Kf2)", "You: king to c6 (Kc6) · attacks the knight"]
    # The played line starts with the move itself, then the opponent's reply from the comment.
    assert lines["played"] == [
        "You: pawn to h6 (h6)",
        "They: knight to c7 (Nc7+) · check + forks the king and rook",
        "You: king to d7 (Kd7) · king steps out",
    ]


def test_review_facts_label_only_when_given_the_side():
    sess = _session()
    (review,) = sess.mistakes
    assert explainer.review_facts(sess, review, 10.0)["played"][0] == "Pawn h6 (h6)"
    assert explainer.review_facts(sess, review, 10.0, "white")["played"][0] == "They: pawn to h6 (h6)"


def test_a_mistake_without_an_engine_line_gets_empty_lines_not_an_error():
    (lines,) = explainer.mistake_lines(_session(best=[]))
    assert lines["best"] == []
    assert lines["played"][0] == "You: pawn to h6 (h6)"


def test_session_route_serves_the_explanations_aligned_with_the_mistakes():
    session_mod.set_session(_session())
    try:
        summary = TestClient(app_module.create_app()).get("/api/session").json()
    finally:
        session_mod.clear_session()
    assert len(summary["explain"]) == len(summary["mistakes"]) == 1
    assert summary["explain"][0]["played"][1] == "They: knight to c7 (Nc7+) · check + forks the king and rook"


def test_a_white_reviewed_game_reads_you_for_white_and_they_for_black():
    sess = _session(BEST_WHITE, REPLY_WHITE, FORK_DEFENDER_WHITE, "h2h3", "white")
    expected = {
        "best": ["You: king to d2 (Kd2)", "They: king to f7 (Kf7)", "You: king to c3 (Kc3) · attacks the knight"],
        "played": [
            "You: pawn to h3 (h3)",
            "They: knight to c2 (Nc2+) · check + forks the king and rook",
            "You: king to d2 (Kd2) · king steps out",
        ],
    }
    (lines,) = explainer.mistake_lines(sess)
    assert {key: lines[key] for key in expected} == expected
    session_mod.set_session(sess)
    try:
        summary = TestClient(app_module.create_app()).get("/api/session").json()
    finally:
        session_mod.clear_session()
    assert {key: summary["explain"][0][key] for key in expected} == expected


def test_session_route_degrades_to_no_explanations_on_an_unreadable_session():
    sess = _session()
    sess.timeline = []
    session_mod.set_session(sess)
    try:
        summary = TestClient(app_module.create_app()).get("/api/session").json()
    finally:
        session_mod.clear_session()
    assert summary["explain"] == [] and len(summary["mistakes"]) == 1
