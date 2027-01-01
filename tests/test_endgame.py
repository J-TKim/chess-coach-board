import shutil
import subprocess
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import chess
import chess.engine
import chess.pgn
import pytest
from fastapi.testclient import TestClient

from server import config
from server.core import analysis_cache, engine, game_analysis, history, puzzle_endgame as endgame
from server.core import puzzle_mistakes, puzzle_rating, puzzle_scan, puzzle_session, tablebase
from server.core.evaluation import win_percent
from server.insights.__main__ import ATTEMPT_MODES
from server.web import jobs, routes_puzzles
from server.web.app import create_app
from test_deck_flow import REVIEW_DAYS, assert_preview_is_the_next_card, preview
from test_today_drills import _utc


ROOK = "6k1/5ppp/8/8/8/8/PPP5/1R4K1 w - - 0 31"
ROOKS = ROOK.replace("6k1", "r5k1")
PAWNS = ROOK.replace("1R4K1", "6K1")
SEVEN = "6k1/6pp/8/8/8/8/PP6/1R4K1 w - - 0 31"
MATE = "7k/8/5KQ1/8/8/8/8/8 w - - 0 31"
NOW = datetime(2026, 12, 4, 12).astimezone()


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(config, "USERNAME", "")
    monkeypatch.setattr(config, "USERNAME_ALIASES", [])
    monkeypatch.setattr(config, "ANALYSIS_CACHE_ENABLED", True)
    monkeypatch.setattr(config, "TABLEBASE_ENABLED", True)
    monkeypatch.setattr(config, "PUZZLES_ENABLED", True)
    monkeypatch.setattr(tablebase, "_cache", {})
    monkeypatch.setattr(tablebase, "probe", lambda fen: pytest.fail("Unexpected probe"))
    monkeypatch.setattr(tablebase, "keeps_result", lambda fen, uci, game_drawn: False)  # the review of a game takes the scores as they are
    monkeypatch.setattr(endgame, "_POOL", {})
    monkeypatch.setattr(puzzle_scan, "pool_refresher", None)
    monkeypatch.setattr(puzzle_scan, "_now", lambda: NOW)
    monkeypatch.setattr(puzzle_session, "_CURRENT", None)
    monkeypatch.setattr(jobs, "status", lambda: {"status": "idle"})
    monkeypatch.setattr(routes_puzzles, "_has_engine", lambda: True)


def _record(monkeypatch, fen=ROOK, line="a2a3", scores=(50, 50), clock="600"):
    board = chess.Board(fen)
    player = "white" if board.turn else "black"
    for uci in line.split():
        board.push_uci(uci)
    game = chess.pgn.Game.from_board(board)
    game.headers.update(White="test-white", Black="test-black", TimeControl=clock, Date="2026.12.01")
    values = iter(scores)

    def evaluate(board, *, depth):
        best = min(board.legal_moves, key=lambda move: move.uci())
        return game_analysis._PosEval(next(values), 0, [best.uci()], False)

    monkeypatch.setattr(game_analysis, "_evaluate_position", evaluate)
    session = game_analysis.analyze_game(str(game), player=player)
    analysis_cache.store(session)
    history.append_record(history.build_game_record(session))
    return session


@pytest.mark.parametrize("back, accepted", [
    ("1R4K1", True), ("1Q4K1", True), ("6K1", True),
    ("1B4K1", False), ("1N4K1", False), ("1RN3K1", False),
    ("1RR3K1", False), ("1QR3K1", False), ("1QQ3K1", False),
])
def test_material_is_counted_on_players_side(monkeypatch, back, accepted):
    _record(monkeypatch, ROOK.replace("1R4K1", back).replace("6k1", "rnb3k1"))
    assert bool(endgame.pool()["cards"]) == accepted


@pytest.mark.parametrize("number, clock, win, goal", [
    (30, "600", 80, None), (31, "180", 80, None), (31, "600", 25, None),
    (31, "600", 25.1, "draw"), (31, "600", 74.9, "draw"), (31, "600", 75, "win"),
])
def test_mines_only_rapid_moves_after_30_with_a_playable_goal(monkeypatch, number, clock, win, goal):
    _record(monkeypatch, ROOK[:-2] + str(number), scores=(win, 50), clock=clock)
    assert [card["goal"] for card in endgame.pool()["cards"]] == ([goal] if goal else [])


def test_first_playable_position_beats_later_slips(monkeypatch):
    sess = _record(monkeypatch, line="a2a3 h7h6 b2b3 g7g6 c2c3", scores=(50, 10, 75, 26, 60, 75))
    card, = endgame.pool()["cards"]
    assert card["fen"] == sess.all_moves[0].fen_before
    assert card["move_number"] == 31 and card["goal"] == "draw"
    assert "slip" not in card
    assert endgame.pool() is endgame.pool()
    assert jobs._pool_modes["endgame"] is endgame


def test_lost_position_is_skipped_before_first_playable_position(monkeypatch):
    sess = _record(monkeypatch, line="a2a3 h7h6 b2b3 g7g6 c2c3", scores=(20, 80, 50, 50, 80, 50))
    card, = endgame.pool()["cards"]
    assert card["fen"] == sess.all_moves[1].fen_before
    assert card["move_number"] == 32 and card["goal"] == "draw"
    assert "slip" not in card


def test_first_move_losing_the_draw_keeps_the_slip(monkeypatch):
    _record(monkeypatch, line="b2b3", scores=(50, 80))
    card, = endgame.pool()["cards"]
    assert card["fen"] == ROOK and card["goal"] == "draw"
    assert card["slip"] == {"san": "b3", "best_san": "a3"}


def test_first_candidate_if_no_slip_and_black_to_move(monkeypatch):
    fen = ROOK.replace(" w ", " b ")
    _record(monkeypatch, fen, "h7h6 a2a3 g7g6", (50, 25, 75, 20))
    card, = endgame.pool()["cards"]
    assert card["fen"] == fen and card["goal"] == "draw" and "slip" not in card
    assert card["color"] == card["reviewed_side"] == "black"
    assert card["white"] == "test-white" and card["speed"] == "rapid"


# The engine sees a draw before and after the move. One known answer decides both, and what it leaves open is the engine's again.
@pytest.mark.parametrize("category, after, goal, slip", [
    ("win", "loss", "win", None), ("win", "blessed-loss", "win", "a3"), ("win", "draw", "win", "a3"), ("draw", "draw", "draw", None),
    ("draw", "win", "draw", "a3"), ("win", "maybe-loss", "draw", None), ("maybe-win", "win", "draw", None),
])
def test_a_known_tablebase_answer_overrides_both_mining_bands_without_warmup_io(monkeypatch, category, after, goal, slip):
    _record(monkeypatch, SEVEN, scores=(60, 40))
    tablebase._cache[SEVEN] = {"category": category, "moves": {"a2a3": after}}
    card, = endgame.pool()["cards"]
    assert (card["goal"], card.get("slip", {}).get("san")) == (goal, slip)


def test_a_position_that_the_tables_call_lost_is_no_card(monkeypatch):
    _record(monkeypatch, SEVEN, scores=(60, 40))
    tablebase._cache[SEVEN] = {"category": "loss", "moves": {"a2a3": "win"}}
    assert endgame.pool()["cards"] == []


# The training day of the analysis decides, not the day of the game, which was played on 1 December at 00:00 UTC.
@pytest.mark.parametrize("analyzed_at, day", [
    (_utc("2026-12-04T02:59"), "2026-12-03"),
    (_utc("2026-12-04T03:00"), "2026-12-04"),
    (None, config.training_day(datetime(2026, 12, 1, tzinfo=timezone.utc).astimezone()).isoformat()),
], ids=["before-the-day-starts", "after-the-day-starts", "no-analysis-time"])
def test_card_keeps_the_training_day_of_the_analysis(monkeypatch, analyzed_at, day):
    monkeypatch.setattr(history, "_now_iso", lambda: analyzed_at)
    _record(monkeypatch)
    assert [card["analyzed"] for card in endgame.pool()["cards"]] == [day]


def _card(fen=ROOK, goal="draw", key="end-test", accept_swing=5.0, analyzed="2026-12-01"):
    board = chess.Board(fen)
    side = "white" if board.turn else "black"
    return {
        "id": key, "analyzed": analyzed, "color": side, "fen": fen, "goal": goal, "move_number": board.fullmove_number,
        "accept_swing": accept_swing,
        "game_id": "test-game", "reviewed_side": side, "game_url": None, "ply": board.ply() + 1,
        "white": "test-white", "black": "test-black", "speed": "rapid", "date": "2026-12-01",
    }


def test_due_before_fresh_bands_with_slips_first_and_stable_ties(monkeypatch):
    mixed = ROOK.replace("6k1", "rn4k1")
    cards = [
        _card(mixed, key="due"), _card(mixed, key="mixed"), _card(ROOKS, key="rooks"),
        _card(ROOK, key="rook"), _card(PAWNS, key="pawns"), _card(mixed, key="mixed-slip"),
        _card(ROOKS.replace("PPP5", "PP6"), key="few-pawns-slip"),
        _card(ROOKS, key="rooks-slip"), _card(ROOK.replace("R", "Q"), key="queen-slip"),
        _card(PAWNS, key="pawns-slip"), _card(ROOK.replace("R", "Q"), key="queen"),
    ]
    for card in cards:
        if card["id"].endswith("-slip"):
            card["slip"] = {"san": "a3", "best_san": "b3"}
    monkeypatch.setattr(endgame, "pool", lambda: {"cards": cards})
    docs = {"due": {"history": [{"at": "2026-12-03T12:00:00", "ok": False}]}}
    state = {"quizzes": {"endgame": docs}}
    for key in (
        "due", "rooks-slip", "rooks", "pawns-slip", "pawns", "queen-slip", "rook", "queen",
        "few-pawns-slip", "mixed-slip", "mixed",
    ):
        assert endgame.next_card(state)["id"] == key
        docs.setdefault(key, {"history": []})["history"].append({"at": NOW.isoformat(), "ok": True})
    assert endgame.next_card(state) is None


@pytest.mark.parametrize("fen, first", [
    pytest.param(ROOKS, True, id="three-pawns-each"),
    pytest.param(ROOKS.replace(" w ", " b "), True, id="black-to-move"),
    pytest.param(ROOKS.replace("5ppp", "4pppp"), True, id="more-pawns"),
    pytest.param(ROOKS.replace("PPP5", "PP6"), False, id="two-white-pawns"),
    pytest.param(ROOKS.replace("5ppp", "6pp"), False, id="two-black-pawns"),
    pytest.param(ROOKS.replace("r5k1", "rr4k1"), False, id="another-rook"),
    pytest.param(ROOKS.replace("r5k1", "rn4k1"), False, id="a-knight"),
    pytest.param(ROOKS.replace("r5k1", "q5k1").replace("R", "Q"), False, id="queens"),
])
def test_new_endings_with_one_rook_and_three_pawns_each_come_first(monkeypatch, fen, first):
    pawns = {**_card(PAWNS, key="pawns"), "slip": {"san": "a3", "best_san": "b3"}}
    monkeypatch.setattr(endgame, "pool", lambda: {"cards": [pawns, _card(fen, key="rooks")]})
    assert endgame.next_card({})["id"] == ("rooks" if first else "pawns")


@pytest.mark.parametrize("fen, tip", [
    (PAWNS, "pawns"),
    (ROOK, "rook"),
    (ROOK.replace("6k1", "rr4k1"), "rook"),
    (ROOK.replace("6k1", "q5k1").replace(" w ", " b "), "queen"),
    (ROOK.replace("6k1", "rn4k1"), "rook_minor"),
    (ROOK.replace("6k1", "b5k1"), "rook_minor"),
    (ROOK.replace("6k1", "qn4k1"), None),
    (PAWNS.replace("6k1", "n5k1"), None),
    (ROOK.replace(" w ", " b "), None),
])
def test_served_tip_uses_both_sides_from_the_players_perspective(fen, tip):
    assert endgame.served({**_card(fen), "source": "endgame"}, {})["tip"] == tip


def test_due_before_slips_before_other_new_cards_with_ten_new_per_day(monkeypatch):
    cards = [_card(key=f"card-{i}") for i in range(14)]
    cards[-1]["slip"] = {"san": "a3", "best_san": "b3"}
    monkeypatch.setattr(endgame, "pool", lambda: {"cards": cards})
    docs = {"card-1": {"history": [{"at": "2026-12-03T12:00:00", "ok": False}]}}
    state = {"quizzes": {"endgame": docs}}
    assert endgame.next_card(state)["id"] == "card-1"
    docs["card-1"]["history"].append({"at": NOW.isoformat(), "ok": True})
    assert endgame.next_card(state)["id"] == "card-13"
    for _ in range(10):
        docs[endgame.next_card(state)["id"]] = {"history": [{"at": NOW.isoformat(), "ok": True}]}
    assert endgame.next_card(state) is None
    assert endgame.next_card(state, date(2026, 12, 5))["id"] == "card-10"


def test_every_day_has_four_new_cards_even_if_all_are_missed(monkeypatch):
    monkeypatch.setattr(endgame, "pool", lambda: {"cards": [_card(key=f"{i:02}") for i in range(30)]})
    docs = {}
    state = {"quizzes": {"endgame": docs}}
    days = []
    for day in range(1, 5):
        dealt = []
        for _ in range(10):
            key = endgame.next_card(state, date(2026, 12, day))["id"]
            docs.setdefault(key, {"history": []})["history"].append({"at": f"2026-12-0{day}T12:00:00", "ok": False})
            dealt.append(key)
        days.append(" ".join(dealt))
    # The first day has only new cards. Then the ones that have waited longest come back first.
    assert days == [
        "00 01 02 03 04 05 06 07 08 09",
        "00 01 02 03 04 05 10 11 12 13",
        "06 07 08 09 00 01 14 15 16 17",
        "02 03 04 05 10 11 18 19 20 21",
    ]


def test_review_gap_resets_after_miss_and_second_success_retires(monkeypatch):
    monkeypatch.setattr(endgame, "pool", lambda: {"cards": [_card()]})
    attempts = []
    state = {"quizzes": {"endgame": {"end-test": {"history": attempts}}}}
    for day, ok, due in REVIEW_DAYS:
        assert endgame.next_card(state, date(2026, 12, day))
        attempts.append({"at": datetime(2026, 12, day, 12).isoformat(), "ok": ok})
        assert endgame.next_card(state, date(2026, 12, (due or 32) - 1)) is None


@pytest.fixture
def play(monkeypatch):
    cards, searches, lines, probes = [], [], [], []

    def analyse(fen, **options):
        assert options == {"multipv": 1, "seconds": 0.3, "threads": 1}
        searches.append(fen)
        moves, score = lines.pop(0)
        pv = moves.split() if moves else []
        board = chess.Board(fen)
        for uci in pv:
            board.push_uci(uci)
        return engine.AnalysisResult(fen, 1, [engine.EngineLine(score, None, pv)])

    monkeypatch.setattr(engine, "analyse", analyse)
    monkeypatch.setattr(endgame, "pool", lambda: {"cards": cards})
    monkeypatch.setattr(tablebase, "probe", lambda fen: probes.append(fen))
    with TestClient(create_app()) as client:
        yield client, cards, searches, lines, probes


def _next(client):
    return client.get("/api/puzzle/next?source=endgame")


def _move(client, uci, secs=4, key="end-test"):
    return client.post("/api/puzzle/move", json={"id": key, "uci": uci, "secs": secs})


def _attempts():
    return puzzle_scan.histories(puzzle_rating.load_state(read_only=True), "endgame").get("end-test", [])


@pytest.mark.parametrize("accept_swing, correct", [
    pytest.param(5, True, id="borderline"),
    pytest.param(win_percent(-260) - (100 - win_percent(310)), False, id="exact-threshold"),
    pytest.param(3, False, id="above-threshold"),
])
def test_same_band_crossing_uses_the_cards_margin_and_opening_pv(play, accept_swing, correct):
    client, cards, searches, lines, _ = play
    cards.append(_card(accept_swing=accept_swing))
    served = _next(client).json()
    assert "baseline" not in served and "best_uci" not in served
    lines.extend([("b2b3 h7h6", -260), ("h7h6", 310)])
    res = _move(client, "a2a3").json()
    after = chess.Board(ROOK)
    after.push_uci("a2a3")
    assert searches == [ROOK, after.fen()]
    assert res["class_after"] == "loss" and res["correct"] is correct
    if correct:
        assert not res["is_complete"] and res["opponent_reply_uci"] == "h7h6"
        assert not _attempts()
    else:
        assert res["is_complete"] and "opponent_reply_uci" not in res
        assert res["result"]["slip"] == {
            "move_number": 31, "san": "a3", "better_san": "b3", "better_uci": "b2b3",
        }
        assert _attempts()[0]["slip"] == res["result"]["slip"]


@pytest.mark.parametrize("exact_first", [False, True], ids=["eval", "tablebase"])
def test_reply_search_sets_next_baseline_and_supplies_pv_second_move(play, monkeypatch, exact_first):
    client, cards, searches, lines, _ = play
    cards.append(_card(SEVEN))
    _next(client)
    if exact_first:
        verdicts = iter([{"moves": {"a2a3": "draw"}}, None, None])
        monkeypatch.setattr(tablebase, "probe", lambda fen: next(verdicts))
    lines.extend([("b2b3", 1000), ("h7h6 a3a4", 260), ("g7g6 b3b4", 310), (None, 600)])
    first = _move(client, "a2a3").json()
    assert first["correct"] and first["class_after"] == "draw"
    puzzle = puzzle_session.get_current().puzzle
    assert puzzle["baseline"] == 100 - win_percent(260)
    second = _move(client, "b2b3").json()
    assert second["correct"] and second["class_after"] == "loss" and not _attempts()
    assert puzzle["baseline"] == 100 - win_percent(310)
    third = _move(client, "a3a4").json()
    assert not third["correct"] and third["is_complete"] and len(searches) == 4
    assert third["result"]["slip"] == {
        "move_number": 33, "san": "a4", "better_san": "b4", "better_uci": "b3b4",
    }


# Two short searches of one position can disagree. A slip needs a better move than the one that was played.
@pytest.mark.parametrize("goal, opening_cp, reply_cp, outcome", [("win", 500, 0, "draw"), ("draw", 0, 600, "loss")])
def test_the_best_move_is_no_slip_when_the_next_search_sees_less(play, goal, opening_cp, reply_cp, outcome):
    client, cards, searches, lines, _ = play
    cards.append(_card(goal=goal))
    _next(client)
    lines.append(("a2a3 h7h6 b2b3", opening_cp))
    users, replies = "a2a3 b2b3 c2c3 a3a4 b3b4".split(), "h7h6 g7g6 f7f6 h6h5 g6g5".split()
    for i, (user, reply) in enumerate(zip(users, replies), 1):
        lines.append((reply if i < 5 else None, reply_cp))
        response = _move(client, user).json()
        assert response["correct"] and response["class_after"] == outcome, "the run goes on from what the later search saw"
    assert len(searches) == 6
    result = response["result"]
    assert (result["ok"], result["goal"], result["outcome"]) == (True, goal, outcome)
    assert [(attempt["ok"], attempt["goal"]) for attempt in _attempts()] == [(True, goal)], "the attempt keeps the goal of the card"


def test_after_that_a_slip_is_measured_from_what_the_later_search_saw(play):
    client, cards, _, lines, _ = play
    cards.append(_card(goal="win"))
    _next(client)
    lines.extend([("a2a3", 500), ("h7h6 b2b3", 0), ("g7g6", 600)])
    assert _move(client, "a2a3").json()["class_after"] == "draw"
    second = _move(client, "c2c3").json()
    assert second["is_complete"] and not second["correct"] and second["class_after"] == "loss"
    assert second["result"]["goal"] == "win"
    assert second["result"]["slip"] == {"move_number": 32, "san": "c3", "better_san": "b3", "better_uci": "b2b3"}


def test_a_loss_inside_the_margin_does_not_lower_what_is_measured(play):
    client, cards, _, lines, _ = play
    cards.append(_card(goal="win"))
    _next(client)
    just_won, just_drawn, drawn = 310, -290, 0
    lines.extend([("a2a3", just_won), ("h7h6 b2b3", just_drawn), ("g7g6", drawn)])
    assert _move(client, "a2a3").json()["class_after"] == "draw"
    second = _move(client, "c2c3").json()
    assert not second["correct"] and second["class_after"] == "draw"


def test_once_the_later_search_saw_a_draw_a_move_that_keeps_it_is_right(play):
    client, cards, _, lines, _ = play
    cards.append(_card(goal="win"))
    _next(client)
    just_drawn, drawn = -290, 0
    lines.extend([("a2a3", 500), ("h7h6 b2b3", just_drawn), ("g7g6", drawn)])
    assert _move(client, "a2a3").json()["class_after"] == "draw"
    second = _move(client, "c2c3").json()
    assert second["correct"] and not second["is_complete"] and second["class_after"] == "draw"


@pytest.mark.parametrize("goal, opening_cp, low_cp, high_cp, low, high", [
    ("win", 500, 0, -500, "draw", "win"), ("draw", 0, 600, 0, "loss", "draw"), ("draw", 0, 600, -500, "loss", "win"),
])
@pytest.mark.parametrize("second", ["b2b3", "c2c3"], ids=["best-move", "another-move"])
def test_a_later_search_that_sees_the_goal_again_raises_what_is_measured(
    play, goal, opening_cp, low_cp, high_cp, low, high, second,
):
    client, cards, _, lines, _ = play
    cards.append(_card(goal=goal))
    _next(client)
    lines.extend([("a2a3", opening_cp), ("h7h6 b2b3", low_cp), ("g7g6 g1g2", high_cp), ("f7f6", low_cp)])
    assert _move(client, "a2a3").json()["class_after"] == low
    again = _move(client, second).json()
    assert again["correct"] and again["class_after"] == high
    third = _move(client, "g1h1").json()
    assert third["is_complete"] and not third["correct"] and third["class_after"] == low
    assert third["result"]["slip"]["better_uci"] == "g1g2"


def test_a_won_position_does_not_raise_the_goal_of_a_draw(play):
    client, cards, _, lines, _ = play
    cards.append(_card(goal="draw"))
    _next(client)
    lines.extend([("b2b3", 1000), ("h7h6 b2b3", -500), ("g7g6", 0)])
    assert _move(client, "a2a3").json()["class_after"] == "win"
    second = _move(client, "c2c3").json()
    assert second["correct"] and second["class_after"] == "draw"


@pytest.mark.parametrize("users, searched, ok", [
    ("b7h7", [("b7h7", 0), ("h8h7", 0)], True),
    ("b7a7 a7g7", [("b7a7", 500), ("h8g8 a7a1", 0), ("g8g7", 0)], True),
    ("b7a7 a7g7", [("b7b1", 500), ("h8g8 a7a1", -500), ("g8g7", 0)], False),
], ids=["best-move", "drawn-before", "still-won"])
def test_a_draw_by_their_reply_is_a_slip_only_when_a_better_move_was_there(play, users, searched, ok):
    client, cards, _, lines, _ = play
    cards.append(_card("7k/1R6/8/8/8/8/8/6K1 w - - 0 31", "win"))
    _next(client)
    lines.extend(searched)
    for uci in users.split():
        response = _move(client, uci).json()
    assert response["is_complete"] and response["result"]["outcome"] == "draw"
    assert (response["result"]["ok"], [attempt["ok"] for attempt in _attempts()]) == (ok, [ok])


def test_the_better_move_is_searched_again_when_the_reply_did_not_name_it_and_can_be_the_one_played(play):
    client, cards, searches, lines, _ = play
    cards.append(_card(goal="win"))
    _next(client)
    lines.extend([(None, 500), ("h7h6 b2b3", 0), ("a2a3", 500)])
    first = _move(client, "a2a3").json()
    assert first["correct"] and not first["is_complete"] and first["class_after"] == "draw"
    assert searches[0] == searches[2] == ROOK


@pytest.mark.parametrize("last, expected", [("2026-12-03", 2), ("2026-12-04", 1)])
@pytest.mark.parametrize("goal, opening_cp, reply_cp, outcome", [
    pytest.param("win", 500, -500, "win", id="kept-win"),
    pytest.param("draw", -260, 310, "loss", id="five-moves-below-band"),
])
def test_five_moves_no_drop_only_files_at_finish_and_leaves_rating_alone(
    play, goal, opening_cp, reply_cp, outcome, streak_clock, last, expected,
):
    client, cards, searches, lines, probes = play
    streak_clock("2026-12-05T02:59")
    cards.append({**_card(goal=goal), "slip": {"san": "b3", "best_san": "a3"}})
    initial = puzzle_rating.load_state()
    initial.update(last_active_date=last, daily_streak=1, best_daily_streak=1)
    puzzle_rating.save_state(initial)
    served = _next(client).json()
    assert served["fen"] == ROOK and served["goal"] == goal and served["side_to_move"] == "white"
    assert served["move_index"] == 1 and served["move_limit"] == 5 and served["move_number"] == 31
    assert served["badge"]["black"] == "test-black" and "slip" not in served
    assert served["day"] == {"done": 0, "goal": 1, "clean": 0, "text": "Today 0/1"}
    assert client.get("/api/puzzle/current").json() == {"active": False}
    assert "endgame" not in client.get("/api/puzzle/day").json() and "endgame" in ATTEMPT_MODES
    for route in ("hint", "giveup"):
        assert client.post("/api/puzzle/" + route, json={"id": served["id"]}).status_code == 400

    board = chess.Board(ROOK)
    lines.append(("b2b3", opening_cp))
    moves = []
    for i, (user, reply) in enumerate(zip(
        "a2a3 b2b3 c2c3 a3a4 b3b4".split(),
        "h7h6 g7g6 f7f6 h6h5 g6g5".split(),
    ), 1):
        assert _attempts() == []
        assert puzzle_rating.load_state() == initial
        lines.append((reply if i < 5 else None, reply_cp))
        secs = i + 0.5
        moves.append({"uci": user, "san": board.san_and_push(board.parse_uci(user)), "secs": secs})
        response = _move(client, user, secs).json()
        assert searches[-1] == board.fen()
        assert response["class_after"] == outcome and response["correct"]
        if i < 5:
            assert not response["is_complete"] and response["move_index"] == i + 1
            assert "result" not in response and "day" not in response
            assert response["opponent_reply_uci"] == reply
            assert response["opponent_reply_san"] == board.san_and_push(board.parse_uci(reply))
    assert searches[0] == ROOK and len(searches) == 6 and not probes
    assert response["is_complete"] and "opponent_reply_uci" not in response and "can_retry" not in response
    attempt = {"at": NOW.isoformat(), "goal": goal, "ok": True, "moves": moves, "secs": 17.5}
    assert response["result"] == {
        **attempt, "outcome": outcome, "phase": "done", "median_secs": 3.5, "counted": True,
        "game_slip": {"move_number": 31, "san": "b3"},
        "day": {"done": 1, "goal": 1, "clean": 1, "text": "Today 1/1 done · right first try 1/1"},
    }
    assert response["result"]["day"] == client.get(f"/api/puzzle/day?day={NOW.date()}").json()["endgame"]
    assert _move(client, "b3b4").json()["error"]
    assert _attempts() == [attempt]
    done = _next(client)
    assert done.status_code == 200
    assert done.json()["empty"] == "No endgames due. Analyse more rapid games or try again later."
    assert "error" not in done.json()
    assert client.get("/api/puzzle/state").json()["endgame"] == {
        "n": 1, "lines": ["Endgames: kept 1/1 · median 3.5 s/move"],
    }
    assert puzzle_rating.load_state() == {
        **initial, "quizzes": {"endgame": {"end-test": {"history": [attempt]}}},
        "daily_streak": expected, "best_daily_streak": expected, "last_active_date": "2026-12-04",
    }


def test_endgame_day_carries_over_to_the_next_card(play):
    client, cards, _, lines, _ = play
    cards.extend([_card(MATE, "win"), _card(key="second")])
    assert _next(client).json()["day"]["text"] == "Today 0/2"
    lines.append(("g6g7", 500))
    result = _move(client, "g6f7").json()["result"]
    day = client.get(f"/api/puzzle/day?day={NOW.date()}").json()["endgame"]
    assert result["day"] == day == {"done": 1, "goal": 2, "clean": 0, "text": "Today 1/2 · right first try 0/1"}
    assert _next(client).json()["day"] == day


def test_preview_is_the_next_card(play, tmp_path):
    client, cards, *_ = play
    cards.extend([_card(ROOK.replace(" w ", " b "), key="second"), _card(MATE, "win", "first")])
    puzzle_rating.load_state()
    for key in ("first", "second"):
        card = assert_preview_is_the_next_card(client, "endgame", tmp_path / "puzzles" / "state.json")
        assert card["id"] == key
        _answer(key, NOW.isoformat(), True)
    assert preview(client, "endgame") == {"empty": True}


def _answer(key, at, ok):
    puzzle_rating.update_state(lambda state: puzzle_scan._file(state, "endgame", key, {"at": at, "ok": ok}))


def _day(client, day="2026-12-04"):
    # The answered cards and the goal of a day. The page and the export must always give the same goal.
    shown = client.get(f"/api/puzzle/day?day={day}").json()
    status = shown.get("endgame") or {"done": 0, "goal": shown["goals"]["endgame"]}
    assert status["goal"] == ATTEMPT_MODES["endgame"](puzzle_rating.load_state())["queue"][day]
    return status["done"], status["goal"]


def test_goal_is_what_was_ready_when_the_day_began_and_no_answer_moves_it(play, monkeypatch):
    client, cards, *_ = play
    monkeypatch.setattr(puzzle_mistakes, "_now", lambda: NOW)
    cards.extend(_card(key=key, analyzed="2026-11-27") for key in ("done", "resting", "right", "missed", "new-1", "new-2"))
    _answer("done", "2026-11-28T12:00:00", True)
    _answer("done", "2026-12-01T12:00:00", True)
    _answer("right", "2026-12-01T12:00:00", True)
    _answer("resting", "2026-12-02T12:00:00", True)
    _answer("missed", "2026-12-03T12:00:00", False)
    # Ready on 4 December: "right" after its three days, "missed" since yesterday, and the two new cards.
    assert _day(client) == (0, 4)

    minutes = iter(range(60))

    def answer(key, ok):
        _answer(key, (NOW + timedelta(minutes=next(minutes))).isoformat(), ok)
        return _day(client)

    assert answer("right", True) == (1, 4)
    assert answer("new-1", False) == (2, 4)
    assert answer("new-1", True) == (2, 4)
    # A game analysed today brings a new card. It joins the day with its answer.
    cards.append(_card(key="today", analyzed="2026-12-04"))
    assert _day(client) == (2, 4)
    assert answer("today", False) == (3, 5)
    assert answer("missed", False) == (4, 5)
    assert answer("new-2", True) == (5, 5)
    assert endgame.next_card(puzzle_rating.load_state()) is None


@pytest.mark.parametrize("new, goal, dealt", [
    (12, 10, "b0 b1 b2 b3 b4 b5 n0 n1 n2 n3 b6 b7 n4 n5 n6 n7 n8 n9"),
    (2, 10, "b0 b1 b2 b3 b4 b5 n0 n1 b6 b7"),
    (1, 9, "b0 b1 b2 b3 b4 b5 n0 b6 b7"),
    (0, 8, "b0 b1 b2 b3 b4 b5 b6 b7"),
], ids=["twelve-new", "two-new", "one-new", "no-new"])
def test_at_most_six_of_the_first_ten_cards_come_back_while_there_are_new_ones(play, monkeypatch, new, goal, dealt):
    client, cards, *_ = play
    monkeypatch.setattr(puzzle_mistakes, "_now", lambda: NOW)
    cards.extend(_card(key=f"n{i}") for i in range(new))
    cards.extend(_card(key=f"b{i}") for i in range(8))
    for i in range(8):
        _answer(f"b{i}", (NOW - timedelta(days=9 - i)).isoformat(), False)
    assert _day(client) == (0, goal)
    for done, key in enumerate(dealt.split(), 1):
        assert endgame.next_card(puzzle_rating.load_state())["id"] == key
        _answer(key, NOW.isoformat(), done % 2 == 0)
        assert _day(client) == (done, goal)
    assert endgame.next_card(puzzle_rating.load_state()) is None


def test_card_of_a_game_analysed_after_a_finished_day_counts_with_its_answer_or_from_the_next_day(play, monkeypatch):
    client, cards, _, lines, _ = play
    monkeypatch.setattr(puzzle_mistakes, "_now", lambda: NOW + timedelta(days=1))

    def solve():
        served = _next(client).json()
        lines.append(("g6g7", 500))
        result = _move(client, "g6g7", key=served["id"]).json()["result"]
        assert _day(client) == (result["day"]["done"], result["day"]["goal"])
        return served["id"], served["day"]["text"], result["day"]["text"]

    cards.extend(_card(MATE, "win", key) for key in "abcd")
    assert [solve() for _ in cards] == [
        ("a", "Today 0/4", "Today 1/4 · right first try 1/1"),
        ("b", "Today 1/4 · right first try 1/1", "Today 2/4 · right first try 2/2"),
        ("c", "Today 2/4 · right first try 2/2", "Today 3/4 · right first try 3/3"),
        ("d", "Today 3/4 · right first try 3/3", "Today 4/4 done · right first try 4/4"),
    ]
    assert "empty" in _next(client).json()

    cards.append(_card(MATE, "win", "today", analyzed="2026-12-04"))
    assert _day(client) == (4, 4)
    assert _day(client, "2026-12-05") == (0, 1)
    assert solve() == ("today", "Today 4/4 done · right first try 4/4", "Today 5/5 done · right first try 5/5")
    assert _day(client, "2026-12-05") == (0, 0)


def test_past_day_keeps_its_goal_after_later_answers_and_games(play, monkeypatch):
    client, cards, *_ = play
    monkeypatch.setattr(puzzle_mistakes, "_now", lambda: NOW)
    analyzed = {"a": "2026-11-30", "b": "2026-11-30", "c": "2026-12-03", "d": "2026-12-03"}
    cards.extend(_card(key=key, analyzed=day) for key, day in analyzed.items())
    expected = {}
    for day, answers, status in [
        ("2026-12-01", [("a", True)], (1, 2)),
        ("2026-12-02", [], (0, 1)),
        # "c" and "d" come from a game analysed on this day. Only "c" is answered on it.
        ("2026-12-03", [("b", False), ("c", False)], (2, 2)),
        ("2026-12-04", [("a", True), ("b", True), ("c", True), ("d", True)], (4, 4)),
    ]:
        for key, ok in answers:
            _answer(key, f"{day}T12:00:00", ok)
        expected[day] = status
        assert {past: _day(client, past) for past in expected} == expected


def test_game_analysed_again_keeps_the_card_that_was_already_answered_in_the_goal(monkeypatch):
    monkeypatch.setattr(puzzle_mistakes, "_now", lambda: NOW)
    client = TestClient(create_app())
    monkeypatch.setattr(history, "_now_iso", lambda: _utc("2026-12-01T12:00"))
    _record(monkeypatch)
    card, = endgame.pool()["cards"]
    _answer(card["id"], "2026-12-02T12:00:00", False)
    before = {day: _day(client, day) for day in ("2026-12-02", "2026-12-03", "2026-12-04")}
    assert before == {"2026-12-02": (1, 1), "2026-12-03": (0, 1), "2026-12-04": (0, 1)}
    # The history keeps only the last analysis of a game. The answer proves that there was an earlier one.
    monkeypatch.setattr(history, "_now_iso", lambda: _utc("2026-12-04T12:00"))
    _record(monkeypatch)
    again, = endgame.pool()["cards"]
    assert (again["id"], again["analyzed"]) == (card["id"], "2026-12-04")
    assert {day: _day(client, day) for day in before} == before


@pytest.mark.parametrize("game_slip", [False, True])
def test_slip_uses_position_before_slip_for_better_move_and_exact_history(play, game_slip):
    client, cards, searches, lines, _ = play
    cards.append(_card(goal="win"))
    if game_slip:
        cards[0]["slip"] = {"san": "c3", "best_san": "a3"}
    served = _next(client).json()
    assert not {"slip", "game_slip", "best_san", "analyzed"} & served.keys()
    prog = puzzle_session.get_current()
    puzzle = prog.puzzle
    lines.extend([("b2b3", 500), ("h7h6", -500), (None, 0), ("a3a4", 500)])
    _move(client, "a2a3", 4)
    before = puzzle["board"].fen()
    res = _move(client, "b2b3", 12).json()
    assert len(searches) == 4 and searches[-1] == before
    assert res["is_complete"] and not res["correct"] and res["class_after"] == "draw"
    assert res["can_retry"] and "opponent_reply_uci" not in res
    attempt = {
        "at": NOW.isoformat(), "ok": False, "goal": "win", "secs": 16,
        "moves": [{"uci": "a2a3", "san": "a3", "secs": 4}, {"uci": "b2b3", "san": "b3", "secs": 12}],
        "slip": {"move_number": 32, "san": "b3", "better_san": "a4", "better_uci": "a3a4"},
    }
    assert prog.finished and prog.scored and prog.failed
    assert puzzle["phase"] == "play" and puzzle["board"].fen() == before
    assert puzzle["steps"] == attempt["moves"][:1]
    assert _attempts() == [attempt]
    extra = {"game_slip": {"move_number": 31, "san": "c3"}} if game_slip else {}
    assert res["result"] == {
        **attempt, **extra, "phase": "done", "outcome": "draw", "median_secs": 8, "counted": True,
        "line": {"ucis": [], "sans": []},
        "show": {"base": before, "ucis": ["b2b3"], "sans": ["b3"], "scenes": [{"label": "Your move", "plies": 1}], "story": []},
        "day": {"done": 1, "goal": 1, "clean": 0, "text": "Today 1/1 done · right first try 0/1"},
    }

    lines.extend([("g7g6 b2b3", -500), (None, 0)])
    assert _move(client, "a3a4", 3).json()["move_index"] == 3
    before = puzzle["board"].fen()
    again = _move(client, "c2c3").json()
    assert again["is_complete"] and not again["correct"] and again["can_retry"]
    assert again["result"]["slip"] == {
        "move_number": 33, "san": "c3", "better_san": "b3", "better_uci": "b2b3",
    }
    assert puzzle["phase"] == "play" and puzzle["board"].fen() == before
    assert puzzle["steps"] == again["result"]["moves"][:2]
    assert _attempts() == [attempt] and prog.failed

    lines.extend([("f7f6", -500), ("h6h5", -500), (None, -500)])
    assert _move(client, "b2b3").json()["move_index"] == 4
    assert _move(client, "c2c3").json()["move_index"] == 5
    passed = _move(client, "b3b4").json()
    assert passed["correct"] and passed["is_complete"] and "can_retry" not in passed
    assert passed["result"]["ok"] and "slip" not in passed["result"]
    assert [move["uci"] for move in passed["result"]["moves"]] == "a2a3 a3a4 b2b3 c2c3 b3b4".split()
    for result in (again["result"], passed["result"]):
        assert result["counted"] is False and result["phase"] == "done"
        assert result["day"] == res["result"]["day"]
        assert ("game_slip" in result) == game_slip
        assert result.get("game_slip") == extra.get("game_slip")
    assert puzzle["phase"] == "done" and prog.failed and prog.scored
    assert puzzle["attempt"] == attempt and _attempts() == [attempt]


@pytest.mark.parametrize("category, after", [
    ("win", "loss"), ("loss", "win"), ("draw", "draw"), ("blessed-loss", "draw"), ("cursed-win", "draw"),
])
def test_seven_men_override_from_opponents_perspective(play, monkeypatch, category, after):
    client, cards, searches, lines, _ = play
    cards.append(_card(SEVEN, accept_swing=100))
    _next(client)
    board = chess.Board(SEVEN)
    board.push_uci("a2a3")
    probes = []
    monkeypatch.setattr(
        tablebase, "probe", lambda fen: probes.append(fen) or {"category": "unknown", "moves": {"a2a3": category}})
    lines.extend([("b2b3", -500), ("h7h6", 800)])
    response = _move(client, "a2a3").json()
    assert probes == [SEVEN] and response["class_after"] == after
    assert response["correct"] == (after != "loss")
    assert searches == [SEVEN, board.fen()]
    if after == "loss":
        assert response["result"]["slip"]["better_uci"] == "b2b3"
    assert bool(_attempts()) == (after == "loss")


@pytest.mark.parametrize("pawns, probed", [("1p6", True), ("pp6", False)], ids=["seven-men-left", "eight-men-left"])
def test_a_capture_is_judged_by_the_tablebase_as_soon_as_seven_men_are_left(play, monkeypatch, pawns, probed):
    client, cards, searches, lines, _ = play
    fen = SEVEN.replace("8/PP6", f"{pawns}/PP6")
    cards.append(_card(fen, accept_swing=100))
    _next(client)
    after = chess.Board(fen)
    after.push_uci("a2b3")
    probes = []
    monkeypatch.setattr(
        tablebase, "probe", lambda fen: probes.append(fen) or {"category": "loss", "moves": {"a2b3": "win"}})
    lines.extend([("a2b3", 0), ("h7h6", 0)])
    response = _move(client, "a2b3").json()
    assert probes == [after.fen()] * probed and response["class_after"] == ("win" if probed else "draw")
    assert searches == [fen, after.fen()]


@pytest.mark.parametrize("exact", [False, True], ids=["eval", "tablebase"])
@pytest.mark.parametrize("fen, uci, better, pv, sans", [
    pytest.param(SEVEN, "a2a3", "b2b3", "h7h6 b2b3 g7g6 b3b4 g6g5", ["h6", "b3", "g6"], id="white"),
    pytest.param(SEVEN.replace(" w ", " b "), "h7h6", "g7g6", "a2a3 g7g6 b2b3 g6g5", ["a3", "g6", "b3"], id="black"),
    pytest.param(SEVEN, "a2a3", "b2b3", "h7h6 b2b3", ["h6", "b3"], id="short"),
    pytest.param(SEVEN, "a2a3", "b2b3", None, [], id="none"),
])
def test_slip_shows_three_plies_from_the_position_after_it_and_files_no_line(play, monkeypatch, exact, fen, uci, better, pv, sans):
    client, cards, searches, lines, _ = play
    cards.append(_card(fen))
    _next(client)
    if exact:
        monkeypatch.setattr(tablebase, "probe", lambda fen: {"moves": {uci: "win"}})
    lines.extend([(better, 0), (pv, 600)])
    result = _move(client, uci).json()["result"]
    after = chess.Board(fen)
    after.push_uci(uci)
    assert searches == [fen, after.fen()]
    assert result["line"] == {"ucis": (pv or "").split()[:3], "sans": sans}
    assert result["slip"]["better_uci"] == better
    attempt, = _attempts()
    assert attempt["slip"] == result["slip"] and "line" not in attempt


@pytest.mark.parametrize("fen, uci, searched, reply", [
    pytest.param(MATE, "g6f7", [("g6g7", 0)], None, id="stalemate"),
    pytest.param("7k/1R6/8/8/8/8/8/6K1 w - - 0 31", "b7h7", [("b7b8", 0), ("h8h7", 0)], "Kxh7", id="reply"),
])
def test_slip_that_ends_the_game_has_no_line(play, fen, uci, searched, reply):
    client, cards, _, lines, _ = play
    cards.append(_card(fen, "win"))
    _next(client)
    lines.extend(searched)
    res = _move(client, uci).json()
    assert not res["correct"] and res.get("opponent_reply_san") == reply and not lines
    assert res["result"]["outcome"] == "draw" and res["result"]["line"] == {"ucis": [], "sans": []}


@pytest.mark.parametrize("fen, uci, searched, answer, label, story", [
    pytest.param(SEVEN, "a2a3", [("b2b3", 0), ("h7h6 b2b3 g7g6", 600)], "h7h6", "Pawn to h6",
                 ["If you play a3, Black's pawn goes to h6."], id="white"),
    pytest.param(SEVEN.replace(" w ", " b "), "h7h6", [("g7g6", 0), ("a2a3 g7g6", 600)], "a2a3", "Pawn to a3",
                 ["If you play h6, White's pawn goes to a3."], id="black"),
    pytest.param("7k/1R6/8/8/8/8/8/6K1 w - - 0 31", "b7h7", [("b7b8", 0), ("h8h7", 0)], "h8h7", "King takes",
                 ["If you play Rh7+, Black takes your rook on h7."], id="the-answer-ends-the-game"),
    pytest.param(MATE, "g6f7", [("g6g7", 0)], None, None, [], id="stalemate"),
    pytest.param(SEVEN, "a2a3", [("b2b3", 0), (None, 600)], None, None, [], id="no-known-answer"),
])
def test_a_lost_ending_shows_the_move_and_the_answer(play, fen, uci, searched, answer, label, story):
    client, cards, _, lines, _ = play
    cards.append(_card(fen, "win"))
    _next(client)
    lines.extend(searched)
    result = _move(client, uci).json()["result"]
    assert not result["ok"]
    shown = result["show"]
    assert (shown["base"], shown["ucis"], shown["story"]) == (fen, [uci, *([answer] if answer else [])], story)
    answered = [{"label": label, "plies": 2}] if answer else []
    assert shown["scenes"] == [{"label": "Your move", "plies": 1}, *answered]


def test_an_ending_that_is_not_lost_shows_no_line(play):
    client, cards, _, lines, _ = play
    cards.append(_card())
    _next(client)
    lines.append(("a2a3", 0))
    for uci, reply in zip("a2a3 a3a4 b2b3 c2c3".split(), "h7h6 g7g6 f7f6 h6h5".split()):
        lines.append((reply, 0))
        response = _move(client, uci).json()
        assert response["correct"] and response["opponent_reply_uci"] == reply
        assert not {"show", "story", "result"} & response.keys()
    lines.append((None, 0))
    assert "show" not in _move(client, "b3b4").json()["result"]


def test_right_end_has_no_line(play):
    client, cards, _, lines, _ = play
    cards.append(_card(MATE, "win"))
    _next(client)
    lines.append(("g6g7", 500))
    result = _move(client, "g6g7").json()["result"]
    assert result["ok"] and "line" not in result


@pytest.mark.parametrize("error", [chess.engine.EngineTerminatedError("gone"), TimeoutError()], ids=["crash", "timeout"])
def test_engine_error_during_the_line_search_still_files_the_slip(play, monkeypatch, error):
    client, cards, searches, lines, _ = play
    cards.append(_card(SEVEN))
    _next(client)
    analyse = engine.analyse

    def fail_after_opening(fen, **options):
        if searches:
            raise error
        return analyse(fen, **options)

    monkeypatch.setattr(engine, "analyse", fail_after_opening)
    monkeypatch.setattr(tablebase, "probe", lambda fen: {"moves": {"a2a3": "win"}})
    lines.append(("b2b3", 0))
    response = _move(client, "a2a3")
    assert response.status_code == 200
    assert response.json()["result"]["line"] == {"ucis": [], "sans": []}
    assert _attempts()[0]["slip"]["better_uci"] == "b2b3"


def test_probe_unavailable_uses_single_reply_search_for_black_and_abandonment_files_nothing(play):
    client, cards, searches, lines, probes = play
    fen = SEVEN.replace(" w ", " b ")
    cards.append(_card(fen))
    assert _next(client).json()["side_to_move"] == "black"
    lines.extend([("g7g6", 0), ("a2a3", -500)])
    response = _move(client, "h7h6").json()
    after = chess.Board(fen)
    after.push_uci("h7h6")
    assert searches == [fen, after.fen()] and probes == [fen]
    assert response["class_after"] == "win" and response["opponent_reply_san"] == "a3"
    assert _next(client).json()["fen"] == fen
    assert _attempts() == []


@pytest.mark.parametrize("fen, goal, uci, outcome", [
    (MATE, "win", "g6g7", "win"),
    (MATE, "draw", "g6g7", "win"),
    (MATE, "draw", "g6f7", "draw"),
    (MATE, "win", "g6f7", "draw"),
    ("7k/8/8/8/8/8/4r3/4K3 w - - 0 31", "draw", "e1e2", "draw"),
])
def test_terminal_user_move_needs_no_reply_or_probe(play, fen, goal, uci, outcome):
    client, cards, searches, lines, probes = play
    cards.append(_card(fen, goal))
    _next(client)
    lines.append(("g6g7" if fen == MATE else "e1e2", 0))
    res = _move(client, uci).json()
    assert res["is_complete"] and not probes and "opponent_reply_uci" not in res
    assert res["result"]["outcome"] == outcome
    assert "game_slip" not in res["result"]
    assert res["correct"] == (goal == "draw" or outcome == "win")
    assert searches == [fen]
    assert _attempts()[0]["ok"] == res["correct"]


@pytest.mark.parametrize("goal", ["draw", "win"])
def test_insufficient_material_after_engine_reply_is_judged_against_goal(play, goal):
    client, cards, _, lines, _ = play
    cards.append(_card("7k/1R6/8/8/8/8/8/6K1 w - - 0 31", goal))
    _next(client)
    lines.extend([("b7b8", 0), ("h8h7", 0)])
    res = _move(client, "b7h7").json()
    assert res["is_complete"] and res["opponent_reply_san"] == "Kxh7"
    assert res["result"]["outcome"] == "draw" and res["result"]["ok"] == (goal == "draw")


def test_history_survives_replies_for_claimable_repetition(play):
    client, cards, _, lines, _ = play
    cards.append(_card())
    _next(client)
    lines.append(("b1c1", 0))
    for move, reply in [("b1c1", "g8f8"), ("c1b1", "f8g8")] * 2:
        lines.append((reply, 0))
        res = _move(client, move).json()
    assert res["is_complete"] and res["result"]["outcome"] == "draw" and len(_attempts()[0]["moves"]) == 4


def test_illegal_move_and_missing_or_invalid_time_leave_board_ready(play):
    client, cards, searches, lines, probes = play
    cards.append(_card(MATE))
    _next(client)
    for uci, secs in [("a1a7", 4), ("0000", 4), ("g6g7", -1), ("g6g7", None)]:
        assert _move(client, uci, secs).json()["error"]
    assert not _attempts() and not searches and not probes
    lines.append(("g6g7", 500))
    assert _move(client, "g6g7").json()["result"]["ok"]


@pytest.mark.parametrize("busy, error", [
    (False, "Endgames need the chess engine (Stockfish)."),
    (True, "A game is being analysed. Try again when it finishes."),
])
def test_blocked_serve_and_move_do_not_file(play, monkeypatch, busy, error):
    client, cards, searches, _, probes = play
    cards.append(_card(MATE))
    _next(client)
    monkeypatch.setattr(routes_puzzles, "_has_engine", lambda: busy)
    monkeypatch.setattr(jobs, "status", lambda: {"status": "pending" if busy else "idle"})
    for response in (_next(client), _move(client, "g6g7")):
        assert response.status_code == 409 and response.json()["error"] == error
    assert not _attempts() and not searches and not probes


def test_analysis_starting_during_move_prevents_filing(play, monkeypatch):
    client, cards, searches, lines, _ = play
    cards.append(_card(SEVEN))
    _next(client)

    def probe(fen):
        monkeypatch.setattr(jobs, "status", lambda: {"status": "pending"})
        return {"moves": {"a2a3": "win"}}

    monkeypatch.setattr(tablebase, "probe", probe)
    lines.append(("b2b3", 0))
    assert _move(client, "a2a3").status_code == 409
    assert not _attempts() and searches == [SEVEN]


def test_analysis_starting_during_the_line_search_prevents_filing(play, monkeypatch):
    client, cards, searches, lines, _ = play
    cards.append(_card(SEVEN))
    _next(client)
    analyse = engine.analyse

    def start_job_after_opening(fen, **options):
        if searches:
            monkeypatch.setattr(jobs, "status", lambda: {"status": "pending"})
        return analyse(fen, **options)

    monkeypatch.setattr(engine, "analyse", start_job_after_opening)
    monkeypatch.setattr(tablebase, "probe", lambda fen: {"moves": {"a2a3": "win"}})
    lines.extend([("b2b3", 0), ("h7h6", 0)])
    assert _move(client, "a2a3").status_code == 409
    assert not _attempts() and len(searches) == 2


def test_missing_reply_or_better_move_can_be_retried_without_recording(play):
    client, cards, searches, lines, _ = play
    cards.append(_card())
    _next(client)
    lines.extend([(None, 0), (None, 0), (None, 600), (None, 0), ("h7h6", 0)])
    for _ in range(2):
        assert _move(client, "a2a3").status_code == 409
        assert not _attempts()
    assert _move(client, "a2a3").json()["move_index"] == 2
    assert searches.count(ROOK) == 2 and not lines


def test_stats_pool_user_move_times_across_passes_and_misses():
    docs = {
        "test-a": {"history": [{"ok": True, "moves": [{"secs": 2}, {"secs": 3}, {"secs": 4}]}]},
        "test-b": {"history": [{"ok": False, "moves": [{"secs": 15}]}]},
    }
    assert endgame.stats({"quizzes": {"endgame": docs}}) == {
        "n": 2, "lines": ["Endgames: kept 1/2 · median 3.5 s/move"],
    }


def test_thread_override_is_restored_before_pool_reuse_and_cache_is_unchanged(monkeypatch):
    calls = []

    class FakeStockfish:
        id = {"name": "test-engine"}

        def configure(self, options):
            calls.append(("configure", options))

        def analyse(self, board, limit, multipv, **kwargs):
            calls.append(("search", limit.time, multipv, kwargs))
            if board.fen() == MATE:
                raise TimeoutError
            return {"score": chess.engine.PovScore(chess.engine.Cp(0), board.turn), "pv": [next(iter(board.legal_moves))]}

    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", 1)
    monkeypatch.setattr(config, "ENGINE_THREADS", 2)
    monkeypatch.setattr(engine, "_POOL", engine._EnginePool())
    monkeypatch.setattr(chess.engine.SimpleEngine, "popen_uci", lambda path: FakeStockfish())
    first = engine.analyse(ROOK, seconds=0.3, threads=1)
    assert engine.analyse(ROOK) is first
    with pytest.raises(TimeoutError):
        engine.analyse(MATE, seconds=0.3, threads=1)
    assert engine._POOL._pool.qsize() == 1
    engine.analyse(SEVEN)
    assert calls == [
        ("configure", {"Threads": 2, "Hash": config.ENGINE_HASH_MB}),
        ("search", 0.3, 1, {"options": {"Threads": 1}}),
        ("configure", {"Threads": 2}),
        ("search", 0.3, 1, {"options": {"Threads": 1}}),
        ("configure", {"Threads": 2}),
        ("search", None, 1, {}),
    ]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_endgame_board():
    subprocess.run(["node", Path(__file__).parent / "js/endgame.mjs"], check=True, timeout=30)
