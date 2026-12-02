"""Game filters (server.insights.filters): flag parsing, selection over a pool of synthetic games,
the opening-family "other" folding, and the folder name and description of a filtered run."""
from __future__ import annotations

import datetime
import os
from dataclasses import replace

import chess
import pytest

from server.core.session import MoveReview, ReviewSession
from server.insights.dataset import OTHER, Game, opening_family
from server.insights.filters import DEFAULTS, canonical_line, colors_text, conditions, describe, out_dir, select, slug
from server.insights.stats import MIN_GAMES

# A fixed +09:00 zone, so a game's calendar date never depends on the machine's local zone.
ZONE = datetime.timezone(datetime.timedelta(hours=9))
FIRST_GAME = datetime.datetime(2026, 11, 1, 20, 0, tzinfo=ZONE)
THRESHOLDS = [6.0, 12.0, 18.0]
WIN_BEFORE = 55.0
ITALIAN = ["e4", "e5", "Nf3", "Nc6", "Bc4", "Bc5", "c3", "Nf6", "d4", "exd4"]
SCANDI = ["e4", "d5", "exd5", "Qxd5", "Nc3", "Qa5"]
OPEN_GAME = ["e4", "e5", "Nf3", "Nc6"]
QUEENS = ["d4", "d5", "c4", "e6"]
AS_OF = datetime.date(2026, 11, 10)


def _synthetic_game(number, side, sans, name="Alpha Opening: Main Line", speed="rapid", time_control="600"):
    # Game `g{number}` ends `number` days after FIRST_GAME; every move by `side` is a "best" move.
    board = chess.Board()
    timeline, reviews = [], []
    for ply, san in enumerate(sans, start=1):
        color = "white" if board.turn == chess.WHITE else "black"
        move = board.parse_san(san)
        fen_before, move_number = board.fen(), board.fullmove_number
        timeline.append(
            {
                "node": ply - 1,
                "fen": fen_before,
                "move_number": move_number,
                "ply": ply,
                "color": color,
                "move_san": san,
                "move_uci": move.uci(),
            }
        )
        board.push(move)
        if color == side:
            reviews.append(
                MoveReview(
                    ply=ply,
                    move_number=move_number,
                    color=color,
                    move_san=san,
                    move_uci=move.uci(),
                    fen_before=fen_before,
                    fen_after=board.fen(),
                    eval_before=0.0,
                    eval_after=0.0,
                    win_before=WIN_BEFORE,
                    win_after=WIN_BEFORE,
                    win_swing=0.0,
                    classification="best",
                    best_move_san=san,
                    accuracy=100.0,
                )
            )
    timeline.append(
        {
            "node": len(sans),
            "fen": board.fen(),
            "move_number": board.fullmove_number,
            "move_san": None,
            "move_uci": None,
        }
    )
    session = ReviewSession(
        pgn="",
        player=side,
        headers={"TimeControl": time_control},
        speed=speed,
        all_moves=reviews,
        timeline=timeline,
        thresholds=THRESHOLDS,
    )
    return Game(
        game_id=f"g{number}",
        url="",
        played=FIRST_GAME + datetime.timedelta(days=number),
        speed=speed,
        session=session,
        base=600.0,
        increment=0.0,
        thresholds=THRESHOLDS,
        opening_name=name,
        opening_family=opening_family(name),
    )


def _pool():
    # g0..g6 end on 11-01..11-07 (20:00 at +09:00); g3 is the only blitz game, g2 the only 900+10 one.
    return [
        _synthetic_game(0, "white", ITALIAN, name="Italian Game: Giuoco Piano"),
        _synthetic_game(1, "black", SCANDI, name="Scandinavian Defense: Main Line"),
        _synthetic_game(
            2, "black", SCANDI, name="Nimzowitsch Defense: Scandinavian Variation", time_control="900+10"
        ),
        _synthetic_game(
            3, "black", SCANDI, name="Scandinavian Defense: Main Line", speed="blitz", time_control="180+2"
        ),
        _synthetic_game(4, "white", QUEENS, name="Queen's Gambit Declined"),
        _synthetic_game(5, "black", OPEN_GAME, name="Italian Game"),
        _synthetic_game(6, "white", SCANDI, name="Scandinavian Defense: Main Line"),
    ]


def _ids(games):
    return [game.game_id for game in games]


def _chosen(games=None, **values):
    return _ids(select(_pool() if games is None else games, conditions(values), AS_OF))


# --- conditions ----------------------------------------------------------------------------------

def test_no_flags_means_every_rapid_game():
    assert conditions({}) == DEFAULTS
    assert conditions({})["time_class"] == "rapid"
    assert conditions({"games_dir": "elsewhere", "color": None}) == DEFAULTS


def test_line_accepts_san_or_uci_with_or_without_move_numbers():
    assert canonical_line("1.e4 d5") == "1. e4 d5"
    assert canonical_line("e4 d5") == "1. e4 d5"
    assert canonical_line("e2e4 d7d5") == "1. e4 d5"
    assert canonical_line("1. e4 1... d5 2.exd5") == "1. e4 d5 2. exd5"
    assert conditions({"line": " 1.e4  d5 "})["line"] == "1. e4 d5"


def test_dates_and_texts_are_normalised():
    wanted = conditions(
        {"since": "2026-11-01", "until": "2026-11-30", "opening": "  Caro-Kann ", "time_control": " 600 "}
    )
    assert (wanted["since"], wanted["until"]) == ("2026-11-01", "2026-11-30")
    assert (wanted["opening"], wanted["time_control"]) == ("Caro-Kann", "600")


@pytest.mark.parametrize(
    "values, name",
    [
        ({"last_games": 0}, "--last-games"),
        ({"days": -3}, "--days"),
        ({"since": "2026-13-01"}, "--since"),
        ({"until": "12/01"}, "--until"),
        ({"since": "2026-11-30", "until": "2026-11-01"}, "--since"),
        ({"time_class": "hyperbullet"}, "--time-class"),
        ({"color": "red"}, "--color"),
        ({"opening": "   "}, "--opening"),
        ({"time_control": ""}, "--time-control"),
        ({"line": "1.e4 e4"}, "--line"),
        ({"line": "1... d5"}, "--line"),
        ({"line": "1."}, "--line"),
    ],
)
def test_bad_values_are_refused_with_the_flag_name(values, name):
    with pytest.raises(ValueError, match=name):
        conditions(values)


# --- each filter on its own ----------------------------------------------------------------------

def test_time_class_defaults_to_rapid_and_all_keeps_every_class():
    assert _chosen() == ["g0", "g1", "g2", "g4", "g5", "g6"]
    assert _chosen(time_class="blitz") == ["g3"]
    assert _chosen(time_class="all") == ["g0", "g1", "g2", "g3", "g4", "g5", "g6"]


def test_time_control_must_match_the_pgn_value_exactly():
    assert _chosen(time_control="900+10") == ["g2"]
    assert _chosen(time_control="600") == ["g0", "g1", "g4", "g5", "g6"]
    assert _chosen(time_control="900") == []
    assert _chosen(time_control="180+2") == []


def test_color_keeps_the_side_you_played():
    assert _chosen(color="black") == ["g1", "g2", "g5"]
    assert _chosen(color="white") == ["g0", "g4", "g6"]


def test_opening_matches_a_family_or_any_part_of_the_name_ignoring_case():
    assert _chosen(opening="Scandinavian Defense") == ["g1", "g6"]
    assert _chosen(opening="scandinavian") == ["g1", "g2", "g6"]
    assert _chosen(opening="ITALIAN GAME") == ["g0", "g5"]
    assert _chosen(opening="giuoco") == ["g0"]
    assert _chosen(opening="Sicilian") == []


def test_line_matches_the_move_order_whatever_the_opening_is_called():
    # g2 is the same 1.e4 d5 game as g1, but the name lookup calls it a Nimzowitsch Defense.
    assert _chosen(line="1.e4 d5") == ["g1", "g2", "g6"]
    assert _chosen(line="e4") == ["g0", "g1", "g2", "g5", "g6"]
    assert _chosen(line="1.d4 d5") == ["g4"]
    assert _chosen(line="1.e4 e5 2.Nf3 Nc6 3.Bc4") == ["g0"]


def test_a_line_longer_than_the_game_or_in_another_order_does_not_match():
    assert _chosen(line="1.e4 d5 2.exd5 Qxd5 3.Nc3 Qa5 4.Nf3") == []
    assert _chosen(line="1.d4 d5 2.e4") == []


def test_a_game_from_a_set_up_position_never_matches_a_line():
    session = _pool()[1].session.model_copy(deep=True)
    session.timeline[0]["fen"] = "rbnqkbrn/pppppppp/8/8/8/8/PPPPPPPP/RBNQKBRN w KQkq - 0 1"
    set_up = replace(_pool()[1], game_id="g9", session=session)
    assert _chosen([set_up]) == ["g9"]
    assert _chosen([set_up], line="1.e4 d5") == []


def test_days_count_calendar_days_ending_on_as_of():
    assert _chosen(days=5) == ["g5", "g6"]
    assert _chosen(days=6) == ["g4", "g5", "g6"]
    assert _chosen(days=1) == []
    # 00:30 on 11-06 at +09:00 is still 11-05 in UTC; 23:30 on 11-05 at +09:00 is the day before the window.
    late = replace(_pool()[0], game_id="late", played=datetime.datetime(2026, 11, 5, 23, 30, tzinfo=ZONE))
    early = replace(_pool()[0], game_id="early", played=datetime.datetime(2026, 11, 6, 0, 30, tzinfo=ZONE))
    assert _chosen([late, early], days=5) == ["early"]


def test_since_and_until_are_inclusive_dates():
    assert _chosen(since="2026-11-03", until="2026-11-05") == ["g2", "g4"]
    assert _chosen(since="2026-11-06") == ["g5", "g6"]
    assert _chosen(until="2026-11-02") == ["g0", "g1"]


def test_last_games_keeps_the_most_recent_games():
    assert _chosen(last_games=2) == ["g5", "g6"]
    assert _chosen(last_games=100) == ["g0", "g1", "g2", "g4", "g5", "g6"]


def test_the_selection_is_ordered_by_end_time():
    assert _chosen(list(reversed(_pool()))) == ["g0", "g1", "g2", "g4", "g5", "g6"]


# --- combinations --------------------------------------------------------------------------------

def test_last_games_counts_only_games_that_pass_every_other_condition():
    assert _chosen(color="black", last_games=2) == ["g2", "g5"]
    assert _chosen(color="black", line="1.e4 d5", last_games=1) == ["g2"]
    assert _chosen(time_class="all", color="black", line="1.e4 d5", last_games=2) == ["g2", "g3"]


def test_colour_and_line_together():
    assert _chosen(color="black", line="1.e4 d5") == ["g1", "g2"]
    assert _chosen(color="white", line="1.e4 d5") == ["g6"]
    assert _chosen(time_class="all", color="black", line="1.e4 d5") == ["g1", "g2", "g3"]


def test_days_since_and_until_intersect():
    assert _chosen(days=6, until="2026-11-06") == ["g4", "g5"]
    assert _chosen(days=6, since="2026-11-06") == ["g5", "g6"]
    assert _chosen(days=3, since="2026-11-01", until="2026-11-07") == []


def test_time_class_and_time_control_together():
    assert _chosen(time_class="all", time_control="180+2") == ["g3"]
    assert _chosen(time_class="blitz", time_control="600") == []


def test_opening_and_colour_and_dates():
    assert _chosen(opening="scandinavian", color="black", since="2026-11-03") == ["g2"]
    assert _chosen(opening="italian", color="black", time_control="600") == ["g5"]


# --- opening families ----------------------------------------------------------------------------

def test_families_below_min_games_in_the_selection_become_other():
    games = [
        _synthetic_game(n, "black" if n % 2 else "white", SCANDI, name="Scandinavian Defense: Main Line")
        for n in range(MIN_GAMES)
    ]
    games.append(_synthetic_game(MIN_GAMES, "white", ITALIAN, name="Italian Game"))
    families = {game.game_id: game.opening_family for game in select(games, conditions({}), AS_OF)}
    assert families["g0"] == "Scandinavian Defense"
    assert families[f"g{MIN_GAMES}"] == OTHER
    black = select(games, conditions({"color": "black"}), AS_OF)
    assert {game.opening_family for game in black} == {OTHER}
    assert {game.opening_family for game in games} == {"Scandinavian Defense", "Italian Game"}


# --- description -------------------------------------------------------------------------------

def test_the_description_lists_every_condition_with_last_games_applied_last():
    assert describe(conditions({}), AS_OF) == "rapid only"
    assert (
        describe(conditions({"color": "black", "line": "1.e4 d5", "last_games": 20}), AS_OF)
        == "rapid only, as Black, line 1. e4 d5, then the last 20 games"
    )
    assert (
        describe(
            conditions({"time_class": "all", "days": 14, "opening": "Scandinavian"}),
            datetime.date(2026, 12, 1),
        )
        == "every time class, last 14 days (2026-11-18 … 2026-12-01), opening name contains 'Scandinavian'"
    )


# --- folder names --------------------------------------------------------------------------------

def test_a_build_without_filter_flags_writes_the_usual_folder():
    assert slug(conditions({})) == ""
    assert out_dir("insights", conditions({})) == "insights"
    assert out_dir("insights", conditions({"time_class": "rapid"})) == "insights"


@pytest.mark.parametrize(
    ("values", "name"),
    [
        ({"last_games": 20}, "last-games-20"),
        ({"days": 14}, "days-14"),
        ({"color": "black", "line": "1.e4 d5"}, "color-black_line-e4-d5"),
        ({"line": "1.e4 e5 2.Qh5 Nc6 3.Bc4 Nf6 4.Qxf7#"}, "line-e4-e5-Qh5-Nc6-Bc4-Nf6-Qxf7"),
        ({"time_class": "all", "time_control": "600+5"}, "time-class-all_time-control-600+5"),
        ({"opening": "Caro-Kann Defense"}, "opening-caro-kann-defense"),
        ({"since": "2026-11-01", "until": "2026-11-30"}, "since-2026-11-01_until-2026-11-30"),
        ({"line": "1.e4 d5", "color": "black", "last_games": 20}, "last-games-20_color-black_line-e4-d5"),
    ],
)
def test_a_filtered_build_writes_a_folder_named_after_its_conditions(values, name):
    assert slug(conditions(values)) == name
    assert out_dir("insights", conditions(values)) == os.path.join("insights", name)


def test_the_colours_read_as_a_sentence():
    assert colors_text({"white": 3, "black": 2}) == "3 as White, 2 as Black"
