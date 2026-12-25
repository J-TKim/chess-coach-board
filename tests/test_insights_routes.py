"""The Insights routes (server/web/routes_insights.py): /api/insights moved out of routes_history and gained
the time-class filter; /api/insights/importance returns every factor's top 5 as the shared formatter's
text, and as numbers the share of each cause with its costliest moves, of each phase and of each time on the
move; /api/insights/openings returns the repertoire tree per colour with its weakest nodes flagged, the moves
of the weakest one and the results, the score and the practice positions of every branch, the repeated leaks
with each of their games, the costliest opening mistakes and the opening loss by mistake type, every row with
the game and timeline node that opens its position. Both are computed once per filter, day and history
content (the practice positions on every request), and what they and /api/insights/progress work out for one
game is kept for the next answer.
Engine-free: games are analysed with a fake evaluator; every name and
game id is made up."""
from __future__ import annotations

import copy
import dataclasses
import datetime
import re
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import chess
import chess.pgn
import pytest
from fastapi.testclient import TestClient

from server import config
from server.core import analysis_cache, game_analysis, history, puzzle_mistakes, puzzle_rating, puzzle_session
from server.insights import dataset, filters, openings, progress, report, sessions, stats, tagger
from server.web import app as app_module
from server.web import routes_history, routes_insights
from test_deck_flow import _mistake, _record
from test_insights_cli import _fake_eval
from test_insights_openings import synthetic_game
from test_insights_principles import _entry, _write
from test_tactic_cards import LOOSE_KNIGHT, fen_after, game

PREFIX = ["e2e4", "e7e5", "g1f3", "b8c6"]
TRANSPOSED = ["g1f3", "b8c6", "e2e4", "e7e5"]


def _pgn(seed: int, time_control: str, days_ago: int, prefix: list[str] = PREFIX) -> str:
    # Every game opens 1.e4 e5 2.Nf3 Nc6, so the openings block has shared positions and branches.
    board = chess.Board()
    for uci in prefix:
        board.push_uci(uci)
    for i in range(36):
        moves = sorted(board.legal_moves, key=lambda m: m.uci())
        if not moves:
            break
        board.push(moves[(seed * 7 + i * 13) % len(moves)])
    game = chess.pgn.Game.from_board(board)
    day = datetime.date.today() - datetime.timedelta(days=days_ago)
    start = datetime.datetime.combine(day, datetime.time(11, 0)).astimezone().astimezone(datetime.timezone.utc)
    end = start + datetime.timedelta(minutes=12)
    game.headers.update({
        "White": "alice", "Black": "bob", "WhiteElo": str(1000 + 20 * seed), "BlackElo": "1040",
        "TimeControl": time_control, "Result": ("1-0", "0-1", "1/2-1/2")[seed % 3],
        "UTCDate": start.strftime("%Y.%m.%d"), "UTCTime": start.strftime("%H:%M:%S"),
        "EndDate": end.strftime("%Y.%m.%d"), "EndTime": end.strftime("%H:%M:%S"),
    })
    return str(game)


def _add_game(seed: int) -> None:
    # Seeds 0-5: rapid games as White, 8 to 3 days ago; seeds 6 and 7: blitz games as Black, 2 and 1 days
    # ago; any later seed is another rapid game as White.
    blitz = seed in (6, 7)
    sess = game_analysis.analyze_game(_pgn(seed, "180" if blitz else "600", 8 - seed), player="black" if blitz else "white")
    analysis_cache.store(sess)
    history.append_record(history.build_game_record(sess, metadata={"rated": True}))


@pytest.fixture(autouse=True)
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(config, "USERNAME", "")
    monkeypatch.setattr(config, "USERNAME_ALIASES", [])
    monkeypatch.setattr(config, "PLAYER_ELO", None)
    monkeypatch.setattr(config, "ANALYSIS_CACHE_ENABLED", True)
    monkeypatch.setattr(config, "HISTORY_ENABLED", True)
    monkeypatch.setattr(game_analysis, "_evaluate_position", _fake_eval)
    monkeypatch.setattr(routes_insights, "_REPORTS", {})
    monkeypatch.setattr(dataset, "_DERIVED", {})
    for seed in range(8):
        _add_game(seed)


@pytest.fixture
def client():
    return TestClient(app_module.create_app())


def _selection(time_class: str):
    games, _ = dataset.load_games()
    chosen = filters.select(games, filters.conditions({"time_class": time_class}), datetime.date.today())
    return games, chosen, dataset.build_rows(chosen)


# --- /api/insights -------------------------------------------------------------------------------

def test_the_summary_route_moved_and_filters_by_time_class(client):
    assert client.get("/api/insights?days=0").json()["games"] == 8
    assert client.get("/api/insights?days=0&time_class=all").json()["games"] == 8
    assert client.get("/api/insights?days=0&time_class=blitz").json()["games"] == 2
    assert client.get("/api/insights?days=0&time_class=bullet").json()["games"] == 0
    refused = client.get("/api/insights?time_class=hyperbullet")
    assert refused.status_code == 400 and "time_class must be one of" in refused.json()["error"]
    assert not hasattr(routes_history, "get_insights")


# --- /api/insights/importance --------------------------------------------------------------------

def test_every_factor_shows_its_top_five_through_the_shared_formatter(client):
    found = client.get("/api/insights/importance?time_class=rapid&days=0").json()
    games, chosen, rows = _selection("rapid")
    window = stats.window("all", rows, min(r["date"] for r in rows), max(r["date"] for r in rows))
    assert (found["games"], found["filter"], found["summary"]) == (6, "rapid only", report.window_summary(window))
    names = [factor["factor"] for factor in found["factors"]]
    assert names == list(stats.FACTORS) + list(sessions.FACTORS)
    by_name = {factor["factor"]: factor for factor in found["factors"]}
    for name, levels in window["factors"].items():
        named = [{**level, "level": report.cost_level_name(name, level["level"])} for level in levels]
        assert by_name[name]["title"] == report.COST_FACTOR_TITLES[name]
        assert by_name[name]["lines"] == [report.level_line(level) for level in report.ranked(named)[: report.TOP]]
        assert by_name[name]["unranked"] == report.unranked_line(named)
    assert any(by_name[name]["unranked"] for name in stats.FACTORS), "the fixture should leave a level unranked"
    block = sessions.game_factors(sessions.game_records(chosen, rows, sessions.game_context(games)), len(chosen))
    for name, levels in block["factors"].items():
        assert by_name[name]["title"] == report.GAME_FACTOR_TITLES[name]
        assert by_name[name]["lines"] == [report.game_level_line(name, level) for level in levels]
    assert by_name["hour"]["note"] == report.HOUR_NOTE and by_name["after"]["note"] is None


def test_the_ranked_sections_say_how_many_of_the_analysed_games_they_count(client):
    # A review pruned from the cache stays in the history: the summary counts it, the ranking can't.
    assert client.get("/api/insights/importance?time_class=rapid").json()["counted"] is None
    sess = game_analysis.analyze_game(_pgn(9, "600", 0), player="white")
    history.append_record(history.build_game_record(sess))
    assert client.get("/api/insights?time_class=rapid").json()["games"] == 7
    for route in ("importance", "openings"):
        found = client.get(f"/api/insights/{route}?time_class=rapid").json()
        assert found["games"] == 6
        assert found["counted"].startswith("Counted 6 of the 7 analysed games: ")
    assert client.get("/api/insights/importance?time_class=blitz").json()["counted"] is None


def test_a_failure_while_ranking_is_reported_not_raised(client, monkeypatch):
    def broken(wanted, as_of):
        raise ValueError("a review could not be read")

    monkeypatch.setattr(routes_insights, "_build", broken)
    for route in ("importance", "openings"):
        response = client.get(f"/api/insights/{route}?time_class=rapid")
        assert response.status_code == 200
        assert response.json() == {"games": 0, "error": "a review could not be read"}


def test_the_summary_takes_the_period_and_the_time_class_together(client):
    assert client.get("/api/insights?days=3&time_class=blitz").json()["games"] == 2
    assert client.get("/api/insights?days=3&time_class=rapid").json()["games"] == 0
    assert client.get("/api/insights?days=0&time_class=rapid").json()["games"] == 6


def test_one_period_choice_counts_the_same_games_in_every_section(client):
    # The summary and the ranked sections sit under one period picker, so they count the same local
    # calendar days, each game by the local time it ended.
    for days in (1, 2, 3, 7, 0):
        for time_class in ("all", "rapid", "blitz"):
            query = f"days={days}&time_class={time_class}"
            summary = client.get(f"/api/insights?{query}").json()["games"]
            assert summary == client.get(f"/api/insights/importance?{query}").json()["games"], query
            assert summary == client.get(f"/api/insights/openings?{query}").json()["games"], query


def test_the_period_and_time_class_choose_the_games(client):
    assert client.get("/api/insights/importance?time_class=all&days=0").json()["games"] == 8
    recent = client.get("/api/insights/importance?time_class=all&days=3").json()
    assert recent["games"] == 2 and recent["filter"].startswith("every time class, last 3 days (")
    empty = client.get("/api/insights/importance?time_class=bullet").json()
    assert (empty["games"], empty["factors"], empty["summary"]) == (0, [], None)
    assert (empty["causes"], empty["phases"], empty["times"]) == ([], [], [])
    assert client.get("/api/insights/importance?time_class=nope").status_code == 400


# After 3.Ng5 Black's queen can take the knight; Black plays 3...a6 instead.
KNIGHT_ON_G5 = ["Nc3", "e5", "Ne4", "d6", "Ng5", "a6"]
MIDDLEGAME = "r4rk1/ppp2ppp/2npbn2/2b1p3/2B1P3/2NPBN2/PPP2PPP/R4RK1 w - - 0 20"
ENDGAME = "8/5k2/8/8/8/8/4PK2/8 w - - 0 60"


def _loose_knight(number: int, loss: float, slip: float = 0.0):
    # 3.c3 leaves the loose knight on d4 and loses `loss`. The first move loses `slip`, too little for a flag.
    drops = {1: ("good", slip), 5: ("mistake", loss)}
    return game(number, LOOSE_KNIGHT, best={5: "Nxd4"}, lines={5: ["f3d4"]}, drops=drops)


def _costs(client, monkeypatch, games: list) -> dict:
    monkeypatch.setattr(dataset, "load_games", lambda: (games, {}))
    return client.get("/api/insights/importance?time_class=rapid").json()


def test_causes_are_numbers_biggest_first(client, monkeypatch):
    # The ranking puts the small slips first, because it has too few of the other moves to rank them.
    games = [_loose_knight(number, 14.5, slip=3.6) for number in range(10)]
    games.append(game(10, LOOSE_KNIGHT, drops={3: ("blunder", 19.0)}))
    causes = _costs(client, monkeypatch, games)["causes"]
    # 72.5% and 9.5% round up, so the shares add up to 101.
    assert [(cause["key"], cause["share"], cause["moves"], cause["games"], cause["few"]) for cause in causes] == [
        ("missed_tactic", 73, 10, 10, True), ("small_slips", 18, None, None, False), ("opening_inaccuracy", 10, 1, 1, True),
    ]
    assert causes[1] == {"key": "small_slips", "share": 18, "moves": None, "games": None, "few": False, "examples": []}
    assert {type(cause["share"]) for cause in causes} == {int}


@pytest.mark.parametrize("enough, few", [(10, False), (11, True), (31, True)])
def test_few_follows_the_rule_of_the_ranking_but_never_marks_the_small_slips(client, monkeypatch, enough, few):
    # Ten missed knights and thirty other moves.
    monkeypatch.setattr(stats, "MIN_MOVES", enough)
    causes = _costs(client, monkeypatch, [_loose_knight(number, 14.5) for number in range(10)])["causes"]
    assert [(cause["key"], cause["few"]) for cause in causes] == [("missed_tactic", few), ("small_slips", False)]


def test_a_cause_shows_its_eight_most_expensive_moves(client, monkeypatch):
    losses = [13.0, 21.0, 15.0, 20.0, 12.0, 19.0, 14.0, 18.0, 16.0, 17.0]
    cause, _ = _costs(client, monkeypatch, [_loose_knight(*played) for played in enumerate(losses)])["causes"]
    assert [example["loss"] for example in cause["examples"]] == [21, 20, 19, 18, 17, 16, 15, 14]


def test_an_example_shows_the_board_after_the_move_and_who_it_was_against(client, monkeypatch):
    white = _loose_knight(0, 12.5)
    white.session.headers.update(White="test-rook", Black="test-bishop")
    black = game(1, KNIGHT_ON_G5, best={6: "Qxg5"}, lines={6: ["d8g5"]}, drops={6: ("blunder", 40.5)}, side="black")
    black.session.headers.update(White="test-rival", Black="test-rook")
    unnamed = _loose_knight(2, 12.4)
    cause, _ = _costs(client, monkeypatch, [white, black, unnamed])["causes"]
    after = {"fen": fen_after(LOOSE_KNIGHT[:5]), "uci": "c2c3", "san": "c3"}
    assert cause["examples"] == [
        {"game_id": "g1", "side": "black", "node": 5, "fen": fen_after(KNIGHT_ON_G5), "uci": "a7a6", "san": "a6",
         "opponent": "test-rival", "day": "2026-11-02", "loss": 41},
        {"game_id": "g0", "side": "white", "node": 4, **after, "opponent": "test-bishop", "day": "2026-11-01", "loss": 13},
        {"game_id": "g2", "side": "white", "node": 4, **after, "opponent": "?", "day": "2026-11-03", "loss": 12},
    ]
    assert {type(example["loss"]) for example in cause["examples"]} == {int}


def test_two_games_with_the_same_moves_keep_their_own_opponents(client, monkeypatch):
    # A game's id is made from its moves, so a game as White and a game as Black can share one.
    white = _loose_knight(0, 14.5)
    white.session.headers.update(White="test-rook", Black="test-bishop")
    black = game(0, LOOSE_KNIGHT, drops={4: ("blunder", 20.0)}, side="black")
    black.session.headers.update(White="test-rival", Black="test-rook")
    for games in ([white, black], [black, white]):
        causes = _costs(client, monkeypatch, games)["causes"]
        routes_insights._REPORTS.clear()
        examples = [example for cause in causes for example in cause["examples"]]
        assert [(example["side"], example["san"], example["opponent"]) for example in examples] == [
            ("black", "Nd4", "test-rival"), ("white", "c3", "test-bishop"),
        ]


def test_an_example_leads_to_its_move(client):
    causes = client.get("/api/insights/importance?time_class=all&days=0").json()["causes"]
    examples = [example for cause in causes for example in cause["examples"]]
    assert {(example["side"], example["opponent"]) for example in examples} == {("white", "bob"), ("black", "alice")}
    for example in examples:
        after = chess.Board(_opened(example))
        after.push_san(example["san"])
        assert (example["fen"], example["uci"]) == (after.fen(), after.peek().uci())


def test_phases_and_times_come_in_their_own_order(client, monkeypatch):
    # The later the phase and the longer the thought, the more it costs here. The last loss has no clock.
    quick = game(0, LOOSE_KNIGHT, drops={1: ("good", 1.0)})
    middle = game(1, ["a3", "a6", "h3", "h6"], drops={1: ("good", 1.1), 3: ("good", 1.3)}, fen=MIDDLEGAME)
    late = game(2, ["e4", "Ke6", "Ke3", "Ke5"], drops={1: ("good", 2.3), 3: ("good", 2.3)}, fen=ENDGAME)
    for played, seconds in [(quick, [4.9]), (middle, [5.0, 10.0]), (late, [30.0])]:
        for review, spent in zip(played.session.all_moves, seconds):
            review.seconds_spent = spent
    found = _costs(client, monkeypatch, [quick, middle, late])
    # 12.5% and 57.5% of the 8 win% round up.
    assert found["phases"] == [
        {"key": "opening", "share": 13}, {"key": "middlegame", "share": 30}, {"key": "endgame", "share": 58},
    ]
    assert found["times"] == [
        {"key": "<5s", "share": 13}, {"key": "5-10s", "share": 14}, {"key": "10-30s", "share": 16}, {"key": "30s+", "share": 29},
    ]
    assert {type(level["share"]) for level in found["phases"] + found["times"]} == {int}


def test_a_share_is_rounded_once(client, monkeypatch):
    # 15 of 33 win% is 45.45%: 45, and not 46 by way of 45.5.
    played = _loose_knight(0, 15.0, slip=18.0)
    slip, _, miss, _ = played.session.all_moves
    slip.seconds_spent, miss.seconds_spent = 4.0, 40.0
    found = _costs(client, monkeypatch, [played])
    assert [(cause["key"], cause["share"]) for cause in found["causes"]] == [("small_slips", 55), ("missed_tactic", 45)]
    assert found["times"] == [{"key": "<5s", "share": 55}, {"key": "30s+", "share": 45}]


def test_games_without_a_loss_have_no_share(client, monkeypatch):
    found = _costs(client, monkeypatch, [game(0, LOOSE_KNIGHT)])
    assert [(cause["key"], cause["share"]) for cause in found["causes"]] == [("small_slips", 0)]
    assert (found["phases"], found["times"]) == ([{"key": "opening", "share": 0}], [])


# --- /api/insights/openings ----------------------------------------------------------------------

def _opened(row: dict) -> str:
    return analysis_cache.read(row["game_id"], row["side"]).timeline[row["node"]]["fen"]


def _pairs(found: list[dict], built: list[dict]):
    assert len(found) == len(built)
    for found_node, node in zip(found, built):
        yield found_node, node
        yield from _pairs(found_node["children"], node["children"])


def test_each_tree_node_leak_game_and_mistake_opens_the_position_it_names(client):
    # A rapid game reaching 1.e4 e5 2.Nf3 Nc6 by another move order joins the fixture's repeated leak there.
    sess = game_analysis.analyze_game(_pgn(9, "600", 0, prefix=TRANSPOSED), player="white")
    analysis_cache.store(sess)
    history.append_record(history.build_game_record(sess))
    found = client.get("/api/insights/openings?time_class=rapid&days=0").json()
    _, chosen, rows = _selection("rapid")
    records = openings.game_records(chosen, rows)
    block = openings.window_block(openings.ALL, None, records)
    leaks = block["leaks"]
    assert (found["scope"], found["summary"]) == (report.scope_line(block), report.leak_summary(leaks, len(records)))
    shown = leaks["repeated"][: report.TOP]
    assert [row["text"] for row in found["leaks"]] == [report.repeated_text(leak, with_best=False) for leak in shown]
    assert [row["best"] for row in found["leaks"]] == [report.leak_best_text(leak) for leak in shown]
    assert [row for row in found["leaks"] if "; best " in row["text"]] == []
    assert [row["text"] for row in found["costliest"]] == [report.single_text(e) for e in leaks["costliest"][: report.TOP]]
    assert found["leaks"] and found["costliest"], "the fixture should give every kind of row"
    for row, leak in zip(found["leaks"], leaks["repeated"]):
        assert (row["game_id"], row["side"], row["fen"]) == (leak["mistakes"][-1]["game_id"], "white", leak["fen"])
        assert _opened(row) == leak["fen"]
        timeline = analysis_cache.read(row["game_id"], row["side"]).timeline
        assert row["last_uci"] == (timeline[row["node"] - 1]["move_uci"] if row["node"] else None)
        assert row["line"] == leak["line"]
        assert [game["text"] for game in row["games"]] == [report.leak_game_text("white", m) for m in leak["mistakes"]]
        assert {chess.Board(_opened(game)).epd() for game in row["games"]} == {leak["position"]}
    transposed = [row for row in found["leaks"] if len({_opened(game) for game in row["games"]}) > 1]
    assert transposed, "the transposed game should open its own FEN, with its own halfmove clock"
    for row, entry in zip(found["costliest"], leaks["costliest"]):
        assert (row["game_id"], row["side"], row["fen"]) == (entry["game_id"], "white", entry["fen"])
        assert _opened(row) == entry["fen"]
    white = found["sides"]["white"]
    assert found["sides"]["black"] is None, "the fixture's games as Black are blitz"
    played = block["sides"]["white"]
    assert white["summary"] == report.opening_line(played) + report.scarce(played["not_enough_data"])
    assert white["families"] == report.counted(played["families"][: report.TOP])
    weak = {node["line"] for node in block["weakest_branches"]["white"]}
    pairs = list(_pairs(white["tree"], block["tree"]["white"]))
    assert weak and {node["line"] for found_node, node in pairs if found_node["weak"]} == weak
    for found_node, node in pairs:
        assert (found_node["label"], found_node["name"]) == (node["label"], node["name"])
        assert found_node["text"] == report.branch_summary(node)
        assert (found_node["game_id"], found_node["side"], found_node["node"]) == (node["game_id"], "white", node["plies"])
        board = chess.Board()
        for entry in analysis_cache.read(found_node["game_id"], "white").timeline[: found_node["node"]]:
            board.push_uci(entry["move_uci"])
        assert chess.Board().variation_san(board.move_stack) == found_node["line"] == node["line"]
        assert (found_node["fen"], found_node["uci"]) == (board.fen(), board.peek().uci())
        assert type(found_node["games"]) is int and found_node["games"] == node["games"]


def test_a_tree_node_names_its_move_in_the_short_form(client, monkeypatch):
    line = ["e4", "e5", "Nf3", "Nc6", "Bb5", "a6", "O-O", "Nf6"]
    games = [synthetic_game(number, "white", line) for number in range(3)]
    monkeypatch.setattr(dataset, "load_games", lambda: (games, {}))
    nodes = _nodes(client.get("/api/insights/openings?time_class=rapid").json()["sides"]["white"]["tree"])
    assert [node["move"] for node in nodes] == ["1.e4", "1…e5", "2.Nf3", "2…Nc6", "3.Bb5", "3…a6", "4.O-O", "4…Nf6"]


def test_a_colour_names_the_line_that_cost_the_most(client, monkeypatch):
    # The dearest line has the best results and the fewest games, so only its cost can put it first.
    lines = [
        ("white", "e4 e5 Nf3", 7, "loss", 8.0), ("white", "e4 c5 Nf3", 5, "win", 20.0), ("white", "d4 d5 c4", 6, "loss", 9.0),
        ("black", "d4 Nf6 c4 e6", 5, "draw", 7.0),
    ]
    games = []
    for side, line, count, outcome, lost in lines:
        drops = {3 if side == "white" else 4: ("mistake", lost)}
        games += [synthetic_game(len(games) + n, side, line.split(), outcome=outcome, drops=drops) for n in range(count)]
    monkeypatch.setattr(dataset, "load_games", lambda: (games, {}))
    sides = client.get("/api/insights/openings?time_class=rapid").json()["sides"]
    assert {side: block["weakest"] for side, block in sides.items()} == {"white": "e2e4,c7c5", "black": "d2d4,g8f6"}
    weak = {side: {node["moves"] for node in _nodes(block["tree"]) if node["weak"]} for side, block in sides.items()}
    assert weak == {"white": {"e2e4,c7c5", "d2d4,d7d5", "e2e4,e7e5"}, "black": {"d2d4,g8f6"}}


def test_four_games_are_few_and_name_no_weakest_line(client, monkeypatch):
    lines = [("white", "e4 e5", 4), ("black", "e4 e5", 5)]
    games = [
        synthetic_game(10 * at + n, side, line.split(), drops={1: ("mistake", 14.0), 2: ("mistake", 14.0)})
        for at, (side, line, count) in enumerate(lines) for n in range(count)
    ]
    monkeypatch.setattr(dataset, "load_games", lambda: (games, {}))
    sides = client.get("/api/insights/openings?time_class=rapid").json()["sides"]
    assert {side: block["weakest"] for side, block in sides.items()} == {"white": None, "black": "e2e4,e7e5"}
    assert {side: [node["few"] for node in [block, *_nodes(block["tree"])]] for side, block in sides.items()} == {
        "white": [True] * 3, "black": [False] * 3
    }


@pytest.mark.parametrize(("comment", "best_reply", "plies"), [
    ("Played line: Nxe5 d4 Nc6 d5.", None, 3),
    ("", "c6e5", 2),
    ("", None, 0),
])
def test_weak_branch_leak_explains_the_latest_occurrence_of_its_most_played_mistake(client, monkeypatch, comment, best_reply, plies):
    games = []
    for seed, san in enumerate(["Nxe5", "Nxe5", "Nxe5", "Bb5", "Bc4"]):
        reply = "Nxe5" if san == "Nxe5" else "Nf6"
        game = synthetic_game(seed, "white", ["e4", "e5", "Nf3", "Nc6", san, reply],
                              drops={5: ("mistake", 14.0)} if san != "Bb5" else {}, best={5: "Bb5"})
        game.session.all_moves[-1].comment = f"Played line: {reply}."
        games.append(game)
    latest_matching = games[2].session
    latest_matching.all_moves[-1].comment = comment
    latest_matching.timeline[5]["best_uci"] = best_reply
    monkeypatch.setattr(dataset, "load_games", lambda: (games, {}))
    found = client.get("/api/insights/openings?time_class=rapid").json()
    node = found["sides"]["white"]["tree"][0]["children"][0]
    leak, = found["leaks"]
    assert node["weak"] and node["side"] == leak["side"] == "white"
    assert node["line"] == "1. e4 e5" and leak["line"] == "1. e4 e5 2. Nf3 Nc6"
    assert (leak["played_uci"], leak["best_uci"], leak["last_uci"]) == ("f3e5", "f1b5", "b8c6")
    assert leak["summary"] == "Leak: 3. Nxe5 ×3 (wrong 4/5, 56.0 win% lost) · better 3. Bb5"
    assert len(leak["why"]) == plies
    heads = ["You: knight takes the pawn on e5 (Nxe5)", "They: knight takes the knight on e5 (Nxe5)", "You: pawn to d4 (d4)"]
    for step, head in zip(leak["why"], heads):
        assert step.startswith(head)


def test_openings_returns_leak_without_why_when_its_move_review_is_missing(client, monkeypatch):
    games = [
        synthetic_game(seed, "white", ["e4", "e5", "Nf3"], drops={3: ("mistake", 14.0)}, best={3: "d4"})
        for seed in range(2)
    ]
    rows = dataset.build_rows(games)
    missing = games[-1].session.all_moves.pop()
    monkeypatch.setattr(dataset, "load_games", lambda: (games, {}))
    monkeypatch.setattr(dataset, "build_rows", lambda chosen, with_old_tags: rows)

    response = client.get("/api/insights/openings?time_class=rapid")
    assert response.status_code == 200
    leak, = response.json()["leaks"]
    assert (leak["game_id"], leak["fen"]) == (games[-1].game_id, missing.fen_before)
    assert leak["why"] == []


@pytest.mark.parametrize("side", ["white", "black"])
@pytest.mark.parametrize("wins, draws, losses, score", [
    (1, 1, 1, 50), (0, 3, 0, 50), (3, 0, 0, 100), (0, 0, 3, 0),
    # 12.5% rounds up, and 45.45% is 45 and not 46 by way of 45.5.
    (1, 0, 7, 13), (5, 0, 6, 45),
])
def test_an_opening_line_counts_a_draw_as_half(client, monkeypatch, side, wins, draws, losses, score):
    outcomes = ["win"] * wins + ["draw"] * draws + ["loss"] * losses
    games = [synthetic_game(number, side, ["e4", "e5", "Nf3"], outcome=outcome) for number, outcome in enumerate(outcomes)]
    monkeypatch.setattr(dataset, "load_games", lambda: (games, {}))
    played = client.get("/api/insights/openings?time_class=rapid").json()["sides"][side]
    expected = {"wins": wins, "draws": draws, "losses": losses, "score": score}
    lines = [played, *_nodes(played["tree"])]
    assert len(lines) == 4
    for line in lines:
        assert {key: line[key] for key in expected} == expected
        assert type(line["score"]) is int


def test_the_opening_loss_by_mistake_type_uses_the_shared_formatter(client):
    found = client.get("/api/insights/openings?time_class=rapid&days=0").json()["tags"]
    _, _, rows = _selection("rapid")
    levels = [{**level, "level": report.cost_level_name("tag", level["level"])} for level in openings.tag_levels(rows)]
    assert found["lines"] == [report.level_line(level, share_of="opening loss") for level in report.ranked(levels)]
    assert found["unranked"] == report.unranked_line(levels)
    assert found["lines"] and all("% of opening loss (" in line for line in found["lines"])
    assert history._MOTIF_LABELS[tagger.BELOW_THRESHOLD] in "\n".join(found["lines"] + [found["unranked"] or ""])
    empty = client.get("/api/insights/openings?time_class=bullet").json()
    assert (empty["games"], empty["tags"], empty["sides"]) == (0, {"lines": [], "unranked": None}, {"white": None, "black": None})


def test_the_reports_never_work_out_the_old_tags(client, monkeypatch):
    monkeypatch.setattr(dataset, "old_tags", lambda review, base: pytest.fail("No report shows them"))
    assert client.get("/api/insights/importance?time_class=rapid&days=0").json()["games"] == 6


def test_no_raw_tag_key_reaches_the_board(client):
    # The Openings tab showed "below_threshold", and the importance table showed every tag key as is.
    raw_key = re.compile(r"\b[a-z]+_[a-z_]+\b")
    importance = client.get("/api/insights/importance?time_class=rapid&days=0")
    openings_tab = client.get("/api/insights/openings?time_class=rapid&days=0")
    tags = openings_tab.json()["tags"]
    texts = [text for factor in importance.json()["factors"] for text in factor["lines"] + [factor["unranked"] or ""]]
    texts += tags["lines"] + [tags["unranked"] or ""]
    assert texts and [text for text in texts if raw_key.search(text)] == []
    for response in (importance, openings_tab):
        assert tagger.BELOW_THRESHOLD not in response.text


# --- the positions of a branch -------------------------------------------------------------------

@pytest.fixture
def repertoire(tmp_path, monkeypatch):
    # Rapid games made up line by line, and the positions the tree should show at the end of each line.
    # Every game of a line has one mistake until the line has as many cards as it should.
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path / "repertoire"))
    lines = {
        ("white", "e4 e5 Nf3 d6"): 21, ("white", "e4 e5 Nf3 Nc6"): 2, ("white", "e4 c5"): 0,
        ("white", "Nf3 d6 e4 e5"): 1, ("black", "e4 e5 Nf3 d6"): 1, ("black", "d4 d5"): 0,
    }
    played = [move.uci() for move in chess.Board().legal_moves if move.uci() != "e2e4"]
    mistakes = [_mistake(5, uci, fen=fen) for fen in (chess.STARTING_FEN, chess.STARTING_FEN.replace("KQ", "Q")) for uci in played]
    games = []
    for (side, line), cards in lines.items():
        for number in range(max(cards, 3)):
            game = synthetic_game(len(games), side, line.split())
            record = _record(game.game_id, [mistakes.pop()] if number < cards else [])
            history.append_record({**record, "reviewed_side": side, "speed": "rapid", "pgn": f"{line} *"})
            games.append(game)
    monkeypatch.setattr(dataset, "load_games", lambda: (games, {}))
    yield
    puzzle_session.clear_current()


def _nodes(nodes: list[dict]):
    for node in nodes:
        yield node
        yield from _nodes(node["children"])


def _positions(client) -> dict:
    sides = client.get("/api/insights/openings?time_class=rapid").json()["sides"]
    return {(node["side"], node["line"]): node["positions"] for side in sides.values() for node in _nodes(side["tree"])}


def _answered(client, node: dict) -> int:
    # Practise the branch until it has no card left; no card comes twice.
    served = set()
    while "id" in (card := client.get(
        "/api/puzzle/next", params={"source": "your_games", "side": node["side"], "moves": node["moves"]}
    ).json()):
        assert card["id"] not in served
        served.add(card["id"])
        state = puzzle_rating.load_state()
        puzzle_mistakes.record_practice_result(state, card["id"], solved=True)
        puzzle_rating.save_state(state)
    return len(served)


def test_every_node_shows_how_many_cards_its_branch_serves_up_to_20(client, repertoire):
    sides = client.get("/api/insights/openings?time_class=rapid").json()["sides"]
    state, served = puzzle_rating.load_state(), {}
    for side in sides.values():
        for node in _nodes(side["tree"]):
            assert chess.Board().variation_san(map(chess.Move.from_uci, node["moves"].split(","))) == node["line"]
            puzzle_rating.save_state(state)
            served[(node["side"], node["line"])] = _answered(client, node)
            assert node["positions"] == min(20, served[(node["side"], node["line"])])
    assert served == {
        ("white", "1. e4"): 23, ("white", "1. e4 e5"): 23, ("white", "1. e4 e5 2. Nf3"): 23,
        ("white", "1. e4 e5 2. Nf3 d6"): 21, ("white", "1. e4 e5 2. Nf3 Nc6"): 2, ("white", "1. e4 c5"): 0,
        # The same position as after 1. e4 e5 2. Nf3 d6, but another branch.
        ("white", "1. Nf3"): 1, ("white", "1. Nf3 d6"): 1, ("white", "1. Nf3 d6 2. e4"): 1, ("white", "1. Nf3 d6 2. e4 e5"): 1,
        ("black", "1. e4"): 1, ("black", "1. e4 e5"): 1, ("black", "1. e4 e5 2. Nf3"): 1, ("black", "1. e4 e5 2. Nf3 d6"): 1,
        ("black", "1. d4"): 0, ("black", "1. d4 d5"): 0,
    }


def test_the_positions_follow_every_answer_while_the_cached_report_stays_the_same(client, repertoire):
    client.get("/api/insights/importance?time_class=rapid")
    built, kept = routes_insights._REPORTS, copy.deepcopy(routes_insights._REPORTS)
    assert len(kept) == 1
    before = _positions(client)
    card = client.get("/api/puzzle/next?source=your_games&side=white&moves=e2e4,e7e5,g1f3,b8c6").json()
    state = puzzle_rating.load_state()
    puzzle_mistakes.record_practice_result(state, card["id"], solved=True)
    puzzle_rating.save_state(state)
    # Its own node loses one; the nodes above still have 22 cards, so they still show 20.
    assert before[("white", "1. e4 e5 2. Nf3 Nc6")] == 2 and before[("white", "1. e4")] == 20
    assert _positions(client) == {**before, ("white", "1. e4 e5 2. Nf3 Nc6"): 1}
    assert built == kept


def test_a_side_without_games_does_not_break_the_positions(client):
    rapid = client.get("/api/insights/openings?time_class=rapid").json()
    assert rapid["sides"]["black"] is None
    assert [node["positions"] for node in _nodes(rapid["sides"]["white"]["tree"])] == [20] * 4
    assert client.get("/api/insights/openings?time_class=bullet").json()["sides"] == {"white": None, "black": None}


# --- caching -------------------------------------------------------------------------------------

def test_the_ranking_is_computed_once_per_filter_day_and_history(client, monkeypatch):
    built = []
    build = routes_insights._build

    def counting(wanted, as_of):
        built.append(wanted["time_class"])
        return build(wanted, as_of)

    monkeypatch.setattr(routes_insights, "_build", counting)
    first = client.get("/api/insights/importance?time_class=rapid").json()
    client.get("/api/insights/openings?time_class=rapid")
    assert client.get("/api/insights/importance?time_class=rapid").json() == first
    assert built == ["rapid"]
    client.get("/api/insights/importance?time_class=blitz")
    assert built == ["rapid", "blitz"]
    _add_game(8)
    assert client.get("/api/insights/importance?time_class=rapid").json()["games"] == 7
    assert built == ["rapid", "blitz", "rapid"]


def _answers(client, *time_classes: str) -> dict:
    return {
        (route, time_class): client.get(f"/api/insights/{route}?time_class={time_class}").json()
        for time_class in time_classes for route in ("importance", "openings", "progress")
    }


def _from_empty_stores(client, *time_classes: str) -> dict:
    routes_insights._REPORTS.clear()
    dataset._DERIVED.clear()
    return _answers(client, *time_classes)


@pytest.fixture
def worked(monkeypatch):
    # Every row, opening record and habit count that is worked out: its function, its game and the name the
    # game's opening family has there (the reports call a small one "other", Progress doesn't).
    found = []
    for module, name in ((dataset, "move_row"), (openings, "game_record"), (progress, "_verdicts")):
        def counted(game, *rest, name=name, real=getattr(module, name)):
            found.append((name, game.game_id, game.opening_family))
            return real(game, *rest)

        monkeypatch.setattr(module, name, counted)
    return found


def test_only_a_new_game_is_worked_out(client, worked):
    first = _answers(client, "all", "rapid")
    assert {name for name, _, _ in worked} == {"move_row", "game_record", "_verdicts"}
    worked.clear()
    routes_insights._REPORTS.clear()
    assert _answers(client, "all", "rapid") == first
    assert worked == []
    _add_game(8)
    after = _answers(client, "all", "rapid")
    assert after != first
    assert {game_id for _, game_id, _ in worked} == {history.my_records()[-1]["game_id"]}
    for games in (*_selection("all")[:2], *_selection("rapid")[:2]):
        fresh = [dataclasses.replace(game, stamp=None) for game in games]
        rows = dataset.build_rows(fresh, with_old_tags=False)
        assert dataset.build_rows(games, with_old_tags=False) == rows, "an answer changed the rows it was given"
        assert openings.game_records(games, rows) == openings.game_records(fresh, rows)
    assert _from_empty_stores(client, "all", "rapid") == after


def test_a_family_is_itself_under_one_filter_and_other_under_the_next(client):
    # The King's Knight Opening has 4 rapid games, too few for a line of its own, and 2 blitz games.
    alone = {**_from_empty_stores(client, "all"), **_from_empty_stores(client, "rapid")}
    assert "King's Knight Opening" in str(alone["importance", "all"])
    assert "King's Knight Opening" not in str(alone["importance", "rapid"])
    for order in (("all", "rapid"), ("rapid", "all")):
        assert _from_empty_stores(client, *order) == alone


def _milder(board, *, depth):
    # The player loses 10 win% where _fake_eval takes 30: an inaccuracy or a blunder, by the sensitivity.
    return dataclasses.replace(_fake_eval(board, depth=depth), win_stm=60.0 if board.ply() % 4 == 1 else 50.0)


def _study(days_ago: int) -> None:
    studied_on = datetime.date.today() - datetime.timedelta(days=days_ago)
    _write(Path(config.DATA_DIR) / "principles.json", {"principles": [_entry(studied_on=studied_on.isoformat())]})


CHANGES = {
    "a new analysis": lambda patch: (patch.setattr(game_analysis, "_evaluate_position", _fake_eval), _add_game(3)),
    "the mistake sensitivity": lambda patch: (patch.setattr(config, "PLAYER_ELO", 2200), _add_game(3)),
    "the day a habit was studied": lambda patch: _study(7),
    # The games end at 11:12, so each of them moves to the day before.
    "the start of the training day": lambda patch: patch.setattr(config, "DAY_START_HOUR", 12),
    # Each of the last two gives the King's Knight Opening, with 4 games so far, a line of its own.
    "a second account": lambda patch: patch.setattr(config, "USERNAME_ALIASES", [(None, "bob")]),
    "one more game": lambda patch: _add_game(9),
}


@pytest.mark.parametrize("change", CHANGES.values(), ids=CHANGES)
def test_after_a_change_the_answers_are_those_of_empty_stores(client, monkeypatch, change):
    monkeypatch.setattr(config, "USERNAME", "alice")
    monkeypatch.setattr(game_analysis, "_evaluate_position", _milder)
    _add_game(3)
    _study(5)
    before = _answers(client, "all", "rapid")
    change(monkeypatch)
    after = _answers(client, "all", "rapid")
    assert after != before
    assert after == _from_empty_stores(client, "all", "rapid")


def test_requests_at_the_same_moment_work_out_every_game_once(worked):
    asks = 3 * [
        lambda: routes_insights._report("all", 0), lambda: routes_insights._report("all", 30),
        lambda: routes_insights._progress("all"),
    ]
    one_by_one = [ask() for ask in asks]
    routes_insights._REPORTS.clear()
    dataset._DERIVED.clear()
    worked.clear()
    start = threading.Barrier(len(asks))

    def at_once(ask):
        start.wait(5)
        return ask()

    with ThreadPoolExecutor(len(asks)) as callers:
        assert list(callers.map(at_once, asks)) == one_by_one
    assert set(Counter(worked).values()) == {1, 20}, "a game has 20 moves of the player"
