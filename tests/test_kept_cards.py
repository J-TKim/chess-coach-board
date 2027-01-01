"""The cards of a game in the Tactics and the Safety pool are kept (`dataset.derived`) until something they are made
from changes, so a new game costs the work for that game and not for all of them. Engine-free: every game is made up."""
from __future__ import annotations

import dataclasses
import datetime
from collections import Counter

import pytest

from server import config
from server.core import history, puzzle_safety, puzzle_scan
from server.insights import dataset, principles
from server.insights.tactic_cards import tactic_pool
from test_history_cache import _keep
from test_safety_flow import italian_game, scholar_game
from test_tactic_cards import fork_game, found_mate, game, missed_knight

LINK = "https://www.chess.com/game/live/"


def quiet_italian():
    # The stored line ends before White's knight falls. Only the engine's reply 9...hxg5 shows that it does.
    game = italian_game()
    game.session.timeline[17]["best_uci"] = "g8h8"
    game.session.all_moves[-1].comment = "Played line: Kh8 h4 hxg5."
    return game


def missed_twice():
    # The knight on d4 is loose for two moves, and White takes it at neither.
    return game(0, ["e4", "Nc6", "Nf3", "Nd4", "a3", "a6", "h3"], best={5: "Nxd4", 7: "Nxd4"},
                lines={5: ["f3d4"], 7: ["f3d4"]}, drops={5: ("mistake", 15.0), 7: ("mistake", 15.0)})


def mix():
    # Both colours, with and without a link, a game with two cards for each pool, and the same fork missed in one game and
    # played in another.
    games = [
        missed_twice(), found_mate(), fork_game(2, "black", played="Nf6"), fork_game(3), fork_game(4, played="a3"),
        italian_game(), scholar_game(), quiet_italian(),
    ]
    return [stamped(game, number, url=f"{LINK}{700 + number}" if number % 2 else "") for number, game in enumerate(games)]


def stamped(game, number, **changes):
    return dataclasses.replace(game, game_id=f"made-up-{number}", stamp=("made up", number), **changes)


def fresh(games):
    return [dataclasses.replace(game, stamp=None) for game in games]


def tactics(games, replies):
    return tactic_pool(games)


REPLIES = {("made-up-7", "white", 17): ["h6g5"], ("made-up-5", "white", 17): [], ("another game", "white", 17): ["a7a6"]}
POOLS = pytest.mark.parametrize("pool", [tactics, puzzle_safety.safety_pool], ids=["tactics", "safety"])


@pytest.fixture(autouse=True)
def _nothing_kept(monkeypatch):
    monkeypatch.setattr(dataset, "_DERIVED", {})


@pytest.fixture
def built(monkeypatch):
    # The games whose cards are worked out: both pools look at the moves of a game once.
    games = []
    for module, name in ((principles, "user_moves"), (puzzle_safety, "unsafe_candidates")):
        work = getattr(module, name)
        monkeypatch.setattr(module, name, lambda game, *rest, work=work: games.append(game.game_id) or work(game, *rest))
    return games


@POOLS
@pytest.mark.parametrize("replies", [None, {}, REPLIES], ids=["no replies", "empty", "replies"])
def test_kept_cards_give_the_same_pool(pool, replies):
    for games in (mix()[:-1], mix()[:-1], mix(), mix()):  # from the start, again, after one more game, again
        # repr compares deeply: the order of the cards and of their keys counts, and a tuple is not a list.
        assert repr(pool(games, replies)) == repr(pool(fresh(games), replies))
    cards, counts = pool(mix(), replies)
    assert {card["color"] for card in cards} == {"white", "black"} and len({bool(card["game_url"]) for card in cards}) == 2
    assert max(Counter(card["game"] for card in cards).values()) == 2
    assert any(counts)


@POOLS
def test_a_new_game_is_the_only_one_worked_out(pool, built):
    pool(mix()[:-1], REPLIES)
    assert sorted(built) == [f"made-up-{number}" for number in range(7)]
    built.clear()
    pool(mix(), REPLIES)
    assert built == ["made-up-7"]
    pool(mix(), REPLIES)
    assert built == ["made-up-7"]


def test_a_new_reply_is_work_for_the_safety_cards_of_its_game_only(built):
    tactic_pool(mix())
    _, without = puzzle_safety.safety_pool(mix(), {})
    for reply, held in ((["h6g5"], {}), ([], {"dropped": 1})):  # a line, then another answer for the same move: no line
        built.clear()
        replies = {("made-up-7", "white", 17): reply, ("made-up-7", "white", 15): ["a7a6"]}
        found = puzzle_safety.safety_pool(mix(), replies)
        assert built == ["made-up-7"]
        assert found == puzzle_safety.safety_pool(fresh(mix()), replies)
        assert found[1] == without - Counter(engine=1) + Counter(held)
        built.clear()
        assert puzzle_safety.safety_pool(mix(), dict(reversed(replies.items()))) == found
        tactic_pool(mix())
        assert built == []


@POOLS
@pytest.mark.parametrize(("field", "change"), [
    ("url", lambda game: f"{LINK}123456789"), ("speed", lambda game: "blitz"), ("thresholds", lambda game: [1.0, 20.0, 40.0]),
    # The same moment, but the next day in the other zone.
    ("played", lambda game: game.played.astimezone(datetime.timezone(datetime.timedelta(hours=14)))),
], ids=lambda value: value if isinstance(value, str) else "")
def test_what_a_card_takes_from_the_game_and_not_from_the_analysis_gives_other_cards(pool, field, change):
    for game in mix():
        kept, changed = pool([game], None), dataclasses.replace(game, **{field: change(game)})
        assert pool([changed], None) == pool(fresh([changed]), None)
        assert not kept[0] or pool([changed], None) != kept


@pytest.mark.parametrize(("mode", "make", "ply"), [(puzzle_scan, missed_knight, 5), (puzzle_safety, italian_game, 17)],
                         ids=["tactics", "safety"])
def test_a_later_link_and_a_second_analysis_show_in_the_next_pool(mode, make, ply, monkeypatch):
    monkeypatch.setattr(config, "USERNAME", "alice")
    monkeypatch.setattr(config, "HISTORY_ENABLED", True)
    monkeypatch.setattr(config, "ANALYSIS_CACHE_ENABLED", True)

    def served():
        return next(card for card in mode._build_pool()["cards"] if card["ply"] == ply)

    _keep(make())
    record, = history.load_records()
    first = served()
    assert first["game"] == record["game_id"] and first["game_url"] is None
    history.append_record({**record, "game_url": f"{LINK}123456789"})
    linked = served()
    assert linked["game"] == "123456789" and linked["game_url"] == f"{LINK}123456789"
    assert linked["id"] == first["id"].replace(record["game_id"], "123456789")

    again = make()
    review = next(review for review in again.session.all_moves if review.ply == ply)
    review.win_before, review.win_after = 70.0, 30.0
    _keep(again)
    assert (first["loss"], served()["loss"]) != (40.0, 40.0) and served()["loss"] == 40.0


@POOLS
def test_changing_a_card_does_not_change_the_next_pool(pool):
    def spoil(found):
        if isinstance(found, (dict, Counter)):
            for value in found.values():
                spoil(value)
            found["made up"] = 1
        elif isinstance(found, list):
            for value in found:
                spoil(value)
            found.append("made up")

    before = repr(pool(mix(), REPLIES))
    for _ in range(2):
        cards, counts = pool(mix(), REPLIES)
        assert repr((cards, counts)) == before
        spoil(cards)
        spoil(counts)
