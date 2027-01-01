"""The answers that come with a card, so that the page can show a move before the server has it on record.
At every own place the list has to say of every legal move what the server answers to it, or that it has to be asked.
Every position is made up: no engine, no network."""
from __future__ import annotations

import chess
import pytest

from server import mcp_server
from server.core import puzzle_session, puzzles
from server.web import routes_puzzles
from test_deck_flow import START, _history, _mistake, _next as _next_own, _record, board  # noqa: F401
from test_puzzle_books import BACK_RANK, STALEMATE, problem, write
from test_puzzle_books import FORK as BOOK_FORK, LADDER as BOOK_LADDER
from test_puzzle_clue import FORK, LADDER, _puzzle, client  # noqa: F401

# What the page shows of an answer.
SHOWN = ("correct", "is_complete", "opponent_reply_uci", "still_wins")
RIGHT, WRONG = {"correct": True, "is_complete": True}, {"correct": False, "is_complete": False}


def _told(answer):
    return [answer.get(key) for key in SHOWN]


def _walk(client, card):  # noqa: F811
    """Plays every legal move at every own place of the open card. Yields the place, the move, what the list says and the answer."""
    opened = puzzle_session.get_current()
    puzzle, start = opened.puzzle, opened.ply_index
    places = range(start, len(puzzle["moves"]), 2)
    assert len(card["ahead"]) == len(places)
    for number, ply in enumerate(places):
        puzzle_session.set_current({**puzzle}).ply_index = ply
        # A reload in the middle of the line finds the rest of the list.
        current = client.get("/api/puzzle/current").json()
        assert current["ahead"] == card["ahead"][number:]
        step = card["ahead"][number]
        for move in chess.Board(current["fen"]).legal_moves:
            puzzle_session.set_current({**puzzle}).ply_index = ply
            answer = client.post("/api/puzzle/move", json={"id": card["id"], "uci": move.uci()}).json()
            yield number, move.uci(), step["moves"].get(move.uci(), step["others"]), answer


@pytest.mark.parametrize("line, right", [
    pytest.param(FORK, [["d5c7"], ["c7a8"]], id="two moves"),
    pytest.param(LADDER, [["b1b6"], ["a5a7"], ["b6b8"]], id="a mate in three"),
    pytest.param(("7k/5ppp/8/8/8/8/8/RR4K1 b - - 0 1", "h8g8 a1a8"), [["a1a8", "b1b8"]], id="another mate"),
    # Ra8# mates at once, but a mate counts at the last move only.
    pytest.param(("6k1/1p3ppp/8/1n6/8/8/3Q1PPP/R5K1 b - - 0 1", "b5d4 d2d4 b7b6 d4d8"), [["d2d4"], ["d4d8", "a1a8"]],
                 id="a mate too early"),
    pytest.param(("6k1/P4ppp/8/8/8/8/8/6K1 b - - 0 1", "g8h8 a7a8q"), [["a7a8q", "a7a8r"]], id="a promotion"),
])
def test_the_list_of_a_tactic_agrees_with_every_answer(client, monkeypatch, line, right):  # noqa: F811
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: [_puzzle("made-up", *line)])
    card = client.get("/api/puzzle/next").json()
    found = [[] for _ in right]
    for number, uci, known, answer in _walk(client, card):
        assert _told(known) == _told(answer), uci
        if answer["correct"]:
            found[number].append(uci)
    assert [sorted(ucis) for ucis in found] == [sorted(ucis) for ucis in right]
    assert all(step["others"] == WRONG for step in card["ahead"])


@pytest.mark.parametrize("line, right, wins", [
    pytest.param(BOOK_FORK, [["d5c7"], ["c7a8"]], [[], []], id="two moves"),
    pytest.param({**BOOK_FORK, "also": [["d5b6"], ["c7e6"]], "wins": [["d5f6"], ["c7b5"]]},
                 [["d5c7", "d5b6"], ["c7a8", "c7e6"]], [["d5f6"], ["c7b5"]], id="other good moves"),
    pytest.param({**BOOK_LADDER, "wins": [[], ["b8b2"]]}, [["a7a2"], ["b8b1"]], [[], ["b8b2"]], id="Black"),
    pytest.param(BACK_RANK, [["a1a8", "e1e8"]], [[]], id="another mate"),
    pytest.param({**BACK_RANK, "wins": [["e1e8", "a1a7"]]}, [["a1a8", "e1e8"]], [["a1a7"]], id="a mate among the lesser wins"),
    pytest.param({**BOOK_FORK, "also": [["d5b6", "d5c7"]], "wins": [["d5b6", "d5c7"]]}, [["d5c7", "d5b6"], ["c7a8"]], [[], []],
                 id="a move in every list"),
    pytest.param(STALEMATE, [["c2a2"]], [[]], id="their move ends the game"),
    pytest.param({**STALEMATE, "also": [["c2c3"]]}, [["c2a2", "c2c3"]], [[]], id="their move and another good one"),
    pytest.param({"fen": "7k/P7/8/8/8/8/8/K7 w - - 0 1", "moves": ["a7a8q"], "also": [["a7a8r"]]}, [["a7a8q", "a7a8r"]], [[]],
                 id="a promotion"),
])
def test_the_list_of_a_problem_from_a_book_agrees_with_every_answer(client, line, right, wins):  # noqa: F811
    write(problem("a1", line))
    card = client.get("/api/puzzle/next?source=books").json()
    found, lesser = [[] for _ in right], [[] for _ in right]
    for number, uci, known, answer in _walk(client, card):
        assert _told(known) == _told(answer), uci
        if answer["correct"]:
            found[number].append(uci)
        elif answer.get("still_wins"):
            lesser[number].append(uci)
    assert [sorted(ucis) for ucis in found] == [sorted(ucis) for ucis in right]
    assert lesser == wins
    assert all(step["others"] == WRONG for step in card["ahead"])


def test_of_an_own_game_only_the_stored_move_is_known(board, monkeypatch):  # noqa: F811
    client, _ = board
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]))
    card = _next_own(client).json()
    assert card["ahead"] == [{"moves": {"e2e4": RIGHT}, "others": None}]
    assert client.get("/api/puzzle/current").json()["ahead"] == card["ahead"]
    # Without the engine the server can't judge any other move either.
    monkeypatch.setattr(routes_puzzles, "_has_engine", lambda: False)
    puzzle = puzzle_session.get_current().puzzle
    for move in chess.Board(START).legal_moves:
        puzzle_session.set_current({**puzzle})
        answer = client.post("/api/puzzle/move", json={"id": card["id"], "uci": move.uci()}).json()
        assert answer["correct"] is (move.uci() == "e2e4") and bool(answer.get("needs_engine")) is (move.uci() != "e2e4")


def test_an_own_game_without_a_stored_move_has_nothing_to_tell(board, monkeypatch):  # noqa: F811
    client, _ = board
    _history(monkeypatch, _record("g1", [{**_mistake(1, "a2a3"), "best_uci": None, "best_san": None}]))
    assert _next_own(client).json()["ahead"] == [{"moves": {}, "others": None}]


def test_the_list_is_for_the_page_only(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: [_puzzle("made-up", *FORK)])
    assert "ahead" in client.get("/api/puzzle/next").json()
    # The coach reads the puzzle of the session, and the list is not part of it.
    assert "ahead" not in puzzle_session.get_current().puzzle
    for asked in (
        mcp_server.next_puzzle(), *(mcp_server.solve_puzzle(move, explain=False) for move in ("Nc7", "Nxa8")),
        client.post("/api/puzzle/storm/start").json(), client.post("/api/puzzle/storm/move", json={"uci": "d5c7"}).json(),
    ):
        assert "ahead" not in asked and "ahead" not in asked.get("puzzle", {})


def test_a_line_that_cannot_be_read_is_still_dealt(client, monkeypatch):  # noqa: F811
    for moves in ([], ["e2e5", "e7e5"], ["no", "e7e5"]):
        monkeypatch.setattr(puzzles, "_merged_pool", lambda: [
            {"id": "damaged", "fen": chess.STARTING_FEN, "moves": moves, "rating": 1500, "rd": 50, "themes": []}])
        for path in ("next", "current"):
            card = client.get(f"/api/puzzle/{path}").json()
            assert card["id"] == "damaged" and not any(step["moves"] for step in card["ahead"])
