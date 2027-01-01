"""The same card can be open in two tabs or on two devices. The page says with each move from where it was played, and the server
judges a move at no other place than that.
Every position is made up: no engine, no network."""
from __future__ import annotations

import chess
import pytest

from server.core import puzzle_rating, puzzle_session, puzzles
from test_answers_ahead import SHOWN, _told
from test_deck_flow import board as own_games  # noqa: F401
from test_endgame import isolated, play as endgames  # noqa: F401
from test_puzzle_books import FORK as BOOK_FORK, problem, write
from test_puzzle_clue import FORK, LADDER, _puzzle, client  # noqa: F401
from test_safety_flow import board as safety  # noqa: F401
from test_scan_flow import FORK as SCAN_FORK, board as scan  # noqa: F401
from test_sent_once import DRILLS, _stand

NOWHERE = "8/8/8/8/8/8/8/K1k5 w - - 0 1"


class Tab:
    """A page with the card open. Its board goes on with every answer, and it sends the place with each move."""

    def __init__(self, client, source="lichess"):  # noqa: F811
        self.client = client
        self.card = client.get("/api/puzzle/next", params={"source": source}).json()
        self.board = chess.Board(self.card["fen"])
        if self.card.get("setup_move"):
            self.board.push_uci(self.card["setup_move"])
        self.start = self.board.copy()

    def body(self, step, **more):
        # chess.js names the square behind a pawn that went two squares also where nothing can take it. The counters can differ too.
        place, side, *_ = self.board.fen(en_passant="fen").split()
        return {"id": self.card["id"], "fen": f"{place} {side} KQkq e3 7 42", **step, **more}

    def send(self, step, **more):
        answer = self.client.post(f"/api/puzzle/{'answer' if 'call' in step else 'move'}", json=self.body(step, **more))
        return answer.status_code, answer.json()

    def play(self, step, **more):
        status, answer = self.send(step, **more)
        assert status == 200 and "error" not in answer, answer
        if answer.get("phase") == "prove" and "fen" in answer:
            self.board = chess.Board(answer["fen"])
        elif step.get("reply"):
            self.board = self.start.copy()
        elif answer.get("correct") and not answer["is_complete"]:
            self.board.push_uci(step["uci"])
            self.board.push_uci(answer["opponent_reply_uci"])
        return answer


def _open(request, monkeypatch, drill):
    client, source, steps = DRILLS[drill](request, monkeypatch)  # noqa: F811
    return Tab(client, source), steps


def _refused(answer):
    status, told = answer
    assert status == 409 and told["elsewhere"] is True and set(told) == {"error", "elsewhere"}
    assert not {"right", "wrong", "correct", "best"} & set(told["error"].lower().split())


@pytest.mark.parametrize("drill", DRILLS)
def test_a_move_is_judged_where_it_was_played(request, monkeypatch, drill):
    tab, steps = _open(request, monkeypatch, drill)
    for step in steps:
        if "call" not in step:
            stand = _stand()
            # From a place that the card does not have now: nothing is counted, and the move can be played again.
            _refused(tab.send({**step, "fen": NOWHERE}))
            assert _stand() == stand
        tab.play(step)
    assert puzzle_session.get_current().finished


@pytest.mark.parametrize("drill", DRILLS)
def test_a_page_of_before_says_no_place_and_is_judged_as_before(request, monkeypatch, drill):
    tab, steps = _open(request, monkeypatch, drill)
    for step in steps:
        assert tab.send(step, fen=None)[0] == 200


@pytest.mark.parametrize("drill", ["tactics", "books", "tactic"])
def test_a_right_move_that_is_on_record_already_gets_its_answer_again(request, monkeypatch, drill):
    tab, steps = _open(request, monkeypatch, drill)
    *before, first, last = [step for step in steps if step != {"uci": "e1f1"}]
    for step in before:
        tab.play(step)
    place = tab.board.copy()
    known = tab.play(first)
    there, tab.board, stand = tab.board, place, _stand()
    _refused(tab.send({**first, "fen": NOWHERE}))
    again = tab.play(first)
    assert _told(again) == _told(known) and set(again) <= set(SHOWN)
    assert _stand() == stand
    # Both boards stand at the same place now, and the line ends as with one of them.
    assert tab.board.board_fen() == there.board_fen()
    assert tab.play(last)["is_complete"]


def test_a_card_that_two_tabs_solve_together_is_right_at_the_first_try(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: [_puzzle("made-up", *LADDER)])
    one = Tab(client)
    two = Tab(client)
    # The first tab plays without a connection, the second one goes ahead. Then the moves of the first arrive.
    for uci in ("b1b6", "a5a7"):
        two.play({"uci": uci}, sent=len(two.board.move_stack) + 100)
    for number, uci in enumerate(("b1b6", "a5a7", "b6b8"), 1):
        answer = one.play({"uci": uci}, sent=number)
        assert answer["correct"]
    assert answer["is_complete"] and answer["rating"]["rated"]
    assert [entry["result"] for entry in puzzle_rating.load_state()["history"]] == [1.0]
    assert [tried["uci"] for tried in puzzle_session.get_current().tried] == ["b1b6", "a5a7", "b6b8"]


@pytest.mark.parametrize("uci", ["g1h1", "d5f6", "d5b6", "c7a8"], ids=["wrong", "wins too", "ends the problem", "from the next place"])
def test_any_other_move_of_an_earlier_place_counts_for_nothing(client, uci):  # noqa: F811
    # The knight could also have taken another way, which would have ended the problem there. The card went on, so it is not solved.
    write(problem("a1", {**BOOK_FORK, "also": [["d5b6"]], "wins": [["d5f6"]]}))
    tab = Tab(client, "books")
    place = tab.board.copy()
    tab.play({"uci": "d5c7"})
    there, tab.board = tab.board, place
    stand = _stand()
    _refused(tab.send({"uci": uci}, sent=1))
    assert _stand() == stand
    tab.board = there
    assert tab.play({"uci": "c7a8"}, sent=1)["is_complete"], "the number is free again"


def test_an_earlier_place_of_a_line_that_was_changed_has_the_move_that_was_played(scan):  # noqa: F811
    client, cards, _ = scan  # noqa: F811
    cards[:] = [SCAN_FORK]
    tab = Tab(client, "scan")
    tab.play({"call": "tactic"})
    place = tab.board.copy()
    kept = tab.play({"uci": "e1d2"})
    assert kept["verdict"] == "keeps"
    tab.board, stand = place, _stand()
    _refused(tab.send({"uci": "b5c7"}))
    assert _told(tab.send({"uci": "e1d2"})[1]) == _told(kept)
    assert _stand() == stand


@pytest.mark.parametrize("drill", ["tactic", "safety"])
def test_a_card_that_waits_for_its_call_again_takes_no_move(request, monkeypatch, drill):
    tab, steps = _open(request, monkeypatch, drill)
    tab.play(steps[0])
    # Another tab has dealt the same card again.
    puzzle_session.set_current(tab.card | {**puzzle_session.get_current().puzzle, "phase": "call" if drill == "tactic" else "ask"})
    stand = _stand()
    _refused(tab.send(steps[1]))
    assert _stand() == stand


def test_a_reply_that_the_card_no_longer_waits_for_is_from_elsewhere(request, monkeypatch):
    tab, steps = _open(request, monkeypatch, "own games")
    wrong, reply, *_ = steps
    tab.play(wrong)
    place = tab.board.copy()
    tab.play(reply)
    tab.board, stand = place, _stand()
    _refused(tab.send(reply))
    assert _stand() == stand


@pytest.mark.parametrize("sends", ["the first again", "a wrong one in between"])
def test_the_moves_of_a_page_that_was_closed_are_judged_at_their_places(client, monkeypatch, sends):  # noqa: F811
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: [_puzzle("made-up", *FORK)])
    tab = Tab(client)
    place = tab.body({"uci": "d5c7"}, sent=1)
    Tab(client).play({"uci": "d5c7"}, sent=100)
    tab.board.push_uci("d5c7")
    tab.board.push_uci("e8d7")
    last = tab.body({"uci": "c7a8"}, sent=3)
    between = [] if sends == "the first again" else [{**place, "uci": "g1h1", "sent": 2}]
    answer = client.post("/api/puzzle/moves", json={"moves": [place, *between, last]})
    if between:
        _refused((answer.status_code, answer.json()))
        assert not puzzle_session.get_current().failed and puzzle_rating.load_state()["history"] == []
    else:
        assert answer.json()["is_complete"]
        assert [entry["result"] for entry in puzzle_rating.load_state()["history"]] == [1.0]
