from collections import Counter
from datetime import datetime, timedelta
from itertools import cycle
from pathlib import Path
import shutil
import subprocess
import threading
from types import SimpleNamespace

import chess
import pytest
from fastapi.testclient import TestClient

from server import config, mcp_server
from server.core import analysis_cache, engine, puzzle_endgame, puzzle_flow, puzzle_lines as pl, puzzle_mistakes as pm
from server.core import puzzle_rating, puzzle_safety, puzzle_scan, puzzle_session, puzzle_threats
from server.insights import dataset
from server.insights.__main__ import ATTEMPT_MODES
from server.web import jobs, routes_puzzles as routes
from server.web.app import create_app
from test_deck_flow import REVIEW_DAYS, _mistake, _record, play_fourteen_days
from test_english_only import HANGUL
from test_insights_openings import synthetic_game

NOW = datetime(2026, 10, 15, 12).astimezone()
LINE = ["e2e4", "e7e5", "g1f3", "b8c6", "f1b5"]
BASE = {
    "game_id": "synthetic", "reviewed_side": "white", "ply": 1, "speed": "rapid",
    "white": "Player", "black": "Opponent", "game_url": None, "accept_swing": 4.0,
}
SAFETY = {
    **BASE, "id": "saf-synthetic", "expected": "unsafe",
    "fen": "r3k2r/8/3p4/4p3/8/5N2/8/R3K2R w - - 0 1",
    "move": "f3e5", "line": ["h8h2", "a1a2", "h2h1"], "squares": ["h1"],
}


def deck_card(line=LINE[:3], fen=chess.STARTING_FEN):
    return pl.line_card({**BASE, "key": "synthetic:white:1", "fen": fen}, line)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(config, "PUZZLES_ENABLED", True)
    monkeypatch.setattr(pm, "_now", lambda: NOW)
    monkeypatch.setattr(puzzle_session, "_CURRENT", None)
    monkeypatch.setattr(routes, "_has_engine", lambda: False)
    monkeypatch.setattr(pl, "_POOL", {})
    monkeypatch.setattr(puzzle_safety, "_POOL", {})
    monkeypatch.setattr(puzzle_scan, "pool_refresher", None)
    return TestClient(create_app())


def serve(client, monkeypatch, *cards):
    monkeypatch.setattr(pl, "pool", lambda: {"cards": list(cards)})
    response = client.get("/api/puzzle/next?source=lines")
    assert response.status_code == 200, response.text
    return response.json()


def answer(client, card, value, call=None):
    key = "uci" if card["kind"] == "reply" else "square"
    return client.post("/api/puzzle/answer", json={"id": card["id"], "call": call or card["kind"], key: value})


def test_pool_uses_safety_and_canonical_rapid_deck_with_cached_lines(client, monkeypatch):
    game = synthetic_game(1, "white", ["a3"], drops={1: ("mistake", 20.0)}, best={1: "e4"})
    review = game.session.all_moves[0]
    review.best_line_uci = LINE
    game.session.mistakes = [review]
    record = {**_record(game.game_id, [_mistake(1, "a2a3")]), "speed": "rapid"}
    blitz = _record("blitz", [_mistake(1, "b2b3")])
    missing = {**record, "game_id": "uncached", "mistakes": [_mistake(1, "h2h3")]}
    monkeypatch.setattr(pm.history, "my_records", lambda *args: [blitz, record, missing])
    reads = []

    def read(game_id, side):
        reads.append((game_id, side))
        return game.session if game_id == game.game_id else None

    monkeypatch.setattr(analysis_cache, "read", read)
    candidate = {
        **dict.fromkeys(puzzle_safety.CARD_FIELDS), **SAFETY, "color": "white", "played": SAFETY["move"],
        "played_san": "Nxe5", "secs": 12, "reply": SAFETY["line"],
        "row": {"tag": "hung_piece", "win_before": 65, "win_after": 10, "loss": 55, "thrown_win": False},
    }
    unsafe, reason = puzzle_safety.unsafe_card(candidate)
    assert reason is None and unsafe["squares"] == ["h1"]
    monkeypatch.setattr(puzzle_safety, "_build_pool", lambda: {"cards": [unsafe, {**unsafe, "expected": "safe"}]})
    monkeypatch.setattr(dataset, "load_games", lambda: ([], {}))
    pool = pl.pool()
    assert pl.pool() is pool and jobs._pool_modes["lines"] is pl
    assert set(reads) == {(game.game_id, "white"), ("uncached", "white")}
    assert {c["kind"]: c["line"] for c in pool["cards"]} == {"hanging": ["f3e5", "h8h2", "a1a2"], "reply": LINE[:3]}
    assert len(pool["cards"]) == 2
    assert puzzle_rating.load_state().get("aliases", {}) == {}


def test_only_legal_short_forcing_or_best_lines_with_a_question():
    for change in ({"speed": "blitz"}, {"expected": "safe"}, {"line": []}, {"line": ["h8a6"]},
                   {"move": "f3g1", "line": ["h8h2"]}):
        assert pl.line_card({**SAFETY, **change}) is None
    # Nothing hangs after the capture and there is no stored third move.
    plain = {**SAFETY, "fen": "4k3/8/3p4/4p3/8/5N2/8/4K3 w - - 0 1", "line": ["d6e5"]}
    assert pl.line_card(plain) is None
    follow = pl.line_card({**plain, "line": ["d6e5", "e1f1"]})
    assert (follow["kind"], follow["line"], follow["expected"]) == ("reply", ["f3e5", "d6e5"], "e1f1")
    check = pl.line_card({**SAFETY, "fen": SAFETY["fen"].replace("r3k2r", "4k2r"), "move": "a1a8", "line": ["e8f7"]})
    assert check["line"] == ["a1a8", "e8f7"]
    moved = pl.line_card({**SAFETY, "squares": ["a1"]})
    assert moved["expected"] == "a2"
    assert deck_card(LINE[:2]) is None and deck_card([*LINE[:2], "e2e3"]) is None
    assert deck_card()["line"] == LINE[:2] and deck_card()["question"].startswith("It's your move.")
    assert deck_card(LINE)["line"] == LINE[:3] and deck_card(LINE)["question"].startswith("It's their move.")


@pytest.mark.parametrize("fen,uci,us,words", [
    (SAFETY["fen"], "f3e5", chess.WHITE, "You: Nxe5"),
    (SAFETY["fen"], "a1a8", chess.BLACK, "They: Rxa8+"),
    ("7k/8/5KQ1/8/8/8/8/8 w - - 0 1", "g6g7", chess.WHITE, "You: Qg7#"),
    ("4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 2", "e5d6", chess.BLACK, "They: exd6"),
    ("4k3/8/8/8/8/8/8/4K3 b - - 0 1", "e8d7", chess.BLACK, "You: Kd7"),
    ("4k3/8/8/8/8/8/8/2B1K3 w - - 0 1", "c1e3", chess.WHITE, "You: Be3"),
    ("8/P6k/8/8/8/8/8/4K3 w - - 0 1", "a7a8q", chess.WHITE, "You: a8=Q"),
])
def test_move_text(fen, uci, us, words):
    board = chess.Board(fen)
    assert pl.move_text(board, board.parse_uci(uci), us) == words


@pytest.mark.parametrize("pick,ok", [("h1", True), ("a8", True), ("a2", True), ("h2", True), ("e5", True), ("a1", False)])
def test_hanging_accepts_all_and_prefers_named_loss(client, monkeypatch, pick, ok):
    card = serve(client, monkeypatch, pl.line_card(SAFETY))
    assert card["kind"] == "hanging" and card["question"] == "Which piece is now hanging?"
    assert card["words"] == ["You: Nxe5", "They: Rh2", "You: Ra2"]
    assert card["fen"] == SAFETY["fen"]
    assert not card.keys() & {"setup_move", "line", "expected", "squares", "final_fen", "moves"}
    assert answer(client, card, "h9").status_code == 400
    result = answer(client, card, pick).json()
    assert result["expected"] == "h1" and result["ok"] is ok
    assert result["headline"] == ("Right." if ok else "Not quite: Rh1.")
    assert result["line"]["ucis"] == ["f3e5", "h8h2", "a1a2"]
    assert result["marks"]["move"] is None
    assert set(result["marks"]["squares"]) == {"h1", "h2", "a2", "a8", "e5"}


@pytest.mark.parametrize("uci,ok", [("g1f3", True), ("e2e3", False), ("b1c3", False)])
def test_reply_without_engine_and_illegal_move(client, monkeypatch, uci, ok):
    monkeypatch.setattr(puzzle_flow, "_mistake_verdict", lambda *a, **kw: pytest.fail("unexpected verdict"))
    card = serve(client, monkeypatch, deck_card())
    assert answer(client, card, "bad").status_code == 400
    result = answer(client, card, uci).json()
    assert result["ok"] is ok and result["expected"] == "g1f3"
    assert result["line"] == {"base": chess.STARTING_FEN, "ucis": LINE[:3], "sans": ["e4", "e5", "Nf3"]}
    assert result["marks"] == {"move": "g1f3", "squares": []}
    assert result["headline"] == ("Right." if ok else "Not quite: Nf3.")
    for text in [*card["words"], result["headline"]]:
        assert not any(word in text.lower() for word in ("→", "×", *chess.PIECE_NAMES[1:]))


def test_line_vision_payloads_have_no_hangul(client, monkeypatch):
    for puzzle, miss in ((deck_card(), "b1c3"), (pl.line_card(SAFETY), "a1")):
        card = serve(client, monkeypatch, puzzle)
        result = answer(client, card, miss).json()
        assert not result["ok"]
        for text in [*card["words"], result["headline"]]:
            assert not HANGUL.search(text)


def test_other_mate_and_queen_default(client, monkeypatch):
    mate = deck_card(["a2a3", "a7a6", "g6h6"], "7k/p7/5KQ1/8/8/8/P7/8 w - - 0 1")
    card = serve(client, monkeypatch, mate)
    result = answer(client, card, "g6g7").json()
    assert result["ok"] and result["expected"] == "g6h6" and result["line"]["sans"][-1] == "Qg7#"
    assert result["marks"]["move"] == "g6g7"
    promotion = deck_card(["h2h3", "h7g6", "a7a8q"], "8/P6k/8/8/8/8/7P/4K3 w - - 0 1")
    card = serve(client, monkeypatch, {**promotion, "id": "promotion"})
    result = answer(client, card, "a7a8").json()
    assert result["ok"] and result["answer"] == result["marks"]["move"] == "a7a8q"


@pytest.mark.parametrize("case,ok", [("close", True), ("threshold", False), ("failed", False),
                                      ("pending", False), ("prepare", False), ("busy", False), ("illegal", False)])
def test_deck_verdict_is_optional_and_uses_the_final_position(client, monkeypatch, case, ok):
    monkeypatch.setattr(routes, "_has_engine", lambda: True)
    if case in ("pending", "prepare"):
        monkeypatch.setattr(jobs, "status" if case == "pending" else "prepare_status", lambda: {"status": "pending"})
    if case == "busy":
        monkeypatch.setattr(engine, "_POOL", engine._EnginePool())
        engine._POOL._started = True
    calls = []

    def engine_line(fen, move):
        calls.append((fen, move))
        if case == "failed":
            raise RuntimeError("unavailable")
        return {"move": {"win_swing": 4.0 if case == "threshold" else 3.9}}

    monkeypatch.setattr(puzzle_flow.lines, "engine_line", engine_line)
    puzzle = deck_card(LINE)
    card = serve(client, monkeypatch, puzzle)
    result = answer(client, card, "g1f3" if case == "illegal" else "g8f6").json()
    assert result["ok"] is ok
    assert result["marks"]["move"] == ("g8f6" if ok else "b8c6")
    assert calls == ([] if case in ("pending", "prepare", "busy", "illegal") else [(puzzle["final_fen"], "g8f6")])


def test_timeout_does_not_hold_the_answer_or_start_more_checks(client, monkeypatch):
    release = threading.Event()
    calls = []

    def stalled(*a, **kw):
        calls.append(1)
        release.wait(3)
        return {"win_swing": 0}

    monkeypatch.setattr(puzzle_flow, "_mistake_verdict", stalled)
    monkeypatch.setattr(routes, "_has_engine", lambda: True)
    monkeypatch.setattr(puzzle_scan, "CHECK_SECONDS", 0.05)
    try:
        card = serve(client, monkeypatch, deck_card())
        assert not answer(client, card, "b1c3").json()["ok"]
        assert not pl._deck_accepts({}, "b1c3")
    finally:
        release.set()
        assert pl._CHECK_LOCK.acquire(timeout=2)
        pl._CHECK_LOCK.release()
    assert calls == [1]


def test_one_exact_attempt_stats_and_day_progress(client, monkeypatch, streak_clock):
    streak_clock("2026-10-16T02:59")
    monkeypatch.setattr(puzzle_safety, "daily_goal", lambda: 0)
    monkeypatch.setattr(puzzle_threats, "daily_goal", lambda: 0)
    monkeypatch.setattr(puzzle_scan, "today_cards", lambda state, today: [])
    monkeypatch.setattr(puzzle_endgame, "pool", lambda: {"cards": []})
    monkeypatch.setattr(pl, "pool", lambda: {"cards": []})
    before = puzzle_rating.load_state()
    url = f"/api/puzzle/day?day={config.training_day(NOW)}"
    day = client.get(url).json()
    assert "lines" not in day and "lines" in ATTEMPT_MODES
    assert day["goals"] == {"endgame": 0, "lines": 0, "tactics": 10, "defense": 10}
    monkeypatch.setattr(puzzle_session, "time", SimpleNamespace(time=lambda: 100.0))
    monkeypatch.setattr(pl, "time", SimpleNamespace(time=lambda: 112.34))
    cards = [deck_card(), pl.line_card(SAFETY)]
    card = serve(client, monkeypatch, *cards)
    assert card["day"] == {"done": 0, "goal": 2, "clean": 0, "text": "Today 0/2"}
    assert client.get("/api/puzzle/current").json() == {"active": False}
    for route in ("move", "hint", "giveup"):
        assert client.post("/api/puzzle/" + route, json={"id": card["id"], "uci": "e2e4"}).status_code == 400
    assert "Line vision" in mcp_server.solve_puzzle("e4")["error"]
    assert answer(client, {**card, "id": "old"}, "g1f3").status_code == 409
    result = answer(client, card, "g1f3").json()
    assert result["ok"]
    assert result["day"] == client.get(url).json()["lines"] == {
        "done": 1, "goal": 2, "clean": 1, "text": "Today 1/2 · right first try 1/1",
    }
    assert answer(client, card, "b1c3").status_code == 400
    state = puzzle_rating.load_state()
    assert state.pop("quizzes") == {"lines": {card["id"]: {"history": [{
        "at": NOW.isoformat(timespec="seconds"), "ok": True, "kind": "reply",
        "answer": "g1f3", "expected": "g1f3", "secs": 12.3,
    }]}}}
    assert state == {k: v for k, v in before.items() if k != "quizzes"} | {
        "daily_streak": 1, "best_daily_streak": 1, "last_active_date": "2026-10-15",
    }
    hanging = serve(client, monkeypatch, *cards)
    assert hanging["day"] == result["day"]
    result = answer(client, hanging, "a1").json()
    assert not result["ok"]
    assert puzzle_rating.load_state()["daily_streak"] == 1
    assert client.get("/api/puzzle/state").json()["lines"] == {
        "n": 2, "lines": ["Line vision: right 1/2 (hanging 0/1 · reply 1/1)"],
    }
    assert result["day"] == {"done": 2, "goal": 2, "clean": 1, "text": "Today 2/2 done · right first try 1/2"}
    assert client.get(url).json() == {
        **day, "lines": result["day"],
        "goals": {"endgame": 0, "tactics": 10, "defense": 10},
        "your_games": {"done": 0, "goal": 0, "clean": 0, "text": "Today 0/0"},
    }
    done = client.get("/api/puzzle/next?source=lines")
    assert done.status_code == 200
    assert done.json()["empty"] == "No Line vision cards are ready. Try again later or analyse more rapid games."
    assert "error" not in done.json()


def test_fresh_before_due_then_deck_intervals_and_retirement(client, monkeypatch):
    cards = [deck_card(), pl.line_card(SAFETY)]
    card = serve(client, monkeypatch, *cards)
    assert not answer(client, card, "b1c3").json()["ok"]
    monkeypatch.setattr(pm, "_now", lambda: NOW + timedelta(days=1))
    fresh = serve(client, monkeypatch, *cards)
    assert fresh["id"] != card["id"]
    for day in (1, 4):
        monkeypatch.setattr(pm, "_now", lambda: NOW + timedelta(days=day))
        due = serve(client, monkeypatch, cards[0])
        assert due["id"] == card["id"] and answer(client, due, "g1f3").json()["ok"]
        assert pl.next_card(puzzle_rating.load_state()) is None
    monkeypatch.setattr(pm, "_now", lambda: NOW + timedelta(days=90))
    assert pl.next_card(puzzle_rating.load_state()) is None
    assert pl.stats(puzzle_rating.load_state())["n"] == 1


def deck_cards(count):
    return [{**deck_card(), "id": f"lines-{n}"} for n in range(count)]


def take_deck(looks, plies=2):
    """Take cards named by look and length: m2-0 misleads (n is for nothing, s for shows) and has two half-moves."""
    names = {"m": "misleads", "n": "nothing", "s": "shows"}
    return [{"id": f"{look}{plies}-{n}", "kind": "take", "look": names[look], "plies": plies} for n, look in enumerate(looks)]


def play(monkeypatch, state, day, count=10, ok=True):
    """Serve and answer `count` cards on a day counted from NOW and return their ids."""
    served = []
    for minute in range(count):
        now = NOW + timedelta(days=day, minutes=minute)
        monkeypatch.setattr(pm, "_now", lambda: now)
        card = pl.next_card(state)
        attempt = {"at": now.isoformat(), "ok": ok, **{key: card[key] for key in ("kind", "plies") if key in card}}
        puzzle_scan._file(state, pl.SOURCE, card["id"], attempt)
        served.append(card["id"])
    return served


def test_a_card_comes_back_after_3_days_and_is_done_after_two_right_answers_in_a_row(client, monkeypatch):
    monkeypatch.setattr(pl, "pool", lambda: {"cards": deck_cards(1)})
    state = puzzle_rating.load_state()
    for day, ok, due in REVIEW_DAYS:
        assert play(monkeypatch, state, day, count=1, ok=ok) == ["lines-0"]
        monkeypatch.setattr(pm, "_now", lambda: NOW + timedelta(days=(due or 32) - 1))
        assert pl.next_card(state) is None


def test_a_missed_card_comes_back_until_two_right_answers(client, monkeypatch):
    cards = deck_cards(100)
    days = []
    for day in (0, 1, 2, 3, 4, 5, 11, 30):
        for minute in range(10):
            now = NOW + timedelta(days=day, minutes=minute)
            monkeypatch.setattr(pm, "_now", lambda: now)
            card = serve(client, monkeypatch, *cards)
            if card["id"] == "lines-0":
                days.append(day)
            assert answer(client, card, "b1c3" if card["id"] == "lines-0" and day == 0 else "g1f3").status_code == 200
    assert days == [0, 1, 4]


def test_a_returning_card_is_served_like_a_new_one(client, monkeypatch):
    cards = deck_cards(20)
    new = serve(client, monkeypatch, *cards)
    assert not answer(client, new, "b1c3").json()["ok"]
    # The first place of 24 October is for a returning card of the old kinds.
    monkeypatch.setattr(pm, "_now", lambda: NOW + timedelta(days=9))
    assert serve(client, monkeypatch, *cards) == new


def test_without_a_miss_the_cards_come_in_pool_order(monkeypatch):
    monkeypatch.setattr(pl, "pool", lambda: {"cards": deck_cards(40)})
    state = {}
    # Four days later the first ten would be due again if a right answer alone brought a card back.
    assert play(monkeypatch, state, 0) + play(monkeypatch, state, 4) == [f"lines-{n}" for n in range(20)]


@pytest.mark.parametrize("ok", [True, False])
def test_three_of_ten_missed_cards_come_back_among_seven_new_ones_whatever_the_answers(monkeypatch, ok):
    monkeypatch.setattr(pl, "pool", lambda: {"cards": deck_cards(40)})
    state = {}
    assert play(monkeypatch, state, 0, ok=False) == [f"lines-{n}" for n in range(10)]
    assert play(monkeypatch, state, 1, ok=ok) == [f"lines-{n}" for n in (10, 11, 0, 1, 2, 12, 13, 14, 15, 16)]


def test_fourteen_days_of_returning_line_vision_cards(monkeypatch):
    cards = [*deck_cards(80), *(card for plies in (2, 3, 4, 5) for card in take_deck("ssnmnm" * 20, plies))]
    monkeypatch.setattr(pl, "pool", lambda: {"cards": cards})
    state = {}

    def serve_one(day, turn, ok):
        card_id, = play(monkeypatch, state, day, count=1, ok=ok)
        return card_id, "lines" if card_id.startswith("lines") else "take"

    play_fourteen_days(serve_one, ("take", "take", "take", "lines", "lines"), of_a_kind=3)


KNIGHT = "e4 e5 Nf3 Nc6 Bc4 d6 h3 Nf6 Nc3 Nxe4"
KNIGHT_AND_PAWN = "e4 e5 Nf3 Nc6 d3 d6 Be2 Nf6 Nc3 Nxe4"
PINNED = "d4 Nf6 c4 e6 Nc3 Bb4 Nf3 b6 e4 Nxe4"
PINNED_IN_THE_LINE = "d4 Nf6 c4 e6 Nc3 b6 Nf3 Bb7 e4 Bb4 Bd3 Bxe4"
KNIGHT_WAS_TAKEN = "d4 Nf6 c4 e6 Nc3 Bb4 e4 b6 Nf3 Bxc3+ bxc3 Nxe4"
PROMOTES = "a4 b5 axb5 c5 b6 a6 b7 d6 g3 h6 Bh3 h5 Bxc8 Qxc8"
BLACK_CASTLES = "e4 e5 Nf3 d6 Bc4 Nf6 d3 Be7 Ng5 O-O Nxf7"
WHITE_TAKES = "e4 e5 Nf3 Nc6 a3 a6 h3 h6 c3 h5 Nxe5"
STALEMATE = "e3 a5 Qh5 Ra6 Qxa5 h5 h4 Rah6 Qxc7 f6 Qxd7+ Kf7 Qxb7 Qd3 Qxb8 Qh7 Qb3+ Be6 a3 Kg6 Qxe6"


def take_game(sans, side="white", wins=None, number=1, **options):
    """A made-up game. `wins` maps a number of half-moves played to White's win% there; it is 50 everywhere else."""
    game = synthetic_game(number, side, sans.split(), **options)
    for played, node in enumerate(game.session.timeline):
        node["win_white"] = (wins or {}).get(played, 50.0)
    return game


def last_takes(game):
    """The cards whose line ends with the last move of the game, by the length of the line."""
    cards = pl.take_cards(game)
    return {card["plies"]: card for card in cards if card["ply"] + card["plies"] == len(game.session.timeline)}


def test_a_take_card_has_the_fields_of_the_other_kinds_and_its_squares_look_and_length():
    game = take_game(KNIGHT)
    game.session.headers.update(White="Player", Black="Opponent")
    game.url = "https://example.org/g1"
    card, = pl.take_cards(game)
    assert card == {
        "id": "lines-take-2-g1:white:9",
        "fen": "r1bqkb1r/ppp2ppp/2np1n2/4p3/2B1P3/5N1P/PPPP1PP1/RNBQK2R w KQkq - 1 5",
        "final_fen": "r1bqkb1r/ppp2ppp/2np4/4p3/2B1n3/2N2N1P/PPPP1PP1/R1BQK2R w KQkq - 0 6",
        "line": ["b1c3", "f6e4"], "kind": "take", "question": "They just took on e4. What can take back?",
        "expected": "c3", "squares": ["c3"], "accepted": ["b1", "c3"], "look": "misleads", "plies": 2,
        "game_id": "g1", "reviewed_side": "white", "ply": 9, "game_url": "https://example.org/g1",
        "badge": {"white": "Player", "black": "Opponent"},
    }
    assert card.keys() - deck_card().keys() == {"accepted", "look", "plies"}


@pytest.mark.parametrize(("side", "sans", "plies", "square", "look", "squares", "accepted"), [
    pytest.param("white", KNIGHT, 2, "e4", "misleads", "c3", "b1 c3", id="a-knight-that-just-came"),
    pytest.param("white", KNIGHT_AND_PAWN, 2, "e4", "shows", "c3 d3", "b1 c3 d3", id="two-takers"),
    # The knight on c3 guards e4 until ...Bb4 pins it. The bishop that takes back comes from f1.
    pytest.param("white", PINNED_IN_THE_LINE, 3, "e4", "misleads", "d3", "d3 f1", id="one-is-pinned-and-one-is-not"),
    pytest.param("white", "d4 Nf6 c4 e6 Nc3 Bb4 f3 b6 e4 Nxe4", 2, "e4", "misleads", "f3", "f3", id="one-of-two-is-pinned"),
    pytest.param("white", PINNED, 2, "e4", "nothing", "", "", id="pinned"),
    pytest.param("white", KNIGHT_WAS_TAKEN, 3, "e4", "nothing", "", "", id="taken-in-the-line"),
    pytest.param("white", "e3 Nf6 Nf3 Ne4 Be2 d6 a3 a6 h3 Nxf2", 2, "f2", "shows", "e1", "e1", id="king"),
    pytest.param("white", "e4 e5 Nf3 Bc5 Be2 Nf6 a3 Nxe4 h3 Nxf2", 2, "f2", "nothing", "", "", id="king-but-protected"),
    pytest.param("white", "e4 c5 d3 Nc6 a3 e5 b4 a6 Nf3 cxb4", 2, "b4", "shows", "a3", "a3", id="pawn"),
    pytest.param("white", PROMOTES, 2, "c8", "misleads", "b7", "b7", id="pawn-that-promotes"),
    # The pawn that just moved to d4 is gone, and the one that took it stands on d3.
    pytest.param("white", "a3 e5 h3 e4 b3 a6 g3 h6 d4 exd3", 2, "d3", "shows", "d1 c2 e2", "c2 d1 e2", id="en-passant"),
    pytest.param("white", "e4 e5 Nf3 Bc5 Bc4 Nf6 a3 Ng4 O-O Nxf2", 2, "f2", "misleads", "f1", "f1 h1", id="castled-rook"),
    pytest.param("white", "e4 e5 Nf3 Nf6 Bc4 Ng4 a3 d6 O-O Nxf2", 2, "f2", "shows", "g1 f1", "e1 f1 g1 h1", id="castled-both"),
    pytest.param("black", BLACK_CASTLES, 2, "f7", "misleads", "f8", "f8 h8", id="black-misleads"),
    pytest.param("black", "Nf3 d5 e3 Nc6 a3 h6 h3 g6 Bb5 e5 Nxe5", 3, "e5", "nothing", "", "", id="black-nothing"),
    pytest.param("black", "Nf3 d5 g3 Nf6 Bg2 e6 a3 a6 c4 h6 cxd5", 3, "d5", "shows", "d8 f6 e6", "d8 e6 f6", id="black-shows"),
])
def test_what_can_take_back_and_where_it_stood(side, sans, plies, square, look, squares, accepted):
    card = last_takes(take_game(sans, side))[plies]
    assert card["question"] == f"They just took on {square}. What can take back?"
    assert (card["look"], card["squares"], card["accepted"]) == (look, squares.split(), accepted.split())
    assert card["expected"] == (squares.split()[0] if squares else "none")


@pytest.mark.parametrize(("side", "sans", "lengths"), [
    pytest.param("white", KNIGHT, [2], id="a-longer-line-would-start-after-seven-half-moves"),
    pytest.param("white", PROMOTES, [2, 3, 4, 5], id="two-to-five-half-moves"),
    pytest.param("white", "e4 e5 Nf3 Nc6 Bc4 d6 h3 Nf6 Nc3 Nd5", [], id="nothing-was-taken"),
    pytest.param("white", WHITE_TAKES, [], id="the-player-took"),
    pytest.param("black", WHITE_TAKES, [2, 3], id="the-opponent-took"),
    pytest.param("white", "e4 e5 Nf3 Bc5 Nc3 d6 a3 a6 h3 Bxf2+", [], id="check"),
    pytest.param("black", "e4 e5 Bc4 Nc6 a3 a6 h3 h6 Qh5 Nf6 Qxf7#", [], id="mate"),
    pytest.param("black", STALEMATE, [], id="stalemate"),
    # Two half-moves before the end the knight that guarded e4 has gone already.
    pytest.param("white", KNIGHT_WAS_TAKEN, [3, 4], id="nothing-can-and-nothing-seems-to"),
    # The pawn that ends on c3 can take back. In the longer lines a knight that cannot stands on c3 first.
    pytest.param("white", "d4 Nf6 c4 e6 Nc3 Bb4 Nf3 c5 h3 Bxc3+ bxc3 cxd4", [2], id="right-and-wrong-at-once"),
    # The same with a bishop on c3, but the knight that stood there can take back from e2.
    pytest.param("white", "d4 c5 e3 a6 Nc3 h6 Bd2 g6 Nce2 b6 Bc3 cxd4", [2, 3, 4], id="right-both-ways"),
])
def test_which_lines_make_a_take_card(side, sans, lengths):
    assert sorted(last_takes(take_game(sans, side))) == lengths


@pytest.mark.parametrize(("side", "sans", "wins", "lengths"), [
    pytest.param("white", KNIGHT, {9: 40.1, 10: 40.1}, [2], id="white-player-9.9"),
    pytest.param("white", KNIGHT, {9: 40.0, 10: 40.0}, [], id="white-player-10"),
    pytest.param("white", KNIGHT, {8: 35.3, 9: 25.3, 10: 25.3}, [], id="white-player-10-that-floats-just-below"),
    pytest.param("white", KNIGHT, {10: 59.9}, [2], id="black-opponent-9.9"),
    pytest.param("white", KNIGHT, {10: 60.0}, [], id="black-opponent-10"),
    pytest.param("black", BLACK_CASTLES, {10: 59.9, 11: 59.9}, [2, 3], id="black-player-9.9"),
    pytest.param("black", BLACK_CASTLES, {10: 60.0, 11: 60.0}, [], id="black-player-10"),
    pytest.param("black", BLACK_CASTLES, {11: 40.1}, [2, 3], id="white-opponent-9.9"),
    pytest.param("black", BLACK_CASTLES, {11: 40.0}, [], id="white-opponent-10"),
    pytest.param("black", BLACK_CASTLES, {9: 40.0, 10: 40.0, 11: 40.0}, [2], id="in-the-longer-line-alone"),
    pytest.param("white", KNIGHT, {9: 80.0}, [2], id="a-gain-is-no-loss"),
    pytest.param("white", KNIGHT, {7: 10.0}, [2], id="before-the-line"),
])
def test_a_line_with_a_move_that_lost_ten_is_left_out(side, sans, wins, lengths):
    assert sorted(last_takes(take_game(sans, side, wins))) == lengths


def test_a_loss_right_after_the_line_does_not_count():
    game = take_game(KNIGHT + " a3", wins={11: 20.0})
    assert [card["id"] for card in pl.take_cards(game)] == ["lines-take-2-g1:white:9"]


@pytest.mark.parametrize(("played", "lengths"), [(7, [2]), (8, []), (9, []), (10, [])])
def test_a_line_with_a_node_without_a_win_chance_is_left_out(played, lengths):
    game = take_game(KNIGHT, wins={played: None})
    assert sorted(last_takes(game)) == lengths
    del game.session.timeline[played]["win_white"]
    assert sorted(last_takes(game)) == lengths


def test_the_pool_has_the_take_cards_of_rapid_games_in_an_order_that_stays(client, monkeypatch):
    games = [take_game(KNIGHT), take_game(PINNED, number=2), take_game(BLACK_CASTLES, "black", number=3),
             take_game(PROMOTES, number=4, speed="blitz", time_control="180")]
    monkeypatch.setattr(pm.history, "my_records", lambda *args: [])
    monkeypatch.setattr(dataset, "load_games", lambda: (games, {}))
    monkeypatch.setattr(puzzle_safety, "_build_pool", lambda: {"cards": [SAFETY]})
    cards = pl.pool()["cards"]
    assert [card["id"] for card in cards] == sorted(
        ["lines-saf-synthetic", "lines-take-2-g1:white:9", "lines-take-2-g2:white:9",
         "lines-take-3-g3:black:9", "lines-take-2-g3:black:10"],
        key=lambda card_id: puzzle_safety.shuffle_key({"id": card_id}),
    )
    games.reverse()
    monkeypatch.setattr(pl, "_POOL", {})
    assert pl.pool()["cards"] == cards


def test_a_served_take_card_shows_the_line_and_gives_nothing_away(client, monkeypatch):
    puzzle = last_takes(take_game(PINNED_IN_THE_LINE))[3]
    card = serve(client, monkeypatch, puzzle)
    assert card == {
        "id": "lines-take-3-g1:white:10", "source": "lines", "fen": puzzle["fen"], "kind": "take",
        "question": "They just took on e4. What can take back?", "game_id": "g1", "reviewed_side": "white", "ply": 10,
        "game_url": None, "badge": {"white": None, "black": None}, "side_to_move": "white",
        "words": ["They: Bb4", "You: Bd3", "They: Bxe4"],
        "day": {"done": 0, "goal": 1, "clean": 0, "text": "Today 0/1"},
    }
    for other in (deck_card(), pl.line_card(SAFETY)):
        assert serve(client, monkeypatch, other).keys() == card.keys()
    black = last_takes(take_game(BLACK_CASTLES, "black"))
    assert serve(client, monkeypatch, black[2])["words"] == ["You: O-O", "They: Nxf7"]
    assert serve(client, monkeypatch, black[3])["words"] == ["They: Ng5", "You: O-O", "They: Nxf7"]


@pytest.mark.parametrize(("sans", "square", "ok", "headline"), [
    pytest.param(KNIGHT, "c3", True, "Right.", id="where-it-stands-at-the-end"),
    pytest.param(KNIGHT, "b1", True, "Right.", id="where-it-stands-on-the-board"),
    pytest.param(KNIGHT, "c4", False, "Not quite: Nc3 takes back.", id="a-piece-that-cannot"),
    pytest.param(KNIGHT, None, False, "Not quite: Nc3 takes back.", id="nothing-though-one-can"),
    pytest.param(KNIGHT_AND_PAWN, "d3", True, "Right.", id="the-second-of-two"),
    pytest.param(KNIGHT_AND_PAWN, "e4", False, "Not quite: Nc3 or d3 takes back.", id="neither-of-two"),
    pytest.param(PINNED, None, True, "Right.", id="nothing-can"),
    pytest.param(PINNED, "c3", False, "Not quite: nothing can take back.", id="a-pinned-piece"),
])
def test_the_answer_to_a_take_card(client, monkeypatch, sans, square, ok, headline):
    monkeypatch.setattr(puzzle_session, "time", SimpleNamespace(time=lambda: 100.0))
    monkeypatch.setattr(pl, "time", SimpleNamespace(time=lambda: 112.34))
    puzzle = last_takes(take_game(sans))[2]
    card = serve(client, monkeypatch, puzzle)
    result = answer(client, card, square, "take" if square else "none").json()
    given = square or "none"
    assert result == {
        "phase": "done", "ok": ok, "answer": given, "expected": puzzle["expected"], "headline": headline,
        "line": {"base": puzzle["fen"], "ucis": puzzle["line"], "sans": sans.split()[-2:]},
        "marks": {"move": None, "squares": puzzle["squares"]},
        "day": {"done": 1, "goal": 1, "clean": int(ok), "text": f"Today 1/1 done · right first try {int(ok)}/1"},
    }
    assert puzzle_rating.load_state()["quizzes"] == {"lines": {puzzle["id"]: {"history": [{
        "at": NOW.isoformat(timespec="seconds"), "ok": ok, "kind": "take", "answer": given,
        "expected": puzzle["expected"], "secs": 12.3, "plies": 2,
    }]}}}


@pytest.mark.parametrize(("kind", "call", "value", "error"), [
    ("take", "hanging", "c3", "Answer the question on this card."),
    ("take", "reply", "c3e4", "Answer the question on this card."),
    ("take", "take", None, "Answer the question on this card."),
    ("take", "take", "h9", "Tap a square."),
    ("take", "take", "none", "Tap a square."),
    ("hanging", "take", "h1", "Answer the question on this card."),
    ("hanging", "none", None, "Answer the question on this card."),
    ("reply", "take", "g1", "Answer the question on this card."),
    ("reply", "none", None, "Answer the question on this card."),
])
def test_an_answer_that_does_not_fit_the_card_is_refused(client, monkeypatch, kind, call, value, error):
    puzzles = {"take": last_takes(take_game(KNIGHT))[2], "hanging": pl.line_card(SAFETY), "reply": deck_card()}
    card = serve(client, monkeypatch, puzzles[kind])
    response = client.post("/api/puzzle/answer", json={"id": card["id"], "call": call, "square": value, "uci": value})
    assert (response.status_code, response.json()) == (400, {"error": error})
    assert puzzle_scan.histories(puzzle_rating.load_state(), "lines") == {}


def test_a_take_card_never_asks_the_engine(client, monkeypatch):
    calls = []

    def refuse(*args, **kwargs):
        calls.append(args)
        raise RuntimeError("unexpected engine call")

    monkeypatch.setattr(engine._EnginePool, "analyse", refuse)
    monkeypatch.setattr(puzzle_flow.lines, "engine_line", refuse)
    monkeypatch.setattr(routes, "_has_engine", lambda: True)
    card = serve(client, monkeypatch, *pl.take_cards(take_game(KNIGHT)))
    assert answer(client, card, "c4").json()["ok"] is False
    assert calls == []


@pytest.mark.parametrize(("cards", "n", "lines"), [
    pytest.param([], 0, [], id="no-answers"),
    pytest.param(["hanging -+", "reply +-", "reply +"], 3, ["Line vision: right 2/3 (hanging 0/1 · reply 2/2)"],
                 id="old-kinds-alone"),
    pytest.param(["3 +-", "2 -+", "2 +"], 3, ["Take back: right 1/2 at 2 half-moves · 1/1 at 3"], id="take-alone"),
    pytest.param(["hanging +", "4 -"], 2,
                 ["Line vision: right 1/1 (hanging 1/1 · reply 0/0)", "Take back: right 0/1 at 4 half-moves"], id="both"),
])
def test_the_stats_count_the_first_answer_on_each_card(cards, n, lines):
    # "2 -+" is a take card of two half-moves, missed at first and right the next day.
    docs = {}
    for key, tries in enumerate(cards):
        kind, marks = tries.split()
        fields = {"kind": "take", "plies": int(kind)} if kind.isdigit() else {"kind": kind}
        docs[str(key)] = {"history": [
            {"at": f"2026-10-{15 + day}T12:00:00", "ok": mark == "+", **fields} for day, mark in enumerate(marks)
        ]}
    assert pl.stats({"quizzes": {"lines": docs}}) == {"n": n, "lines": lines}


def test_fourteen_days_have_six_take_cards_in_turn_and_four_of_the_old_kinds(monkeypatch):
    takes = {plies: take_deck("ssnmnm" * 10, plies) for plies in (2, 3, 4, 5)}
    monkeypatch.setattr(pl, "pool", lambda: {"cards": [*deck_cards(60), *(card for deck in takes.values() for card in deck)]})
    state = {}
    days = [play(monkeypatch, state, day) for day in range(14)]
    for day in days:
        assert Counter(card_id[0] for card_id in day) == {"m": 2, "n": 2, "s": 2, "l": 4}
    # Every answer is right, so ten cards of each length lead to the next, and the turn does not start again.
    waiting = {(look, plies): iter([card["id"] for card in deck if card["id"][0] == look])
               for plies, deck in takes.items() for look in "mns"}
    lengths = [2] * 10 + [3] * 10 + [4] * 10 + [5] * 54
    served = [card_id for day in days for card_id in day]
    assert [card_id for card_id in served if card_id[0] != "l"] == [
        next(waiting[look, plies]) for look, plies in zip(cycle("mns"), lengths)
    ]
    assert [card_id for card_id in served if card_id[0] == "l"] == [f"lines-{n}" for n in range(56)]


def test_a_day_that_ends_in_the_middle_of_the_turn_goes_on_the_next_day(monkeypatch):
    cards = [*take_deck("ssnmnm" * 5), *take_deck("ssnmnm" * 5, 3)]
    monkeypatch.setattr(pl, "pool", lambda: {"cards": cards})
    state = {}
    days = [play(monkeypatch, state, day, count) for day, count in enumerate((4, 1, 3, 7))]
    assert ["".join(card_id[0] for card_id in day) for day in days] == ["mnsm", "n", "smn", "smnsmns"]


@pytest.mark.parametrize("cards", ["old", "take"])
def test_a_pool_of_one_side_still_serves_ten_a_day(monkeypatch, cards):
    pool = {"old": deck_cards(40), "take": take_deck("ssnmnm" * 5) + take_deck("ssnmnm" * 5, 3)}[cards]
    monkeypatch.setattr(pl, "pool", lambda: {"cards": pool})
    state = {}
    assert len({card_id for day in range(3) for card_id in play(monkeypatch, state, day)}) == 30


def test_when_new_cards_run_out_the_other_side_and_then_a_due_card_is_served(monkeypatch):
    # Three take cards of the first length and one that is longer: it is served all the same.
    cards = [*take_deck("mns"), *take_deck("m", 4), *deck_cards(8)]
    monkeypatch.setattr(pl, "pool", lambda: {"cards": cards})
    state = {}
    first = play(monkeypatch, state, 0)
    assert [card_id for card_id in first if card_id[0] != "l"] == ["m2-0", "n2-1", "s2-2", "m4-0"]
    assert [card_id for card_id in first if card_id[0] == "l"] == [f"lines-{n}" for n in range(6)]
    # Right answers alone bring a card back after three days, when nothing new is left.
    later = play(monkeypatch, state, 3)
    assert later[:2] == ["lines-6", "lines-7"] and set(later[2:]) < set(first)


@pytest.mark.parametrize(("answers", "plies"), [
    pytest.param([], 2, id="at-the-start"),
    pytest.param([(2, "+++++++++")], 2, id="nine-answers"),
    pytest.param([(2, "++++++++--")], 3, id="8-of-10"),
    pytest.param([(2, "+++++++---")], 2, id="7-of-10"),
    pytest.param([(2, "++++++++++"), (3, "++++++----")], 3, id="6-of-10"),
    pytest.param([(2, "++++++++++"), (3, "+++++-----")], 2, id="5-of-10"),
    pytest.param([(2, "----------")], 2, id="not-below-2"),
    pytest.param([(2, "++++++++++"), (3, "++++++++++"), (4, "++++++++++")], 5, id="up-to-5"),
    pytest.param([(2, "++++++++++"), (3, "++++++++++"), (4, "++++++++++"), (5, "++++++++++")], 5, id="not-above-5"),
    # Eight of the last ten are right, but the second ten has only begun.
    pytest.param([(2, "---+++++++" "+")], 2, id="the-next-ten-start-afresh"),
    pytest.param([(2, "---+++++++" "++++++++--")], 3, id="the-second-ten-decides-alone"),
    pytest.param([(2, "++++++++++"), (3, "+++++++++")], 3, id="a-new-length-starts-afresh"),
    pytest.param([(2, "+++++++++"), (3, "++++++++++")], 2, id="another-length-does-not-count"),
    pytest.param([(2, "+++++++++"), (3, "-----"), (2, "+")], 3, id="another-length-between-does-not-count"),
])
def test_ten_first_answers_decide_the_length(answers, plies):
    marks = [(length, mark) for length, tries in answers for mark in tries]
    histories = {
        f"take-{n}": [{"at": (NOW + timedelta(minutes=n)).isoformat(), "ok": mark == "+", "kind": "take", "plies": length}]
        for n, (length, mark) in enumerate(marks)
    }
    histories["old"] = [{"at": NOW.isoformat(), "ok": True, "kind": "reply"}]
    # The time of the answers decides, not their place in the file.
    assert pl.take_plies(dict(reversed(histories.items()))) == plies


def test_a_second_answer_on_a_card_does_not_count_for_the_length():
    histories = {
        f"take-{n}": [{"at": (NOW + timedelta(days=day, minutes=n)).isoformat(), "ok": True, "kind": "take", "plies": 2}
                      for day in (0, 1)]
        for n in range(9)
    }
    assert pl.take_plies(histories) == 2
    histories["last"] = [{"at": (NOW + timedelta(days=2)).isoformat(), "ok": True, "kind": "take", "plies": 2}]
    assert pl.take_plies(histories) == 3


def test_a_returning_take_card_keeps_its_length_when_new_ones_are_shorter(monkeypatch):
    cards = [card for plies in (2, 3, 4) for card in take_deck("ssnmnm" * 5, plies)]
    monkeypatch.setattr(pl, "pool", lambda: {"cards": cards})
    state = {}
    first, second = (play(monkeypatch, state, day, ok=ok) for day, ok in enumerate((True, False)))
    assert {card_id[1] for card_id in first} == {"2"} and {card_id[1] for card_id in second} == {"3"}
    third = play(monkeypatch, state, 2)
    back = [card_id for card_id in third if card_id in second]
    assert len(back) == 3 and {card_id[1] for card_id in third if card_id not in back} == {"2"}


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_line_vision_board():
    subprocess.run(["node", Path(__file__).parent / "js/lines.mjs"], check=True, timeout=30)
