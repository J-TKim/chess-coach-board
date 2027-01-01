"""One answer for one sending. The answer to a move or a call can get lost on its way, so the page sends it again with the
same number. It gets the same answer then, and nothing is judged, recorded or rated twice. An answer whose record could not
be saved is no answer: the same move is judged again then, as if it came for the first time.
Every position is made up: no engine, no network."""
from __future__ import annotations

import os
import threading
import time

import pytest
from fastapi.testclient import TestClient

from server import config
from server.core import engine, lines, puzzle_mistakes, puzzle_rating, puzzle_safety, puzzle_scan, puzzle_session, puzzles
from server.web import routes_puzzles
from server.web.app import create_app
from test_deck_flow import START, _serve as _serve_own, _verdict, board as own_games  # noqa: F401
from test_endgame import _card as _endgame, isolated, play as endgames  # noqa: F401
from test_engine_sweep import PATIENCE
from test_lines_flow import puzzle as _line, set_pool, store
from test_puzzle_books import FORK as BOOK_FORK, problem, write
from test_puzzle_clue import FORK, _puzzle, client, clock  # noqa: F401
from test_safety_flow import MATED, _card as _safety, board as safety  # noqa: F401
from test_scan_flow import DECOY, FORK as SCAN_FORK, board as scan  # noqa: F401
from test_state_file import disk  # noqa: F401


def _tactics(request, monkeypatch, *first):
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: [_puzzle("made-up", *FORK)])
    return request.getfixturevalue("client"), "lichess", [*first, {"uci": "d5c7"}, {"uci": "c7a8"}]


def _tactics_missed(request, monkeypatch):
    return _tactics(request, monkeypatch, {"uci": "g1h1"})


def _books(request, monkeypatch):
    client = request.getfixturevalue("client")  # noqa: F811
    write(problem("a1", {**BOOK_FORK, "wins": [["d5f6"]]}))
    return client, "books", [{"uci": "d5f6"}, {"uci": "g1h1"}, {"uci": "d5c7"}, {"uci": "c7a8"}]


def _own(request, monkeypatch):
    client, _ = request.getfixturevalue("own_games")  # noqa: F811
    _verdict()
    _serve_own(client, monkeypatch)
    return client, "your_games", [{"uci": "d2d4"}, {"uci": "e5d4", "reply": True}, {"uci": "g2g3"}, {"uci": "e2e4"}]


def _scan(card, *steps):
    def served(request, monkeypatch):
        client, cards, _ = request.getfixturevalue("scan")  # noqa: F811
        cards[:] = [card]
        return client, "scan", list(steps)
    return served


def _safety_miss(request, monkeypatch):
    client, card = request.getfixturevalue("safety"), _safety(MATED)  # noqa: F811
    monkeypatch.setattr(puzzle_safety, "pool", lambda: {"cards": [card], "deciding": {}})
    return client, "safety", [{"call": "unsafe", "square": "f6"}, {"uci": "h5f7"}]


def _endgames(request, monkeypatch):
    client, cards, _, lines, _ = request.getfixturevalue("endgames")  # noqa: F811
    cards.append(_endgame(goal="win"))
    lines.extend([("a2a3", 500), ("h7h6 b2b3", 0), ("g7g6", 600)])
    return client, "endgame", [{"uci": "a2a3", "secs": 4}, {"uci": "c2c3", "secs": 2.5}]


def _line_vision(request, monkeypatch):
    client = request.getfixturevalue("client")  # noqa: F811
    set_pool(monkeypatch, _line(1))
    store(_line(1))
    return client, "lines", [{"call": "reply", "uci": "e3e4"}]


DRILLS = {
    "tactics": _tactics, "tactics, missed": _tactics_missed, "books": _books, "own games": _own,
    "tactic": _scan(SCAN_FORK, {"call": "tactic"}, {"uci": "e1f1"}, {"uci": "b5c7"}, {"uci": "c7a8"}),
    "no tactic": _scan(DECOY, {"call": "no_tactic"}), "safety": _safety_miss, "endgames": _endgames, "line vision": _line_vision,
}


def _own_by_engine(*steps):
    def served(request, monkeypatch):
        client, _ = request.getfixturevalue("own_games")  # noqa: F811
        _serve_own(client, monkeypatch, fen=START, played="a2a3")
        return client, "your_games", list(steps)
    return served


def _by(drill, *steps, judged=None):
    """The card of another drill, played another way. The engine says `judged` of a move that it is asked about."""
    def served(request, monkeypatch):
        client, source, _ = drill(request, monkeypatch)
        if judged:
            monkeypatch.setattr(lines, "engine_line", lambda fen, move: {"move": judged})
        return client, source, list(steps)
    return served


# The same cards on other ways to their end. An empty step asks for the solution.
SOLUTION = {}
QUIET = dict(DECOY, loss=14.0, win_before=62.0)  # after the right call it asks what you play
LOSES = {"win_swing": 30.0, "refutation_line_san": ["Nf6"], "refutation_line_uci": ["g8f6"]}
MORE = {
    "tactics, missed twice": _by(_tactics, {"uci": "g1h1"}, {"uci": "g1f1"}, {"uci": "d5c7"}, {"uci": "c7a8"}),
    "tactics, solution": _by(_tactics, SOLUTION),
    "tactics, solution after a miss": _by(_tactics, {"uci": "g1h1"}, SOLUTION),
    "books, right": _by(_books, {"uci": "d5c7"}, {"uci": "c7a8"}),
    "books, solution": _by(_books, SOLUTION),
    "books, solution after a miss": _by(_books, {"uci": "g1h1"}, SOLUTION),
    "own games, right": _by(_own, {"uci": "e2e4"}),
    "own games, right for the engine": _own_by_engine({"uci": "d2d4"}),
    "own games, wrong for the engine": _own_by_engine({"uci": "b2b3"}, {"uci": "e2e4"}),
    "own games, another reply": _by(_own, {"uci": "d2d4"}, {"uci": "d7d5", "reply": True}),
    "own games, solution": _by(_own, SOLUTION),
    "own games, solution after a miss": _by(_own, {"uci": "d2d4"}, SOLUTION),
    "tactic, missed": _scan(SCAN_FORK, {"call": "no_tactic"}),
    "tactic, solution": _scan(SCAN_FORK, {"call": "tactic"}, {"uci": "b5c7"}, SOLUTION),
    "false alarm": _scan(DECOY, {"call": "tactic"}, {"uci": "f3e5"}),
    "quiet move": _scan(QUIET, {"call": "no_tactic"}, {"uci": "f1b5"}),
    "quiet move, wrong for the engine": _by(_scan(QUIET), {"call": "no_tactic"}, {"uci": "f1c4"}, judged=LOSES),
    "quiet move, solution": _scan(QUIET, {"call": "no_tactic"}, SOLUTION),
    "safety, no reply": _by(_safety_miss, {"call": "safe"}, SOLUTION),
    "safety, wrong for the engine": _by(_safety_miss, {"call": "unsafe", "square": "f6"}, {"uci": "h5h7"}, judged=LOSES),
}


@pytest.fixture(params=DRILLS)
def drill(request, monkeypatch):
    """An open card and every move and call on the way to its end."""
    client, source, steps = DRILLS[request.param](request, monkeypatch)  # noqa: F811
    card_id = client.get("/api/puzzle/next", params={"source": source}).json()["id"]

    def post(step, **more):
        body = {"id": card_id, **step, **more}
        answer = client.post(f"/api/puzzle/{'answer' if 'call' in step else 'move'}", json=body)
        return answer.status_code, answer.json()

    return post, steps


def _stand():
    """What is on record, and all that the server knows about the open card."""
    path = puzzle_rating._state_path()
    card = {name: value for name, value in vars(puzzle_session.get_current()).items() if name not in ("search", "judging")}
    return os.path.exists(path) and open(path, encoding="utf-8").read(), repr(card)


def test_what_comes_again_gets_the_same_answer_and_changes_nothing(drill):
    post, steps = drill
    answers = []
    for number, step in enumerate(steps, 1):
        answers.append(post(step, sent=number))
        assert answers[-1][0] == 200, answers[-1]
        stand = _stand()
        # The clock of the page has gone on, and that makes it no other move.
        again = {**step, "secs": 99} if "secs" in step else step
        for _ in range(2):
            assert post(again, sent=number) == answers[-1]
        assert _stand() == stand
    # Also one that was held up on its way while the card went on.
    for number, step in enumerate(steps, 1):
        assert post(step, sent=number) == answers[number - 1]
    assert _stand() == stand
    # And one that comes after the same card was dealt again, for example to a page that was loaded again.
    puzzle_session.set_current({**puzzle_session.get_current().puzzle})
    stand = _stand()
    for number, step in enumerate(steps, 1):
        assert post(step, sent=number) == answers[number - 1]
    assert _stand() == stand


NAMES = {"tactic": "“Tactic”", "no_tactic": "“No tactic”", "unsafe": "“Unsafe, f6”"}


def test_another_move_with_the_number_of_an_earlier_one_is_refused_and_named(drill):
    post, steps = drill
    for number, step in enumerate(steps, 1):
        answer, stand = post(step, sent=number), _stand()
        other = {**step, "call": "safe", "square": None} if "square" in step else \
            {**step, "call": "tactic" if step["call"] == "no_tactic" else "no_tactic"} if "uci" not in step else {**step, "uci": "h2h3"}
        status, told = post(other, sent=number)
        named = f"{step['uci'][:2]}–{step['uci'][2:]}" if "uci" in step else NAMES[step["call"]]
        assert status == 409 and list(told) == ["error"] and named in told["error"]
        assert not {"right", "wrong", "correct"} & set(told["error"].lower().split())
        assert _stand() == stand and post(step, sent=number) == answer


# --- an answer whose record could not be saved ------------------------------------------------------

@pytest.fixture
def board(request, monkeypatch, tmp_path, clock):  # noqa: F811
    """Deals the card of a drill on a board of its own. Every clock stands still, at noon UTC on a Wednesday, and the engine
    says the same twice, so that two boards file the same. Returns what sends one step as the page does, and the steps."""
    clock("2026-12-16T21:00")
    now, known, ask = puzzle_rating._now(), {}, None
    folders = iter([tmp_path, tmp_path / "second"])  # the fixtures of a drill choose the first one themselves
    monkeypatch.setattr(time, "time", now.timestamp)
    for module in (puzzle_mistakes, puzzle_scan, puzzle_safety):
        monkeypatch.setattr(module, "_now", lambda: now)

    def analyse(fen, **options):
        if fen not in known:
            known[fen] = ask(fen, **options)
        return known[fen]

    def deal(name, numbered=True):
        nonlocal ask
        monkeypatch.setattr(config, "DATA_DIR", str(next(folders)))
        puzzle_session.clear_current()
        puzzle_rating.save_state({**puzzle_rating._default_state(), "user_seed": 7})
        client, source, steps = {**DRILLS, **MORE}[name](request, monkeypatch)  # noqa: F811
        if ask is None:
            ask = engine.analyse
            monkeypatch.setattr(engine, "analyse", analyse)
        # A browser gets a 500 when the server breaks.
        page = TestClient(client.app, raise_server_exceptions=False)
        card_id = page.get("/api/puzzle/next", params={"source": source}).json()["id"]

        def send(step, number):
            route = "answer" if "call" in step else "move" if step else "giveup"
            sent = {"sent": number} if numbered and step else {}
            return page.post(f"/api/puzzle/{route}", json={"id": card_id, **step, **sent})

        return send, steps

    return deal


def _kept():
    """What is on record of the answers, and all that the server knows about the open card."""
    state = puzzle_rating.load_state(read_only=True)
    del state["accepts"]  # what the engine said of a move is no record of an answer
    return state, _stand()[1]


@pytest.mark.parametrize("numbered", [True, False], ids=["with numbers", "no numbers"])
@pytest.mark.parametrize("name", [*DRILLS, *MORE])
def test_what_could_not_be_saved_is_judged_again_as_if_it_came_for_the_first_time(board, disk, name, numbered):  # noqa: F811
    def play(breaks):
        send, steps = board(name, numbered)
        answers = []
        for number, step in enumerate(steps, 1):
            # Each save on the way to this answer fails once: the first one at first, then the second one.
            for save in range(1, 4):
                kept, disk.saves, disk.full = _kept(), 0, save if breaks else None
                answer = send(step, number)
                if answer.status_code != 500:
                    break
                assert disk.saves == save and _kept() == kept
            disk.full = None
            answers.append((answer.status_code, answer.json()))
        assert {status for status, _ in answers} == {200}, answers
        return answers, puzzle_rating.load_state(read_only=True)

    assert play(breaks=True) == play(breaks=False)


@pytest.mark.parametrize("name", [*DRILLS, *MORE])
def test_after_the_save_nothing_can_take_the_answer_back(board, disk, name):  # noqa: F811
    def play(saves=None):
        send, steps = board(name)
        counted = []
        for number, step in enumerate(steps, 1):
            # After the last save of this request the file can't be read any more.
            disk.saves, disk.unreadable = 0, saves[number - 1] or None if saves else None
            answer = send(step, number)
            assert answer.status_code == 200, answer.text
            counted.append(disk.saves)
        disk.unreadable = None
        return counted, puzzle_rating.load_state(read_only=True)

    saves, state = play()
    assert play(saves) == (saves, state)


@pytest.mark.parametrize("name, source", [("tactic", "scan"), ("safety", "safety")])
def test_a_card_is_not_open_while_the_size_of_its_day_could_not_be_saved(board, disk, name, source):  # noqa: F811
    board(name)
    page = TestClient(create_app(), raise_server_exceptions=False)
    kept, disk.saves, disk.full, disk.unreadable = _kept(), 0, 1, 2
    asked = [page.get("/api/puzzle/next", params={"source": source}).status_code]
    assert _kept() == kept
    asked.append(page.get("/api/puzzle/next", params={"source": source}).status_code)
    assert asked == [500, 200]


@pytest.mark.parametrize("name", ["tactics", "tactics, missed twice", "tactics, solution after a miss"])
def test_a_move_in_tactics_is_saved_at_once_with_all_that_is_kept_of_it(board, disk, name):  # noqa: F811
    send, steps = board(name)
    for number, step in enumerate(steps, 1):
        disk.saves = 0
        answer = send(step, number).json()
        (entry,) = puzzle_rating.load_state()["history"] or [None]
        assert disk.saves == (entry is not None)
        if step and not answer["correct"]:
            assert (entry["tries"], entry["tried"]) == (number, [step["uci"] for step in steps[:number]])


@pytest.mark.parametrize("numbers", [(1, 2), (None, None)], ids=["new numbers", "no numbers"])
def test_the_same_wrong_move_counts_again_if_it_was_played_again(client, monkeypatch, numbers):  # noqa: F811
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: [_puzzle("made-up", *FORK)])
    client.get("/api/puzzle/next")
    for sent in numbers:
        client.post("/api/puzzle/move", json={"id": "made-up", "uci": "g1h1", "sent": sent})
    assert puzzle_session.get_current().attempts == 2
    assert len(puzzle_session.get_current().tried) == 2


def test_a_refusal_is_not_kept_so_the_number_is_free_again(own_games, monkeypatch):  # noqa: F811
    client, _ = own_games  # noqa: F811
    body = {"id": _serve_own(client, monkeypatch, fen=START, played="a2a3"), "uci": "b2b3", "sent": 1}
    monkeypatch.setattr(routes_puzzles, "_has_engine", lambda: False)
    for _ in range(2):
        refused = client.post("/api/puzzle/move", json=body)
        assert refused.status_code == 409 and refused.json()["needs_engine"]
    monkeypatch.setattr(routes_puzzles, "_has_engine", lambda: True)
    judged = client.post("/api/puzzle/move", json=body)
    assert judged.status_code == 200 and judged.json()["win_swing"] == 40.0


def test_numbers_belong_to_one_card(client, monkeypatch):  # noqa: F811
    for card_id in ("first", "second"):
        monkeypatch.setattr(puzzles, "_merged_pool", lambda: [_puzzle(card_id, *FORK)])
        client.get("/api/puzzle/next")
        for number, uci in enumerate(("d5c7", "c7a8")):
            assert client.post("/api/puzzle/move", json={"id": card_id, "uci": uci, "sent": number}).json()["correct"]
    assert [entry["id"] for entry in puzzle_rating.load_state()["history"]] == ["first", "second"]


class Door:
    """A lock that tells who knocks."""

    def __init__(self):
        self.lock, self.knocked = threading.Lock(), threading.Semaphore(0)

    def __enter__(self):
        self.knocked.release()
        self.lock.acquire()

    def __exit__(self, *_):
        self.lock.release()


@pytest.mark.parametrize("dealt", [1, 2], ids=["the same showing", "dealt again"])
def test_what_comes_again_while_the_first_is_still_judged_waits_for_its_answer(client, monkeypatch, dealt):  # noqa: F811
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: [_puzzle("made-up", *FORK)])
    client.get("/api/puzzle/next")
    prog = puzzle_session.get_current()
    prog.judging = door = Door()
    judging, go_on, judged, answers = threading.Event(), threading.Event(), [], []
    judge = puzzles.validate_step

    def slow(*args):
        judged.append(args[-1])
        judging.set()
        assert go_on.wait(PATIENCE)
        return judge(*args)

    monkeypatch.setattr(puzzles, "validate_step", slow)
    body = routes_puzzles.MoveBody(id="made-up", uci="d5c7", sent=1)
    senders = [threading.Thread(target=lambda: answers.append(routes_puzzles.puzzle_move(body).body)) for _ in range(2)]
    senders[0].start()
    assert door.knocked.acquire(timeout=PATIENCE) and judging.wait(PATIENCE)
    # Meanwhile another page asks for a card and gets the same one.
    for _ in range(1, dealt):
        client.get("/api/puzzle/next")
    senders[1].start()
    assert door.knocked.acquire(timeout=PATIENCE) and not answers
    go_on.set()
    for sender in senders:
        sender.join(PATIENCE)
    assert len(answers) == 2 and answers[0] == answers[1]
    assert judged == ["d5c7"] and (prog.ply_index, len(prog.tried)) == (3, 1)


@pytest.mark.parametrize("first", ["came before", "comes after", "got lost"])
def test_the_moves_of_a_page_that_is_closed_are_recorded_in_their_order(client, monkeypatch, first):  # noqa: F811
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: [_puzzle("made-up", *FORK)])
    client.get("/api/puzzle/next")
    moves = [{"id": "made-up", "uci": uci, "sent": number} for number, uci in enumerate(("d5c7", "c7a8"), 1)]
    # The first move was sent when it was played. The page doesn't know if it has arrived, so it sends it with the others.
    if first == "came before":
        client.post("/api/puzzle/move", json=moves[0])
    last = client.post("/api/puzzle/moves", json={"moves": moves})
    assert last.status_code == 200 and last.json()["is_complete"]
    stand = _stand()
    if first == "comes after":
        assert client.post("/api/puzzle/move", json=moves[0]).json()["opponent_reply_uci"] == "e8d7"
    assert _stand() == stand
    assert [entry["result"] for entry in puzzle_rating.load_state()["history"]] == [1.0]
    assert [tried["uci"] for tried in puzzle_session.get_current().tried] == ["d5c7", "c7a8"]


@pytest.mark.parametrize("dealt", [1, 2], ids=["the same showing", "dealt again"])
def test_a_hint_that_comes_again_counts_once(client, monkeypatch, dealt):  # noqa: F811
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: [_puzzle("made-up", *FORK)])
    client.get("/api/puzzle/next")
    asked = {"id": "made-up", "sent": 1}
    hint = client.post("/api/puzzle/hint", json=asked).json()
    assert hint["from_square"] == "d5" and puzzle_session.get_current().hints_used == 1
    for _ in range(1, dealt):
        client.get("/api/puzzle/next")
    first, last = ({"id": "made-up", "uci": uci, "sent": number} for number, uci in enumerate(("d5c7", "c7a8"), 2))
    client.post("/api/puzzle/moves", json={"moves": [asked, first]})
    assert client.post("/api/puzzle/hint", json=asked).json() == hint
    assert client.post("/api/puzzle/move", json=last).json()["rating"]["rated"] is (dealt == 2)
    assert puzzle_session.get_current().hints_used == 2 - dealt
    # A new number is a new hint.
    client.get("/api/puzzle/next")
    for sent in (4, 5):
        client.post("/api/puzzle/hint", json={**asked, "sent": sent})
    assert puzzle_session.get_current().hints_used == 2


def test_a_hint_that_waits_with_them_counts(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: [_puzzle("made-up", *FORK)])
    client.get("/api/puzzle/next")
    first, last = ({"id": "made-up", "uci": uci, "sent": number} for number, uci in enumerate(("d5c7", "c7a8")))
    answer = client.post("/api/puzzle/moves", json={"moves": [first, {"id": "made-up"}, last]}).json()
    assert answer["is_complete"] and answer["rating"]["rated"] is False
    assert puzzle_session.get_current().hints_used == 1


def test_a_hint_that_is_refused_stops_none_of_them(scan):  # noqa: F811
    client, cards, _ = scan  # noqa: F811
    cards[:] = [SCAN_FORK]
    card_id = client.get("/api/puzzle/next?source=scan").json()["id"]
    client.post("/api/puzzle/answer", json={"id": card_id, "call": "tactic"})
    first, last = ({"id": card_id, "uci": uci, "sent": number} for number, uci in enumerate(("b5c7", "c7a8")))
    assert client.post("/api/puzzle/moves", json={"moves": [first, {"id": card_id}, last]}).json()["result"]["ok"]


def test_after_a_move_that_is_refused_the_others_are_not_taken(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: [_puzzle("made-up", *FORK)])
    client.get("/api/puzzle/next")
    moves = [{"id": card_id, "uci": "g1h1", "sent": number} for number, card_id in enumerate(("another", "made-up"))]
    assert client.post("/api/puzzle/moves", json={"moves": moves}).status_code == 409
    assert client.post("/api/puzzle/moves", json={"moves": []}).json() == {}
    assert puzzle_session.get_current().tried == []
