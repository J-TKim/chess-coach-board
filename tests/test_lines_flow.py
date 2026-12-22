from datetime import datetime, timedelta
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


def answer(client, card, value):
    key = "uci" if card["kind"] == "reply" else "square"
    return client.post("/api/puzzle/answer", json={"id": card["id"], "call": card["kind"], key: value})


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
    assert pl.stats(puzzle_rating.load_state())["n"] == 3


def deck_cards(count):
    return [{**deck_card(), "id": f"lines-{n}"} for n in range(count)]


def play(monkeypatch, state, day, count=10, ok=True):
    """Serve and answer `count` cards on a day counted from NOW and return their ids."""
    served = []
    for minute in range(count):
        now = NOW + timedelta(days=day, minutes=minute)
        monkeypatch.setattr(pm, "_now", lambda: now)
        card = pl.next_card(state)
        puzzle_scan._file(state, pl.SOURCE, card["id"], {"at": now.isoformat(), "ok": ok})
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
    # The first place of 23 October is for a returning card.
    monkeypatch.setattr(pm, "_now", lambda: NOW + timedelta(days=8))
    assert serve(client, monkeypatch, *cards) == new


def test_without_a_miss_the_cards_come_in_pool_order(monkeypatch):
    monkeypatch.setattr(pl, "pool", lambda: {"cards": deck_cards(40)})
    state = {}
    # Four days later the first ten would be due again if a right answer alone brought a card back.
    assert play(monkeypatch, state, 0) + play(monkeypatch, state, 4) == [f"lines-{n}" for n in range(20)]


@pytest.mark.parametrize("ok", [True, False])
def test_six_of_ten_missed_cards_come_back_among_four_new_ones_whatever_the_answers(monkeypatch, ok):
    monkeypatch.setattr(pl, "pool", lambda: {"cards": deck_cards(40)})
    state = {}
    assert play(monkeypatch, state, 0, ok=False) == [f"lines-{n}" for n in range(10)]
    assert play(monkeypatch, state, 1, ok=ok) == [f"lines-{n}" for n in (0, 10, 11, 12, 13, 1, 2, 3, 4, 5)]


def test_fourteen_days_of_returning_line_vision_cards(monkeypatch):
    monkeypatch.setattr(pl, "pool", lambda: {"cards": deck_cards(160)})
    state = {}

    def serve_one(day, turn, ok):
        card_id, = play(monkeypatch, state, day, count=1, ok=ok)
        return card_id, pl.SOURCE

    play_fourteen_days(serve_one, (pl.SOURCE,))


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_line_vision_board():
    subprocess.run(["node", Path(__file__).parent / "js/lines.mjs"], check=True, timeout=30)
