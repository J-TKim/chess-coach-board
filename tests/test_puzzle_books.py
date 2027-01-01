"""Books: problem sets of the user's own, read from puzzles/books.jsonl in the data folder.
Every book, chapter, id and position is made up: no engine, no network."""
from __future__ import annotations

import json
import os
from unittest.mock import Mock

import chess
import pytest

from server import claude_bridge, config, mcp_server
from server.core import engine, puzzle_books, puzzle_rating, puzzle_scan, puzzle_session
from server.core import puzzles as puzzles_mod
from server.insights import progress
from server.web import jobs, routes_puzzles
from test_attempts_golden import _files
from test_puzzle_clue import client, clock  # noqa: F401
from test_safety_flow import _attempts_output

# The knight checks, then takes the rook.
FORK = {"fen": "r3k3/8/8/3N4/8/8/8/6K1 w - - 0 1", "moves": ["d5c7", "e8d7", "c7a8"]}
# Either rook can be taken.
TWO_ROOKS = {"fen": "3r2k1/8/8/8/3Q3r/8/8/6K1 w - - 0 1", "moves": ["d4d8"], "also": [["d4h4"]]}
# Both rooks mate on the back rank.
BACK_RANK = {"fen": "6k1/5ppp/8/8/8/8/8/R3R1K1 w - - 0 1", "moves": ["a1a8"]}
LADDER = {"fen": "1r4k1/r7/8/8/8/8/8/7K b - - 0 1", "moves": ["a7a2", "h1g1", "b8b1"]}
# The king has no square left, so the rook is given away for a draw.
STALEMATE = {"fen": "8/8/8/8/8/3q4/2R5/k1K5 w - - 0 1", "moves": ["c2a2", "a1a2"]}
WRONG = "g1h1"
STILL_WINS = {
    "correct": False, "is_complete": False, "can_retry": True, "rating": None,
    "still_wins": "That wins too, but there is better.",
}


def problem(problem_id, line=BACK_RANK, chapter="Forks", book="Evening Tactics", **changes):
    return {"id": problem_id, "book": book, "chapter": chapter, **line, **changes}


def write(*problems):
    path = puzzle_books.books_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for line in problems:
            fh.write((line if isinstance(line, str) else json.dumps(line)) + "\n")


def stored(card_id):
    return puzzle_rating.load_state()["quizzes"]["books"][f"books-{card_id}"]["history"]


@pytest.fixture
def ask(client):  # noqa: F811
    def ask(path, **query):
        return client.get(f"/api/puzzle/{path}", params=query).json()

    return ask


@pytest.fixture
def deal(ask):
    """The next card. Its id comes back without the "books-" in front."""
    def deal(**query):
        card = ask("next", source="books", **query)
        return card["id"].removeprefix("books-") if "id" in card else card

    return deal


@pytest.fixture
def move(client):  # noqa: F811
    def move(uci):
        response = client.post("/api/puzzle/move", json={"id": puzzle_session.get_current().id, "uci": uci})
        assert response.status_code == 200, response.text
        return response.json()

    return move


@pytest.fixture
def post(client):  # noqa: F811
    def post(path):
        return client.post(f"/api/puzzle/{path}", json={"id": puzzle_session.get_current().id}).json()

    return post


# --- the file ------------------------------------------------------------------------------------
def test_without_a_file_there_is_no_exercise(ask, client):  # noqa: F811
    assert "books" not in ask("config")
    assert ask("books") == {"done": 0, "total": 0, "books": []}
    response = client.get("/api/puzzle/next?source=books")
    assert response.status_code == 404
    assert response.json() == {"error": "No problems found in puzzles/books.jsonl."}


def test_an_empty_file_is_no_exercise_either(ask):
    write()
    assert "books" not in ask("config")


def test_books_are_off_with_the_training(client, monkeypatch):  # noqa: F811
    write(problem("a1"))
    monkeypatch.setattr(config, "PUZZLES_ENABLED", False)
    for path in ("books", "next?source=books"):
        response = client.get(f"/api/puzzle/{path}")
        assert (response.status_code, response.json()) == (404, {"error": "Puzzle mode is disabled."})


def test_the_chapters_stand_in_the_order_of_the_file_under_their_book(ask):
    write(
        problem("a1"), problem("a2"), problem("a3", chapter="Loose pieces"),
        # A second book may use the name of a chapter again.
        problem("b1", chapter="Loose pieces", book="Short Endings"),
        # A later line of an earlier chapter still belongs to it.
        problem("a4"),
    )
    assert ask("config")["books"] == {"done": 0, "total": 5}
    assert ask("books") == {"done": 0, "total": 5, "books": [
        {"title": "Evening Tactics", "chapters": [
            {"id": "Evening Tactics: Forks", "title": "Forks", "done": 0, "total": 3}, {"id": "Evening Tactics: Loose pieces", "title": "Loose pieces", "done": 0, "total": 1},
        ]},
        {"title": "Short Endings", "chapters": [{"id": "Short Endings: Loose pieces", "title": "Loose pieces", "done": 0, "total": 1}]},
    ]}


@pytest.mark.parametrize("line", [
    pytest.param("{not json", id="not JSON"),
    pytest.param("[1, 2]", id="not an object"),
    pytest.param({key: value for key, value in problem("bad").items() if key != "chapter"}, id="no chapter"),
    pytest.param(problem("bad", book=" "), id="an empty title"),
    pytest.param(problem(7), id="the id is a number"),
    pytest.param(problem("bad", fen="8/8/8"), id="not a position"),
    pytest.param(problem("bad", fen="8/8/8/8/8/8/8/K7 w - - 0 1", moves=["a1a2"]), id="only one king"),
    pytest.param(problem("bad", moves=[]), id="no moves"),
    pytest.param(problem("bad", fen="7k/5Q2/6K1/8/8/8/8/8 b - - 0 1", moves=[]), id="no moves in a finished game"),
    pytest.param(problem("bad", moves="a1a8"), id="the moves are a text"),
    pytest.param(problem("bad", moves=["a1b8"]), id="an illegal move"),
    pytest.param(problem("bad", FORK, moves=["d5c7", "e8d7", "c7a6", "d7c6", "g1h1", "c6c5", "a6a8"]), id="an illegal last move"),
    pytest.param(problem("bad", moves=["Ra8#"]), id="a move in other letters"),
    pytest.param(problem("bad", FORK, moves=["d5c7", "e8d7"]), id="their move at the end and the game goes on"),
    pytest.param(problem("bad", fen="7k/P7/8/8/8/8/8/K7 w - - 0 1", moves=["a7a8r"]), id="a promotion to a rook"),
    pytest.param(problem("bad", also=[["a1b8"]]), id="another move that is illegal"),
    pytest.param(problem("bad", also=[[], ["g1h1"]]), id="another move after the end"),
    pytest.param(problem("bad", also=["a1a7"]), id="the other moves are a text"),
    pytest.param(problem("bad", wins=[["a1b8"]]), id="a move that wins too is illegal"),
    pytest.param(problem("bad", goal="mate"), id="a goal that is neither a win nor a draw"),
    pytest.param(problem("good"), id="an id twice"),
])
def test_a_line_that_cannot_be_used_is_left_out_with_one_line_in_the_log(line, ask, capsys):
    write(problem("good"), line, "", problem("last"))
    assert ask("config")["books"] == {"done": 0, "total": 2}
    logged = capsys.readouterr().err.splitlines()
    assert len(logged) == 1 and logged[0].startswith("[chess-books] line 2 left out: "), logged
    # The file is read once, so the line is not logged again.
    assert ask("books")["total"] == 2
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("line", [
    pytest.param(problem("good", also=[]), id="no other moves"),
    pytest.param(problem("good", FORK, also=[[], ["c7e6"], []]), id="more lists than own moves"),
    pytest.param(problem("good", also=None, wins=None, goal=None), id="null instead of a list"),
    pytest.param(problem("good", FORK, wins=[["d5b6", "d5f6"]], goal="win"), id="moves that win too, and a goal"),
    pytest.param(problem("good", STALEMATE, goal="draw"), id="a draw is the goal"),
    pytest.param(problem("good", STALEMATE), id="their last move ends the game"),
    pytest.param(problem("good", fen="7k/P7/8/8/8/8/8/K7 w - - 0 1", moves=["a7a8q"], also=[["a7a8r"]]), id="a rook as another move"),
    pytest.param(problem("good", fen="7k/8/8/8/8/8/p7/6RK w - - 0 1", moves=["g1g8", "h8g8", "h1g2", "a2a1n", "g2g3"]),
                 id="they promote to a knight"),
])
def test_what_a_line_may_look_like(line, ask, capsys):
    write(line)
    assert ask("config")["books"] == {"done": 0, "total": 1}
    assert capsys.readouterr().err == ""


def test_a_changed_file_is_read_again(ask):
    write(problem("a1"))
    assert ask("books")["total"] == 1
    write(problem("a1"), problem("a2"))
    assert ask("books")["total"] == 2
    os.remove(puzzle_books.books_path())
    assert ask("books")["total"] == 0


def test_a_file_from_windows_is_read_too(ask):
    write()
    with open(puzzle_books.books_path(), "wb") as fh:
        fh.write(b"\xef\xbb\xbf" + json.dumps(problem("a1")).encode() + b"\r\n" + json.dumps(problem("a2")).encode())
    assert ask("books")["total"] == 2


# --- attempts ------------------------------------------------------------------------------------
def test_attempts_list_every_problem_in_shelf_order(tmp_path, capsys):
    write(
        problem("a3"), problem("bad", moves=[]), problem("a1"),
        problem("a4", chapter="Loose pieces"), problem("b1", book="Short Endings"),
        problem("a2"),
    )
    records = _attempts_output(str(tmp_path), "books")["records"]
    expected = {
        "books-a3": {"id": "books-a3", "book": "Evening Tactics", "chapter": "Forks", "place": 1},
        "books-a1": {"id": "books-a1", "book": "Evening Tactics", "chapter": "Forks", "place": 2},
        "books-a2": {"id": "books-a2", "book": "Evening Tactics", "chapter": "Forks", "place": 3},
        "books-a4": {"id": "books-a4", "book": "Evening Tactics", "chapter": "Loose pieces", "place": 1},
        "books-b1": {"id": "books-b1", "book": "Short Endings", "chapter": "Forks", "place": 1},
    }
    assert list(records.items()) == list(expected.items())
    assert "[chess-books] line 2 left out:" in capsys.readouterr().err


def test_attempts_keep_both_tries_and_list_the_untried_problem(tmp_path, clock, deal, move):  # noqa: F811
    write(problem("a1"), problem("b1", chapter="Loose pieces"))
    clock("2026-05-04T10:00")
    assert deal() == "a1"
    move(WRONG)
    move("a1a8")
    clock("2026-05-04T10:05")
    assert deal() == "a1"
    move("a1a8")
    first, second = stored("a1")
    assert [(a["ok"], a["tried"]) for a in (first, second)] == [(False, [WRONG, "a1a8"]), (True, ["a1a8"])]
    before = _files(tmp_path)
    dump = _attempts_output(str(tmp_path), "books")
    assert _files(tmp_path) == before
    assert dump["docs"] == {"books-a1": {
        "pid": "books-a1", "set": "books", "kind": None, "first": first, "last": second,
        "n": 2, "updatedAt": second["at"], "history": [first, second],
    }}
    assert dump["queue"] == {}
    assert list(dump["records"]) == ["books-a1", "books-b1"]
    for record in dump["records"].values():
        assert set(record) == {"id", "book", "chapter", "place"}
    text = json.dumps(dump["records"])
    assert all(value not in text for value in (BACK_RANK["fen"], *BACK_RANK["moves"], WRONG))


def test_attempts_keep_the_history_of_a_removed_problem(tmp_path, deal, move):
    write(problem("a1"))
    deal()
    move("a1a8")
    write(problem("b1"))
    dump = _attempts_output(str(tmp_path), "books")
    assert dump["docs"]["books-a1"]["history"] == stored("a1")
    assert list(dump["records"]) == ["books-b1"]


@pytest.mark.parametrize("empty_file", [False, True], ids=["missing", "empty"])
def test_attempts_without_problems_write_nothing(tmp_path, empty_file):
    if empty_file:
        write()
    before = _files(tmp_path)
    assert _attempts_output(str(tmp_path), "books") == {"mode": "books", "docs": {}, "records": {}, "queue": {}}
    assert _files(tmp_path) == before


# --- the card ------------------------------------------------------------------------------------
NOT_RIGHT = {"correct": False, "is_complete": False}
LADDER_AHEAD = [
    {"moves": {"a7a2": {"correct": True, "is_complete": False, "opponent_reply_uci": "h1g1"}}, "others": NOT_RIGHT},
    {"moves": {"b8b1": {"correct": True, "is_complete": True}}, "others": NOT_RIGHT},
]


def test_a_card_shows_the_position_and_its_chapter_and_tells_the_right_moves_to_the_page(ask):
    write(problem("a1", LADDER), problem("a2"))
    assert ask("next", source="books") == {
        "id": "books-a1", "source": "books", "fen": LADDER["fen"], "solve_fen": LADDER["fen"], "side_to_move": "black",
        "themes": [], "your_rating": 1500, "chapter": {"id": "Evening Tactics: Forks", "title": "Forks", "done": 0, "total": 2}, "ahead": LADDER_AHEAD,
    }


def test_a_reload_finds_the_card_where_it_stood(ask, move):
    write(problem("a1", LADDER))
    ask("next", source="books")
    start = {
        "active": True, "finished": False, "source": "books", "id": "books-a1", "fen": LADDER["fen"], "setup_move": None,
        "setup_san": None, "side_to_move": "black", "themes": [], "your_rating": 1500, "failed": False, "hinted": False,
        "chapter": {"id": "Evening Tactics: Forks", "title": "Forks", "done": 0, "total": 1}, "ahead": LADDER_AHEAD,
    }
    assert ask("current") == start
    move("a7a2")
    assert ask("current") == {
        **start, "fen": "1r4k1/8/8/8/8/8/r7/6K1 b - - 2 2", "setup_move": "h1g1", "setup_san": "Kg1", "ahead": LADDER_AHEAD[1:],
    }
    move("b8b1")
    assert ask("current")["finished"] is True


# --- which problem comes next --------------------------------------------------------------------
def test_first_the_new_ones_in_order_then_the_missed_ones_until_each_was_right_once(clock, deal, move):  # noqa: F811
    write(*(problem(f"a{n}") for n in range(1, 5)))
    dealt = []
    for minute, right in enumerate([False, True, False, True, False, True, True]):
        clock(f"2026-05-04T10:{minute:02}")
        dealt.append(deal())
        if not right:
            assert move(WRONG)["correct"] is False
        assert move("a1a8")["is_complete"] is True
    # a1 and a3 were missed. a1 is missed again and then waits behind a3.
    assert dealt == ["a1", "a2", "a3", "a4", "a1", "a3", "a1"]
    assert deal() == {"empty": "You have solved every problem. Choose a chapter to practise it again."}


def test_skipped_problems_come_after_the_other_new_ones(deal, move):
    write(*(problem(f"a{n}") for n in range(1, 5)))
    assert [deal(), deal()] == ["a1", "a2"]
    move("a1a8")
    assert deal() == "a3"
    move("a1a8")
    assert deal() == "a4"
    move("a1a8")
    assert deal() == "a1"
    # Nothing else is left, so a skip brings the same problem back.
    assert deal() == "a1"


def test_every_skip_goes_on_to_the_next_missed_problem(clock, deal, move):  # noqa: F811
    write(*(problem(f"a{n}") for n in range(1, 4)))
    for minute in range(3):
        clock(f"2026-05-04T10:{minute:02}")
        deal()
        move(WRONG)
        move("a1a8")
    assert [deal(), deal(), deal(), deal()] == ["a1", "a2", "a3", "a1"]


def test_a_problem_that_was_not_answered_comes_again_after_a_restart(deal, monkeypatch):
    write(*(problem(f"a{n}") for n in range(1, 4)))
    assert [deal(), deal()] == ["a1", "a2"]
    monkeypatch.setattr(puzzle_session, "_CURRENT", None)
    assert deal() == "a2"


def test_an_open_card_of_another_exercise_is_no_skip(deal, monkeypatch):
    write(problem("a1"), problem("a2"))
    assert deal() == "a1"
    puzzle_session.set_current({"id": "tac-1", "fen": FORK["fen"], "moves": FORK["moves"]})
    assert deal() == "a1"


def test_a_chapter_can_be_chosen_and_stays_the_open_one(ask, deal, move, monkeypatch):
    write(problem("a1"), problem("a2"), problem("b1", chapter="Loose pieces"), problem("b2", chapter="Loose pieces"))
    assert deal() == "a1"
    assert ask("next", source="books", chapter="Evening Tactics: Loose pieces")["chapter"] == {"id": "Evening Tactics: Loose pieces", "title": "Loose pieces", "done": 0, "total": 2}
    move("a1a8")
    monkeypatch.setattr(puzzle_session, "_CURRENT", None)
    assert deal() == "b2"
    assert deal(chapter="Evening Tactics: Forks") == "a1"


def test_a_name_that_is_no_chapter_goes_on_where_it_was(deal):
    write(problem("a1"), problem("b1", chapter="Loose pieces"))
    assert deal(chapter="Evening Tactics: Loose pieces") == "b1"
    assert deal(chapter="Evening Tactics: Mates") == "b1"
    assert deal(chapter="Evening Tactics: Forks") == "a1"
    assert deal(chapter="1") == "a1"


def test_an_open_page_stays_in_its_chapter_when_a_new_one_comes_in_front(ask, deal, move):
    forks, loose = problem("a1"), [problem("b1", chapter="Loose pieces"), problem("b2", chapter="Loose pieces")]
    write(forks, *loose)
    chapter = ask("next", source="books", chapter="Evening Tactics: Loose pieces")["chapter"]
    move("a1a8")
    # The night adds a chapter at the top of the shelf.
    write(problem("n1", book="Made for You", chapter="Mates"), forks, *loose)
    assert deal(chapter=chapter["id"]) == "b2"


def test_a_finished_chapter_goes_over_to_the_next_open_one(deal, move):
    write(problem("a1"), problem("b1", chapter="Loose pieces"), problem("c1", chapter="Mates"))
    assert deal(chapter="Evening Tactics: Loose pieces") == "b1"
    move("a1a8")
    assert deal() == "c1"
    move("a1a8")
    # After the last chapter it goes on at the top.
    assert deal() == "a1"


def test_a_finished_chapter_can_be_practised_again_the_oldest_answer_first(ask, clock, deal, move):  # noqa: F811
    write(problem("a1"), problem("a2"), problem("b1", chapter="Loose pieces"))
    for minute in range(2):
        clock(f"2026-05-04T10:{minute:02}")
        deal()
        move("a1a8")
    clock("2026-05-04T10:05")
    assert deal(chapter="Evening Tactics: Forks") == "a1"
    # Right again: the chapter was finished before, so this is no news.
    assert "next_chapter" not in move("a1a8")
    clock("2026-05-04T10:06")
    assert deal(chapter="Evening Tactics: Forks") == "a2"
    move(WRONG)
    assert ask("books")["books"][0]["chapters"][0]["done"] == 1
    # The miss opens the chapter again, and only that problem is left.
    move("a1a8")
    clock("2026-05-04T10:07")
    assert deal(chapter="Evening Tactics: Forks") == "a2"
    assert move("a1a8")["next_chapter"] == {"id": "Evening Tactics: Loose pieces", "title": "Loose pieces", "cards": 1}


def test_the_open_card_may_be_gone_from_a_new_file(deal):
    write(problem("a1"), problem("b1", chapter="Loose pieces"))
    assert deal(chapter="Evening Tactics: Loose pieces") == "b1"
    write(problem("a1"), problem("a2"))
    assert deal() == "a1"


# --- the answer ----------------------------------------------------------------------------------
def test_a_right_first_try_is_filed_and_leaves_the_rating_alone(clock, deal, move):  # noqa: F811
    write(problem("a1", FORK), problem("a2"))
    clock("2026-05-04T10:00")
    before = puzzle_rating.load_state()
    deal()
    puzzle_session.get_current().started_at -= 30
    assert move("d5c7") == {"correct": True, "is_complete": False, "opponent_reply_uci": "e8d7"}
    assert "books" not in puzzle_rating.load_state()["quizzes"]
    puzzle_session.get_current().started_at -= 30
    assert move("c7a8") == {
        "correct": True, "is_complete": True, "rating": None, "chapter": {"id": "Evening Tactics: Forks", "title": "Forks", "done": 1, "total": 2},
        "books": {"done": 1, "total": 2},
    }
    attempt, = stored("a1")
    assert attempt == {
        "id": "books-a1@2026-05-04T10:00:00+09:00", "at": "2026-05-04T10:00:00+09:00", "ok": True,
        "secs": attempt["secs"], "tried": ["d5c7", "c7a8"],
    }
    # The time to the first move.
    assert 30 <= attempt["secs"] < 60
    after = puzzle_rating.load_state()
    changed = {key for key in after if after[key] != before[key]}
    assert changed == {"quizzes", "books_open", "daily_streak", "best_daily_streak", "last_active_date"}
    assert after["daily_streak"] == 1


def test_a_miss_is_filed_once_and_keeps_every_try(ask, clock, deal, move):  # noqa: F811
    write(problem("a1", FORK))
    clock("2026-05-04T10:00")
    deal()
    assert move(WRONG) == {
        "correct": False, "is_complete": False, "can_retry": True, "rating": None, "clue": "a check that wins a rook",
    }
    first, = stored("a1")
    assert first["ok"] is False and first["tried"] == [WRONG]
    assert ask("current")["failed"] is True
    assert move("d5b6")["clue"] == "a check that wins a rook"
    move("d5c7")
    assert move("c7e6")["clue"] == "a capture that wins a rook"
    solved = move("c7a8")
    assert (solved["is_complete"], solved["chapter"]["done"], solved["books"]) == (True, 0, {"done": 0, "total": 1})
    assert "next_chapter" not in solved
    assert stored("a1") == [{**first, "tried": [WRONG, "d5b6", "d5c7", "c7e6", "c7a8"]}]


def test_a_repeated_request_gives_the_same_answer_and_files_nothing(deal, move, post):
    write(problem("a1"), problem("b1", chapter="Loose pieces"))
    deal()
    answer = move("a1a8")
    before = puzzle_rating.load_state()
    assert move("a1a8") == answer and "next_chapter" in answer
    post("giveup")
    assert puzzle_rating.load_state() == before


def test_a_hint_costs_the_first_try(ask, deal, move, post):
    write(problem("a1", LADDER))
    deal()
    assert post("hint") == {"from_square": "a7", "rated": False}
    assert ask("current")["hinted"] is True
    move("a7a2")
    assert post("hint") == {"from_square": "b8", "rated": False}
    assert move("b8b1")["chapter"]["done"] == 0
    assert [attempt["ok"] for attempt in stored("a1")] == [False]


@pytest.mark.parametrize("line, tried, left", [
    (LADDER, [], (["a7a2", "h1g1", "b8b1"], ["Ra2", "Kg1", "Rb1#"])),
    (LADDER, ["a7a2"], (["h1g1", "b8b1"], ["Kg1", "Rb1#"])),
    (STALEMATE, [], (["c2a2", "a1a2"], ["Ra2+", "Kxa2"])),
])
def test_show_solution_gives_the_rest_of_the_line_and_counts_as_a_miss(line, tried, left, ask, deal, move, post):
    write(problem("a1", line))
    deal()
    for uci in tried:
        move(uci)
    # After a right move the board already stands behind their reply.
    ucis, sans = left if not tried else (left[0][1:], left[1][1:])
    assert post("giveup") == {
        "solution_uci": ucis, "solution_san": sans, "chapter": {"id": "Evening Tactics: Forks", "title": "Forks", "done": 0, "total": 1},
        "books": {"done": 0, "total": 1},
    }
    attempt, = stored("a1")
    assert (attempt["ok"], attempt["tried"]) == (False, tried)
    assert attempt["secs"] >= 0
    current = ask("current")
    assert (current["finished"], current["failed"]) == (True, True)


def test_show_solution_after_a_miss_files_nothing_more(deal, move, post):
    write(problem("a1"))
    deal()
    move(WRONG)
    before = stored("a1")
    post("giveup")
    assert stored("a1") == before


@pytest.mark.parametrize("line, uci, note", [
    pytest.param(TWO_ROOKS, "d4d8", None, id="the move of the line"),
    pytest.param(TWO_ROOKS, "d4h4", "That works too. Main line: Qxd8+.", id="another good move"),
    pytest.param(BACK_RANK, "e1e8", "That works too. Main line: Ra8#.", id="another mate"),
    pytest.param({**FORK, "also": [["d5b6"]]}, "d5b6", "That works too. Main line: Nc7+.", id="another good first move"),
    pytest.param({**STALEMATE, "also": [["c2c3"]]}, "c2c3", "That works too. Main line: Ra2+.", id="another way to a draw"),
])
def test_another_good_move_ends_the_problem(line, uci, note, deal, move):
    write(problem("a1", line))
    deal()
    answer = move(uci)
    assert (answer["correct"], answer["is_complete"], answer["chapter"]["done"]) == (True, True, 1)
    assert answer.get("repeat") == note
    assert "opponent_reply_uci" not in answer


def test_the_move_of_the_line_goes_on_even_when_it_stands_among_the_other_good_moves(deal, move):
    write(problem("a1", {**FORK, "also": [["d5c7", "d5b6"]]}))
    deal()
    assert move("d5c7") == {"correct": True, "is_complete": False, "opponent_reply_uci": "e8d7"}


@pytest.mark.parametrize("key, told", [
    ("also", {"repeat": "That works too. Main line: Rb1#."}), ("wins", {"still_wins": "That wins too, but there is better."}),
])
def test_the_other_good_moves_belong_to_their_own_turn(key, told, deal, move):
    write(problem("a1", {**LADDER, key: [[], ["b8b2"]]}))
    deal()
    assert "clue" in move("b8b2")
    assert move("a7a2")["is_complete"] is False
    assert told.items() <= move("b8b2").items()


def test_a_move_that_wins_by_less_costs_nothing(ask, deal, move):
    write(problem("a1", {**FORK, "wins": [["d5b6"], ["c7e6"]]}))
    deal()
    assert move("d5b6") == move("d5b6") == STILL_WINS
    assert "books" not in puzzle_rating.load_state()["quizzes"]
    current = ask("current")
    assert (current["fen"], current["failed"]) == (FORK["fen"], False)
    # The move belongs to its own turn, and the next move decides.
    assert move("d5c7")["correct"] is True
    assert move("c7e6") == STILL_WINS
    assert move("c7a8")["chapter"]["done"] == 1
    attempt, = stored("a1")
    assert (attempt["ok"], attempt["tried"]) == (True, ["d5b6", "d5b6", "d5c7", "c7e6", "c7a8"])


def test_a_miss_after_a_move_that_wins_by_less_is_a_miss(deal, move):
    write(problem("a1", {**FORK, "wins": [["d5b6"]]}))
    deal()
    move("d5b6")
    assert move(WRONG)["clue"] == "a check that wins a rook"
    assert move("d5b6") == STILL_WINS
    attempt, = stored("a1")
    assert (attempt["ok"], attempt["tried"]) == (False, ["d5b6", WRONG, "d5b6"])


@pytest.mark.parametrize("line, uci", [
    pytest.param({**FORK, "wins": [["d5c7"]]}, "d5c7", id="the move of the line"),
    pytest.param({**FORK, "wins": [["d5b6"]], "also": [["d5b6"]]}, "d5b6", id="another move that is as good"),
    pytest.param({**BACK_RANK, "wins": [["e1e8"]]}, "e1e8", id="another mate"),
])
def test_a_right_move_is_right_wherever_else_it_stands(line, uci, deal, move):
    write(problem("a1", line))
    deal()
    assert move(uci)["correct"] is True


def test_their_last_move_is_played_after_the_solution(ask, deal, move):
    write(problem("a1", STALEMATE))
    deal()
    answer = move("c2a2")
    assert (answer["is_complete"], answer["opponent_reply_uci"], answer["chapter"]["done"]) == (True, "a1a2", 1)
    assert ask("solution", id="books-a1") == {
        "solve_fen": STALEMATE["fen"], "solution_uci": ["c2a2", "a1a2"], "solution_san": ["Ra2+", "Kxa2"],
        "show": {
            "base": STALEMATE["fen"], "ucis": ["c2a2", "a1a2"], "sans": ["Ra2+", "Kxa2"],
            "scenes": [{"label": "Rook to a2", "plies": 1}, {"label": "Stalemate", "plies": 2}],
            "story": ["Your rook goes to a2 with check.", "Black takes your rook on a2. Stalemate."],
        },
    }


def test_the_solution_of_a_normal_line(ask, client):  # noqa: F811
    write(problem("a1", LADDER))
    solution = ask("solution", id="books-a1")
    assert (solution["solve_fen"], solution["solution_uci"]) == (LADDER["fen"], LADDER["moves"])
    assert solution["show"]["story"] == [
        "Your rook goes to a2.", "White's king goes to g1.", "Your rook goes to b1. Checkmate.",
    ]
    assert client.get("/api/puzzle/solution?id=books-none").status_code == 404


def test_the_answer_that_finishes_a_chapter_names_the_next_open_one(deal, move):
    write(problem("a1"), problem("b1", chapter="Loose pieces"), problem("b2", chapter="Loose pieces"), problem("c1", chapter="Mates"))
    deal(chapter="Evening Tactics: Mates")
    assert move("a1a8")["next_chapter"] == {"id": "Evening Tactics: Forks", "title": "Forks", "cards": 1}
    deal(chapter="Evening Tactics: Loose pieces")
    assert "next_chapter" not in move("a1a8")
    deal(chapter="Evening Tactics: Forks")
    # One problem of Loose pieces is solved already.
    assert move("a1a8")["next_chapter"] == {"id": "Evening Tactics: Loose pieces", "title": "Loose pieces", "cards": 1}
    deal(chapter="Evening Tactics: Loose pieces")
    assert move("a1a8")["next_chapter"] is None


# --- why a move fails, and the coach -------------------------------------------------------------
@pytest.fixture
def look(monkeypatch):
    """What the engine finds for the side that answers the wrong move."""
    def look(*line, cp=None, mate=None):
        monkeypatch.setattr(engine, "analyse", lambda fen, **_: engine.AnalysisResult(
            fen, config.SWEEP_DEPTH, [engine.EngineLine(cp, mate, list(line))]))

    monkeypatch.setattr(engine, "any_free", lambda: True)
    monkeypatch.setattr(routes_puzzles, "_has_engine", lambda: True)
    monkeypatch.setattr(jobs, "status", lambda: {"status": "idle"})
    return look


@pytest.mark.parametrize("line, wrong, reply, score, answer", [
    pytest.param(FORK, "d5e7", ["e8e7"], {"cp": 0}, {"uci": "e8e7", "text": "Black takes your knight on e7."}, id="takes a piece"),
    pytest.param(FORK, WRONG, ["a8a1"], {"cp": 500},
                 {"uci": "a8a1", "text": "Black's rook goes to a1 with check. Now you are losing."}, id="now losing"),
    # Whether a win is gone is said only when the file names it as the goal.
    pytest.param(FORK, WRONG, ["e8d7"], {"cp": 0}, {"uci": "e8d7", "text": "Black's king goes to d7."}, id="level again"),
    pytest.param({**FORK, "goal": "draw"}, WRONG, ["e8d7"], {"cp": 0},
                 {"uci": "e8d7", "text": "Black's king goes to d7."}, id="level again, and a draw was the goal"),
    pytest.param({**FORK, "goal": "win"}, WRONG, ["e8d7"], {"cp": 0},
                 {"uci": "e8d7", "text": "Black's king goes to d7. The win is gone."}, id="level again, and a win was the goal"),
    pytest.param({**FORK, "goal": "win"}, WRONG, ["e8d7"], {"cp": -150},
                 {"uci": "e8d7", "text": "Black's king goes to d7."}, id="a small advantage is left"),
    pytest.param({**FORK, "goal": "draw"}, WRONG, ["a8a1"], {"cp": 500},
                 {"uci": "a8a1", "text": "Black's rook goes to a1 with check. Now you are losing."}, id="now losing instead of a draw"),
    pytest.param(LADDER, "a7a3", ["h1g1"], {"mate": -2}, {}, id="a slower mate"),
    pytest.param(FORK, "d5b6", ["a8b8"], {"cp": -400}, {}, id="still winning"),
])
def test_what_is_said_about_a_wrong_move(line, wrong, reply, score, answer, ask, deal, look, move):
    write(problem("a1", line))
    look(*reply, **score)
    deal()
    assert move(wrong)["correct"] is False
    assert ask("refutation", id="books-a1", uci=wrong) == answer


def test_the_coach_hears_whose_moves_the_line_has(deal, move, monkeypatch):
    monkeypatch.setattr(claude_bridge.lines, "engine_line", lambda *_, **__: None)
    write(problem("a1", FORK))
    deal()
    move(WRONG)
    prog = puzzle_session.get_current()
    facts = claude_bridge._puzzle_facts(prog.puzzle, "failed", tried=prog.tried)
    assert "Solution line: your move Nc7+ -> forced reply Kd7 -> your move Nxa8." in facts
    assert "White to move." in facts and FORK["fen"] in facts
    # It has no rating and comes from no curated collection.
    assert "rating" not in facts and "curated" not in facts
    assert "g1h1 (you played this)" in facts


def test_nothing_is_said_about_a_move_that_wins_by_less(ask, deal, look, move):
    write(problem("a1", {**FORK, "wins": [["d5b6"]]}))
    look("a8b8", cp=0)
    deal()
    move("d5b6")
    assert ask("refutation", id="books-a1", uci="d5b6") == {}


@pytest.mark.parametrize("goal, told", [("win", " The goal is a win."), ("draw", " The goal is a draw."), (None, "")])
def test_the_coach_hears_the_goal_and_no_wrong_move_that_wins(goal, told, deal, move, monkeypatch):
    monkeypatch.setattr(claude_bridge.lines, "engine_line", lambda *_, **__: {
        "move": {"move_san": "Nb6", "win_before": 99.0, "win_after": 90.0},
    })
    write(problem("a1", {**FORK, "wins": [["d5b6"]]}, goal=goal))
    deal()
    move("d5b6")
    prog = puzzle_session.get_current()
    role, facts = claude_bridge._tactic_role_facts(prog.puzzle, "solved_first_try", None, prog.tried)
    assert f"White to move.{told}\n" in facts and ("The goal" in facts) is bool(told)
    assert "Nb6 (you played this): win% 99 -> 90, a good move the engine also accepts." in facts
    assert "cleanly" in role and "WRONG" not in role + facts


def test_the_coach_hears_of_a_stalemate(monkeypatch):
    monkeypatch.setattr(claude_bridge.lines, "engine_line", lambda *_, **__: None)
    write(problem("a1", STALEMATE))
    facts = claude_bridge._puzzle_facts(puzzle_books.find("books-a1"), "solved_first_try")
    assert "Solution line: your move Ra2+ -> forced reply Kxa2 (stalemate)." in facts


def test_explain_finds_a_card_that_is_no_longer_open(client, monkeypatch):  # noqa: F811
    asked = Mock(return_value={"answer": "The knight forks.", "session_id": None})
    monkeypatch.setattr(claude_bridge, "explain_puzzle", asked)
    write(problem("a1", FORK))
    body = {"id": "books-a1", "outcome": "failed", "your_move": WRONG}
    assert client.post("/api/puzzle/explain", json=body).json() == {
        "answer": "The knight forks.", "session_id": None, "chat_fen": FORK["fen"],
    }
    assert asked.call_args.args[0]["id"] == "books-a1"


def test_the_terminal_leaves_the_card_to_the_board(deal):
    write(problem("a1", FORK))
    deal()
    before = puzzle_rating.load_state()
    assert mcp_server.solve_puzzle("Nc7") == {"error": "Answer this card on the board."}
    assert puzzle_rating.load_state() == before
    assert puzzle_session.get_current().tried == []


# --- what stays as it is -------------------------------------------------------------------------
def test_the_numbers_of_the_other_exercises_do_not_change(ask, clock, deal, move):  # noqa: F811
    write(problem("a1"), problem("a2"))
    # Noon in UTC on a Wednesday: the same training day and week in every time zone.
    clock("2026-05-06T21:00")
    puzzle_rating.update_state(lambda state: puzzle_scan._file(state, "scan", "card", {"at": "2026-05-06T20:30:00+09:00", "ok": True}))
    day, state = ask("day", day="2026-05-06"), ask("state")
    deal()
    move("a1a8")
    deal()
    move(WRONG)
    assert ask("day", day="2026-05-06") == day
    assert ask("state") == state
    report = {"weeks": [{"week": "2026-W19"}]}
    assert progress.with_drills(report)["weeks"][0]["drills"] == {"right": 1, "answered": 1}


def test_the_other_exercises_still_begin_after_the_opponents_move(client, monkeypatch):  # noqa: F811
    from test_puzzle_clue import FORK as TACTIC, _puzzle
    monkeypatch.setattr(puzzles_mod, "_merged_pool", lambda: [_puzzle("tac-1", *TACTIC)])
    assert client.get("/api/puzzle/next").json()["setup_move"] == "f8e8"
    assert puzzle_session.get_current().ply_index == 1


def test_the_positions_of_this_file_are_what_they_claim():
    for line in (FORK, TWO_ROOKS, BACK_RANK, LADDER, STALEMATE):
        board = chess.Board(line["fen"])
        assert board.is_valid()
        for uci in line["moves"]:
            board.push(board.parse_uci(uci))
    assert board.is_stalemate()
