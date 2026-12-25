"""The clue after a wrong move in Tactics, and what the rated history keeps about the tries.
Every puzzle and id is made up: no engine, no network."""
from __future__ import annotations

import time
from datetime import datetime
from types import SimpleNamespace

import chess
import pytest
from fastapi.testclient import TestClient

from server import config
from server.core import lines, puzzle_flow, puzzle_rating, puzzle_session
from server.core import puzzles as puzzles_mod
from server.web import routes_puzzles
from server.web.app import create_app

# The first move of each line is the opponent's. The knight checks, then takes the rook.
FORK = ("r4k2/8/8/3N4/8/8/8/6K1 b - - 0 1", "f8e8 d5c7 e8d7 c7a8")
LADDER = ("8/3k4/8/R7/8/8/8/1R4K1 b - - 0 1", "d7d6 b1b6 d6d7 a5a7 d7d8 b6b8")
BISHOP_FOR_KNIGHT = ("6k1/1p6/2n5/1B6/8/8/8/6K1 b - - 0 1", "g8f8 b5c6 b7c6 g1f2")
QUEEN_FOR_ROOK = ("3qk3/8/8/8/8/8/8/3R2K1 b - - 0 1", "e8e7 d1d8 e7d8 g1f2")
KNIGHT_FOR_BISHOP = ("b4k2/8/8/3N4/8/8/r7/6K1 b - - 0 1", FORK[1])
WRONG = "g1h1"
FILED = {"id", "puzzle_rating", "result", "rated", "rating_after", "date", "theme", "secs", "tried"}


def _puzzle(puzzle_id, fen, line):
    moves, board = line.split(), chess.Board(fen)
    for uci in moves:
        board.push(board.parse_uci(uci))  # an illegal move in a made-up line fails here
    return {"id": puzzle_id, "fen": fen, "moves": moves, "rating": 1500, "rd": 50, "themes": ["fork"]}


@pytest.mark.parametrize(("fen", "line", "ply", "phrase"), [
    pytest.param("4k3/8/8/8/8/8/4P3/4K3 b - - 0 1", "e8d8 e1d2", 1, "a quiet move", id="quiet"),
    pytest.param("5k2/8/8/8/8/8/8/R5K1 b - - 0 1", "f8e8 a1a8", 1, "a check", id="check, material level"),
    pytest.param("8/5k2/8/8/8/8/5PPP/3R2K1 b - - 0 1", "f7e7 d1d7 e7d7 f2f4", 1, "a check", id="check, rook lost"),
    pytest.param(*BISHOP_FOR_KNIGHT, 1, "a capture", id="bishop for knight"),
    pytest.param("1r6/P4k2/8/8/8/8/8/6K1 b - - 0 1", "f7e7 a7a8q b8a8 g1f2", 1, "a promotion",
                 id="promotion, taken back"),
    pytest.param("6k1/8/8/7p/8/8/8/6KR b - - 0 1", "g8h8 h1h5", 1, "a check that wins a pawn",
                 id="check that is a capture"),
    pytest.param("4k3/3p4/8/4P3/8/8/8/4K3 b - - 0 1", "d7d5 e5d6", 1, "a capture that wins a pawn", id="en passant"),
    pytest.param(*LADDER, 5, "a check that mates", id="mate now"),
    pytest.param(*LADDER, 3, "a check that mates in 2", id="mate in 2"),
    pytest.param(*LADDER, 1, "a check that mates in 3", id="mate in 3"),
    pytest.param("6k1/P4ppp/8/8/8/8/8/6K1 b - - 0 1", "g8h8 a7a8q", 1, "a promotion that mates",
                 id="promotion with mate"),
    pytest.param(*FORK, 1, "a check that wins a rook", id="rook"),
    pytest.param(*FORK, 3, "a capture that wins a rook", id="rook, second move"),
    pytest.param("r4k2/2p5/8/3N4/8/8/8/6K1 b - - 0 1", FORK[1], 1, "a check that wins a rook", id="rook and pawn"),
    pytest.param("6k1/8/8/8/3n4/8/8/R4K2 w - - 0 1", "f1e1 d4c2 e1d2 c2a1", 1, "a check that wins a rook",
                 id="rook, Black to move"),
    pytest.param("6k1/1p6/2n5/pB6/8/8/8/R5K1 b - - 0 1", "g8f8 b5c6 b7c6 a1a5", 1, "a capture that wins a pawn",
                 id="bishop for knight and pawn"),
    pytest.param(*QUEEN_FOR_ROOK, 1, "a capture that wins material", id="queen for rook"),
    # What counts is the material from this move on: the queen fell a move earlier.
    pytest.param(*QUEEN_FOR_ROOK, 3, "a quiet move", id="queen for rook, second move"),
    pytest.param("8/P3k3/8/8/8/8/8/6K1 b - - 0 1", "e7d6 a7a8q", 1, "a promotion that wins material",
                 id="promotion without a capture"),
    pytest.param("5k2/P7/8/8/8/8/8/6K1 b - - 0 1", "f8e8 a7a8q", 1, "a promotion that wins material",
                 id="promotion with check"),
    pytest.param("r7/1P3k2/8/8/8/8/8/6K1 b - - 0 1", "f7e7 b7a8q", 1, "a promotion that wins material",
                 id="promotion that takes a rook"),
    # A pawn promoted and a pawn won count as a trade, so no single piece is left to name.
    pytest.param("8/P3k3/8/8/4p3/8/8/6K1 b - - 0 1", "e7d6 a7a8q d6e6 a8e4", 1, "a promotion that wins material",
                 id="promotion and pawn"),
    # A piece that can be taken after the last move must have won more than it is worth, or it was a plain trade.
    pytest.param("3rk3/8/8/8/8/8/8/3R2K1 b - - 0 1", "e8e7 d1d8", 1, "a capture", id="trade of rooks"),
    pytest.param("5qk1/8/8/8/8/8/8/5Q1K w - - 0 1", "h1g1 f8f1", 1, "a check", id="trade of queens, Black to move"),
    pytest.param(*KNIGHT_FOR_BISHOP, 1, "a check", id="knight for bishop"),
    pytest.param(*KNIGHT_FOR_BISHOP, 3, "a capture", id="knight for bishop, second move"),
    pytest.param(QUEEN_FOR_ROOK[0], "e8e7 d1d8", 1, "a capture that wins a queen",
                 id="queen for a rook that can be taken"),
    # Nobody may take back: the bishop on e7 is pinned, and the rook on f8 is protected from the king.
    pytest.param("5k2/4b3/8/8/1n6/2B5/8/4R1K1 b - - 0 1", "f8e8 c3b4", 1, "a capture that wins a knight",
                 id="only defender pinned"),
    pytest.param("5r1k/8/8/8/8/B7/8/5RK1 b - - 0 1", "h8g8 f1f8", 1, "a check that wins a rook",
                 id="protected from the king"),
    pytest.param("6k1/8/8/n6p/6P1/8/8/R5K1 b - - 0 1", "g8f8 a1a5", 1, "a capture that wins a knight",
                 id="only another piece can be taken"),
])
def test_the_clue_is_the_kind_of_the_move_and_what_the_solution_brings(fen, line, ply, phrase):
    assert puzzle_flow.clue(_puzzle("table", fen, line), ply) == phrase


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(config, "PUZZLE_MISTAKE_INTERLEAVE", False)
    monkeypatch.setattr(puzzle_session, "_CURRENT", None)
    return TestClient(create_app())


@pytest.fixture
def clock(monkeypatch, streak_clock):
    def set_time(at):
        streak_clock(at)
        utc = time.gmtime(datetime.fromisoformat(at).timestamp())
        monkeypatch.setattr(puzzle_rating, "time", SimpleNamespace(strftime=time.strftime, gmtime=lambda: utc))

    return set_time


@pytest.fixture
def play(client, monkeypatch):
    def play(puzzle_id, steps, query="", resume=False):
        if not resume:
            monkeypatch.setattr(puzzles_mod, "_merged_pool", lambda: [_puzzle(puzzle_id, *FORK)])
            assert client.get("/api/puzzle/next" + query).json()["id"] == puzzle_id
        answers = []
        for step in steps.split():
            route, body = step, {"id": puzzle_id}
            if step in ("wrong", "right"):
                prog = puzzle_session.get_current()
                route, body["uci"] = "move", WRONG if step == "wrong" else prog.puzzle["moves"][prog.ply_index]
            response = client.post(f"/api/puzzle/{route}", json=body)
            assert response.status_code == 200
            answers.append(response.json())
        return answers

    return play


def _added():
    """What the entries of the history have beyond the fields they always had."""
    return [
        (entry["id"], {key: value for key, value in entry.items() if key not in FILED})
        for entry in puzzle_rating.load_state()["history"]
    ]


@pytest.mark.parametrize("query", ["", "?theme=fork"])
def test_every_wrong_move_gets_the_clue_for_the_move_to_find_now(play, query):
    first, second, right, later, last = play("fork", "wrong wrong right wrong right", query)
    assert first.pop("rating")["rated"] is True
    miss = {"correct": False, "is_complete": False, "can_retry": True}
    assert first == {**miss, "clue": "a check that wins a rook"}
    assert second == {**miss, "rating": None, "clue": "a check that wins a rook"}
    assert right == {"correct": True, "is_complete": False, "opponent_reply_uci": "e8d7"}
    assert later == {**miss, "rating": None, "clue": "a capture that wins a rook"}
    assert last == {"correct": True, "is_complete": True, "rating": None}


def test_nothing_tells_the_clue_before_the_first_wrong_move(client, monkeypatch):
    monkeypatch.setattr(puzzles_mod, "_merged_pool", lambda: [_puzzle("fork", *FORK)])
    for response in (
        client.get("/api/puzzle/next"),
        client.get("/api/puzzle/current"),
        client.post("/api/puzzle/hint", json={"id": "fork"}),
        client.get("/api/puzzle/current"),
    ):
        assert response.status_code == 200
        assert "clue" not in response.text and "wins a rook" not in response.text


def test_a_wrong_move_on_a_card_from_your_own_games_has_no_clue(client, monkeypatch):
    refuted = {"win_swing": 40.0, "better_move_san": "Nc7+", "is_engine_best": False,
               "refutation_line_san": ["Kd7"], "refutation_line_uci": ["e8d7"]}
    monkeypatch.setattr(routes_puzzles, "_has_engine", lambda: True)
    monkeypatch.setattr(lines, "engine_line", lambda fen, move=None, **kwargs: {"move": refuted})
    puzzle = _puzzle("card", *FORK)
    card = {
        **puzzle, "key": "card", "source": "your_games", "side_to_move": "white",
        "prev_fen": puzzle["fen"], "setup_uci": "f8e8", "fen": puzzles_mod.position_fen(puzzle, 1),
        "best_uci": "d5c7", "best_san": "Nc7+", "accept_swing": 5.0,
    }
    puzzle_session.set_current(card)
    assert client.post("/api/puzzle/move", json={"id": "card", "uci": WRONG}).json() == {
        "correct": False, "is_complete": False, "can_retry": True, "source": "your_games", "repeat": None,
        "win_swing": 40.0, "refutation_san": ["Kd7"], "refutation_uci": ["e8d7"],
    }


@pytest.mark.parametrize(("steps", "added"), [
    # Still open.
    ("wrong", {"tries": 1}),
    ("wrong wrong", {"tries": 2}),
    ("wrong right wrong", {"tries": 2}),
    ("hint wrong", {"tries": 1}),
    # Played to the end or shown after a wrong move, with or without a hint.
    ("wrong right right", {"tries": 1, "solved": True}),
    ("right wrong right", {"tries": 1, "solved": True}),
    ("hint wrong right right", {"tries": 1, "solved": True}),
    ("wrong hint right right", {"tries": 1, "solved": True}),
    ("wrong wrong wrong giveup", {"tries": 3, "solved": False}),
    ("wrong right giveup", {"tries": 1, "solved": False}),
    # Filed without a wrong move.
    ("right right", {}),
    ("hint right right", {}),
    ("giveup", {}),
    ("hint right giveup", {}),
    # The puzzle is over, and a second device that still shows it answers too.
    ("right right wrong", {}),
    ("right right giveup", {}),
    ("giveup wrong", {}),
    ("giveup right right", {}),
    ("wrong right right wrong", {"tries": 1, "solved": True}),
    ("wrong right right giveup", {"tries": 1, "solved": True}),
    ("wrong giveup right right", {"tries": 1, "solved": False}),
])
def test_the_history_keeps_the_tries_and_how_the_puzzle_ended(play, steps, added):
    play("fork", steps)
    assert _added() == [("fork", added)]


@pytest.mark.parametrize(("steps", "tried"), [
    ("right right", "d5c7 c7a8"),
    ("wrong", "g1h1"),
    ("wrong right", "g1h1 d5c7"),
    ("wrong wrong right wrong right", "g1h1 g1h1 d5c7 g1h1 c7a8"),
    ("right wrong", "d5c7 g1h1"),
    ("hint right right", "d5c7 c7a8"),
    ("right giveup", "d5c7"),
    ("right wrong giveup", "d5c7 g1h1"),
    # What is played after the solution was shown is no try.
    ("wrong giveup right right", "g1h1"),
])
def test_the_history_keeps_the_moves_as_they_were_tried(play, steps, tried):
    play("fork", steps)
    entry, = puzzle_rating.load_state()["history"]
    assert entry["tried"] == tried.split()


# The time is that of the first move, whether it was right or not, and not that of the move that settled the result.
@pytest.mark.parametrize("steps", ["right right", "right wrong", "right giveup", "wrong right right", "wrong wrong", "hint right right"])
def test_the_history_keeps_the_seconds_to_the_first_move(play, steps):
    play("fork", "")
    current = puzzle_session.get_current()
    for step in steps.split():
        if step != "hint":
            current.started_at -= 40
        play("fork", step, resume=True)
    entry, = puzzle_rating.load_state()["history"]
    assert 40 <= entry["secs"] < 60


def test_the_seconds_are_kept_to_the_tenth(play, monkeypatch):
    play("fork", "")
    started = puzzle_session.get_current().started_at
    monkeypatch.setattr(puzzle_session, "time", SimpleNamespace(time=lambda: started + 7.26))
    play("fork", "wrong", resume=True)
    entry, = puzzle_rating.load_state()["history"]
    assert entry["secs"] == 7.3


def test_a_puzzle_without_a_move_keeps_no_time_and_no_moves(play):
    play("shown", "giveup")
    play("hinted", "hint giveup")
    assert [set(entry) & {"secs", "tried"} for entry in puzzle_rating.load_state()["history"]] == [set(), set()]


def test_each_puzzle_keeps_its_own_tries(play):
    play("left-open", "wrong wrong")
    play("solved", "wrong right right")
    play("shown", "wrong wrong wrong giveup")
    play("clean", "right right")
    assert _added() == [
        ("left-open", {"tries": 2}),
        ("solved", {"tries": 1, "solved": True}),
        ("shown", {"tries": 3, "solved": False}),
        ("clean", {}),
    ]


def test_a_result_filed_in_between_does_not_get_the_tries(play):
    play("fork", "wrong")
    # The terminal tool can run in a process of its own: it shares the file, not the puzzle on the board.
    puzzle_rating.update_state(lambda state: puzzle_rating.record_result(
        state, puzzle_id="terminal", puzzle_rating=1500, puzzle_rd=50, themes=[], score=0.0, rated=True,
    ))
    play("fork", "wrong right right", resume=True)
    assert _added() == [("fork", {"tries": 2, "solved": True}), ("terminal", {})]


def test_the_same_puzzle_on_a_later_day_leaves_the_earlier_entries_alone(play, clock):
    days = [
        ("2026-12-08T12:00", "wrong", {"tries": 1}),
        ("2026-12-09T12:00", "wrong wrong giveup", {"tries": 2, "solved": False}),
        ("2026-12-10T12:00", "right right", {}),
        ("2026-12-11T12:00", "wrong right right", {"tries": 1, "solved": True}),
        ("2026-12-12T12:00", "giveup", {}),
    ]
    for at, steps, _ in days:
        clock(at)
        play("fork", steps)
    assert _added() == [("fork", added) for _, _, added in days]


def test_the_rest_of_the_state_and_the_day_are_as_before(client, play, clock):
    clock("2026-12-08T12:00")
    start = puzzle_rating.load_state()
    fork = "?theme=fork"
    # After the steps: the score of the one result that each puzzle files, and whether it is always unrated.
    plays = [
        ("t1", "", "wrong wrong right wrong right", 0.0, False),
        ("t2", "", "right right", 1.0, False),
        ("f1", fork, "wrong wrong giveup", 0.0, False),
        ("f2", fork, "right right", 1.0, False),
        ("t3", "", "hint wrong right right", 0.0, True),
        ("t4", "", "hint right right", 0.0, True),
        ("f3", fork, "giveup", 0.0, True),
        ("t5", "", "wrong", 0.0, False),
    ]
    for puzzle_id, query, steps, _, _ in plays:
        play(puzzle_id, steps, query)
    state, day = puzzle_rating.load_state(), client.get("/api/puzzle/day?day=2026-12-08").json()
    for entry in state["history"]:
        for added in ("tries", "solved", "secs", "tried"):
            entry.pop(added, None)

    puzzle_rating.save_state(start)
    for puzzle_id, query, _, score, unrated in plays:
        play(puzzle_id, "", query)
        puzzle_flow.score_attempt(puzzle_session.get_current(), score=score, hinted_or_given=unrated)
    assert puzzle_rating.load_state() == state
    assert client.get("/api/puzzle/day?day=2026-12-08").json() == day
    assert (day["tactics"]["done"], day["tactics"]["clean"]) == (5, 1)
