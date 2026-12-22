import contextlib
import io
import json
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from server import config
from server.core import puzzle_rating, puzzle_session, puzzle_threats as threats
from server.insights import __main__ as insights_cli
from server.web import app as app_module
from test_threats_cards import games, loose_knight_on_h5, phase_cards

FREE, THREAT, QUIET = "thr-g0-5", "thr-g1-6", "thr-g1-2"
QUESTION = "Tap what their last move threatens, or the piece it left loose. Neither? Tap No threat."


@pytest.fixture
def board(games, monkeypatch):
    monkeypatch.setattr(threats, "_now", lambda: datetime(2026, 12, 4, 12).astimezone())
    monkeypatch.setattr(threats.dataset, "load_games", lambda: (games, {}))
    monkeypatch.setattr(threats.dataset, "history_key", lambda: tuple(game.game_id for game in games))
    monkeypatch.setattr(threats, "_POOL", {})
    puzzle_session.clear_current()
    yield TestClient(app_module.create_app())
    puzzle_session.clear_current()


def _next(client):
    return client.get("/api/puzzle/next", params={"source": "threats"})


def _answer(client, card_id, call, square=None):
    body = {"id": card_id, "call": call}
    if square is not None:
        body["square"] = square
    return client.post("/api/puzzle/answer", json=body)


def test_question_is_identical_for_threat_none_and_free_cards(board):
    cards = threats.pool()["cards"]
    assert {card["expected"] for card in cards} == {threats.THREAT, threats.NONE, threats.FREE}
    assert {threats.question(card) for card in cards} == {QUESTION}


def test_serving_hides_the_solution_until_the_answer_and_reveals_the_correct_line(board):
    for i, card_id in enumerate((FREE, QUIET, THREAT)):
        card = next(card for card in threats.pool()["cards"] if card["id"] == card_id)
        response = _next(board)
        assert response.status_code == 200
        day_text = f"Today {i}/3" + (f" · right first try {i}/{i}" if i else "")
        assert response.json() == {
            "id": card_id, "source": "threats", "fen": card["prev_fen"], "setup_move": card["setup"],
            "setup_san": card["setup_san"], "solve_fen": card["fen"], "side_to_move": card["color"],
            "question": QUESTION,
            "day": {"done": i, "goal": 3, "clean": i, "text": day_text},
            "game_id": card["game_id"], "reviewed_side": card["reviewed_side"], "ply": card["ply"], "game_url": None,
            "badge": {"white": None, "black": None, "speed": "rapid", "date": card["date"]},
        }
        for hidden in ['"tempt"', "Their threat", "Free piece", *card["pv_san"][:1]]:
            assert hidden not in response.text
        prog = puzzle_session.get_current()
        assert prog is not None and prog.puzzle["tempt"] == card["tempt"]
        if card_id == QUIET:
            res = _answer(board, card_id, "none").json()
            assert (res["outcome"], res["headline"], res["title"]) == ("clear", "Correct. There's no threat here", "No threat")
            assert res["line"]["ucis"] == res["line"]["sans"] == []
            assert res["tags"] == []
        else:
            res = _answer(board, card_id, "threat", "d4").json()
            free = card_id == FREE
            assert res["outcome"] == "found"
            assert res["headline"] == ("Correct. You found the free piece" if free else "Correct. You found their threat")
            assert res["title"] == ("Free piece: Nxd4" if free else "Their threat: Nxd4")
            assert res["tags"] == ["free piece" if free else "hanging piece", "missed in the game"]
            assert res["line"] == {"base": card["fen"] if free else card["null_fen"], "ucis": card["pv"], "sans": card["pv_san"]}
        assert res["phase"] == "done" and res["ok"] is True
        (attempt,) = puzzle_rating.load_state()["quizzes"]["threats"][card_id]["history"]
        assert attempt["tempt"] == card["tempt"]
        assert res["marks"] == {
            "move": "f3d4" if card_id == FREE else None, "threat": "f3d4" if card_id == THREAT else None,
            "squares": card["squares"], "pick": None if card_id == QUIET else "d4", "pick_ok": True,
        }
        for key in ("expected", "explain", "steps_lead", "steps", "why", "note"):
            assert res[key] == card[key]
        assert "rating" not in res and "your_rating" not in res


@pytest.mark.parametrize(("call", "square", "outcome", "headline"), [
    ("threat", "e4", "wrong_square", "Not that square. See the marked squares"),
    ("none", None, "missed", "There was a threat. See the marked squares"),
])
def test_incorrect_answers_show_the_pick_and_marked_squares(board, call, square, outcome, headline):
    assert _next(board).json()["id"] == FREE
    res = _answer(board, FREE, "threat", "e4").json()
    assert (res["outcome"], res["headline"]) == ("wrong_square", "Not that square. See the marked squares")
    assert _next(board).json()["id"] == QUIET
    res = _answer(board, QUIET, "threat", "d4").json()
    assert (res["ok"], res["outcome"], res["headline"]) == (False, "false_alarm", "There's no threat here")
    assert res["marks"] == {"move": None, "threat": None, "squares": [], "pick": "d4", "pick_ok": False}
    assert _next(board).json()["id"] == THREAT
    res = _answer(board, THREAT, call, square).json()
    assert (res["ok"], res["outcome"], res["headline"]) == (False, outcome, headline)
    assert res["marks"] == {"move": None, "threat": "f3d4", "squares": ["d4"], "pick": square, "pick_ok": False}


def test_invalid_calls_and_squares_keep_the_card_open_and_only_one_answer_is_filed(board):
    _next(board)
    for call, square in (("safe", None), ("threat", None), ("threat", "a9")):
        assert _answer(board, FREE, call, square).status_code == 400
    assert puzzle_rating.load_state()["quizzes"] == {}
    assert _answer(board, FREE, "threat", "d4").status_code == 200
    again = _answer(board, FREE, "threat", "e4")
    assert again.status_code == 400 and again.json()["error"] == "This card is already answered."
    assert len(puzzle_rating.load_state()["quizzes"]["threats"][FREE]["history"]) == 1


def test_no_threat_on_a_free_card_records_a_miss_and_names_the_piece(board):
    assert _next(board).json()["id"] == FREE
    response = _answer(board, FREE, "none")
    assert response.status_code == 200
    result = response.json()
    assert (result["ok"], result["outcome"], result["headline"]) == (False, "missed", "You missed the free piece")
    assert result["title"] == "Free piece: Nxd4"
    assert result["explain"] == "After Nd4, their knight on d4 is left unguarded."
    assert result["marks"] == {"move": "f3d4", "threat": None, "squares": ["d4"], "pick": None, "pick_ok": False}
    (attempt,) = puzzle_rating.load_state()["quizzes"]["threats"][FREE]["history"]
    assert (attempt["expected"], attempt["answer"], attempt["ok"]) == ("free", "none", False)


def test_move_hint_giveup_and_resume_are_off_and_a_stale_answer_is_refused(board):
    _next(board)
    for route, extra, error in (
        ("move", {"uci": "f3d4"}, "Answer by tapping a square or No threat; this card takes no moves."),
        ("hint", {}, "Threats has no hints."),
        ("giveup", {}, QUESTION),
    ):
        res = board.post(f"/api/puzzle/{route}", json={"id": FREE, **extra})
        assert res.status_code == 400
        assert res.json()["error"] == error
    assert board.get("/api/puzzle/current").json() == {"active": False}
    stale = _answer(board, THREAT, "none")
    assert stale.status_code == 409 and "Threats" in stale.json()["error"]
    assert puzzle_rating.load_state()["quizzes"] == {}
    assert _answer(board, FREE, "threat", "d4").status_code == 200


def test_only_the_threats_history_and_daily_streak_change_on_answer(board, monkeypatch, streak_clock):
    streak_clock("2026-12-05T02:59")
    before = puzzle_rating.load_state()
    rating = board.get("/api/puzzle/config").json()
    _next(board)
    _answer(board, FREE, "threat", "d4")
    assert puzzle_rating.load_state()["daily_streak"] == 1
    _next(board)
    _answer(board, QUIET, "none")
    _next(board)
    served_state = puzzle_rating.load_state()
    prog = puzzle_session.get_current()
    monkeypatch.setattr(threats, "time", SimpleNamespace(time=lambda: prog.started_at + 7.4))
    res = _answer(board, THREAT, "threat", "e4").json()
    at = threats._now().isoformat(timespec="seconds")
    assert res["answer"] == "e4" and res["times"] == {"call": None, "card": 7.4, "text": "Time: card 7.4 s"}
    after = puzzle_rating.load_state()
    assert after["quizzes"]["threats"][THREAT] == {"history": [{
        "id": f"{THREAT}@{at}", "at": at, "ok": False, "expected": "threat", "answer": "e4", "kind": "hanging",
        "missed": True, "pv": ["f3d4", "g8f6", "d4b5"], "pv_san": ["Nxd4", "Nf6", "Nb5"], "secs": 7.4, "tempt": 0,
    }]}
    del after["quizzes"]["threats"][THREAT]
    assert after == served_state
    changed = ("quizzes", threats.QUEUE, "daily_streak", "best_daily_streak", "last_active_date")
    assert {k: v for k, v in after.items() if k not in changed} == {
        k: v for k, v in before.items() if k not in changed}
    assert after["daily_streak"] == after["best_daily_streak"] == 1
    assert after["last_active_date"] == "2026-12-04"
    again = board.get("/api/puzzle/config").json()
    assert again["daily_streak"] == again["best_daily_streak"] == 1
    for key in ("your_rating", "rd", "streak", "best_streak"):
        assert again[key] == rating[key]


def test_day_goal_uses_first_tries_and_cards_keep_coming_after_ten(board, monkeypatch):
    card = next(c for c in threats.pool()["cards"] if c["expected"] == threats.THREAT)
    cards = [{**card, "id": f"thr-g{n}-5"} for n in range(11)]
    monkeypatch.setattr(threats, "pool", lambda: {"cards": cards})
    for i, card in enumerate(cards[:10]):
        assert _next(board).json()["id"] == card["id"]
        res = _answer(board, card["id"], "threat", "d4" if i % 3 != 2 else "e4").json()
        if i == 2:
            assert res["day"]["text"] == "Today 3/10 · right first try 2/3"
    assert res["day"] == {"done": 10, "goal": 10, "clean": 7, "text": "Today 10/10 done · right first try 7/10"}
    assert _next(board).json()["id"] == cards[10]["id"]
    _answer(board, cards[10]["id"], "threat", "d4")
    assert _next(board).json()["id"] == cards[2]["id"]


@pytest.fixture
def seoul_clock(monkeypatch):
    with contextlib.ExitStack() as restore:
        if hasattr(time, "tzset"):
            restore.callback(time.tzset)
            local = restore.enter_context(monkeypatch.context())
            local.setenv("TZ", "Asia/Seoul")
            time.tzset()
        yield


def test_one_am_in_seoul_counts_toward_yesterday_and_the_latest_serve_sets_its_goal(board, games, monkeypatch, seoul_clock):
    monkeypatch.setattr(threats, "_now", lambda: datetime(2026, 12, 5, 1).astimezone())
    assert _next(board).json()["day"]["text"] == "Today 0/3"
    assert _answer(board, FREE, "threat", "d4").json()["day"]["text"] == "Today 1/3 · right first try 1/1"
    assert puzzle_rating.load_state()[threats.QUEUE] == {"2026-12-04": 3}
    games.pop(0)
    assert _next(board).json()["day"]["goal"] == 2
    assert puzzle_rating.load_state()[threats.QUEUE] == {"2026-12-04": 2}
    monkeypatch.setattr(threats, "_now", lambda: datetime(2026, 12, 5, 3).astimezone())
    assert _next(board).json()["day"]["text"] == "Today 0/2"
    assert puzzle_rating.load_state()[threats.QUEUE] == {"2026-12-04": 2, "2026-12-05": 2}
    assert _answer(board, THREAT, "none").json()["day"]["text"] == "Today 1/2 · right first try 0/1"


def test_empty_pool_returns_the_threats_message(board, games):
    games.clear()
    missing = _next(board)
    assert missing.status_code == 200
    assert missing.json()["empty"] == "No Threats cards yet - analyse some of your rapid games first."
    assert "error" not in missing.json()
    assert missing.json()["day"] == {"done": 0, "goal": 0, "clean": 0, "text": "Today 0/0"}


def test_stats_count_first_tries_and_time_every_answer(board, monkeypatch):
    assert board.get("/api/puzzle/state").json()["threats"] == {"n": 0, "lines": []}
    elapsed = iter((5.0, 8.0, 9.0, 12.0))
    for card_id, call, square in ((FREE, "threat", "d4"), (QUIET, "none", None), (THREAT, "none", None), (QUIET, "threat", "d4")):
        assert _next(board).json()["id"] == card_id
        prog = puzzle_session.get_current()
        end = prog.started_at + next(elapsed)
        monkeypatch.setattr(threats, "time", SimpleNamespace(time=lambda: end))
        if card_id == QUIET and square:
            monkeypatch.setattr(threats, "_now", lambda: datetime(2026, 12, 4, 13).astimezone())
        res = _answer(board, card_id, call, square).json()
        if card_id == FREE:
            assert board.get("/api/puzzle/state").json()["threats"]["lines"] == [
                "Free pieces: right first try 1/1 (100%)", "Missed in your games: right first try 1/1",
                "Time per card: median 5.0 s (n=1)",
            ]
    assert res["day"]["text"] == "Today 3/3 done · right first try 2/3"
    assert board.get("/api/puzzle/state").json()["threats"] == {"n": 3, "lines": [
        "Threat cards: right first try 0/1 (0%) · said No threat 1/1",
        "No-threat cards: right first try 1/1 (100%)",
        "Free pieces: right first try 1/1 (100%)",
        "By kind (right/seen): hanging piece 0/1",
        "Missed in your games: right first try 1/2",
        "Time per card: median 8.5 s (n=4)",
        "No-threat cards U 0–1: right first try 1/1 (100%) · 95% Wilson 20.7%–100.0%",
    ]}


def test_stats_rank_threat_kinds_and_omit_empty_groups():
    docs = {}
    for i, (kind, ok, answer) in enumerate([
        ("fork", False, "none"), ("hanging", True, "d4"), ("hanging", False, "e4"), ("hanging", True, "d4"),
    ]):
        docs[f"thr-g{i}-5"] = {"history": [{
            "at": "2026-12-04T12:00:00+09:00", "kind": kind, "ok": ok, "expected": "threat", "answer": answer,
        }]}
    assert threats.stats({"quizzes": {"threats": docs}}) == {"n": 4, "lines": [
        "Threat cards: right first try 2/4 (50%) · said No threat 1/4",
        "By kind (right/seen): hanging piece 2/3 · fork 0/1",
    ]}


def _attempts_output(folder):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert insights_cli.main(["attempts", "--mode", "threats", "--data-dir", str(folder)]) == 0
    return json.loads(out.getvalue())


def test_export_reads_state_without_writing_and_includes_every_pool_card(board, tmp_path, monkeypatch):
    _next(board)
    _answer(board, FREE, "threat", "d4")
    path = tmp_path / "puzzles" / "state.json"
    before = path.read_bytes()
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path / "elsewhere"))
    dump = _attempts_output(tmp_path)
    assert path.read_bytes() == before
    assert set(dump) == {"mode", "docs", "records", "queue"}
    assert dump["mode"] == "threats" and dump["queue"] == {"2026-12-04": 3}
    assert set(dump["docs"]) == {FREE}
    assert dump["docs"][FREE]["first"]["tempt"] == 2
    assert set(dump["records"]) == {FREE, THREAT, QUIET}
    assert dump["records"][THREAT] == {
        "id": THREAT, "expected": "threat", "kind": "hanging", "kind_label": "hanging piece",
        "pv": ["f3d4", "g8f6", "d4b5"], "pv_san": ["Nxd4", "Nf6", "Nb5"], "missed": True, "tempt": 0,
    }


def test_export_keeps_a_missed_threat_after_it_leaves_the_selection(board, monkeypatch):
    threat = next(c for c in threats.pool()["cards"] if c["id"] == THREAT)
    cards = [threat]
    monkeypatch.setattr(threats.dataset, "history_key", lambda: (len(cards),))
    monkeypatch.setattr(threats, "threats_pool", lambda games, verdicts: cards)
    assert _next(board).json()["id"] == THREAT
    assert _answer(board, THREAT, "none").json()["outcome"] == "missed"

    cards.extend({**threat, **c, "missed": True} for c in phase_cards("threat", 4, 2, 1))
    assert THREAT not in {c["id"] for c in threats.pool()["cards"]}
    dump = threats.attempt_docs(puzzle_rating.load_state())
    assert dump["docs"][THREAT]["first"]["ok"] is False
    assert dump["records"][THREAT] == {
        "id": THREAT, "expected": "threat", "kind": "hanging", "kind_label": "hanging piece",
        "pv": ["f3d4", "g8f6", "d4b5"], "pv_san": ["Nxd4", "Nf6", "Nb5"], "missed": True, "tempt": 0,
    }


def test_stored_answer_outlives_a_card_that_left_the_pool(board, games):
    # A No threat card answered the day before. White's bishop on f4 hangs in it, so the pool no longer has it.
    left = "thr-g2-7"
    games.append(loose_knight_on_h5("Bf4"))
    threats.append_verdicts({"game_id": "g2", "side": "white", "picks": [{"ply": 7, "expected": "none"}]})
    noon = datetime(2026, 12, 3, 12).astimezone()
    at = noon.isoformat()
    stored = {"id": f"{left}@{at}", "at": at, "ok": True, "expected": "none", "answer": "none"}
    puzzle_rating.update_state(lambda state: state["quizzes"].update(threats={left: {"history": [stored]}}))
    assert {c["id"] for c in threats.pool()["all_cards"]} == {FREE, THREAT, QUIET}

    assert _next(board).json()["id"] == FREE
    assert _answer(board, FREE, "none").json()["day"]["text"] == "Today 1/3 · right first try 0/1"
    state = puzzle_rating.load_state()
    assert state["quizzes"]["threats"][left] == {"history": [stored]}
    assert threats.day_status(state, noon.date()) == {
        "done": 1, "goal": 3, "clean": 1, "text": "Today 1/3 · right first try 1/1",
    }
    dump = threats.attempt_docs(state)
    assert dump["docs"][left]["history"] == [stored]
    assert set(dump["docs"]) == {FREE, left}
    assert set(dump["records"]) == {FREE, THREAT, QUIET}


def test_export_handles_old_and_missing_state(board, tmp_path):
    _next(board)
    path = tmp_path / "puzzles" / "state.json"
    old = json.loads(path.read_bytes())
    del old["threat_queue"]
    path.write_text(json.dumps(old), encoding="utf-8")
    assert _attempts_output(tmp_path)["queue"] == {}
    assert puzzle_rating.load_state()["threat_queue"] == {}
    path.unlink()
    assert _attempts_output(tmp_path) == {"mode": "threats", "docs": {}, "records": {}, "queue": {}}
    assert not path.exists()


@pytest.fixture
def replay_pool(board, monkeypatch):
    base = {c["expected"]: c for c in threats.pool()["cards"]}
    cards = [
        dict(base[kind], id=f"{kind}-{i}", missed=kind == threats.FREE, tempt=i % 6)
        for kind, count in [(threats.THREAT, 30), (threats.FREE, 20), (threats.NONE, 50)] for i in range(count)
    ]
    ordered = threats.serving_order(cards)
    monkeypatch.setattr(threats, "pool", lambda: {"cards": ordered})


def test_stratified_pool_alternates_and_caps_free_cards_at_two():
    cards = phase_cards("threat", 6, 4, 2) + phase_cards("none", 8, 7, 5) + phase_cards("free", 3, 3, 2)
    for card in cards:
        card["missed"] = card["expected"] == "free"
        card["tempt"] = 0
    ordered = threats.serving_order(threats.stratified_pool(cards))
    assert len(ordered) == 31
    now = datetime(2026, 12, 4, 12).astimezone()
    attempts = {}
    for expected in ["free", "none"] * 2 + ["threat", "none"] * 3:
        card = threats.pick_daily(ordered, attempts, now.date())
        assert card["expected"] == expected
        attempts[card["id"]] = [{"at": now.isoformat(), "expected": expected, "ok": True}]


def test_threats_ten_day_replay(board, replay_pool, monkeypatch):
    start = datetime(2026, 12, 4, 12).astimezone()
    seen = set()
    for day in range(10):
        threat_count = free_count = none_count = 0
        for turn in range(10):
            instant = start + timedelta(days=day, minutes=turn)
            monkeypatch.setattr(threats, "_now", lambda: instant)
            served = _next(board).json()
            assert served["id"] not in seen
            seen.add(served["id"])
            assert served["day"]["done"] == turn
            result = _answer(board, served["id"], "threat", "a1").json()
            kind = result["expected"]
            assert (kind != threats.NONE) == (threat_count == none_count)
            threat_count += kind != threats.NONE
            free_count += kind == threats.FREE
            none_count += kind == threats.NONE
            assert free_count <= 2
        assert (threat_count, none_count) == (5, 5)
        assert result["day"]["done"] == result["day"]["goal"] == 10
    assert len(seen) == 100


def test_none_side_orders_unseen_then_tempt_then_gain_then_pool_order(board, monkeypatch):
    base = next(c for c in threats.pool()["cards"] if c["expected"] == threats.NONE)
    specs = [("seen", 5, 99), ("low", 1, 99), ("no-gain", 2, None), ("far", 2, -50),
             ("z", 2, 87), ("a", 2, 87), ("higher", 3, 10)]
    cards = [dict(base, id=cid, tempt=u, gain=gain) for cid, u, gain in specs]
    monkeypatch.setattr(threats, "pool", lambda: {"cards": cards})
    puzzle_rating.update_state(lambda state: state["quizzes"].update(threats={"seen": {"history": [
        {"expected": "none", "at": "2026-12-02T12:00:00Z", "ok": True},
    ]}}))
    for cid in ("higher", "z", "a", "far", "no-gain", "low", "seen"):
        assert _next(board).json()["id"] == cid
        assert _answer(board, cid, "none").status_code == 200


def test_previously_tried_none_cards_use_history_before_tempt_and_gain(board, monkeypatch):
    base = next(c for c in threats.pool()["cards"] if c["expected"] == threats.NONE)
    specs = [
        ("twice", 5, 99, 2, False), ("right-high", 5, 99, 1, True), ("miss-new", 5, 99, 3, False),
        ("miss-low", 1, 99, 2, False), ("miss-high-far", 4, 30, 2, False),
        ("miss-high-near", 4, 95, 2, False), ("miss-first", 0, 0, 1, False),
    ]
    cards, docs = [], {}
    for cid, u, gain, day, ok in specs:
        cards.append(dict(base, id=cid, tempt=u, gain=gain))
        docs[cid] = {"history": [{"at": f"2026-12-{day:02}T12:00:00Z", "expected": "none", "ok": ok}]}
    docs["twice"]["history"].append({"at": "2026-12-03T13:00:00Z", "expected": "none", "ok": True})
    monkeypatch.setattr(threats, "pool", lambda: {"cards": cards})
    puzzle_rating.update_state(lambda state: state["quizzes"].update(threats=docs))
    for cid in ("miss-first", "miss-high-near", "miss-high-far", "miss-low", "miss-new", "right-high", "twice"):
        assert _next(board).json()["id"] == cid
        assert _answer(board, cid, "none").status_code == 200


def test_free_cap_holds_for_a_long_day_and_resets_at_the_training_day_boundary(board, monkeypatch):
    base = {c["expected"]: c for c in threats.pool()["cards"]}
    cards = [dict(base[kind], id=f"{kind}-{i}") for kind in (threats.FREE, threats.THREAT) for i in range(10)]
    monkeypatch.setattr(threats, "pool", lambda: {"cards": cards})
    for day in (4, 5):
        start = datetime(2026, 12, day, 3).astimezone()
        for turn in range(10):
            instant = start + timedelta(minutes=turn if turn < 9 else 24 * 60 - 1)
            monkeypatch.setattr(threats, "_now", lambda: instant)
            served = _next(board).json()
            assert served["day"]["done"] == turn
            kind = _answer(board, served["id"], "threat", "d4").json()["expected"]
            assert kind == (threats.FREE if turn < 2 else threats.THREAT)


def test_retries_of_a_free_card_use_one_daily_slot(board, monkeypatch):
    free = next(c for c in threats.pool()["cards"] if c["expected"] == threats.FREE)
    cards = [free]
    monkeypatch.setattr(threats, "pool", lambda: {"cards": cards})
    for minute in range(3):
        monkeypatch.setattr(threats, "_now", lambda: datetime(2026, 12, 4, 12, minute).astimezone())
        assert _next(board).json()["id"] == FREE
        assert _answer(board, FREE, "none").json()["day"]["done"] == 1
    cards.extend([dict(free, id="second"), dict(free, id="third")])
    assert _next(board).json()["id"] == "second"
    assert _answer(board, "second", "none").json()["day"]["done"] == 2
    done = _next(board)
    assert done.status_code == 200
    assert done.json()["empty"] == "Today's free-piece limit is reached. New cards come tomorrow."
    assert "error" not in done.json()


def test_capped_free_cards_yield_to_none_then_wait_for_tomorrow(board, monkeypatch):
    base = {c["expected"]: c for c in threats.pool()["cards"]}
    cards = [dict(base[kind], id=f"{kind}-{i}") for i in range(4) for kind in (threats.FREE, threats.NONE)]
    monkeypatch.setattr(threats, "pool", lambda: {"cards": cards})
    kinds = []
    for _ in range(6):
        served = _next(board).json()
        kinds.append(_answer(board, served["id"], "threat", "a1").json()["expected"])
    assert kinds == ["free", "none", "free", "none", "none", "none"]
    cards[:] = [c for c in cards if c["expected"] == threats.FREE]
    done = _next(board)
    assert done.status_code == 200
    assert done.json()["empty"] == "Today's free-piece limit is reached. New cards come tomorrow."
    assert "error" not in done.json()
    monkeypatch.setattr(threats, "_now", lambda: datetime(2026, 12, 5, 12).astimezone())
    assert _next(board).json()["id"] == "free-2"
