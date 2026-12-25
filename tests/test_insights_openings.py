"""The openings block (server.insights.openings): opening families and variations per colour, the score
with its bootstrap interval, the opening-phase cost, repertoire leaks keyed by position (EPD) so that
transpositions merge, the costliest single opening mistakes, the move-order tree (each node with the family
stats, its latest game and its book name) with its weakest branches, and the opening-phase loss by mistake
type. Engine-free: every game is synthetic, with made-up names and ids."""
from __future__ import annotations

import datetime

import chess
import pytest

from server.core.session import MoveReview, ReviewSession
from server.insights.dataset import FLAGGED, NO_TACTIC, Game, move_rows, opening_family
from server.insights.openings import (
    LINE_PLIES,
    REPEAT_MIN_GAMES,
    TREE_MIN_GAMES,
    branches,
    game_records,
    group_stats,
    repertoire,
    tag_levels,
    weakest,
)
from server.insights.report import branch_summary, openings_section
from server.insights.stats import MIN_GAMES

RESULTS = {
    ("white", "win"): "1-0",
    ("white", "loss"): "0-1",
    ("black", "win"): "0-1",
    ("black", "loss"): "1-0",
    ("white", "draw"): "1/2-1/2",
    ("black", "draw"): "1/2-1/2",
}
THRESHOLDS = [6.0, 12.0, 18.0]
WIN_BEFORE = 55.0
# A fixed +09:00 zone, so a game's calendar date never depends on the machine's local zone.
ZONE = datetime.timezone(datetime.timedelta(hours=9))
FIRST_GAME = datetime.datetime(2026, 11, 1, 20, 0, tzinfo=ZONE)
SHUFFLE = ["Nf3", "Nf6", "Ng1", "Ng8"] * 7
ITALIAN = ["e4", "e5", "Nf3", "Nc6", "Bc4", "Bc5", "c3", "Nf6", "d4", "exd4"]


def synthetic_game(number, side, sans, outcome="win", name="Alpha Opening: Main Line", drops=None, best=None,
                   user_elo=1000, opponent_elo=1000, speed="rapid", time_control="600", fen=chess.STARTING_FEN):
    # Game `g{number}` ends `number` days after FIRST_GAME. `drops` maps a ply of `side` to its
    # (classification, win% lost); every other move of `side` is a best move.
    drops, best = drops or {}, best or {}
    board = chess.Board(fen)
    timeline, reviews = [], []
    for ply, san in enumerate(sans, start=1):
        color = "white" if board.turn == chess.WHITE else "black"
        move = board.parse_san(san)
        fen_before, move_number = board.fen(), board.fullmove_number
        timeline.append({"node": ply - 1, "fen": fen_before, "move_number": move_number, "ply": ply, "color": color,
                         "move_san": san, "move_uci": move.uci()})
        board.push(move)
        if color == side:
            classification, loss = drops.get(ply, ("best", 0.0))
            reviews.append(
                MoveReview(
                    ply=ply, move_number=move_number, color=color, move_san=san, move_uci=move.uci(),
                    fen_before=fen_before, fen_after=board.fen(), eval_before=0.0, eval_after=0.0,
                    win_before=WIN_BEFORE, win_after=WIN_BEFORE - loss, win_swing=loss,
                    classification=classification, best_move_san=best.get(ply, san), accuracy=100.0,
                )
            )
    timeline.append({"node": len(sans), "fen": board.fen(), "move_number": board.fullmove_number, "move_san": None,
                     "move_uci": None})
    white, black = (user_elo, opponent_elo) if side == "white" else (opponent_elo, user_elo)
    session = ReviewSession(
        pgn="", player=side, headers={"TimeControl": time_control, "WhiteElo": str(white), "BlackElo": str(black)},
        result=RESULTS[(side, outcome)], speed=speed, all_moves=reviews,
        mistakes=[review for review in reviews if review.classification in FLAGGED], timeline=timeline, thresholds=THRESHOLDS,
    )
    return Game(
        game_id=f"g{number}", url="", played=FIRST_GAME + datetime.timedelta(days=number), speed=speed,
        session=session, base=600.0, increment=0.0, thresholds=THRESHOLDS, opening_name=name,
        opening_family=opening_family(name),
    )


def build(games, sizes=(10,)):
    rows = [row for game in games for row in move_rows(game)]
    return repertoire(games, rows, list(sizes))


def by_name(groups, key):
    return {group[key]: group for group in groups}


# --- identity ------------------------------------------------------------------------------------

def test_family_is_the_name_before_the_colon_and_sides_group_apart():
    games = [
        synthetic_game(0, "white", ITALIAN, name="Alpha Opening: Knight Line"),
        synthetic_game(1, "white", ITALIAN, name="Alpha Opening: Bishop Line"),
        synthetic_game(2, "white", ITALIAN, name="Alpha Opening: Knight Line"),
        synthetic_game(3, "black", ITALIAN, name="Alpha Opening: Knight Line"),
    ]
    sides = build(games)["windows"]["all"]["sides"]
    assert [(group["family"], group["games"]) for group in sides["white"]["families"]] == [("Alpha Opening", 3)]
    variations = by_name(sides["white"]["variations"], "variation")
    assert {name: group["games"] for name, group in variations.items()} == {
        "Alpha Opening: Knight Line": 2, "Alpha Opening: Bishop Line": 1
    }
    assert {group["family"] for group in variations.values()} == {"Alpha Opening"}
    assert [(group["family"], group["games"]) for group in sides["black"]["families"]] == [("Alpha Opening", 1)]


def test_a_name_without_a_colon_is_its_own_family_and_missing_names_are_unknown():
    games = [synthetic_game(0, "white", ITALIAN, name="Beta Gambit"), synthetic_game(1, "white", ITALIAN, name="")]
    records = game_records(games, [row for game in games for row in move_rows(game)])
    assert [(r["family"], r["variation"]) for r in records] == [("Beta Gambit", "Beta Gambit"), ("unknown", "unknown")]


def test_the_line_keeps_the_first_eight_plies_in_san():
    game = synthetic_game(0, "white", ITALIAN)
    record = game_records([game], move_rows(game))[0]
    assert record["sans"] == ITALIAN[:LINE_PLIES]
    assert len(record["ucis"]) == LINE_PLIES


# --- windows -------------------------------------------------------------------------------------

def test_last_n_takes_the_most_recent_games_of_both_colours():
    games = [synthetic_game(n, "white" if n % 2 == 0 else "black", ITALIAN) for n in range(6)]
    windows = build(games, sizes=(2, 4, 10))["windows"]
    assert list(windows) == ["last_2", "last_4", "last_10", "all"]
    assert {label: window["games"] for label, window in windows.items()} == {
        "last_2": 2, "last_4": 4, "last_10": 6, "all": 6
    }
    assert (windows["last_4"]["from"], windows["last_4"]["to"]) == ("2026-11-03", "2026-11-06")
    assert (windows["last_2"]["sides"]["white"]["games"], windows["last_2"]["sides"]["black"]["games"]) == (1, 1)
    assert windows["all"]["size"] is None
    assert windows["last_2"]["size"] == 2


def test_a_side_without_games_in_a_window_is_empty():
    games = [synthetic_game(0, "black", ITALIAN), synthetic_game(1, "white", ITALIAN)]
    window = build(games, sizes=(1,))["windows"]["last_1"]
    assert window["sides"]["black"] is None
    assert window["sides"]["white"]["games"] == 1


# --- score ---------------------------------------------------------------------------------------

def test_draws_count_half_and_the_interval_brackets_the_score():
    outcomes = ["win", "win", "win", "draw", "loss", "loss"]
    games = [synthetic_game(n, "white", ITALIAN, outcome=outcome) for n, outcome in enumerate(outcomes)]
    white = build(games)["windows"]["all"]["sides"]["white"]
    assert (white["wins"], white["draws"], white["losses"]) == (3, 1, 2)
    assert white["score_pct"] == 58.3
    low, high = white["score_pct_ci"]
    assert low < white["score_pct"] < high
    assert 0.0 <= low and high <= 100.0


def test_all_wins_give_a_point_interval():
    games = [synthetic_game(n, "black", ITALIAN) for n in range(MIN_GAMES)]
    black = build(games)["windows"]["all"]["sides"]["black"]
    assert black["score_pct"] == 100.0
    assert black["score_pct_ci"] == [100.0, 100.0]


def test_the_rating_difference_is_opponent_minus_you():
    games = [
        synthetic_game(0, "white", ITALIAN, user_elo=1000, opponent_elo=1100),
        synthetic_game(1, "black", ITALIAN, user_elo=1000, opponent_elo=900),
    ]
    sides = build(games)["windows"]["all"]["sides"]
    assert sides["white"]["rating_diff"] == 100.0
    assert sides["black"]["rating_diff"] == -100.0


# --- opening-phase cost --------------------------------------------------------------------------

def test_only_opening_phase_drops_count_and_mistakes_need_mistake_or_blunder():
    first = synthetic_game(0, "white", SHUFFLE, drops={3: ("inaccuracy", 7.0), 9: ("mistake", 14.0),
                                                      13: ("blunder", 20.0), 23: ("good", 3.0), 25: ("blunder", 30.0)})
    second = synthetic_game(1, "white", SHUFFLE, drops={23: ("blunder", 25.0)})
    records = game_records([first, second], move_rows(first) + move_rows(second))
    assert [record["cost"] for record in records] == [44.0, 25.0]
    assert [record["first_mistake_move"] for record in records] == [5, 12]
    assert [record["win_after_opening"] for record in records] == [52.0, 30.0]
    white = build([first, second])["windows"]["all"]["sides"]["white"]
    assert white["opening_cost_per_game"] == 34.5
    assert white["mistake_games"] == 2
    assert white["first_mistake_move_median"] == 8.5
    assert white["win_after_opening"] == 41.0
    assert white["worse_after_opening_pct"] == 50.0


def test_a_game_without_opening_mistakes_has_no_first_mistake():
    game = synthetic_game(0, "black", SHUFFLE, drops={4: ("inaccuracy", 8.0)})
    black = build([game])["windows"]["all"]["sides"]["black"]
    assert (black["mistake_games"], black["first_mistake_move_median"]) == (0, None)
    assert black["opening_cost_per_game"] == 8.0


# --- leaks ---------------------------------------------------------------------------------------

def leak_games():
    # g0 and g1 reach the same position by two move orders and both go wrong there with Bg5.
    return [
        synthetic_game(0, "white", ["d4", "d5", "Nf3", "Nf6", "Bg5"], drops={5: ("mistake", 15.0)}, best={5: "c4"}),
        synthetic_game(1, "white", ["Nf3", "d5", "d4", "Nf6", "Bg5"], drops={5: ("mistake", 13.0)}, best={5: "c4"}),
        synthetic_game(2, "white", ["d4", "d5", "Nf3", "Nf6", "c4"]),
        synthetic_game(3, "white", ["e4", "e5", "Nf3", "Nc6", "Bb5"], drops={5: ("blunder", 25.0)}, best={5: "Bc4"}),
    ]


def test_the_same_position_by_two_move_orders_with_mistakes_in_two_games_is_a_repeated_leak():
    leaks = build(leak_games())["windows"]["all"]["leaks"]
    assert (leaks["opening_mistakes"], leaks["positions"], leaks["repeated_positions"]) == (3, 2, 1)
    leak = leaks["repeated"][0]
    assert leak["mistake_games"] == REPEAT_MIN_GAMES
    assert (leak["reached_games"], leak["mistake_rate_pct"]) == (3, 66.7)
    assert (leak["total_cost"], leak["played"], leak["best"]) == (28.0, {"Bg5": 2}, "c4")
    assert (leak["side"], leak["move_number"], leak["move_orders"]) == ("white", 3, 2)
    assert leak["line"] == "1. Nf3 d5 2. d4 Nf6"
    assert leak["dates"] == ["2026-11-01", "2026-11-02"]
    assert leak["position"] == chess.Board(leak["fen"]).epd()


def test_the_costliest_single_mistakes_are_ranked_by_loss_and_marked_when_repeated():
    costliest = build(leak_games())["windows"]["all"]["leaks"]["costliest"]
    assert [(entry["game_id"], entry["played"], entry["repeated"]) for entry in costliest] == [
        ("g3", "Bb5", False), ("g0", "Bg5", True), ("g1", "Bg5", True)
    ]
    assert costliest[0]["line"] == "1. e4 e5 2. Nf3 Nc6"
    assert costliest[0]["best"] == "Bc4"


def test_leaks_only_use_games_inside_the_window():
    window = build(leak_games(), sizes=(2,))["windows"]["last_2"]
    assert window["leaks"]["repeated"] == []
    assert [entry["game_id"] for entry in window["leaks"]["costliest"]] == ["g3"]


def test_the_markdown_lists_the_leak_with_its_line_and_best_move():
    text = "\n".join(openings_section(build(leak_games(), sizes=(2,))))
    assert "## Openings (last 2 / all)" in text
    assert "after `1. Nf3 d5 2. d4 Nf6` (2 move orders, latest shown): you played 3. Bg5 ×2; best 3. c4." in text
    assert "you played 3. Bb5 (blunder, 55.0 → 30.0 win%); best 3. Bc4." in text
    assert "Names come from `session.resolve_opening`." in text


# --- tree ----------------------------------------------------------------------------------------

def test_branches_need_three_games_and_carry_score_and_average_cost():
    games = [
        synthetic_game(0, "white", ["e4", "e5", "Nf3", "Nc6"], outcome="win", drops={3: ("mistake", 12.0)}),
        synthetic_game(1, "white", ["e4", "e5", "Nf3", "Nc6"], outcome="loss"),
        synthetic_game(2, "white", ["e4", "e5", "Nf3", "Nc6"], outcome="draw"),
        synthetic_game(3, "white", ["e4", "c5", "Nf3", "d6"], outcome="win"),
    ]
    tree = build(games)["windows"]["all"]["tree"]["white"]
    assert [(node["move"], node["games"]) for node in tree] == [("e4", 4)]
    assert [(node["move"], node["games"]) for node in tree[0]["children"]] == [("e5", TREE_MIN_GAMES)]
    reply = tree[0]["children"][0]
    assert (reply["line"], reply["plies"], reply["score_pct"], reply["opening_cost_per_game"]) == ("1. e4 e5", 2, 50.0, 4.0)
    assert tree[0]["score_pct"] == 62.5


def test_tree_nodes_carry_the_group_stats_the_latest_game_and_the_book_name():
    # Five Italian games and three Sicilian ones share 1. e4; the lone 1. d4 game is pruned at the root.
    outcomes = ["win", "loss", "draw", "win", "win"]
    games = [synthetic_game(n, "white", ITALIAN, outcome=outcome) for n, outcome in enumerate(outcomes)]
    games += [synthetic_game(5 + n, "white", ["e4", "c5", "Nf3", "d6"], outcome="loss") for n in range(TREE_MIN_GAMES)]
    games.append(synthetic_game(9, "white", ["d4", "d5", "c4", "e6"]))
    records = game_records(games, [row for game in games for row in move_rows(game)])
    tree = branches(records)
    assert [node["label"] for node in tree] == ["1. e4"]
    first = tree[0]
    through = [record for record in records if record["ucis"][0] == "e2e4"]
    expected = group_stats(through)
    assert {key: first[key] for key in expected} == expected
    assert (first["name"], first["game_id"], first["games"]) == ("King's Pawn Game", "g7", 8)
    reply, sicilian = first["children"]
    assert (reply["label"], reply["games"], reply["game_id"]) == ("1...e5", 5, "g4")
    assert (reply["wins"], reply["draws"], reply["losses"]) == (3, 1, 1)
    low, high = reply["score_pct_ci"]
    assert low <= reply["score_pct"] <= high
    assert not reply["not_enough_data"]
    # Three games keep a branch in the tree, but fewer than MIN_GAMES say so in the shared text.
    assert (sicilian["label"], sicilian["name"], sicilian["games"]) == ("1...c5", "Sicilian Defense", TREE_MIN_GAMES)
    assert sicilian["not_enough_data"] and branch_summary(sicilian).endswith(" · not enough data")
    node = reply
    while node["children"]:
        node = node["children"][0]
    assert (node["label"], node["name"], node["plies"]) == ("4...Nf6", "Italian Game: Classical Variation", LINE_PLIES)


@pytest.mark.parametrize("side", ["white", "black"])
def test_each_tree_node_has_its_position_last_move_and_game_count(side):
    main = ITALIAN[:8]
    other = main[:6] + ["d3", "d6"]
    lines = [main] * (TREE_MIN_GAMES + 1) + [other] * TREE_MIN_GAMES
    games = [synthetic_game(n, side, line) for n, line in enumerate(lines)]
    tree = build(games)["windows"]["all"]["tree"][side]

    for line in (main, other):
        board = chess.Board()
        nodes = tree
        for ply, san in enumerate(line, start=1):
            node = next(node for node in nodes if node["move"] == san)
            move = board.push_san(san)
            assert (node["fen"], node["uci"]) == (board.fen(), move.uci())
            assert node["ucis"] == [played.uci() for played in board.move_stack]
            assert type(node["games"]) is int
            assert node["games"] == sum(played[:ply] == line[:ply] for played in lines)
            nodes = node["children"]


def test_the_tree_stops_after_eight_plies():
    games = [synthetic_game(n, "black", ITALIAN) for n in range(TREE_MIN_GAMES)]
    node = build(games)["windows"]["all"]["tree"]["black"][0]
    while node["children"]:
        node = node["children"][0]
    assert node["plies"] == LINE_PLIES
    assert node["line"] == "1. e4 e5 2. Nf3 Nc6 3. Bc4 Bc5 4. c3 Nf6"


def test_the_weakest_branches_skip_short_thin_and_same_path_nodes():
    def node(line, plies, games, cost, children=()):
        return {"move": line.split()[-1], "line": line, "plies": plies, "games": games, "score_pct": 50.0,
                "opening_cost_per_game": cost, "children": list(children)}

    tree = [
        node("1. e4", 1, 10, 90.0, [
            node("1. e4 e5", 2, 6, 70.0, [node("1. e4 e5 2. Nf3", 3, 5, 80.0)]),
            node("1. e4 c5", 2, MIN_GAMES - 1, 99.0),
            node("1. e4 d5", 2, 5, 60.0),
        ])
    ]
    assert [entry["line"] for entry in weakest(tree)] == ["1. e4 e5 2. Nf3", "1. e4 d5"]
    assert "children" not in weakest(tree)[0]


# --- opening loss by mistake type ----------------------------------------------------------------

def test_the_tag_split_counts_opening_moves_only_and_merges_the_residual_tags():
    rows = [
        {"game_id": "g1", "phase": "opening", "tag": "hung_piece", "loss": 20.0},
        {"game_id": "g1", "phase": "opening", "tag": "opening_inaccuracy", "loss": 6.0},
        {"game_id": "g2", "phase": "opening", "tag": "positional", "loss": 4.0},
        {"game_id": "g2", "phase": "opening", "tag": "below_threshold", "loss": 2.0},
        {"game_id": "g2", "phase": "middlegame", "tag": "hung_piece", "loss": 50.0},
        {"game_id": "g3", "phase": "endgame", "tag": "endgame_technique", "loss": 30.0},
    ]
    levels = {level["level"]: level for level in tag_levels(rows)}
    assert set(levels) == {"hung_piece", NO_TACTIC, "below_threshold"}
    assert (levels["hung_piece"]["n_moves"], levels["hung_piece"]["total_loss"]) == (1, 20.0)
    assert (levels[NO_TACTIC]["n_moves"], levels[NO_TACTIC]["total_loss"]) == (2, 10.0)
    # The share is of the opening's own loss (32.0), and the per-game cost counts the two games with opening moves.
    assert (levels["hung_piece"]["share_pct"], levels["hung_piece"]["loss_per_game"]) == (62.5, 10.0)
    assert sum(level["share_pct"] for level in levels.values()) == pytest.approx(100.0, abs=0.2)
    assert tag_levels([row for row in rows if row["phase"] != "opening"]) == []


# --- minimum games -------------------------------------------------------------------------------

def test_families_and_variations_below_min_games_are_marked():
    games = [synthetic_game(n, "white", ITALIAN, name="Alpha Opening: One") for n in range(MIN_GAMES)]
    games += [synthetic_game(MIN_GAMES + n, "white", ITALIAN, name="Beta Opening: Two") for n in range(MIN_GAMES - 1)]
    white = build(games)["windows"]["all"]["sides"]["white"]
    families = by_name(white["families"], "family")
    variations = by_name(white["variations"], "variation")
    assert not families["Alpha Opening"]["not_enough_data"]
    assert families["Beta Opening"]["not_enough_data"]
    assert not variations["Alpha Opening: One"]["not_enough_data"]
    assert variations["Beta Opening: Two"]["not_enough_data"]
    assert [group["family"] for group in white["families"]] == ["Alpha Opening", "Beta Opening"]
