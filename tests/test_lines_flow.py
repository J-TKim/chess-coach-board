from collections import Counter
from datetime import datetime, timedelta
import json
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import chess
import pytest
from fastapi.testclient import TestClient

from server import config, mcp_server
from server.core import engine, lines, puzzle_endgame, puzzle_lines as pl, puzzle_mistakes as pm, puzzle_rating
from server.core import puzzle_safety, puzzle_scan, puzzle_session, puzzle_shards, puzzle_threats, puzzles
from server.insights.__main__ import ATTEMPT_MODES
from server.web import jobs, routes_puzzles as routes
from server.web.app import create_app
from test_deck_flow import REVIEW_DAYS, play_fourteen_days
from test_english_only import HANGUL

NOW = datetime(2026, 10, 15, 12).astimezone()


def promotion(piece):
    """A pawn that comes to c7 in the line takes a rook on d8 and becomes `piece`."""
    return {"id": f"promotes-{piece}", "rating": 1000, "fen": "3r4/8/2P4k/8/8/8/8/4K3 b - - 0 1",
            "moves": ["h6g6", "c6c7", "g6f6", f"c7d8{piece}"]}


SHIPPED = {puzzle["id"]: puzzle for puzzle in puzzles._baseline()}
PUZZLES = {**SHIPPED, **{puzzle["id"]: puzzle for puzzle in map(promotion, "qrbn")}}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(config, "PUZZLES_ENABLED", True)
    monkeypatch.setattr(pm, "_now", lambda: NOW)
    monkeypatch.setattr(puzzle_session, "_CURRENT", None)
    monkeypatch.setattr(routes, "_has_engine", lambda: False)
    monkeypatch.setattr(puzzle_safety, "_POOL", {})
    monkeypatch.setattr(puzzle_scan, "pool_refresher", None)
    return TestClient(create_app())


def set_pool(monkeypatch, *rows):
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: list(rows))


def serve(client):
    response = client.get("/api/puzzle/next?source=lines")
    assert response.status_code == 200, response.text
    return response.json()


def answer(client, card, uci, call="reply"):
    return client.post("/api/puzzle/answer", json={"id": card["id"], "call": call, "uci": uci})


def attempt(day, ok, plies, minute=0):
    """An answer of the present drill on a day counted from NOW."""
    at = (NOW + timedelta(days=day, minutes=minute)).isoformat()
    return {"at": at, "ok": ok, "kind": "reply", "plies": plies}


def state_at(plies):
    """A player whose earlier answers, all on puzzles that are not in the pool, lead to new cards of `plies`."""
    tens = [(4, False)] if plies == 3 else [(length, True) for length in range(4, plies)]
    state = puzzle_rating.load_state()
    state["quizzes"] = {"lines": {
        f"lines-past-{length}-{n}": {"history": [attempt(length - 20, ok, length, n)]}
        for length, ok in tens for n in range(10)
    }}
    return state


def play(monkeypatch, state, day, count=10, ok=True):
    """Serve and answer `count` cards on a day counted from NOW and return them. `ok` is for all or one by one."""
    served = []
    for minute in range(count):
        now = NOW + timedelta(days=day, minutes=minute)
        monkeypatch.setattr(pm, "_now", lambda: now)
        card = pl.next_card(state)
        right = ok if isinstance(ok, bool) else ok[minute]
        puzzle_scan._file(state, pl.SOURCE, card["id"], attempt(day, right, card["plies"], minute))
        served.append(card)
    return served


@pytest.mark.parametrize("fen,uci,us,words", [
    ("r3k2r/8/3p4/4p3/8/5N2/8/R3K2R w - - 0 1", "f3e5", chess.WHITE, "You: Nxe5"),
    ("r3k2r/8/3p4/4p3/8/5N2/8/R3K2R w - - 0 1", "a1a8", chess.BLACK, "They: Rxa8+"),
    ("7k/8/5KQ1/8/8/8/8/8 w - - 0 1", "g6g7", chess.WHITE, "You: Qg7#"),
    ("4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 2", "e5d6", chess.BLACK, "They: exd6"),
    ("4k3/8/8/8/8/8/8/4K3 b - - 0 1", "e8d7", chess.BLACK, "You: Kd7"),
    ("4k3/8/8/8/8/8/8/2B1K3 w - - 0 1", "c1e3", chess.WHITE, "You: Be3"),
    ("8/P6k/8/8/8/8/8/4K3 w - - 0 1", "a7a8q", chess.WHITE, "You: a8=Q"),
])
def test_move_text(fen, uci, us, words):
    board = chess.Board(fen)
    assert pl.move_text(board, board.parse_uci(uci), us) == words


def mirrored(puzzle):
    """The same puzzle with the colours changed."""
    moves, mirror = map(chess.Move.from_uci, puzzle["moves"]), chess.square_mirror
    turned = [chess.Move(mirror(move.from_square), mirror(move.to_square), move.promotion) for move in moves]
    return {**puzzle, "fen": chess.Board(puzzle["fen"]).mirror().fen(), "moves": [move.uci() for move in turned]}


# Every puzzle that is left out here breaks one rule only.
@pytest.mark.parametrize("colours", ["as-they-are", "changed"])
@pytest.mark.parametrize(("puzzle_id", "plies", "used"), [
    # The two squares work on the shown board already, whatever stands on them there.
    pytest.param("GJg1J", 3, False, id="there-already"),
    pytest.param("rO94y", 3, False, id="there-already-for-the-queen-that-stood-there"),
    pytest.param("WFVF3", 4, False, id="there-already-but-nothing-to-take-yet"),
    pytest.param("WFVF3", 5, False, id="there-already-before-their-first-move"),
    pytest.param("njDnN", 3, False, id="there-already-though-the-king-would-be-in-check"),
    pytest.param("pR9SK", 3, True, id="the-start-square-is-empty"),
    pytest.param("g5Hl4", 3, True, id="their-piece-is-on-the-start-square"),
    pytest.param("6PlYd", 4, True, id="another-piece-that-cannot-go-there"),
    pytest.param("68qmv", 3, True, id="the-way-is-blocked"),
    pytest.param("8LqTT", 3, True, id="nothing-to-take-yet-for-a-pawn"),
    pytest.param("VeMGm", 3, False, id="takes-back"),
    pytest.param("OygL5", 3, False, id="takes-back-with-check"),
    pytest.param("3icUJ", 3, True, id="takes-back-with-mate"),
    pytest.param("9t37g", 4, True, id="takes-a-piece-that-took-nothing"),
    pytest.param("lPCdo", 4, True, id="takes-on-another-square-than-they-did"),
    pytest.param("3r3xU", 3, False, id="quiet"),
    pytest.param("RofXu", 4, True, id="mate-alone"),
    pytest.param("YPjQ7", 4, True, id="capture-alone"),
    pytest.param("VmVN6", 4, True, id="check-alone"),
    pytest.param("promotes-r", 3, False, id="promotes-to-a-rook"),
    pytest.param("promotes-b", 3, False, id="promotes-to-a-bishop"),
    pytest.param("promotes-n", 3, False, id="promotes-to-a-knight"),
    pytest.param("promotes-q", 3, True, id="promotes-to-a-queen"),
])
def test_which_puzzles_make_a_card(puzzle_id, plies, used, colours):
    puzzle = PUZZLES[puzzle_id] if colours == "as-they-are" else mirrored(PUZZLES[puzzle_id])
    card = pl.line_card(puzzle, plies)
    if used:
        assert (card["plies"], card["expected"]) == (plies, puzzle["moves"][-1])
    else:
        assert card is None


@pytest.mark.parametrize(("puzzle_id", "plies", "fen", "side", "words", "reply"), [
    ("nhtAa", 3, "8/5Rp1/7p/4Pk2/8/8/4rPKP/8 b - - 0 30", "white", "They: Kxe5 You: Re7+ They: Kf6", "Rxe2"),
    ("V4BIJ", 3, "2B5/8/R5pk/5p1p/3r4/8/5K2/8 w - - 3 46", "black", "They: Bxf5 You: Rf4+ They: Kg3", "Rxf5"),
    ("f9cbF", 4, "7k/6p1/6P1/4PK2/8/7p/8/8 w - - 0 57", "white", "You: e6 They: h2 You: e7 They: h1=Q", "e8=Q#"),
    ("p7Os9", 4, "2Q5/q7/5k2/4R2p/8/1P3P2/6PP/7K b - - 2 33", "black",
     "You: Qa1+ They: Qc1 You: Qxc1+ They: Re1", "Qxe1#"),
    ("f9cbF", 5, "7k/6p1/6P1/4PK2/7p/8/8/8 b - - 1 56", "white",
     "They: h3 You: e6 They: h2 You: e7 They: h1=Q", "e8=Q#"),
    ("p7Os9", 5, "2Q5/q7/5k2/7p/8/1P3P2/6PP/4R2K w - - 1 33", "black",
     "They: Re5 You: Qa1+ They: Qc1 You: Qxc1+ They: Re1", "Qxe1#"),
    ("MePai", 6, "6r1/p1pp2pk/1p5r/2PPQ3/4Pp2/5q2/PB3PRP/7K w - - 0 26", "white",
     "You: Qf5+ They: Kh8 You: Bxg7+ They: Rxg7 You: Qf8+ They: Rg8", "Qxh6#"),
    ("h4zk9", 6, "8/8/7p/2p5/2P2p2/2k2P1P/B4K2/8 b - - 5 41", "black",
     "You: Kb2 They: Ke2 You: Kxa2 They: Kd3 You: Kb3 They: Ke4", "Kxc4"),
    ("MePai", 7, "6r1/p1pp2pk/1p5r/2PPQ3/4Pp2/5P1q/PB3PRP/7K b - - 0 25", "white",
     "They: Qxf3 You: Qf5+ They: Kh8 You: Bxg7+ They: Rxg7 You: Qf8+ They: Rg8", "Qxh6#"),
    ("h4zk9", 7, "8/8/7p/2p5/2P2p2/1Bk2P1P/5K2/8 w - - 4 41", "black",
     "They: Ba2 You: Kb2 They: Ke2 You: Kxa2 They: Kd3 You: Kb3 They: Ke4", "Kxc4"),
])
def test_the_card_of_each_length(client, monkeypatch, puzzle_id, plies, fen, side, words, reply):
    set_pool(monkeypatch, SHIPPED[puzzle_id])
    puzzle_rating.save_state(state_at(plies))
    card = serve(client)
    said = card.pop("words")
    # The whole card: the last move is nowhere in it.
    assert card == {
        "id": f"lines-{puzzle_id}", "source": "lines", "fen": fen, "kind": "reply", "side_to_move": side,
        "question": "Your move. Where does the best move go?",
        "day": {"done": 0, "goal": 10, "clean": 0, "text": "Today 0/10"},
    }
    assert len(said) == plies and " ".join(said) == words
    result = answer(client, card, SHIPPED[puzzle_id]["moves"][-1]).json()
    assert result["ok"] and result["line"]["base"] == fen
    assert result["line"]["sans"] == [*(word.split()[1] for word in said), reply]
    # The length of the next lines is worked out from the one stored with each answer.
    history = puzzle_rating.load_state()["quizzes"]["lines"][card["id"]]["history"]
    assert [attempt["plies"] for attempt in history] == [plies]


@pytest.mark.parametrize(("rating", "lengths"), [
    (799, []), (800, [3, 4, 5, 6, 7]), (1399, [3, 4, 5, 6, 7]), (1400, [6, 7]), (1599, [6, 7]), (1600, []),
])
def test_the_long_lines_take_harder_puzzles(monkeypatch, rating, lengths):
    served = []
    for plies, puzzle_id in ((3, "nhtAa"), (4, "f9cbF"), (5, "f9cbF"), (6, "MePai"), (7, "MePai")):
        set_pool(monkeypatch, {**SHIPPED[puzzle_id], "rating": rating})
        if card := pl.next_card(state_at(plies)):
            served.append(card["plies"])
    assert served == lengths


@pytest.mark.parametrize(("answers", "plies"), [
    pytest.param([], 4, id="at-the-start"),
    pytest.param([(4, "+++++++++")], 4, id="nine-right-answers"),
    pytest.param([(4, "---------")], 4, id="nine-misses"),
    pytest.param([(4, "++++++++--")], 5, id="8-of-10"),
    pytest.param([(4, "+++++++---")], 4, id="7-of-10"),
    pytest.param([(4, "++++++----")], 4, id="6-of-10"),
    pytest.param([(4, "+++++-----")], 3, id="5-of-10"),
    pytest.param([(4, "----------"), (3, "----------")], 3, id="not-below-3"),
    pytest.param([(4, "----------"), (3, "++++++++++")], 4, id="up-from-3"),
    pytest.param([(4, "++++++++++"), (5, "++++++++++"), (6, "++++++++++")], 7, id="up-to-7"),
    pytest.param([(4, "++++++++++"), (5, "++++++++++"), (6, "++++++++++"), (7, "++++++++++")], 7, id="not-above-7"),
    # Eight of the last ten are right, but the second ten has only begun.
    pytest.param([(4, "---+++++++" "+")], 4, id="the-next-ten-start-afresh"),
    pytest.param([(4, "---+++++++" "++++++++--")], 5, id="the-second-ten-decides-alone"),
    pytest.param([(4, "++++++++++"), (5, "+++++++++")], 5, id="a-new-length-starts-afresh"),
    # Cards of another length come when the present one has none left.
    pytest.param([(4, "+++++++++"), (5, "++++++++++")], 4, id="another-length-does-not-count"),
    pytest.param([(4, "+++++++++"), (3, "-----"), (4, "+")], 5, id="another-length-between-does-not-count"),
])
def test_ten_first_answers_decide_the_length(answers, plies):
    marks = [(length, mark) for length, tries in answers for mark in tries]
    histories = {f"lines-{n}": [attempt(0, mark == "+", length, n)] for n, (length, mark) in enumerate(marks)}
    # The time of the answers decides, not their place in the file.
    assert pl.level(dict(reversed(histories.items()))) == plies


@pytest.mark.parametrize("old", [{"kind": "hanging"}, {"kind": "take", "plies": 4}, {"kind": "reply"}],
                         ids=["hanging", "take", "reply"])
def test_answers_to_the_old_cards_do_not_count_for_the_length(old):
    histories = {
        f"lines-old-{n}": [{"at": (NOW + timedelta(minutes=n)).isoformat(), "ok": True, **old}] for n in range(10)
    }
    histories |= {f"lines-{n}": [attempt(0, True, 4, n)] for n in range(9)}
    assert pl.level(histories) == 4
    histories["lines-tenth"] = [attempt(1, True, 4)]
    assert pl.level(histories) == 5


def test_a_second_try_does_not_count_for_the_length():
    histories = {f"lines-{n}": [attempt(day, True, 4, n) for day in (0, 1)] for n in range(9)}
    assert pl.level(histories) == 4
    histories["lines-tenth"] = [attempt(2, True, 4)]
    assert pl.level(histories) == 5


@pytest.mark.parametrize(("plies", "lengths"), [
    (3, [3, 4, 5, 6]), (4, [4, 3, 5, 6]), (5, [5, 4, 6, 3]), (6, [6, 5, 4, 3]), (7, [7, 5, 4, 3]),
])
def test_when_a_length_is_used_up_the_nearest_one_comes_and_no_puzzle_twice(monkeypatch, plies, lengths):
    # nhtAa has a line of 3, r8qqw one of 4 only, iidbK one of 5 only, and MePai lines of 6 and 7.
    set_pool(monkeypatch, *(SHIPPED[puzzle_id] for puzzle_id in ("nhtAa", "r8qqw", "iidbK", "MePai")))
    state = state_at(plies)
    assert [card["plies"] for card in play(monkeypatch, state, 0, count=4)] == lengths
    assert pl.next_card(state) is None


def test_new_puzzles_come_in_one_shuffled_order_that_a_larger_set_keeps(monkeypatch):
    usable = [puzzle for puzzle in SHIPPED.values() if len(puzzle["moves"]) == 6 and 800 <= puzzle["rating"] <= 1399
              and pl.line_card(puzzle, 4)]
    order = [f"lines-{puzzle['id']}" for puzzle in sorted(usable, key=puzzle_safety.shuffle_key)]
    assert order != [f"lines-{puzzle['id']}" for puzzle in usable]
    for some in (usable[:60], usable[59::-1], usable):
        set_pool(monkeypatch, *some)
        ids = {f"lines-{puzzle['id']}" for puzzle in some}
        served = [card["id"] for card in play(monkeypatch, puzzle_rating.load_state(), 0, count=9)]
        assert served == [card_id for card_id in order if card_id in ids][:9]


def test_a_puzzle_met_in_tactics_or_defense_is_not_new(monkeypatch):
    set_pool(monkeypatch, SHIPPED["f9cbF"], SHIPPED["p7Os9"])
    state = puzzle_rating.load_state()
    first = pl.next_card(state)
    state["seen_ids"].append(first["id"].removeprefix("lines-"))
    second = pl.next_card(state)
    assert {first["id"], second["id"]} == {"lines-f9cbF", "lines-p7Os9"}
    state["seen_ids"].append(second["id"].removeprefix("lines-"))
    assert pl.next_card(state) is None


def test_a_card_comes_back_after_3_days_and_is_done_after_two_right_answers_in_a_row(monkeypatch):
    set_pool(monkeypatch, SHIPPED["nhtAa"])
    state = puzzle_rating.load_state()
    card = pl.line_card(SHIPPED["nhtAa"], 3)
    for day, ok, due in REVIEW_DAYS:
        assert play(monkeypatch, state, day, count=1, ok=ok) == [card]
        monkeypatch.setattr(pm, "_now", lambda: NOW + timedelta(days=(due or 32) - 1))
        assert pl.next_card(state) is None


@pytest.mark.parametrize("ok", [True, False])
def test_four_of_ten_missed_cards_come_back_among_six_new_ones_whatever_the_answers(monkeypatch, ok):
    set_pool(monkeypatch, *SHIPPED.values())
    state = puzzle_rating.load_state()
    missed = [card["id"] for card in play(monkeypatch, state, 0, ok=False)]
    second = [card["id"] for card in play(monkeypatch, state, 1, ok=ok)]
    assert len(set(missed)) == 10 and len(set(second)) == 10
    assert [card_id for card_id in second if card_id in missed] == missed[:4]


def test_fourteen_days_of_returning_line_vision_cards(monkeypatch):
    set_pool(monkeypatch, *SHIPPED.values())
    state = puzzle_rating.load_state()

    def serve_one(day, turn, ok):
        card, = play(monkeypatch, state, day, count=1, ok=ok)
        return card["id"], pl.SOURCE

    play_fourteen_days(serve_one, (pl.SOURCE,))


@pytest.mark.parametrize(("right", "back", "new"), [
    pytest.param(8, {4: 2}, {5: 8}, id="after-the-next-ones-got-longer"),
    pytest.param(5, {4: 4}, {3: 6}, id="after-the-next-ones-got-shorter"),
])
def test_a_returning_card_keeps_its_length(monkeypatch, right, back, new):
    set_pool(monkeypatch, *SHIPPED.values())
    state = puzzle_rating.load_state()
    first = play(monkeypatch, state, 0, ok=[turn < right for turn in range(10)])
    assert Counter(card["plies"] for card in first) == {4: 10}
    second = play(monkeypatch, state, 1)
    assert Counter(card["plies"] for card in second if card in first) == back
    assert Counter(card["plies"] for card in second if card not in first) == new


def test_the_shipped_file_has_puzzles_for_every_length():
    usable = Counter(plies for puzzle in SHIPPED.values() for plies in range(3, 8)
                     if pl._fits(puzzle, plies) and pl.line_card(puzzle, plies))
    assert usable == {3: 275, 4: 113, 5: 113, 6: 16, 7: 15}


def test_the_same_card_comes_until_it_is_answered(monkeypatch):
    set_pool(monkeypatch, *SHIPPED.values())
    state = puzzle_rating.load_state()
    play(monkeypatch, state, 0, ok=False)
    # Ten cards of a day with four that come back and six new ones.
    for _ in range(10):
        monkeypatch.setattr(pm, "_now", lambda: NOW + timedelta(days=1))
        waiting = pl.next_card(state)
        assert play(monkeypatch, state, 1, count=1) == [waiting]


def test_a_month_on_the_shipped_file_alone(monkeypatch):
    set_pool(monkeypatch, *SHIPPED.values())
    state = puzzle_rating.load_state()
    served = [card for day in range(30) for card in play(monkeypatch, state, day)]
    assert len({card["id"] for card in served}) == 300
    # Every answer is right, so the lines get longer day by day. Only six more puzzles have a line of 7 then,
    # none a line of 6, and the next shorter lengths go on.
    lengths = [card["plies"] for card in served]
    assert lengths[:36] == [4] * 10 + [5] * 10 + [6] * 10 + [7] * 6
    assert lengths[36:] == sorted(lengths[36:], reverse=True) and {*lengths[36:]} == {5, 4, 3}


OLD_CARDS = {
    "lines-saf-synthetic": {"kind": "hanging", "answer": "a1", "expected": "h1"},
    "lines-take-4-synthetic:white:9": {"kind": "take", "answer": "none", "expected": "c3", "plies": 4},
    "lines-synthetic:white:1": {"kind": "reply", "answer": "b1c3", "expected": "g1f3"},
}


def test_the_day_of_the_switch(client, monkeypatch):
    # The three old cards were missed yesterday and are due today. Three more were answered this morning.
    docs = {
        f"{card_id}{day}": {"history": [{
            "at": (NOW + timedelta(days=day, hours=-3, minutes=n)).isoformat(timespec="seconds"),
            "ok": day == 0 and n > 0, "secs": 5.0, **fields,
        }]}
        for day in (-1, 0) for n, (card_id, fields) in enumerate(OLD_CARDS.items())
    }
    puzzle_rating.save_state({**puzzle_rating.load_state(), "quizzes": {"lines": docs}})
    set_pool(monkeypatch, *SHIPPED.values())
    assert serve(client)["day"] == {"done": 3, "goal": 10, "clean": 2, "text": "Today 3/10 · right first try 2/3"}
    for done in range(4, 11):
        card = serve(client)
        assert card["id"] not in docs and len(card["words"]) == 4
        result = answer(client, card, SHIPPED[card["id"].removeprefix("lines-")]["moves"][-1]).json()
        assert (result["ok"], result["day"]["done"]) == (True, done)
    assert result["day"]["text"] == "Today 10/10 done · right first try 9/10"
    state = puzzle_rating.load_state()
    stored = state["quizzes"]["lines"]
    assert len(stored) == 13 and {card_id: stored[card_id] for card_id in docs} == docs
    export = pl.attempt_docs(state)
    assert export["docs"].keys() == export["records"].keys() == stored.keys()
    record = {"id": "lines-saf-synthetic0", "expected": "h1", "kind": "hanging"}
    assert export["records"][record["id"]] == record
    assert export["queue"] == {"2026-10-14": 10, "2026-10-15": 10}
    assert pl.stats(state) == {"n": 7, "lines": ["Line vision: right 7/7 at 4 half-moves"]}
    for day in range(1, 8):
        assert not docs.keys() & {card["id"] for card in play(monkeypatch, state, day)}


@pytest.mark.parametrize(("puzzle_id", "tapped", "given", "ok", "headline"), [
    pytest.param("V4BIJ", "f4f5", "f4f5", True, "Right.", id="the-best-move"),
    pytest.param("V4BIJ", "f4g4", "f4g4", False, "Not quite: Rxf5.", id="another-check"),
    pytest.param("V4BIJ", "a1a2", "a1a2", False, "Not quite: Rxf5.", id="not-a-legal-move"),
    pytest.param("mxU9w", "f8g7", "f8g7", True, "Right.", id="the-mate-of-the-puzzle"),
    pytest.param("mxU9w", "g1g7", "g1g7", True, "Right.", id="another-mate"),
    pytest.param("mxU9w", "f8g8", "f8g8", False, "Not quite: Qxg7#.", id="a-check-that-is-not-mate"),
    pytest.param("promotes-q", "c7d8", "c7d8q", True, "Right.", id="a-pawn-becomes-a-queen"),
    pytest.param("promotes-q", "c7c8", "c7c8q", False, "Not quite: cxd8=Q+.", id="another-new-queen"),
])
def test_only_the_best_move_or_another_mate_is_right(client, monkeypatch, puzzle_id, tapped, given, ok, headline):
    moves = PUZZLES[puzzle_id]["moves"]
    set_pool(monkeypatch, PUZZLES[puzzle_id])
    result = answer(client, serve(client), tapped).json()
    shown = given if ok else moves[-1]
    assert (result["ok"], result["headline"]) == (ok, headline)
    assert (result["answer"], result["expected"]) == (given, moves[-1])
    assert result["marks"] == {"move": shown, "squares": []}
    assert result["line"]["ucis"] == [*moves[:-1], shown]


@pytest.mark.parametrize(("call", "uci", "error"), [
    ("hanging", "f4f5", "Answer the question on this card."),
    ("take", "f4f5", "Answer the question on this card."),
    ("none", None, "Answer the question on this card."),
    ("reply", None, "Answer the question on this card."),
    ("reply", "f4", "Tap the starting square and then the destination."),
    ("reply", "f4f9", "Tap the starting square and then the destination."),
    ("reply", "0000", "Tap two different squares."),
])
def test_an_answer_that_does_not_fit_the_card_is_refused(client, monkeypatch, call, uci, error):
    set_pool(monkeypatch, SHIPPED["V4BIJ"])
    card = serve(client)
    refused = answer(client, card, uci, call)
    assert (refused.status_code, refused.json()) == (400, {"error": error})
    assert puzzle_scan.histories(puzzle_rating.load_state(), "lines") == {}
    assert answer(client, card, "f4f5").json()["ok"]


def test_one_exact_attempt_stats_and_day_progress(client, monkeypatch, streak_clock):
    streak_clock("2026-10-16T02:59")
    monkeypatch.setattr(puzzle_safety, "daily_goal", lambda: 0)
    monkeypatch.setattr(puzzle_threats, "daily_goal", lambda: 0)
    monkeypatch.setattr(puzzle_scan, "today_cards", lambda state, today: [])
    monkeypatch.setattr(puzzle_endgame, "pool", lambda: {"cards": []})
    before = puzzle_rating.load_state()
    url = f"/api/puzzle/day?day={config.training_day(NOW)}"
    day = client.get(url).json()
    assert "lines" not in day and "lines" in ATTEMPT_MODES
    assert day["goals"] == {"endgame": 0, "lines": 10, "tactics": 10, "defense": 10}
    monkeypatch.setattr(puzzle_session, "time", SimpleNamespace(time=lambda: 100.0))
    monkeypatch.setattr(pl, "time", SimpleNamespace(time=lambda: 112.34))
    set_pool(monkeypatch, SHIPPED["p7Os9"])
    card = serve(client)
    assert client.get("/api/puzzle/current").json() == {"active": False}
    for route in ("move", "hint", "giveup"):
        assert client.post("/api/puzzle/" + route, json={"id": card["id"], "uci": "c1e1"}).status_code == 400
    assert "Line vision" in mcp_server.solve_puzzle("Qxe1#")["error"]
    assert answer(client, {**card, "id": "old"}, "c1e1").status_code == 409
    result = answer(client, card, "c1e1").json()
    assert result["ok"]
    assert result["day"] == client.get(url).json()["lines"] == {
        "done": 1, "goal": 10, "clean": 1, "text": "Today 1/10 · right first try 1/1",
    }
    again = answer(client, card, "c1a1")
    assert (again.status_code, again.json()) == (400, {"error": "This card is already answered."})
    state = puzzle_rating.load_state()
    assert state.pop("quizzes") == {"lines": {"lines-p7Os9": {"history": [{
        "at": NOW.isoformat(timespec="seconds"), "ok": True, "kind": "reply",
        "answer": "c1e1", "expected": "c1e1", "secs": 12.3, "plies": 4,
    }]}}}
    assert state == {k: v for k, v in before.items() if k != "quizzes"} | {
        "daily_streak": 1, "best_daily_streak": 1, "last_active_date": "2026-10-15",
    }
    set_pool(monkeypatch, SHIPPED["p7Os9"], SHIPPED["f9cbF"])
    second = serve(client)
    assert (second["id"], second["day"]) == ("lines-f9cbF", result["day"])
    result = answer(client, second, "f5e6").json()
    assert not result["ok"]
    assert result["day"] == {"done": 2, "goal": 10, "clean": 1, "text": "Today 2/10 · right first try 1/2"}
    assert puzzle_rating.load_state()["daily_streak"] == 1
    assert client.get("/api/puzzle/state").json()["lines"] == {
        "n": 2, "lines": ["Line vision: right 1/2 at 4 half-moves"],
    }
    assert client.get(url).json() == {
        **day, "lines": result["day"],
        "goals": {"endgame": 0, "tactics": 10, "defense": 10},
        "your_games": {"done": 0, "goal": 0, "clean": 0, "text": "Today 0/0"},
    }
    assert serve(client) == {"empty": "No Line vision cards are ready. Try again later."}


def test_the_drill_never_asks_the_engine(client, monkeypatch):
    calls = []

    def refuse(*args, **kwargs):
        calls.append(args)
        raise RuntimeError("unexpected engine call")

    monkeypatch.setattr(engine._EnginePool, "analyse", refuse)
    monkeypatch.setattr(lines, "engine_line", refuse)
    monkeypatch.setattr(routes, "_has_engine", lambda: True)
    set_pool(monkeypatch, SHIPPED["V4BIJ"])
    card = serve(client)
    assert answer(client, card, "f4g4").json()["ok"] is False
    assert calls == []


def test_only_the_next_card_reads_the_puzzle_files(client, monkeypatch):
    calls = []
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: calls.append("files") or [SHIPPED["V4BIJ"]])
    monkeypatch.setattr(puzzle_shards, "ensure_all_bands", lambda: calls.append("download"))
    assert client.get("/api/puzzle/day").json()["goals"]["lines"] == 10
    assert client.get("/api/puzzle/state").json()["lines"] == {"n": 0, "lines": []}
    assert calls == [] and pl.SOURCE not in jobs._pool_modes
    card = serve(client)
    assert calls == ["download", "files"]
    assert answer(client, card, "f4f5").json()["ok"]
    assert client.get("/api/puzzle/day").status_code == 200
    assert calls == ["download", "files"]


def test_line_vision_payloads_have_no_hangul(client, monkeypatch):
    set_pool(monkeypatch, SHIPPED["f9cbF"])
    card = serve(client)
    result = answer(client, card, "f5e6").json()
    assert result["headline"] == "Not quite: e8=Q#."
    for payload in (card, result, serve(client), client.get("/api/puzzle/state").json()["lines"]):
        assert not HANGUL.search(json.dumps(payload, ensure_ascii=False))


@pytest.mark.parametrize(("cards", "n", "text"), [
    pytest.param([], 0, [], id="no-answers"),
    pytest.param(["hanging +", "take +", "reply -"], 0, [], id="old-cards-alone"),
    pytest.param(["4 +-", "4 -+", "4 +"], 3, ["Line vision: right 2/3 at 4 half-moves"], id="first-tries"),
    pytest.param(["reply +", "take +", "7 +", "3 -", "4 -", "3 +"], 4,
                 ["Line vision: right 1/2 at 3 half-moves · 0/1 at 4 · 1/1 at 7"], id="by-length"),
])
def test_the_stats_count_the_first_answer_on_each_new_card(cards, n, text):
    # "4 -+" is a card of four half-moves, missed at first and right the next day.
    docs = {}
    for key, tries in enumerate(cards):
        kind, marks = tries.split()
        fields = {"kind": "reply", "plies": int(kind)} if kind.isdigit() else {"kind": kind}
        if kind == "take":
            fields["plies"] = 4
        docs[str(key)] = {"history": [
            {"at": f"2026-10-{15 + day}T12:00:00", "ok": mark == "+", **fields} for day, mark in enumerate(marks)
        ]}
    assert pl.stats({"quizzes": {"lines": docs}}) == {"n": n, "lines": text}


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_line_vision_board():
    subprocess.run(["node", Path(__file__).parent / "js/lines.mjs"], check=True, timeout=30)
