"""The shared ranking formatter (server/insights/report.py): every ranking states its n, its window
and its 95% CI, or "not enough data". The API returns this text and the board, MCP and Snowie's
prompts quote it as is, so there is no second formatter in JavaScript."""
from __future__ import annotations

from server.insights import report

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
