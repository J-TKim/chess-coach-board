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
from server.web import routes_board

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
            {"node": 1, "fen": after.fen(), "mate_white": None, "move_uci": None, "best_uci": reply[0] if reply else None},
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


# --- what their answer did, and what the better move does ----------------------------------------

def _served(sess) -> dict:
    session_mod.set_session(sess)
    try:
        return TestClient(app_module.create_app()).get("/api/session").json()
    finally:
        session_mod.clear_session()


@pytest.mark.parametrize(("args", "compared"), [
    ((), {"played": "White's knight goes to c7 with check.", "better": "Your king goes to d7."}),
    ((BEST_WHITE, REPLY_WHITE, FORK_DEFENDER_WHITE, "h2h3", "white"),
     {"played": "Black's knight goes to c2 with check.", "better": "Your king goes to d2."}),
], ids=["black", "white"])
def test_a_mistake_says_what_they_did_and_what_the_better_move_does(args, compared):
    assert _served(_session(*args))["compare"] == [compared]


def test_a_quiet_answer_to_a_mistake_is_named():
    served = _served(_session(reply=["g1f2"]))
    assert served["compare"][0]["played"] == "White's best answer is 2.Kf2."


def test_a_mistake_that_is_stalemate_says_that_the_game_is_a_draw():
    served = _served(_session(["g1g7"], [], "7k/8/5K2/8/8/8/8/6Q1 w - - 0 60", "g1g6", "white"))
    assert served["compare"] == [{
        "played": "Stalemate: Black has no move left, so the game is a draw.", "better": "Your queen goes to g7. Checkmate.",
    }]
    assert served["explain"][0]["why"] == "Qg6 is stalemate"


def test_a_mistake_says_only_what_is_known():
    assert _served(_session(best=[]))["compare"] == [{"played": "White's knight goes to c7 with check.", "better": None}]
    sess = _session()
    sess.mistakes[0].comment, sess.timeline[1]["best_uci"] = "", None
    assert _served(sess)["compare"] == [{"played": None, "better": "Your king goes to d7."}]


def _session_after(fen, theirs, best, played, reply) -> ReviewSession:
    """A mistake right after their move `theirs`."""
    board = chess.Board(fen)
    assert board.is_valid()
    board.push_uci(theirs)
    sess = _session([best], [reply], board.fen(), played, chess.COLOR_NAMES[board.turn])
    sess.timeline.insert(0, {"node": 0, "fen": fen, "mate_white": None, "move_uci": theirs, "best_uci": theirs})
    sess.mistakes[0].ply = 2
    return sess


@pytest.mark.parametrize(("fen", "theirs", "best", "played", "reply", "compared"), [
    pytest.param("4r1k1/5ppp/8/8/4R3/3P4/5PPP/6K1 b - - 0 20", "e8e4", "d3e4", "h2h3", "e4e1",
                 {"played": "Black's rook goes to e1 with check.", "better": "You take back on e4."}, id="rook-for-rook"),
    # A queen for a pawn is no trade, so the sentence names the queen.
    pytest.param("3qk3/8/8/8/3P4/2P5/8/4K3 b - - 0 20", "d8d4", "c3d4", "e1e2", "d4c3",
                 {"played": "Black takes your pawn on c3.", "better": "You take the queen on d4."}, id="queen-for-a-pawn"),
    pytest.param("4r1k1/5ppp/8/8/4R3/3P4/5PPP/6K1 b - - 0 20", "e8e4", "g2g3", "d3e4", "g8f8",
                 {"played": "Black's best answer is 21…Kf8.", "better": "Your pawn goes to g3 and stops the mate on e1."},
                 id="another-square"),
    pytest.param("4r1k1/5ppp/8/8/4R3/3P4/5PPP/6K1 b - - 0 20", "h7h6", "e4e8", "e4d4", "e8e1",
                 {"played": "Black's rook goes to e1. Checkmate.", "better": "You take the rook on e8 with check."},
                 id="nothing-was-taken"),
])
def test_the_better_move_takes_back_only_after_a_fair_trade(fen, theirs, best, played, reply, compared):
    assert _served(_session_after(fen, theirs, best, played, reply))["compare"] == [compared]


@pytest.mark.parametrize("broken", [0, 1])
def test_a_mistake_that_cannot_be_read_leaves_the_others(broken):
    sess = _session()
    known = {"played": "White's knight goes to c7 with check.", "better": "Your king goes to d7."}
    sess.mistakes.insert(broken, sess.mistakes[0].model_copy(update={"ply": 9}))
    served = _served(sess)
    assert len(served["mistakes"]) == 2 and served["explain"] == []
    assert served["compare"] == ([{"played": None, "better": None}, known] if broken == 0 else [known, {"played": None, "better": None}])


def test_a_game_without_mistakes_has_nothing_to_compare():
    sess = _session()
    sess.mistakes = []
    assert _served(sess)["compare"] == []


def _their_comparison(monkeypatch, fen, played, best, reply=None, previous=None, answer=None):
    board = chess.Board(fen)
    nodes = []
    if previous:
        nodes.append(dict(fen=fen, is_my_move=True, move_uci=previous))
        board.push_uci(previous)
    player = chess.COLOR_NAMES[not board.turn]
    index = len(nodes)
    nodes.append(dict(fen=board.fen(), is_my_move=False, move_uci=played, best_uci=best,
                      win_white=80 if board.turn else 20))
    board.push_uci(played)
    if answer:
        nodes.append(dict(fen=board.fen(), is_my_move=True, move_uci=answer, best_uci=reply, win_white=50))
        board.push_uci(answer)
    nodes.append(dict(fen=board.fen(), win_white=50))
    sess = ReviewSession(pgn="", player=player, timeline=nodes)
    monkeypatch.setattr(session_mod, "get_session", lambda: sess)
    return routes_board.get_timeline()["nodes"][index]["compare"]


def test_opponent_recaptures_and_you_can_take_back_too(monkeypatch):
    fen = "rnbqkbnr/pp2pppp/2p5/3p4/2P1P3/8/PP1P1PPP/RNBQKBNR w KQkq - 0 3"
    compared = _their_comparison(monkeypatch, fen, "c6d5", "d8d5", "c4d5", previous="e4d5", answer="d2d4")
    assert compared == {"played": "You take back on d5.", "better": "Black takes back on d5."}


def test_opponent_comparison_without_a_best_reply(monkeypatch):
    compared = _their_comparison(monkeypatch, FORK_DEFENDER, "h7h6", "e8d7", answer="g1f2")
    assert compared == {"played": None, "better": "Black's king goes to d7."}


def test_opponent_stalemate_ends_the_game(monkeypatch):
    compared = _their_comparison(monkeypatch, "7k/8/5K2/8/8/8/8/6Q1 w - - 0 60", "g1g6", "g1g7")
    assert compared == {
        "played": "Stalemate: Black has no move left, so the game is a draw.",
        "better": "White's queen goes to g7. Checkmate.",
    }


@pytest.mark.parametrize("broken", ["reply_text", "sentence"])
def test_an_unreadable_comparison_clears_both_sentences_for_either_side(monkeypatch, broken):
    sentence = explainer.sentence

    def fail(board, *args):
        if board.turn == chess.WHITE:
            return sentence(board, *args)
        raise ValueError("unreadable")

    monkeypatch.setattr(explainer, broken, fail)
    expected = {"played": None, "better": None}
    assert _served(_session())["compare"] == [expected]
    assert _their_comparison(monkeypatch, FORK_DEFENDER, "h7h6", "e8d7", "b5c7", answer="g1f2") == expected
