"""The shared ranking formatter (server/insights/report.py): every ranking states its n, its window
and its 95% CI, or "not enough data". The API returns this text and the board, MCP and Coach's
prompts quote it as is, so there is no second formatter in JavaScript."""
from __future__ import annotations

from server.insights import report
from server.insights.dataset import NO_TACTIC
from server.insights.filters import DEFAULTS
from server.insights.stats import FACTORS, REAL_TACTIC
from server.insights.tagger import BELOW_THRESHOLD, PRIMARY_TAGS, SIMPLE_CAPTURE, SUB_TYPES

LEVEL = {
    "level": "hung_piece", "loss_per_game": 3.1, "loss_per_game_ci": [1.2, 5.0], "share_pct": 12.5,
    "share_pct_ci": [6.0, 19.4], "n_moves": 34, "n_games": 21, "rank": 2, "not_enough_data": False,
}


def _window(**over):
    return {"size": 60, "days": None, "games": 60, "from": "2026-11-12", "to": "2026-11-30", **over}


def test_a_level_line_carries_cost_ci_share_and_n():
    assert report.level_line(LEVEL) == (
        "**hung_piece**: 3.1 win%/game (95% CI 1.2 to 5.0), 12.5% of all loss (6.0 to 19.4); 34 moves in 21 games"
    )
    assert report.level_line({**LEVEL, "loss_per_game_ci": None}).startswith("**hung_piece**: 3.1 win%/game (95% CI n/a)")


def test_a_level_line_can_name_another_base_for_its_share():
    # The Openings tab splits the opening's own loss, so its shares are of that, not of all loss.
    assert report.level_line(LEVEL, share_of="opening loss") == (
        "**hung_piece**: 3.1 win%/game (95% CI 1.2 to 5.0), 12.5% of opening loss (6.0 to 19.4); 34 moves in 21 games"
    )


NODE = {
    "line": "1. e4 e5 2. Nf3", "games": 6, "wins": 3, "draws": 1, "losses": 2, "score_pct": 58.3,
    "score_pct_ci": [25.0, 91.7], "opening_cost_per_game": 4.2, "opening_cost_per_game_ci": [1.5, 7.8],
    "not_enough_data": False,
}


def test_a_tree_node_shows_its_record_score_and_cost_with_intervals():
    assert report.branch_summary(NODE) == (
        "6 games (3-1-2), score 58.3% (95% CI 25.0 to 91.7), opening cost 4.2/game (1.5 to 7.8)"
    )
    assert report.branch_summary({**NODE, "games": 3, "not_enough_data": True}).endswith("(1.5 to 7.8) · not enough data")
    assert report.branch_text("white", NODE) == f"White `1. e4 e5 2. Nf3`: {report.branch_summary(NODE)}"


LEAK = {
    "side": "white", "move_number": 3, "line": "1. Nf3 d5 2. d4 Nf6", "move_orders": 2, "played": {"Bg5": 2},
    "best": "c4", "reached_games": 3, "mistake_games": 2, "mistake_rate_pct": 66.7, "total_cost": 28.0,
    "dates": ["2026-11-01", "2026-11-03"],
}


def test_a_repeated_leak_keeps_its_full_sentence_and_can_leave_the_best_move_out():
    # The markdown keeps the whole sentence; the Openings tab shows the best move only on "Show best".
    assert report.repeated_text(LEAK) == (
        "**White, move 3** after `1. Nf3 d5 2. d4 Nf6` (2 move orders, latest shown): you played 3. Bg5 ×2; "
        "best 3. c4. Reached in 3 games, went wrong in 2 (66.7%), 28.0 win% lost in total; 2026-11-01, 2026-11-03."
    )
    assert report.repeated_text(LEAK, with_best=False) == (
        "**White, move 3** after `1. Nf3 d5 2. d4 Nf6` (2 move orders, latest shown): you played 3. Bg5 ×2. "
        "Reached in 3 games, went wrong in 2 (66.7%), 28.0 win% lost in total; 2026-11-01, 2026-11-03."
    )
    assert report.leak_best_text(LEAK) == "best 3. c4"
    assert report.leak_best_text({**LEAK, "side": "black"}) == "best 3... c4"


def test_a_leak_game_and_the_scope_line_name_their_dates():
    mistake = {"date": "2026-11-02", "move_number": 3, "played": "Bg5", "classification": "mistake", "loss": 13.0}
    assert report.leak_game_text("white", mistake) == "2026-11-02: you played 3. Bg5 (mistake, 13.0 win% lost)"
    assert report.leak_game_text("black", mistake) == "2026-11-02: you played 3... Bg5 (mistake, 13.0 win% lost)"
    assert report.scope_line(_window(games=12)) == "12 games, 2026-11-12 … 2026-11-30"
    assert report.scope_line(_window(games=0, **{"from": None, "to": None})) == "0 games"


def test_scarce_levels_say_not_enough_data():
    assert report.scarce(True) == " · not enough data"
    assert report.scarce(False) == ""


def test_window_names_cover_game_counts_days_and_all_games():
    assert report.window_name(_window()) == "Last 60 games (2026-11-12 … 2026-11-30)"
    assert report.window_name(_window(size=None)) == "All games (2026-11-12 … 2026-11-30)"
    assert report.window_name(_window(size=None, days=30)) == "Last 30 days (2026-11-12 … 2026-11-30)"
    assert report.window_name(_window(size=None, days=1)) == "Last day (2026-11-12 … 2026-11-30)"
    assert report.window_name(_window(games=0)) == "Last 60 games"


def test_the_window_says_how_many_games_carry_engine_tags():
    assert report.tagged_window(_window(), 60) == "Last 60 games (2026-11-12 … 2026-11-30)"
    assert report.tagged_window(_window(), 57) == (
        "Last 60 games (2026-11-12 … 2026-11-30), 57 of 60 games with engine tags"
    )


def test_the_recurring_clause_names_rank_cost_window_and_ci():
    # The ranking covers the tactical tags only, so the clause says "tactical theme".
    assert report.recurring_clause(LEVEL, report.span(_window(), 60)) == (
        " — also a recurring theme, your 2nd costliest tactical theme: 3.1 win%/game over the last 60 games "
        "(95% CI 1.2 to 5.0)"
    )
    assert report.span(_window(), 57) == "57 of the last 60 games (those with engine tags)"
    assert report.span(_window(size=None, games=12), 12) == "all 12 games"


# --- the importance table and the report page -----------------------------------------------------

def _levels(count, scarce_from):
    # `count` tag levels, costliest first; levels from `scarce_from` on are below the n floors.
    return [
        {**LEVEL, "level": f"tag{i}", "loss_per_game": 9.0 - i, "rank": i + 1 if i < scarce_from else None,
         "not_enough_data": i >= scarce_from}
        for i in range(count)
    ]


def _cost_window(tags):
    factors = {name: [] for name in FACTORS}
    return {"games": 21, "moves": 600, "flagged": 80, "loss_per_game": 12.34, "factors": {**factors, "tag": tags}}


def test_the_top_costs_show_five_ranked_levels_and_name_the_unranked_ones():
    window = _cost_window(_levels(8, scarce_from=6))
    text = "\n".join(report.window_section("Top costs, all data", window))
    assert report.window_summary(window) == "21 games, 600 moves, 80 flagged; 12.34 win% lost per game in total."
    assert [line[:11] for line in text.splitlines() if line[:1].isdigit() and ". **" in line] == [
        "1. **tag0**", "2. **tag1**", "3. **tag2**", "4. **tag3**", "5. **tag4**"
    ]
    assert "**tag5**" not in text
    assert report.unranked_line(window["factors"]["tag"]) == (
        "Not ranked (too little data): tag6 (34 moves / 21 games, 12.5% of loss); tag7 (34 moves / 21 games, 12.5% of loss)."
    )
    assert report.unranked_line(_levels(3, scarce_from=3)) is None


def test_without_the_engine_step_the_page_says_how_to_add_it():
    assert report.time_section(None) == [
        "## Time use in critical positions", "", "Engine step skipped (add --engine to run it).", ""
    ]


def test_the_page_names_the_filter_its_n_and_local_time():
    meta = {
        "as_of": "2026-11-10", "filter": {**DEFAULTS, "color": "black", "last_games": 2},
        "cached_games": 7, "games": 2, "moves": 40, "flagged": 0, "date_range": ["2026-11-03", "2026-11-06"],
        "colors": {"white": 0, "black": 2},
    }
    assert report.title(meta["filter"]) == "Rapid importance table"
    assert report.title({**meta["filter"], "time_class": "all"}) == "Importance table, every time class"
    assert report.selection_lines(meta) == [
        "Filter: rapid only, as Black, then the last 2 games. 2 of the 7 cached games are selected; every section "
        "below uses only these.",
        "",
        "2 rapid games (2026-11-03 … 2026-11-06, local time; 0 as White, 2 as Black), 40 of your moves, 0 flagged. "
        "Cost = win% lost on your moves, max(0, before − after).",
        "",
    ]


def test_a_game_factor_line_names_the_level_in_words():
    level = {"level": "after_loss", "games": 6, "moves": 180, "cost_per_game": 14.2, "cost_per_game_ci": [9.1, 20.3],
             "score_pct": 41.7, "score_pct_ci": [16.7, 66.7], "vs_expected_pts": -8.3, "vs_expected_pts_ci": [-33.0, 16.1],
             "rating_diff": 12.5, "not_enough_data": False}
    assert report.game_level_line("after", level) == (
        "after a loss: 6 games, 180 moves; cost 14.2/game (95% CI 9.1 to 20.3); score 41.7% (16.7 to 66.7), "
        "vs Elo expectation -8.3 pts (-33.0 to 16.1); opponent − you +12.5 on average"
    )
    assert report.game_level_line("session_game", {**level, "level": "5+", "not_enough_data": True}).startswith("game 5+: ")
    assert report.game_level_line("session_game", {**level, "not_enough_data": True}).endswith(" · not enough data")


def test_a_cost_factor_names_its_tag_levels_in_words_and_keeps_the_others():
    # The Openings tab's loss by type showed "below_threshold"; tag levels reach the board in words.
    below = report.cost_level_name("tag", BELOW_THRESHOLD)
    assert below == "small slips below the inaccuracy threshold"
    assert report.level_line({**LEVEL, "level": below}).startswith("**small slips below the inaccuracy threshold**: 3.1 win%/game")
    assert report.cost_level_name("tag", "hung_piece") == "hanging pieces (leaving a piece en prise)"
    assert report.cost_level_name("sub", "missed_tactic:missed_capture_simple") == (
        "missing tactics (a forcing best move): missed capture simple"
    )
    assert report.cost_level_name("tactic_kind", REAL_TACTIC) == "real tactic"
    subs = [f"{tag}:{sub}" for tag, names in SUB_TYPES.items() for sub in names]
    named = {
        "tag": [*PRIMARY_TAGS, BELOW_THRESHOLD, NO_TACTIC],
        "sub": subs,
        "tactic_kind": [SIMPLE_CAPTURE, REAL_TACTIC],
    }
    assert set(FACTORS) - set(report.OTHER_FACTORS) == set(named)
    for factor, levels in named.items():
        for level in levels:
            assert "_" not in report.cost_level_name(factor, level), (factor, level)
    for factor, level in (("opening", "other"), ("time_bucket", "<5s"), ("thrown_win", "yes"), ("phase", "opening"), ("color", "white")):
        assert report.cost_level_name(factor, level) == level


def test_a_ranking_over_fewer_games_than_were_analysed_says_so():
    assert report.counted_line(12, 12) is None
    assert report.counted_line(11, 12) == (
        "Counted 11 of the 12 analysed games: the rest have no cached review or no clock, or are a second review "
        "of the same game."
    )
