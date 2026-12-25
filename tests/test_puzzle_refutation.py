"""Their answer to a wrong move in Tactics: which move it is, what is said about it, and when nothing is said.
Every puzzle and id is made up. The engine is a stand-in that returns what the test gives it."""
from __future__ import annotations

from unittest.mock import Mock

import chess
import chess.engine
import pytest

from server import config
from server.core import engine, puzzle_rating, puzzle_session
from server.core import puzzles as puzzles_mod
from server.web import jobs, routes_puzzles
from test_puzzle_clue import FORK, WRONG, _puzzle, client, clock  # noqa: F401

# The first move of each line is the opponent's.
FORK_WITH_PAWN = ("r4k2/8/8/3N4/8/8/P7/6K1 b - - 0 1", FORK[1])
FORK_FOR_BLACK = ("6k1/8/8/8/3n4/8/8/R4K2 w - - 0 1", "f1e1 d4c2 e1d2 c2a1")
BISHOP = ("6k1/1p6/2n5/1B6/8/8/8/6K1 b - - 0 1", "g8f8 g1f2")
ROOK = ("6k1/r4ppp/8/8/8/6B1/5PPP/1R4K1 b - - 0 1", "a7a8 b1b7")
BACK_RANK = ("6k1/r4ppp/8/3N4/8/8/5PPP/6K1 b - - 0 1", "a7a8 g2g3")
MATE_NEXT = ("7k/8/6K1/8/8/8/8/R7 b - - 0 1", "h8g8 a1a8")
QUEEN_MATE = ("6k1/8/7K/8/8/8/8/5Q2 b - - 0 1", "g8h8 f1f8")
LAST_PAWN = ("8/8/8/8/8/3k4/7p/5NK1 b - - 0 1", "d3e2 g1g2")
CHECK = "Black's rook goes to a1 with check."


@pytest.fixture
def look(monkeypatch):
    """What the engine finds for the side that answers the wrong move."""
    def look(*line, cp=None, mate=None, depth=config.SWEEP_DEPTH):
        looked.side_effect = lambda fen, **_: engine.AnalysisResult(fen, depth, [engine.EngineLine(cp, mate, list(line))])
        return looked

    looked = Mock()
    monkeypatch.setattr(engine, "analyse", looked)
    monkeypatch.setattr(engine, "any_free", lambda: True)
    monkeypatch.setattr(routes_puzzles, "_has_engine", lambda: True)
    monkeypatch.setattr(jobs, "status", lambda: {"status": "idle"})
    return look


@pytest.fixture
def missed(client, monkeypatch):  # noqa: F811
    """A puzzle of Tactics after this wrong move."""
    def missed(uci=WRONG, puzzle=FORK, themes=("crushing",)):
        monkeypatch.setattr(puzzles_mod, "_merged_pool", lambda: [{**_puzzle("made-up", *puzzle), "themes": list(themes)}])
        assert client.get("/api/puzzle/next").json()["id"] == "made-up"
        assert client.post("/api/puzzle/move", json={"id": "made-up", "uci": uci}).json()["correct"] is False
        return uci

    return missed


@pytest.fixture
def answer(client):  # noqa: F811
    def answer(uci=WRONG, puzzle_id="made-up"):
        response = client.get("/api/puzzle/refutation", params={"id": puzzle_id, "uci": uci})
        assert response.status_code == 200
        return response.json()

    return answer


@pytest.mark.parametrize("puzzle, wrong, reply, score, text", [
    pytest.param(FORK, "d5e7", ["e8e7"], {"cp": 500}, "Black takes your knight on e7.", id="takes a piece"),
    pytest.param(FORK_FOR_BLACK, "d4e2", ["e1e2"], {"cp": 500}, "White takes your knight on e2.", id="Black to move"),
    pytest.param(FORK_WITH_PAWN, WRONG, ["a8a2"], {"cp": 500}, "Black takes your pawn on a2. Now you are losing.",
                 id="takes a pawn"),
    pytest.param(BISHOP, "b5c6", ["b7c6"], {"cp": 0}, "Black takes back on c6. The win is gone.", id="takes back"),
    pytest.param(ROOK, "b1b8", ["a8b8", "g3b8"], {"cp": 0}, "Black takes your rook on b8. The win is gone.",
                 id="takes a rook that is taken back"),
    pytest.param(FORK, WRONG, ["a8a1"], {"cp": 500}, f"{CHECK} Now you are losing.", id="check"),
    pytest.param(FORK, WRONG, ["e8d7"], {"cp": 0}, "Black's king goes to d7. The win is gone.", id="quiet"),
    pytest.param(ROOK, "b1c1", ["a8a1"], {"cp": 0}, "Black's rook goes to a1 and pins your rook. The win is gone.", id="pin"),
    pytest.param(FORK, WRONG, ["a8a1", "h1g2", "a1d1", "g2f2", "d1d5"], {"cp": 0}, f"{CHECK} The win is gone.", id="takes a piece later"),
    # Their answer stands on the board already, so it is not one of the moves to the mate any more.
    pytest.param(FORK, WRONG, ["a8a1", "h1g2"], {"mate": 3}, f"{CHECK} Black mates in 2.", id="mate later"),
    pytest.param(FORK, WRONG, ["a8a1", "h1g2"], {"mate": 2}, f"{CHECK} Black mates in 1.", id="mate at the next move"),
    pytest.param(FORK, "d5e7", ["e8e7"], {"mate": 3}, "Black takes your knight on e7. Black mates in 2.", id="takes a piece, mate later"),
    pytest.param(BACK_RANK, "d5f4", ["a8a1"], {"mate": 1}, "Black's rook goes to a1. Checkmate.", id="mate now"),
    # The square of the mate would tell the solution.
    pytest.param(MATE_NEXT, "a1b1", ["g8f8"], {"cp": 0}, "Black's king goes to f8. The win is gone.", id="stops the mate"),
])
def test_their_answer_and_what_it_does(look, missed, answer, puzzle, wrong, reply, score, text):
    look(*reply, **score)
    missed(wrong, puzzle)
    assert answer(wrong) == {"uci": reply[0], "text": text}


@pytest.mark.parametrize("themes, cp, words", [
    (["fork", "mate", "mateIn2"], 0, " The win is gone."),
    (["fork", "crushing"], 0, " The win is gone."),
    (["fork", "advantage"], 0, " The advantage is gone."),
    (["fork", "equality"], 0, ""),
    (["fork"], 0, ""),
    # From 25% win chance down it is lost, from 55% up something of the win is left.
    (["fork", "crushing"], 299, " Now you are losing."),
    (["fork", "crushing"], 298, " The win is gone."),
    (["fork", "crushing"], -54, " The win is gone."),
    (["fork", "crushing"], -55, ""),
    (["fork", "advantage"], 299, " Now you are losing."),
    (["fork", "equality"], 299, " Now you are losing."),
    (["fork"], 299, " Now you are losing."),
])
def test_a_quiet_answer_says_what_is_lost(look, missed, answer, themes, cp, words):
    look("a8a1", cp=cp)
    missed(themes=themes)
    assert answer() == {"uci": "a8a1", "text": CHECK + words}


# A puzzle has one move that wins. When the engine finds that another one wins too, it has not looked deep enough.
@pytest.mark.parametrize("score, found", [
    ({"cp": -298}, {"uci": "a8a1", "text": CHECK}), ({"cp": -299}, {}), ({"cp": -900}, {}), ({"mate": -4}, {}),
])
def test_a_move_that_seems_to_win_too_gets_no_answer(look, missed, answer, score, found):
    look("a8a1", **score)
    missed()
    assert answer() == found


def test_a_stalemate_is_told_without_the_engine(look, missed, answer):
    looked = look()
    missed("f1f7", QUEEN_MATE)
    assert answer("f1f7") == {"text": "Stalemate: Black has no move left, so the game is a draw."}
    looked.assert_not_called()


def test_another_end_of_the_game_says_nothing(look, missed, answer):
    looked = look()
    missed("f1h2", LAST_PAWN)
    assert answer("f1h2") == {}
    looked.assert_not_called()


def test_the_engine_searches_the_position_after_the_move_for_a_second_at_most(look, missed, answer):
    looked = look("a8a1", cp=0)
    missed()
    looked.assert_not_called()
    answer()
    looked.assert_called_once_with(
        "r3k3/8/8/3N4/8/8/8/7K b - - 2 2", depth=config.SWEEP_DEPTH, persist=True, seconds=1,
    )


def test_the_first_try_is_stored_before_the_engine_is_asked(look, missed):
    looked = look("a8a1", cp=0)
    missed()
    looked.assert_not_called()
    assert [entry["tried"] for entry in puzzle_rating.load_state()["history"]] == [[WRONG]]


@pytest.mark.parametrize("trouble", [
    pytest.param(lambda patch: patch.setattr(routes_puzzles, "_has_engine", lambda: False), id="no engine"),
    pytest.param(lambda patch: patch.setattr(jobs, "status", lambda: {"status": "pending"}), id="a game is being reviewed"),
    pytest.param(lambda patch: patch.setattr(engine, "any_free", lambda: False), id="all engines are at work"),
])
def test_without_a_free_engine_nothing_is_searched(look, missed, answer, monkeypatch, trouble):
    looked = look("a8a1", cp=0)
    missed()
    trouble(monkeypatch)
    assert answer() == {}
    looked.assert_not_called()


@pytest.mark.parametrize("trouble", [OSError(), RuntimeError(), chess.engine.EngineError(), chess.engine.EngineTerminatedError()])
def test_a_failed_search_says_nothing(look, missed, answer, trouble):
    looked = look("a8a1", cp=0)
    missed()
    looked.side_effect = trouble
    assert answer() == {}


@pytest.mark.parametrize("line, depth", [(["a8a1"], config.SWEEP_DEPTH - 1), ([], config.SWEEP_DEPTH)])
def test_a_search_that_was_too_slow_or_found_no_move_says_nothing(look, missed, answer, line, depth):
    look(*line, cp=0, depth=depth)
    missed()
    assert answer() == {}


# Only the last try of the open puzzle has an answer, and only as long as it was wrong and the puzzle is still to be solved.
def test_only_the_last_wrong_move_of_the_open_puzzle_is_answered(client, look, missed, answer, monkeypatch):  # noqa: F811
    looked = look("a8a1", cp=0)

    def post(route, **body):
        assert client.post(f"/api/puzzle/{route}", json={"id": "made-up", **body}).status_code == 200

    missed()
    assert answer("g1f1") == answer(puzzle_id="another") == {}
    post("move", uci="d5b4")
    assert answer() == {}
    looked.assert_not_called()
    assert answer("d5b4") == {"uci": "a8a1", "text": f"{CHECK} The win is gone."}
    looked.reset_mock()
    post("giveup")
    assert answer("d5b4") == {}
    missed()
    post("move", uci="d5c7")
    assert answer("d5c7") == {}
    puzzle_session.clear_current()
    assert answer() == {}
    looked.assert_not_called()


@pytest.mark.parametrize("uci", ["a1a8", "nonsense"])
def test_a_move_that_cannot_be_played_has_no_answer(look, missed, answer, uci):
    looked = look("a8a1", cp=0)
    missed(uci)
    assert answer(uci) == {}
    looked.assert_not_called()


def test_a_card_from_a_game_has_no_answer_here(look, missed, answer):
    looked = look("a8a1", cp=0)
    missed()
    puzzle_session.get_current().puzzle["source"] = "your_games"
    assert answer() == {}
    looked.assert_not_called()


def test_with_puzzles_switched_off_there_is_no_answer(client, look, missed, monkeypatch):  # noqa: F811
    looked = look("a8a1", cp=0)
    missed()
    monkeypatch.setattr(config, "PUZZLES_ENABLED", False)
    off = [client.get(url) for url in ("/api/puzzle/next", f"/api/puzzle/refutation?id=made-up&uci={WRONG}")]
    assert [(answered.status_code, answered.json()) for answered in off] == [(404, {"error": "Puzzle mode is disabled."})] * 2
    looked.assert_not_called()
