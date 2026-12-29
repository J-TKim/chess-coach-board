import chess
import pytest
from fastapi.testclient import TestClient

from server import config
from server.core import analysis_cache, game_analysis, session
from server.web import app, routes_board


_GAME = "1. a3 a6 2. b3 b6 3. c3 c6 4. Bb2 Bb7 5. Ra2 Ra7 6. Qc2 Qc7 7. Qd1 Qd8 8. f3 e5 9. g4 Qh4# 0-1"


@pytest.fixture
def reviews(monkeypatch):
    # Both sides lose the same amount in each pair. Both queen retreats are first choices despite the drop.
    white = [60, 54.1, 60, 54, 60, 48.1, 60, 48, 60, 42.1, 60, 42, 60, 25, 60, 59, 59, 0]
    best = {12: "c2d1", 13: "c7d8", 17: "d8h4"}
    judge = game_analysis._evaluate_position

    def evaluate(board, *, depth):
        if board.is_checkmate():
            return judge(board, depth=depth)
        i = board.ply()
        win = white[i] if board.turn == chess.WHITE else 100 - white[i]
        choice = best.get(i, "e2e4" if board.turn == chess.WHITE else "d7d5")
        return game_analysis._PosEval(win, 0, [choice], False, 1 if i == 17 else None)

    monkeypatch.setattr(game_analysis, "_evaluate_position", evaluate)
    return {side: game_analysis.analyze_game(_GAME, side, elo=1100) for side in ("white", "black")}


@pytest.mark.parametrize("player,other,last", [("white", "black", "best"), ("black", "white", "blunder")])
def test_opponent_grades_match_the_other_review_at_every_limit_and_mate(monkeypatch, reviews, player, other, last):
    sess = reviews[player]
    assert sess.thresholds == reviews[other].thresholds == [6, 12, 18]
    monkeypatch.setattr(session, "get_session", lambda: sess)
    nodes = routes_board.get_timeline()["nodes"]
    opponents = [node for node in nodes if node.get("is_my_move") is False]
    grades = [node["classification"] for node in opponents]
    assert grades == ["good", "inaccuracy", "inaccuracy", "mistake", "mistake", "blunder", "best", "best", last]
    assert grades == [move.classification for move in reviews[other].all_moves]
    for node in opponents:
        assert ("compare" in node) == (node["classification"] != "best")
        assert node["mistake_index"] is None
    white = "Your" if player == "white" else "White's"
    black = "Your" if player == "black" else "Black's"
    assert nodes[0]["compare"] == {"played": None, "better": f"{white} pawn goes to e4."}
    assert nodes[1]["compare"] == {"played": None, "better": f"{black} pawn goes to d5."}
    if player == "black":
        assert opponents[-1]["compare"]["played"] == "Your queen goes to h4. Checkmate."


def test_missing_chances_and_best_moves_in_an_older_review(monkeypatch, reviews):
    sess = session.ReviewSession.model_validate(reviews["black"].model_dump(exclude={"thresholds"}))
    del sess.timeline[2]["win_white"]
    del sess.timeline[0]["best_uci"]
    sess.timeline[5]["win_white"] = None
    del sess.timeline[6]["best_uci"]
    monkeypatch.setattr(session, "get_session", lambda: sess)
    nodes = routes_board.get_timeline()["nodes"]
    assert nodes[0]["classification"] == "good"  # Elo still sets the first limit at 6.
    assert nodes[0]["compare"] == {"played": None, "better": None}
    for i in (2, 4):
        assert nodes[i]["classification"] is None and "compare" not in nodes[i]
    assert nodes[6]["classification"] == "mistake"
    assert nodes[6]["compare"]["better"] is None and nodes[6]["compare"]["played"]


def test_only_the_timeline_response_gains_opponent_grades(monkeypatch, reviews, tmp_path):
    client = TestClient(app.create_app())
    monkeypatch.setattr(session, "_SESSION", None)
    assert client.get("/api/timeline").json() == {"empty": True}
    session.set_session(session.ReviewSession(pgn="", player="white"))
    assert client.get("/api/timeline").json() == {"player": "white", "result": "*", "nodes": []}

    sess = reviews["white"]
    session.set_session(sess)
    monkeypatch.setattr(config, "ANALYSIS_CACHE_ENABLED", True)
    analysis_cache.store(sess)
    path, = (tmp_path / "analysis-cache").glob("*.json")
    stored = path.read_bytes()
    before = sess.model_copy(deep=True)
    summary = client.get("/api/session").json()
    response = client.get("/api/timeline").json()
    nodes = response["nodes"]
    assert response == {"player": "white", "result": "0-1", "nodes": nodes}
    assert len(nodes) == len(before.timeline)
    for saved, shown in zip(before.timeline, nodes):
        if saved.get("is_my_move") is False:
            assert saved["classification"] is None and "compare" not in saved
            assert shown["classification"]
            shown.pop("compare", None)
            assert shown == {**saved, "classification": shown["classification"]}
        elif saved.get("classification") == "good":
            assert shown == {**saved, "compare": {"played": None, "better": "Your pawn goes to e4."}}
        else:
            assert shown == saved
    assert session.get_session() == before
    assert path.read_bytes() == stored
    assert client.get("/api/session").json() == summary
