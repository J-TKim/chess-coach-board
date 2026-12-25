"""Missed puzzles of Tactics come back: which ones, when, at which places of the day, and what the answers tell.
Every puzzle and id is made up: no engine, no network."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from server import config, mcp_server
from server.core import puzzle_mistakes, puzzle_rating, puzzle_session
from server.core import puzzles as puzzles_mod
from server.web import routes_puzzles
from test_puzzle_clue import client, clock  # noqa: F401
from test_puzzles import rated_pool
from test_web_puzzles import _next

NEW = 60
TODAY = "2026-12-17T12:00"
WRONG = "g1h1"


def _filed(puzzle_id, at, result=0, **more):
    date = datetime.fromisoformat(at).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"id": puzzle_id, "puzzle_rating": 1300.0, "result": result, "rated": True, "rating_after": 1500.0,
            "date": date, **more}


@pytest.fixture
def past(client, clock, monkeypatch):  # noqa: F811
    """A state with these answers, in a pool with enough new puzzles. Every answered puzzle was seen."""
    def past(*history, at=TODAY, gone=(), ratings={}, **state):
        clock(at)
        ids = dict.fromkeys(entry["id"] for entry in history)
        (known, *_), new = rated_pool(r1300=1), rated_pool(r1300=NEW)
        pool = [*new, *(
            {**known, "id": puzzle_id, "rating": ratings.get(puzzle_id, 1300)} for puzzle_id in ids if puzzle_id not in gone
        )]
        monkeypatch.setattr(puzzles_mod, "_merged_pool", lambda: pool)
        puzzle_rating.save_state({
            **puzzle_rating._default_state(), "user_seed": 7, "seen_ids": list(ids), "history": list(history), **state,
        })

    return past


def _solution():
    prog = puzzle_session.get_current()
    return prog.puzzle["moves"][prog.ply_index]


def _answer(client, puzzle_id, *steps):  # noqa: F811
    for step in steps or ["right"]:
        route, body = step, {"id": puzzle_id}
        if step in ("right", "wrong"):
            route, body["uci"] = "move", _solution() if step == "right" else WRONG
        response = client.post(f"/api/puzzle/{route}", json=body)
        assert response.status_code == 200
    return response.json()


def _day(client, count=10, params=None, caller="web", steps=("right",)):  # noqa: F811
    """The ids of the next puzzles of the day, when each one is solved."""
    dealt = []
    for _ in range(count):
        dealt.append(_next(client, caller, params or {})["id"])
        _answer(client, dealt[-1], *steps)
    return dealt


def _deal(client, wanted, caller="web"):  # noqa: F811
    """Solve the puzzles of the day until this one is dealt."""
    for _ in range(10):
        if _next(client, caller, {})["id"] == wanted:
            return
        _answer(client, puzzle_session.get_current().id)
    raise AssertionError(f"{wanted} did not come")


def _back(dealt):
    return [puzzle_id for puzzle_id in dealt if not puzzle_id.startswith("r1300")]


def _entries(puzzle_id):
    return [entry for entry in puzzle_rating.load_state()["history"] if entry["id"] == puzzle_id]


@pytest.mark.parametrize("today, last_try, back", [
    ("2026-12-17T12:00", "2026-12-14T03:00", True),
    ("2026-12-17T12:00", "2026-12-15T02:59", True),
    ("2026-12-17T12:00", "2026-12-15T03:00", False),
    ("2026-12-17T12:00", "2026-12-17T09:00", False),
    ("2026-12-17T03:00", "2026-12-14T23:59", True),
    ("2026-12-17T02:59", "2026-12-14T02:59", True),
    ("2026-12-17T02:59", "2026-12-14T03:00", False),
    ("2026-12-17T12:00", "2026-03-01T12:00", True),
])
def test_a_missed_puzzle_comes_back_from_the_third_training_day_on(client, past, today, last_try, back):  # noqa: F811
    past(_filed("old", last_try), at=today)
    assert _back(_day(client)) == ["old"] * back


@pytest.mark.parametrize("caller", ["web", "mcp"])
@pytest.mark.parametrize("due", [0, 1, 3, 4, 6])
def test_at_most_four_of_the_first_ten_come_back_the_one_missed_longest_ago_first(client, past, due, caller):  # noqa: F811
    # The order in the history is by the first try. What counts is the last one.
    first = [_filed(f"old-{n}", f"2026-11-{n + 10}T12:00") for n in range(due)]
    last = [_filed(f"old-{n}", f"2026-12-0{9 - n}T12:00") for n in reversed(range(due))]
    past(*first, *last)
    dealt = _day(client, 30, caller=caller)
    assert _back(dealt) == _back(dealt[:10]) == [f"old-{n}" for n in reversed(range(due))][:4]
    assert len(set(dealt)) == 30


def test_the_page_and_the_chat_tool_deal_them_at_the_same_places_and_each_day_has_its_own(client, past):  # noqa: F811
    missed = [_filed("a", "2026-12-01T12:00"), _filed("b", "2026-12-02T12:00")]
    places = []
    for day in range(10, 26):
        streams = []
        for caller in ("web", "mcp"):
            past(*missed, at=f"2026-12-{day}T12:00")
            streams.append(_day(client, caller=caller))
        assert streams[0] == streams[1]
        places.append(tuple(streams[0].index(puzzle_id) for puzzle_id in "ab"))
    assert len(set(places)) > 8 and {place for pair in places for place in pair} == set(range(10))


@pytest.mark.parametrize("caller", ["web", "mcp"])
@pytest.mark.parametrize("params", [
    {"theme": "fork"}, {"weakness": True}, {"difficulty": "easier"}, {"difficulty": "harder"},
])
def test_they_come_only_in_plain_tactics(client, past, monkeypatch, params, caller):  # noqa: F811
    monkeypatch.setattr(puzzles_mod, "weakness_themes", lambda state: [])
    past(*(_filed(f"old-{n}", "2026-12-01T12:00") for n in range(4)))
    assert not _back(_day(client, params=params, caller=caller))
    assert not any("returning" in entry for entry in puzzle_rating.load_state()["history"])


@pytest.mark.parametrize("history, back", [
    pytest.param([("a", "01", 0, {"theme": "defensiveMove"})], "", id="a theme"),
    pytest.param([("a", "01", 0, {"theme": "defensiveMove"}), ("a", "02", 1, {})], "", id="a theme, then right"),
    pytest.param([("a", "01", 0, {}), ("a", "02", 1, {"theme": "fork"})], "a", id="a theme does not finish it"),
    pytest.param([("a", "01", 0, {}), ("a", "16", 0, {"theme": "fork"})], "a", id="nor does it start the wait again"),
    pytest.param([("a", "01", 0, {}), ("a", "05", 1, {})], "", id="right since then"),
    pytest.param([("a", "01", 1, {}), ("a", "05", 0, {})], "a", id="wrong since then"),
    pytest.param([("a", "01", 0, {"tries": 2, "solved": True})], "a", id="solved after a miss"),
    pytest.param([("a", "01", 0, {"rated": False})], "a", id="with a hint"),
])
def test_what_counts_is_the_last_first_try_in_tactics(client, past, history, back):  # noqa: F811
    past(*(_filed(puzzle_id, f"2026-12-{day}T12:00", result, **more) for puzzle_id, day, result, more in history))
    assert "".join(_back(_day(client))) == back


def test_a_puzzle_that_left_the_pool_leaves_its_place_to_the_next_one(client, past):  # noqa: F811
    past(*(_filed(puzzle_id, f"2026-12-0{n + 1}T12:00") for n, puzzle_id in enumerate("abcdef")), gone="bd")
    assert _back(_day(client)) == ["a", "c", "e", "f"]


@pytest.mark.parametrize("caller", ["web", "mcp"])
def test_a_puzzle_above_the_rating_waits_until_the_rating_is_there(client, past, clock, caller):  # noqa: F811
    past(_filed("hard", "2026-12-01T12:00"), _filed("easy", "2026-12-02T12:00"), ratings={"hard": 1500}, rating=1499.9)
    unrated = {"caller": caller, "steps": ("hint", "right")}
    assert _back(_day(client, **unrated)) == ["easy"]
    clock("2026-12-18T12:00")
    puzzle_rating.update_state(lambda state: state.update(rating=1500.0))
    assert _back(_day(client, **unrated)) == ["hard"]


@pytest.mark.parametrize("caller", ["web", "mcp"])
def test_nothing_before_the_answer_tells_that_a_puzzle_came_back(client, past, caller):  # noqa: F811
    past(*(_filed(f"old-{n}", "2026-12-01T12:00") for n in range(4)))
    looks = {True: [], False: []}
    for _ in range(10):
        card = _next(client, caller, {})
        body = {"id": card["id"]}
        shown = [card, client.get("/api/puzzle/current").json(), client.post("/api/puzzle/hint", json=body).json(),
                 client.get("/api/puzzle/current").json()]
        looks[bool(_back([card["id"]]))].append([{**look, "id": ""} for look in shown])
        _answer(client, card["id"])
    assert len(looks[True]) == 4 and len(looks[False]) == 6
    assert all(look == looks[True][0] for found in looks.values() for look in found)


def test_right_at_the_first_try_is_done(client, past):  # noqa: F811
    stats = {"fork": {"seen": 9, "solved": 5}}
    past(_filed("old", "2026-12-14T12:00"), rating=1450.0, rd=80.0, vol=0.05, by_theme=stats, streak=3, best_streak=3)
    _deal(client, "old")
    before, done = puzzle_rating.load_state(), len(puzzle_rating.load_state()["history"]) - 1
    assert done < 10
    assert _answer(client, "old")["rating"] == {
        "rating_before": round(before["rating"], 1), "rating_after": round(before["rating"], 1), "delta": 0.0,
        "rated": False, "streak": before["streak"] + 1,
    }
    after = puzzle_rating.load_state()
    kept = ("rating", "rd", "vol", "by_theme")
    assert [after[key] for key in kept] == [before[key] for key in kept]
    assert after["daily_streak"] == 1 and after["solved_ids"][-1] == "old"
    assert client.get("/api/puzzle/day?day=2026-12-17").json()["tactics"]["done"] == done + 1
    filed = _entries("old")[-1]
    assert filed.pop("secs") >= 0
    assert filed == {
        **_filed("old", TODAY, 1), "rated": False, "rating_after": round(before["rating"], 1), "returning": True, "tried": ["b5c6"],
    }


@pytest.mark.parametrize("steps", ["right", "wrong", "wrong right", "hint right", "wrong giveup", "giveup"])
def test_anything_but_right_at_the_first_try_comes_again_three_days_later(client, past, clock, steps):  # noqa: F811
    past(_filed("old", "2026-12-14T12:00"))
    _deal(client, "old")
    _answer(client, "old", *steps.split())
    (_, entry), solved = _entries("old"), steps == "right"
    assert (entry["result"], entry["rated"], entry["returning"]) == (int(solved), False, True)
    assert "old" not in _day(client, 12)
    for day, back in (("19", False), ("20", not solved)):
        clock(f"2026-12-{day}T12:00")
        assert _back(_day(client)) == ["old"] * back
    if not solved:
        assert client.get("/api/puzzle/day?day=2026-12-20").json()["tactics"]["clean"] == 10
        clock("2026-12-29T12:00")
        assert not _back(_day(client))


def test_a_reload_keeps_the_mark(client, past):  # noqa: F811
    past(_filed("old", "2026-12-14T12:00"))
    _deal(client, "old")
    assert client.get("/api/puzzle/current").json()["id"] == "old"
    assert _answer(client, "old")["repeat"]
    assert _entries("old")[-1]["returning"] is True


@pytest.mark.parametrize("caller", ["web", "mcp"])
def test_a_skipped_one_does_not_come_again_on_the_same_day(client, past, clock, caller):  # noqa: F811
    past(_filed("old", "2026-12-14T12:00"))
    _deal(client, "old", caller)
    assert "old" not in [_next(client, caller, {})["id"] for _ in range(5)]
    assert "old" not in _day(client, 12, caller=caller)
    assert len(_entries("old")) == 1
    clock("2026-12-18T12:00")
    assert _back(_day(client, caller=caller)) == ["old"]


def test_the_next_ones_take_the_places_of_the_skipped_ones(client, past, clock):  # noqa: F811
    past(*(_filed(puzzle_id, f"2026-12-0{n + 1}T12:00") for n, puzzle_id in enumerate("abcdef")))
    dealt, solved = [], []
    while len(solved) < 10:
        dealt.append(_next(client, "web", {})["id"])
        if dealt[-1] not in "ac":
            solved.append(dealt[-1])
            _answer(client, dealt[-1])
    assert "".join(_back(dealt)) == "abcdef" and _back(solved) == ["b", "d", "e", "f"]
    clock("2026-12-18T12:00")
    assert _back(_day(client)) == ["a", "c"]


@pytest.mark.parametrize("last_try, note", [
    ("2026-12-14T12:00", "You missed this one on Dec 14."),
    ("2026-12-14T02:59", "You missed this one on Dec 13."),
    ("2026-12-05T12:00", "You missed this one on Dec 5."),
])
def test_the_end_of_the_card_tells_the_day_of_the_miss(client, past, last_try, note):  # noqa: F811
    first = _filed("old", "2026-11-01T12:00")
    for end in ("right", "giveup"):
        past(first, _filed("old", last_try))
        _deal(client, "old")
        assert _answer(client, "old", end)["repeat"] == note
        past(first, _filed("old", last_try))
        _deal(client, "old")
        assert "repeat" not in _answer(client, "old", "wrong")
        assert _answer(client, "old", end)["repeat"] == note


@pytest.mark.parametrize("end", ["right", "giveup"])
def test_a_new_puzzle_has_no_such_note(client, past, end):  # noqa: F811
    past()
    card = _next(client, "web", {})
    assert "repeat" not in _answer(client, card["id"], end)
    assert "returning" not in _entries(card["id"])[0]


def test_the_chat_tool_tells_it_when_the_puzzle_is_over(client, past, monkeypatch):  # noqa: F811
    note = "You missed this one on Dec 14."
    line = {"fen": "r4k2/8/8/3N4/8/8/8/6K1 b - - 0 1", "moves": ["f8e8", "d5c7", "e8d7", "c7a8"]}
    for moves, told in ((["d5c7", "c7a8"], [None, note]), (["g1h1"], [note]), (["d5c7", "g1h1"], [None, note])):
        past(_filed("old", "2026-12-14T12:00"))
        pool = [{**puzzle, **(line if puzzle["id"] == "old" else {})} for puzzle in puzzles_mod._merged_pool()]
        monkeypatch.setattr(puzzles_mod, "_merged_pool", lambda pool=pool: pool)
        _deal(client, "old", "mcp")
        assert [mcp_server.solve_puzzle(move, explain=False).get("repeat") for move in moves] == told
    past()
    mcp_server.next_puzzle()
    assert "repeat" not in mcp_server.solve_puzzle(_solution(), explain=False)


def test_the_share_of_your_own_games_stays(client, past, monkeypatch):  # noqa: F811
    own = {"id": "own", "key": "own", "source": "your_games", "fen": "8/8/8/8/8/8/8/8 w - - 0 1", "best_uci": "d2d4"}
    past(*(_filed(f"old-{n}", "2026-12-01T12:00") for n in range(4)))
    monkeypatch.setattr(routes_puzzles, "_has_engine", lambda: True)
    monkeypatch.setattr(routes_puzzles, "_deck_has_work", lambda state: True)
    monkeypatch.setattr(puzzle_mistakes, "next_mistake_puzzle", lambda *args, **options: dict(own))
    monkeypatch.setattr(puzzle_mistakes, "deck_status", lambda *args: {"due": 1, "new": 0, "cards": 1})
    monkeypatch.setattr(config, "PUZZLE_MISTAKE_INTERLEAVE", True)
    dealt = []
    for n in range(20):
        monkeypatch.setattr(config, "PUZZLE_MISTAKE_INTERLEAVE_PROB", n % 2)
        dealt.append(_next(client, "web", {})["id"])
        if dealt[-1] != "own":
            _answer(client, dealt[-1])
    assert dealt[1::2] == ["own"] * 10 and len(_back(dealt[::2])) == 4
