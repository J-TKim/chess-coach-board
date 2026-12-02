"""The session, hour and opponent factors (server.insights.sessions): a session is a run of analysed games
with at most 60 minutes between one game's end and the next one's start, counted over every analysed
game before any filter; each level carries its cost, its score against the Elo expectation and 95%
bootstrap intervals, or "not enough data". Synthetic games only; names and ids are made up."""
from __future__ import annotations

import datetime
from dataclasses import replace

import chess

from server.core.session import MoveReview, ReviewSession
from server.insights.dataset import Game, move_rows, opening_family
from server.insights.report import game_factors_section
from server.insights.sessions import (
    expected_score,
    factor_table,
    game_context,
    game_factors,
    game_records,
    hour_bucket,
    level_stats,
    rating_band,
    started,
)
from server.insights.stats import MIN_GAMES

# A fixed +09:00 zone for the fixtures; started() turns the PGN start time into the machine's zone.
ZONE = datetime.timezone(datetime.timedelta(hours=9))
EVENING = datetime.datetime(2026, 11, 2, 20, 0, tzinfo=ZONE)
ITALIAN = ["e4", "e5", "Nf3", "Nc6", "Bc4", "Bc5", "c3", "Nf6", "d4", "exd4"]
RESULTS = {"win": {"white": "1-0", "black": "0-1"}, "loss": {"white": "0-1", "black": "1-0"}}


def synthetic_game(number, side, sans, outcome="win", user_elo=1000, opponent_elo=1000):
    # Game `g{number}` ends `number` days after EVENING; every move of `side` is a best move.
    board = chess.Board()
    timeline, reviews = [], []
    for ply, san in enumerate(sans, start=1):
        color = "white" if board.turn == chess.WHITE else "black"
        move = board.parse_san(san)
        fen_before, move_number = board.fen(), board.fullmove_number
        timeline.append({"node": ply - 1, "fen": fen_before, "move_number": move_number, "ply": ply, "color": color,
                         "move_san": san, "move_uci": move.uci()})
        board.push(move)
        if color == side:
            reviews.append(
                MoveReview(
                    ply=ply, move_number=move_number, color=color, move_san=san, move_uci=move.uci(),
                    fen_before=fen_before, fen_after=board.fen(), eval_before=0.0, eval_after=0.0, win_before=55.0,
                    win_after=55.0, win_swing=0.0, classification="best", best_move_san=san, accuracy=100.0,
                )
            )
    timeline.append({"node": len(sans), "fen": board.fen(), "move_san": None, "move_uci": None})
    white, black = (user_elo, opponent_elo) if side == "white" else (opponent_elo, user_elo)
    session = ReviewSession(
        pgn="", player=side, headers={"TimeControl": "600", "WhiteElo": str(white), "BlackElo": str(black)},
        result=RESULTS.get(outcome, {}).get(side, "1/2-1/2"), speed="rapid", all_moves=reviews, timeline=timeline,
        thresholds=[6.0, 12.0, 18.0],
    )
    return Game(
        game_id=f"g{number}", url="", played=EVENING + datetime.timedelta(days=number), speed="rapid",
        session=session, base=600.0, increment=0.0, thresholds=[6.0, 12.0, 18.0],
        opening_name="Alpha Opening: Main Line", opening_family=opening_family("Alpha Opening: Main Line"),
    )


def timed(number, start, minutes=10, outcome="win", side="white", user_elo=1000, opponent_elo=1000):
    # The game starts at `start` (PGN UTCDate + UTCTime) and ends `minutes` later.
    game = synthetic_game(number, side, ITALIAN, outcome=outcome, user_elo=user_elo, opponent_elo=opponent_elo)
    session = game.session.model_copy(deep=True)
    utc = start.astimezone(datetime.timezone.utc)
    session.headers.update(UTCDate=utc.strftime("%Y.%m.%d"), UTCTime=utc.strftime("%H:%M:%S"))
    return replace(game, session=session, played=start + datetime.timedelta(minutes=minutes))


def at(minutes):
    return EVENING + datetime.timedelta(minutes=minutes)


def numbers(context):
    return [(game_id, found["session_game"]) for game_id, found in context.items()]


def record(cost, score, expected=0.5, moves=10, **levels):
    return dict({"cost": cost, "score": score, "expected": expected, "moves": moves, "rating_diff": 0}, **levels)


# --- sessions ------------------------------------------------------------------------------------

def test_an_idle_gap_of_more_than_60_minutes_starts_a_new_session():
    # Each game lasts 10 min: g1 starts 30 min after g0 ends, g2 exactly 60 min after g1, g3 61 min after g2.
    games = [timed(0, at(0)), timed(1, at(40)), timed(2, at(110)), timed(3, at(181))]
    assert numbers(game_context(games)) == [("g0", "1"), ("g1", "2"), ("g2", "3"), ("g3", "1")]


def test_the_gap_runs_from_the_previous_end_to_the_next_start():
    # g1 starts 55 min after g0 ends but ends 85 min after g0 ends: still the same session.
    games = [timed(0, at(0)), timed(1, at(65), minutes=30)]
    assert numbers(game_context(games)) == [("g0", "1"), ("g1", "2")]


def test_without_start_headers_the_end_time_stands_in():
    game = synthetic_game(0, "white", ITALIAN)
    assert started(game) == game.played
    assert started(timed(0, at(0))) == at(0)


def test_the_start_time_is_in_the_local_zone():
    assert started(timed(0, at(0))).utcoffset() == at(0).astimezone().utcoffset()


def test_games_are_ordered_by_end_time_and_numbering_pools_five_and_later():
    outcomes = ["win", "loss", "draw", "win", "loss", "win"]
    games = [timed(n, at(15 * n), outcome=outcome) for n, outcome in enumerate(outcomes)]
    context = game_context(list(reversed(games)))
    assert [context[f"g{n}"]["session_game"] for n in range(6)] == ["1", "2", "3", "4", "5+", "5+"]
    assert [context[f"g{n}"]["after"] for n in range(6)] == [
        "first", "after_win", "after_loss", "after_draw", "after_win", "after_loss"
    ]
    assert [context[f"g{n}"]["result"] for n in range(6)] == outcomes


def test_an_unfinished_previous_game_is_named_as_such():
    unfinished = timed(0, at(0))
    session = unfinished.session.model_copy(update={"result": "*"})
    context = game_context([replace(unfinished, session=session), timed(1, at(20))])
    assert (context["g0"]["result"], context["g1"]["after"]) == (None, "after_unknown")


def test_hour_buckets_use_the_clock_of_the_games_end():
    cases = [((23, 30), "22-24h"), ((0, 10), "00-06h"), ((5, 59), "00-06h"), ((6, 0), "06-12h"),
             ((12, 0), "12-18h"), ((18, 0), "18-22h"), ((21, 59), "18-22h")]
    for (hour, minute), bucket in cases:
        assert hour_bucket(datetime.datetime(2026, 11, 2, hour, minute, tzinfo=ZONE)) == bucket
    late = timed(0, datetime.datetime(2026, 11, 2, 23, 55, tzinfo=ZONE))
    assert game_context([late])["g0"]["hour"] == "00-06h"


def test_rating_bands_and_the_elo_expectation():
    assert [rating_band(diff) for diff in (-120, -50, -49, 0, 49, 50, 300, None)] == [
        "weaker", "weaker", "similar", "similar", "similar", "stronger", "stronger", None
    ]
    assert expected_score(0) == 0.5
    assert abs(expected_score(400) - 1 / 11) < 1e-12
    assert abs(expected_score(-400) - 10 / 11) < 1e-12
    context = game_context([
        timed(0, at(0), user_elo=1000, opponent_elo=1080),
        timed(1, at(20), side="black", user_elo=1000, opponent_elo=940),
    ])
    assert [(found["rating_diff"], found["opponent"]) for found in context.values()] == [(80, "stronger"), (-60, "weaker")]


# --- records -------------------------------------------------------------------------------------

def test_sessions_use_every_analysed_game_while_the_tables_use_the_selection():
    games = [timed(0, at(0)), timed(1, at(20)), timed(2, at(40), side="black", outcome="loss")]
    context = game_context(games)
    selected = games[2:]
    records = game_records(selected, [row for game in selected for row in move_rows(game)], context)
    assert [(r["game_id"], r["session_game"], r["after"], r["score"], r["moves"]) for r in records] == [
        ("g2", "3", "after_win", 0.0, 5)
    ]


def test_cost_is_the_games_total_loss_and_games_without_a_result_are_left_out():
    games = [timed(0, at(0)), timed(1, at(20))]
    rows = [row for game in games for row in move_rows(game)]
    for row in rows:
        row["loss"] = 2.5 if row["game_id"] == "g0" else 1.0
    session = games[1].session.model_copy(update={"result": "*"})
    games[1] = replace(games[1], session=session)
    records = game_records(games, rows, game_context(games))
    assert [(r["game_id"], r["cost"], r["date"]) for r in records] == [("g0", 12.5, "2026-11-02")]
    block = game_factors(records, len(games))
    assert (block["games"], block["games_without_result_or_rating"]) == (1, 1)


# --- level statistics ----------------------------------------------------------------------------

def test_cost_score_and_score_against_the_elo_expectation():
    stats = level_stats("x", [record(100.0, 1.0, 0.25), record(200.0, 0.0, 0.25), record(150.0, 0.5, 0.25)])
    assert (stats["games"], stats["moves"], stats["cost_per_game"], stats["score_pct"]) == (3, 30, 150.0, 50.0)
    assert (stats["expected_pct"], stats["vs_expected_pts"]) == (25.0, 25.0)
    low, high = stats["cost_per_game_ci"]
    assert 100.0 <= low <= 150.0 <= high <= 200.0
    assert stats["not_enough_data"]


def test_the_minimum_n_rules_match_the_importance_table():
    assert not level_stats("x", [record(10.0, 1.0, moves=6)] * MIN_GAMES)["not_enough_data"]
    assert level_stats("x", [record(10.0, 1.0, moves=5)] * MIN_GAMES)["not_enough_data"]
    assert level_stats("x", [record(10.0, 1.0, moves=40)] * (MIN_GAMES - 1))["not_enough_data"]


def test_levels_follow_their_natural_order_and_empty_levels_are_left_out():
    records = [record(1.0, 1.0, after=after) for after in ("after_loss", "first", "after_win", "after_loss")]
    assert [(level["level"], level["games"]) for level in factor_table(records, "after")] == [
        ("first", 1), ("after_win", 1), ("after_loss", 2)
    ]
    hours = [record(1.0, 1.0, hour=hour) for hour in ("00-06h", "22-24h", "06-12h")]
    assert [level["level"] for level in factor_table(hours, "hour")] == ["06-12h", "22-24h", "00-06h"]


# --- markdown ------------------------------------------------------------------------------------

def test_the_markdown_names_each_factor_and_labels_the_hours_exploratory():
    games = [timed(n, at(15 * n), outcome="win" if n % 2 else "loss") for n in range(6)]
    rows = [row for game in games for row in move_rows(game)]
    records = game_records(games, rows, game_context(games))
    text = "\n".join(game_factors_section(game_factors(records, len(games))))
    assert "## Session, hour and opponent factors" in text
    assert "**Local hour of the game's end (exploratory)**" in text
    assert "no Holm or other correction is applied, only this label" in text
    assert "- game 5+: 2 games, 10 moves;" in text
    assert "- first game: 1 games, 5 moves;" in text
    assert "score 50.0%" in text
    assert "· not enough data" in text
    assert "- within 49: 6 games, 30 moves;" in text
