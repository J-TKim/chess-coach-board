"""One file, state.json, holds all that the exercises have on record. Each change is made on what the file holds at that
moment, so two requests at the same time keep what both of them store. A request whose record can't be read or saved fails:
the file stays as it is, and nothing looks kept that is not.
Every position, game and id is made up: no engine, no network."""
from __future__ import annotations

import errno
import json
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from server import config, mcp_server
from server.core import (
    puzzle_books, puzzle_flow, puzzle_mistakes, puzzle_rating, puzzle_scan, puzzle_session, puzzle_storm, puzzles,
)
from server.web.app import create_app
from test_deck_flow import START, _history, _mistake, _record, _verdict, board as own_games, interleave  # noqa: F401
from test_engine_sweep import PATIENCE
from test_puzzle_books import problem, write
from test_puzzle_clue import FORK, WRONG, _puzzle

TODAY = "2026-12-10"  # the day on which `own_games` deals
NOTED = {"due": 3, "new": 2}


@pytest.fixture
def disk(monkeypatch):
    """The disk under the state file. It counts the saves. The save with the number `full` fails, and so does every read
    once there were `unreadable` saves."""
    disk = SimpleNamespace(saves=0, full=None, unreadable=None)
    replace = os.replace

    def put(source, target):
        if target == puzzle_rating._state_path():
            disk.saves += 1
            if disk.saves == disk.full:
                raise OSError(errno.ENOSPC, "No space left on device")
        replace(source, target)

    def read(file, *args, **options):
        if disk.unreadable is not None and disk.saves >= disk.unreadable:
            raise PermissionError(errno.EACCES, "locked by another process")
        return open(file, *args, **options)

    monkeypatch.setattr(os, "replace", put)
    monkeypatch.setattr(puzzle_rating, "open", read, raising=False)
    return disk


@pytest.fixture
def page(own_games, monkeypatch):  # noqa: F811
    """A page with a card of Tactics open. Like a browser it gets a 500 when the server breaks."""
    # One deal in five would look for a card from the own games first, at random.
    monkeypatch.setattr(config, "PUZZLE_MISTAKE_INTERLEAVE", False)
    _pool(monkeypatch, "open-card")
    page = TestClient(create_app(), raise_server_exceptions=False)
    assert page.get("/api/puzzle/next").json()["id"] == "open-card"
    return page


def _pool(monkeypatch, *ids):
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: [_puzzle(puzzle_id, *FORK) for puzzle_id in ids])


def _bytes():
    with open(puzzle_rating._state_path(), "rb") as fh:
        return fh.read()


def _on_file():
    return json.loads(_bytes())


def _folder():
    return os.listdir(os.path.dirname(puzzle_rating._state_path()))


# --- a file that can't be read or saved -----------------------------------------------------------

def _move(page):
    return page.post("/api/puzzle/move", json={"id": "open-card", "uci": WRONG})


def _run(page):
    """A Storm run with one puzzle solved."""
    assert page.post("/api/puzzle/storm/start").json()["active"]
    for uci in ("d5c7", "c7a8"):
        answer = page.post("/api/puzzle/storm/move", json={"uci": uci}).json()
    assert answer["solved"] and answer["score"] == 1


ASKED = {
    "config": lambda page: page.get("/api/puzzle/config"),
    "state": lambda page: page.get("/api/puzzle/state"),
    "current": lambda page: page.get("/api/puzzle/current"),
    "next": lambda page: page.get("/api/puzzle/next"),
    "next, own games": lambda page: page.get("/api/puzzle/next?source=your_games"),
    "move": _move,
    "solution": lambda page: page.post("/api/puzzle/giveup", json={"id": "open-card"}),
    "storm": lambda page: page.post("/api/puzzle/storm/start"),
    "storm bests": lambda page: page.get("/api/puzzle/storm/state"),
}


@pytest.mark.parametrize("asked", ASKED)
def test_a_file_that_cannot_be_read_stays_and_the_next_request_works(page, disk, asked):
    puzzle_rating.update_state(lambda state: state.update(seen_ids=["open-card", "earlier"]))
    before, written, disk.unreadable = _on_file(), _bytes(), 0
    failed = ASKED[asked](page)
    assert failed.status_code == 500 and "correct" not in failed.text
    assert _bytes() == written and _folder() == ["state.json"]
    disk.unreadable = None
    assert ASKED[asked](page).status_code == 200
    # A fresh state would have a seed of its own.
    assert _on_file()["user_seed"] == before["user_seed"] and "earlier" in _on_file()["seen_ids"]


def test_a_reader_that_changes_nothing_gets_a_fresh_state_when_the_file_cannot_be_read(page, disk):
    puzzle_rating.update_state(lambda state: state.update(rating=1873.0))
    disk.unreadable = 0
    assert puzzle_rating.load_state(read_only=True)["rating"] == 1500.0
    for path in ("day", "preview?source=scan", "books"):
        assert page.get(f"/api/puzzle/{path}").status_code == 200
    disk.unreadable = None
    assert _on_file()["rating"] == 1873.0


def test_a_broken_file_that_cannot_be_moved_aside_stays(page):
    with open(puzzle_rating._state_path(), "w", encoding="utf-8") as fh:
        fh.write("{not json")

    def stuck(source, target):
        assert source == puzzle_rating._state_path() and ".bak-" in target, "the broken file is written over"
        raise PermissionError(errno.EACCES, "locked by another process")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "replace", stuck)
        for ask in (ASKED["config"], _move):
            assert ask(page).status_code == 500
        assert puzzle_rating.load_state(read_only=True)["rating"] == 1500.0
    assert _bytes() == b"{not json" and _folder() == ["state.json"]
    # It can be moved now, and the exercises go on with a fresh state.
    assert ASKED["config"](page).status_code == 200
    assert sorted(name.split("-")[0] for name in _folder()) == ["state.json", "state.json.bak"]


def _full(*args, **options):
    raise OSError(errno.ENOSPC, "No space left on device")


@pytest.mark.parametrize("module, name", [
    (os, "makedirs"), (tempfile, "mkstemp"), (json, "dumps"), (os, "fsync"), (os, "replace"),
], ids=["folder", "temporary file", "writing", "flushing", "renaming"])
def test_a_save_that_fails_leaves_the_old_file_and_no_other(module, name):
    puzzle_rating.save_state({**puzzle_rating._default_state(), "rating": 1873.0})
    before = _on_file()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(module, name, _full)
        with pytest.raises(Exception, match="could not be saved") as failure:
            puzzle_rating.save_state({**before, "rating": 1.0})
    # The engine's and the network's failures are OSError and RuntimeError, and many places answer those themselves.
    assert type(failure.value) is puzzle_rating.StateError and not isinstance(failure.value, (OSError, RuntimeError))
    assert isinstance(failure.value.__cause__, OSError)
    assert _on_file() == before and _folder() == ["state.json"]


def test_the_first_start_fails_too_when_nothing_can_be_saved(disk):
    disk.full = 1
    with pytest.raises(puzzle_rating.StateError):
        puzzle_rating.load_state()
    assert _folder() == []
    state = puzzle_rating.load_state()
    assert _on_file() == state


def test_the_new_state_is_on_the_disk_before_it_takes_the_place_of_the_old_one(monkeypatch):
    done, flush, replace = [], os.fsync, os.replace

    def flushed(number):
        done.append(("flushed", os.fstat(number).st_size))
        flush(number)

    def replaced(source, target):
        done.append(("replaced", os.path.getsize(source)))
        replace(source, target)

    monkeypatch.setattr(os, "fsync", flushed)
    monkeypatch.setattr(os, "replace", replaced)
    puzzle_rating.save_state(puzzle_rating._default_state())
    size = os.path.getsize(puzzle_rating._state_path())
    assert size and done == [("flushed", size), ("replaced", size)]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_page_says_so_when_the_server_breaks_and_asks_again():
    subprocess.run(["node", Path(__file__).parent / "js/server_errors.mjs"], check=True, timeout=30)


# --- two requests at the same time ------------------------------------------------------------------

def test_only_one_place_saves_the_state():
    server = Path(mcp_server.__file__).parent
    assert [path.name for path in server.rglob("*.py") if "save_state(" in path.read_text(encoding="utf-8")] == ["puzzle_rating.py"]


def _while_it_chooses(monkeypatch, module, name, ask, meanwhile):
    """What `ask` gets. It has read the state, and `name`, which chooses its card, waits until `meanwhile` is over."""
    choosing, go_on, dealt, choose = threading.Event(), threading.Event(), [], getattr(module, name)

    def slowly(*args, **options):
        choosing.set()
        assert go_on.wait(PATIENCE)
        return choose(*args, **options)

    monkeypatch.setattr(module, name, slowly)
    asking = threading.Thread(target=lambda: dealt.append(ask()), daemon=True)
    asking.start()
    try:
        assert choosing.wait(PATIENCE)
        assert not puzzle_rating._STATE_LOCK.locked(), "an answer would wait for the choice of a card"
        meanwhile()
        assert not dealt
    finally:
        go_on.set()
        asking.join(PATIENCE)
        assert not asking.is_alive(), "a thread outlives its test"
    return dealt[0]


def _another_page(page, noted):
    """Solves the open card. With `noted` a card of each kind was dealt on that page too, so the day's numbers stand, and a
    mistake was missed there."""
    def work():
        for uci in ("d5c7", "c7a8"):
            answer = page.post("/api/puzzle/move", json={"id": "open-card", "uci": uci})
            assert answer.status_code == 200
        assert answer.json()["is_complete"]
        if noted:
            puzzle_rating.update_state(lambda state: state.update(
                deck_queue={TODAY: NOTED}, mistake_recent=["another"], aliases={"another": "head"},
                seen_ids=[*state["seen_ids"], "another"], tactics_returned={TODAY: ["another"]}, books_open="another",
                practiced={"g1:white:1": {"history": [{"at": f"{TODAY}T10:00:00", "ok": False}]}},
            ))
        kept.update(_on_file())

    kept: dict = {}
    return work, kept


def _own_games(monkeypatch):
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]), _record("g2", [_mistake(1, "a2a3")], date="2026.11.21"))


def _nothing_due(monkeypatch):
    _history(monkeypatch, _record("g1", [_mistake(1, "a2a3")]))
    solved = {"g1:white:1": {"history": [{"at": "2026-12-09T10:00:00", "ok": True}]}}
    puzzle_rating.update_state(lambda state: state.update(practiced=solved))


def _in_tactics(monkeypatch):
    _own_games(monkeypatch)
    interleave(monkeypatch, START)


def _tactics(monkeypatch):
    _pool(monkeypatch, "open-card", "new")


def _missed_before(monkeypatch):
    _pool(monkeypatch, "open-card", "new", "old")
    missed = {"id": "old", "puzzle_rating": 1300.0, "result": 0, "rated": True, "rating_after": 1500.0,
              "date": "2026-12-01T12:00:00Z"}
    puzzle_rating.update_state(lambda state: state.update(history=[missed], seen_ids=["old", "open-card"]))
    monkeypatch.setattr(puzzle_rating, "_training_day", lambda: TODAY)
    monkeypatch.setattr(puzzle_mistakes, "next_place", lambda *args: (0, "old"))


def _book(monkeypatch):
    write(problem("a1"), problem("a2"))


def _card_kept(state, dealt):
    state["mistake_recent"].append("g2:white:1")
    state["aliases"]["g1:white:1"] = "g2:white:1"
    state["deck_queue"].setdefault(TODAY, {"due": 0, "new": 1})
    assert dealt["id"] == "g2:white:1"


def _note_kept(state, dealt):
    state["deck_queue"].setdefault(TODAY, {"due": 0, "new": 0})
    assert "id" not in dealt and dealt["deck"] == puzzle_mistakes.deck_status(state)


def _seen_kept(state, dealt):
    state["seen_ids"].append("new")
    assert dealt["id"] == "new"


def _return_kept(state, dealt):
    state["seen_ids"].remove("old")
    state["seen_ids"].append("old")
    state["tactics_returned"] = {TODAY: [*state["tactics_returned"].get(TODAY, []), "old"]}
    assert dealt["id"] == "old"


def _problem_kept(state, dealt):
    state["books_open"] = "books-a1"
    assert dealt["id"] == "books-a1"


CHOICES = {
    "own games": (_own_games, puzzle_mistakes, "build_deck", {"source": "your_games"}, _card_kept),
    "own games, nothing due": (_nothing_due, puzzle_mistakes, "build_deck", {"source": "your_games"}, _note_kept),
    "own games in Tactics": (_in_tactics, puzzle_mistakes, "build_deck", {}, _card_kept),
    "tactics": (_tactics, puzzles, "next_puzzle", {}, _seen_kept),
    "a tactic that comes back": (_missed_before, puzzle_flow, "returning_puzzle", {}, _return_kept),
    "a problem of a book": (_book, puzzle_books, "next_card", {"source": "books"}, _problem_kept),
}
DEALS = [(choice, "web") for choice in CHOICES] + [
    # The chat tool has no books, and deals no own games in Tactics.
    (choice, "mcp") for choice in CHOICES if choice not in ("a problem of a book", "own games in Tactics")
]


@pytest.mark.parametrize("noted", [False, True], ids=["first card of the day", "after another card"])
@pytest.mark.parametrize("choice, caller", DEALS)
def test_an_answer_that_comes_while_a_card_is_chosen_stays(page, monkeypatch, choice, caller, noted):
    prepare, module, name, params, change = CHOICES[choice]
    prepare(monkeypatch)
    other = TestClient(create_app())
    meanwhile, kept = _another_page(page, noted)
    ask = (lambda: other.get("/api/puzzle/next", params=params).json()) if caller == "web" else (lambda: mcp_server.next_puzzle(**params))
    dealt = _while_it_chooses(monkeypatch, module, name, ask, meanwhile)
    assert [entry["id"] for entry in kept["history"]][-1] == "open-card" and kept["history"][-1]["result"] == 1
    change(kept, dealt)
    assert _on_file() == kept
    if dealt.get("source") == "your_games":
        assert dealt["your_rating"] == round(kept["rating"]), "the rating after the answer of the other page"


def _right_after_the_read(monkeypatch, work):
    """Does `work`, and files an answer of another drill as soon as the state was read for it. If the lock is held for the
    change then, that answer waits its turn. If not, it is on file before the work goes on."""
    read, others = puzzle_rating.load_state, []

    def file_another():
        puzzle_rating.update_state(lambda state: puzzle_scan._file(state, "scan", "another", {"at": f"{TODAY}T12:00:00", "ok": True}))

    def load_state(*args, **options):
        state, held = read(*args, **options), puzzle_rating._STATE_LOCK.locked()
        if not others:
            others.append(threading.Thread(target=file_another, daemon=True))
            others[0].start()
            if not held:
                others[0].join(PATIENCE)
        return state

    monkeypatch.setattr(puzzle_rating, "load_state", load_state)
    try:
        work()
    finally:
        monkeypatch.setattr(puzzle_rating, "load_state", read)
        for other in others:
            other.join(PATIENCE)
            assert not other.is_alive(), "a thread outlives its test"
    assert others, "nothing was read"


def _time_over():
    puzzle_storm.get_run().deadline = 0


def _last_seconds():
    puzzle_storm.get_run().deadline -= 175


def _entry(state):
    return [(entry["id"], entry["result"]) for entry in state["history"]]


def _high(state):
    return state["storm_high"], state["storm_best_combo"]


# What comes before, the request, and what it has to leave on file.
WRITES = {
    "a wrong move": (None, _move, _entry, [("open-card", 0)]),
    "the solution": (None, ASKED["solution"], _entry, [("open-card", 0)]),
    "the chat tool": (None, lambda page: mcp_server.solve_puzzle("d5c7 c7a8", explain=False), _entry, [("open-card", 1)]),
    "a card of Books": (
        lambda page: write(problem("a1")), lambda page: page.get("/api/puzzle/next?source=books"),
        lambda state: state["books_open"], "books-a1"),
    "a start of Storm": (None, ASKED["storm"], lambda state: state["daily_streak"], 1),
    "a start in a run": (_run, ASKED["storm"], _high, (1, 1)),
    "the end of a run": (_run, lambda page: page.post("/api/puzzle/storm/end"), _high, (1, 1)),
    "the next puzzle when the time is over": (
        lambda page: (_run(page), _time_over()), lambda page: page.get("/api/puzzle/storm/next"), _high, (1, 1)),
    "a wrong move in the last seconds": (
        lambda page: (_run(page), page.get("/api/puzzle/storm/next"), _last_seconds()),
        lambda page: page.post("/api/puzzle/storm/move", json={"uci": WRONG}), _high, (1, 1)),
}


@pytest.fixture
def no_run(monkeypatch):
    monkeypatch.setattr(puzzle_storm, "_RUN", None)


@pytest.mark.parametrize("name", WRITES)
def test_an_answer_that_comes_right_after_the_state_was_read_stays(page, no_run, monkeypatch, name):
    before, ask, part, expected = WRITES[name]
    if before:
        before(page)
    if name != "a start of Storm":
        puzzle_rating.update_state(lambda state: state.update(storm_high=0, storm_best_combo=0))
    _right_after_the_read(monkeypatch, lambda: ask(page))
    state = _on_file()
    assert list(state["quizzes"]["scan"]) == ["another"]
    assert part(state) == expected


# --- a request that could not save comes again ---------------------------------------------------------

@pytest.mark.parametrize("choice, caller", DEALS)
def test_a_card_that_could_not_be_noted_is_not_open_and_comes_when_it_is_asked_for_again(page, disk, monkeypatch, choice, caller):
    prepare, _, _, params, change = CHOICES[choice]
    prepare(monkeypatch)
    # The first save fails. After the second one the file can't be read any more, and that takes nothing back.
    before, disk.saves, disk.full, disk.unreadable = _on_file(), 0, 1, 2
    card = puzzle_session.get_current()

    def ask():
        if caller == "web":
            return page.get("/api/puzzle/next", params=params)
        return mcp_server.next_puzzle(**params)

    if caller == "web":
        assert ask().status_code == 500
    else:
        with pytest.raises(puzzle_rating.StateError):
            ask()
    assert _on_file() == before
    assert puzzle_session.get_current() is card and not card.stop.is_set()
    dealt = ask() if caller == "mcp" else ask().json()
    change(before, dealt)
    assert _on_file() == before and disk.saves == 2


@pytest.mark.parametrize("moves, source", [
    (WRONG, None), ("d5c7 c7a8", None), ("d2d4", "your_games"), ("e2e4", "your_games"),
], ids=["tactics, wrong", "tactics, right", "own games, wrong", "own games, right"])
def test_the_chat_tool_judges_a_move_again_that_could_not_be_saved(page, disk, monkeypatch, moves, source):
    if source:
        _own_games(monkeypatch)
        mcp_server.next_puzzle(source=source)
        _verdict(fen=START)
    before, card = _on_file(), puzzle_session.get_current()
    known = {**vars(card), "puzzle": dict(card.puzzle), "tried": []}
    disk.saves, disk.full, disk.unreadable = 0, 1, 2
    with pytest.raises(puzzle_rating.StateError, match="could not be saved"):
        mcp_server.solve_puzzle(moves, explain=False)
    assert _on_file() == before and vars(card) == known and not card.stop.is_set()
    answer = mcp_server.solve_puzzle(moves, explain=False)
    right = moves in ("d5c7 c7a8", "e2e4")
    assert (answer["correct"], answer["is_complete"], card.attempts) == (right, right, int(not right))
    state = _on_file()
    (attempt,) = state["practiced"]["g2:white:1"]["history"] if source else state["history"]
    assert (attempt["ok"] if source else attempt["result"]) == right


def _ends_it(page):
    return page.post("/api/puzzle/storm/end")


FINISHES = {
    "end": (None, _ends_it),
    "time over": (_time_over, lambda page: page.get("/api/puzzle/storm/next")),
    "late move": (_time_over, lambda page: page.post("/api/puzzle/storm/move", json={"uci": WRONG})),
    "last move": (_last_seconds, lambda page: page.post("/api/puzzle/storm/move", json={"uci": WRONG})),
}


@pytest.mark.parametrize("finish", FINISHES)
def test_a_run_whose_result_could_not_be_saved_ends_when_it_is_asked_again(page, no_run, disk, finish):
    before, ask = FINISHES[finish]
    _run(page)
    page.get("/api/puzzle/storm/next")
    if before:
        before()
    card = puzzle_session.get_current()
    disk.saves, disk.full, disk.unreadable = 0, 1, 2
    assert ask(page).status_code == 500
    assert not puzzle_storm.get_run().ended and puzzle_session.get_current() is card
    assert _on_file()["storm_high"] == 0
    result = ask(page).json()
    assert (result["active"], result["ended"], result["remaining"]) == (False, True, 0.0)
    assert (result["score"], result["high"], result["new_high"], result["previous_high"]) == (1, 1, True, 0)
    assert result["misses"] == (finish == "last move") and len(result["log"]) == 1 + result["misses"]
    assert _high(_on_file()) == (1, 1) and puzzle_session.get_current() is None


def test_a_start_that_could_not_be_saved_starts_no_run(page, no_run, disk):
    _run(page)
    left = puzzle_storm.get_run()
    puzzle_rating.update_state(lambda state: state.update(last_active_date="", daily_streak=0))
    # The start ends the run before it, and then it counts the day.
    for save, high, ended in ((1, 0, False), (2, 1, True)):
        disk.saves, disk.full = 0, save
        assert ASKED["storm"](page).status_code == 500
        assert puzzle_storm.get_run() is left and left.ended is ended
        assert (_on_file()["storm_high"], _on_file()["daily_streak"]) == (high, 0)
    disk.saves, disk.full = 0, None
    assert ASKED["storm"](page).json()["active"]
    run = puzzle_storm.get_run()
    assert run is not left and (run.previous_high, run.score) == (1, 0)
    assert _on_file()["daily_streak"] == 1 and disk.saves == 1
