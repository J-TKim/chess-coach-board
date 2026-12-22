"""Cost table and planner inputs (server.insights.stats) on synthetic per-move rows, plus the dataset
helpers they lean on: time buckets, ISO weeks, the opponent's line and opening families."""
from __future__ import annotations

import datetime
import random

import pytest

from server.insights import critical, openings, sessions, stats
from server.insights.dataset import iso_week, opening_family, opponent_line, time_bucket, week_bounds
from server.insights.stats import (
    BOOTSTRAP_SAMPLES,
    BOOTSTRAP_SEED,
    MIN_GAMES,
    MIN_MOVES,
    _resample,
    bootstrap,
    cost_table,
    interval,
    level_stats,
    planner_inputs,
    resample,
    weighted,
    window,
)
from server.insights.tagger import BELOW_THRESHOLD, PRIMARY_TAGS, SIMPLE_CAPTURE, SUB_TYPES

AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"


def _row(game, loss, tag="positional", seconds=3.0, miss=False, sub=None):
    return {
        "game_id": game,
        "loss": loss,
        "tag": tag,
        "sub": sub,
        "thrown_win": False,
        "time_bucket": time_bucket(seconds),
        "phase": "middlegame",
        "opening": "other",
        "color": "white",
        "flagged": tag != "below_threshold",
        "seconds_spent": seconds,
        "miss": miss,
    }


def _uncached_draws(n_games, samples, seed):
    rng = random.Random(seed)
    draws = []
    for _ in range(samples):
        counts = [0] * n_games
        for _ in range(n_games):
            counts[rng.randrange(n_games)] += 1
        draws.append(counts)
    return draws


def _counts(draws):
    return [list(row) for row in draws]


# The bootstrap sums as they were first written: the new ones must give the same floats, bit by bit.
def _old_weighted(weights, values):
    return sum(w * v for w, v in zip(weights, values))


def _old_level_samples(loss_by_game, moves_by_game, n_games, draws, boot_totals):
    games = list(loss_by_game)
    shares, per_game, per_move = [], [], []
    for weights, boot_total in zip(draws, boot_totals):
        boot_loss = sum(weights[g] * loss_by_game[g] for g in games)
        boot_moves = sum(weights[g] * moves_by_game[g] for g in games)
        per_game.append(boot_loss / n_games)
        if boot_total > 0:
            shares.append(100.0 * boot_loss / boot_total)
        if boot_moves:
            per_move.append(boot_loss / boot_moves)
    return shares, per_game, per_move


# Made-up losses per game. The last set adds up to 2 ** 53 in this order, but to 2 ** 53 + 2 from the other end or with
# an exact sum (math.fsum, math.sumprod), so it shows any other way of adding.
GAME_LOSSES = [
    pytest.param([61.80339887498949], id="one-game"),
    pytest.param([12.345678901234567, 0.1234567890123, 88.76543210987654, 33.333333333333336], id="many-decimals"),
    pytest.param([2.0**53, 1.0, 2.0**-53, 2.0**-53], id="order-matters"),
]


# --- cost table ----------------------------------------------------------------------------------

def test_resampling_is_seeded_and_keeps_the_game_count():
    assert resample(6, samples=20, seed=7) == resample(6, samples=20, seed=7)
    assert all(sum(draw) == 6 for draw in resample(6, samples=20, seed=7))


@pytest.mark.parametrize(("n_games", "samples", "seed"), [(1, 5, 0), (6, 10000, BOOTSTRAP_SEED), (37, 40, 7)])
def test_resample_matches_uncached_draws(n_games, samples, seed):
    draws = resample(n_games=n_games, samples=samples, seed=seed)
    assert _counts(draws) == _uncached_draws(n_games, samples, seed)
    assert all(type(count) is int for row in draws for count in row)


@pytest.mark.parametrize("samples", [1, 25])
@pytest.mark.parametrize("seed", [7, BOOTSTRAP_SEED])
@pytest.mark.parametrize("n_games", [0, 1, 2, 3, 7, 8, 100, 490])
def test_resample_draws_what_randrange_draws(n_games, seed, samples):
    draws = resample(n_games, samples, seed)
    expected = _uncached_draws(n_games, samples, seed)
    assert [len(row) for row in draws] == [n_games] * samples
    assert [[row[g] for g in range(n_games)] for row in draws] == expected
    assert [[count for count, _ in zip(row, range(n_games))] for row in draws] == expected


@pytest.mark.parametrize("n_games", [255, 256, 490])
def test_a_row_can_count_every_draw_on_one_game(n_games, monkeypatch):
    class FirstGame(random.Random):
        def getrandbits(self, k):
            return 0

    monkeypatch.setattr(stats.random, "Random", FirstGame)
    # Not through the cache, which would keep these draws for the other tests.
    row, = _resample.__wrapped__(n_games, 1, BOOTSTRAP_SEED)
    assert list(row) == [n_games] + [0] * (n_games - 1)


def test_resample_shares_one_entry_for_default_arguments():
    _resample.cache_clear()
    draws = resample(6)
    assert resample(6, BOOTSTRAP_SAMPLES) is draws
    assert resample(6, samples=BOOTSTRAP_SAMPLES, seed=BOOTSTRAP_SEED) is draws
    assert _resample(6, BOOTSTRAP_SAMPLES, BOOTSTRAP_SEED) is draws


@pytest.mark.parametrize(("samples", "seed"), [(20, 8), (21, 7)])
def test_resample_distinguishes_samples_and_seed(samples, seed):
    draws = resample(6, 20, 7)
    other = resample(6, samples, seed)
    assert draws != other
    assert _counts(draws) == _uncached_draws(6, 20, 7)
    assert _counts(other) == _uncached_draws(6, samples, seed)
    assert resample(6, samples=samples, seed=seed) is other


def test_resample_keeps_at_most_64_matrices():
    _resample.cache_clear()
    for n_games in range(1, 66):
        resample(n_games, samples=2)
    assert _resample.cache_info().currsize == 64


def test_board_callers_leave_cached_draws_unchanged():
    _resample.cache_clear()
    records = [
        {"cost": cost, "moves": 10, "score": score, "expected": 0.5, "rating_diff": 0,
         "result": result, "win_after_opening": 50.0, "first_mistake_move": None}
        for cost, score, result in [(2.0, 1.0, "win"), (12.0, 0.0, "loss"), (5.0, 0.5, "draw")]
    ]
    sessions.level_stats("all", records)
    critical.fast_vs_slow([_row("g0", 2.0), _row("g1", 12.0, seconds=20.0, miss=True)])
    bootstrap([2.0, 12.0])
    openings.group_stats(records)

    assert _resample.cache_info().currsize == 2
    for n_games in (2, 3):
        assert _counts(resample(n_games)) == _uncached_draws(n_games, BOOTSTRAP_SAMPLES, BOOTSTRAP_SEED)
    assert _resample.cache_info().misses == 2


@pytest.mark.parametrize("values", GAME_LOSSES)
def test_weighted_sums_keep_every_bit(values):
    draws = resample(len(values), 300, 7)
    assert [weighted(weights, values) for weights in draws] == [_old_weighted(weights, values) for weights in draws]
    moves = [round(value) % 50 for value in values]
    sums = [weighted(weights, moves) for weights in draws]
    assert sums == [_old_weighted(weights, moves) for weights in draws] and all(type(total) is int for total in sums)


@pytest.mark.parametrize("game_loss", GAME_LOSSES)
def test_bootstrap_totals_keep_every_bit(game_loss):
    draws, totals = bootstrap(game_loss)
    assert draws is resample(len(game_loss))
    assert totals == [_old_weighted(weights, game_loss) for weights in draws]


@pytest.mark.parametrize("losses", GAME_LOSSES)
def test_level_samples_keep_every_bit(losses, monkeypatch):
    # Twelve games: the level has the last ones, listed from the latest to the earliest, and is missing in some draws.
    monkeypatch.setattr(stats, "interval", lambda values, digits=1: values)
    loss_by_game = {11 - i: loss for i, loss in enumerate(losses)}
    moves_by_game = {g: 3 * g + 1 for g in sorted(loss_by_game)}
    draws, boot_totals = bootstrap([loss_by_game.get(g, 0.7 * g) for g in range(12)])
    level = level_stats("x", loss_by_game, moves_by_game, 12, sum(losses), draws, boot_totals)
    found = level["share_pct_ci"], level["loss_per_game_ci"], level["loss_per_move_ci"]
    assert found == _old_level_samples(loss_by_game, moves_by_game, 12, draws, boot_totals)
    assert 0 < len(level["loss_per_move_ci"]) < len(draws)


def test_interval_brackets_the_middle_95_percent():
    assert interval([float(v) for v in range(1, 101)]) == [3.5, 97.5]


def test_small_levels_are_marked_and_not_ranked():
    rows = []
    for g in range(MIN_GAMES):
        rows += [_row(f"g{g}", 1.0, tag="below_threshold") for _ in range(MIN_MOVES // MIN_GAMES + 1)]
    rows += [_row(f"g{g}", 20.0, tag="allowed_mate") for g in range(MIN_GAMES - 1)]
    table = {level["level"]: level for level in cost_table(rows)["tag"]}
    assert not table["below_threshold"]["not_enough_data"]
    assert table["below_threshold"]["rank"] == 1
    assert table["allowed_mate"]["not_enough_data"]
    assert table["allowed_mate"]["rank"] is None
    assert sum(level["share_pct"] for level in table.values()) == pytest.approx(100.0, abs=0.5)


def test_point_estimates_sit_inside_their_intervals():
    rows = [
        _row(f"g{g}", float(g + m), tag="hung_piece" if m % 3 == 0 else "positional")
        for g in range(8)
        for m in range(6)
    ]
    for level in cost_table(rows)["tag"]:
        low, high = level["loss_per_game_ci"]
        assert low <= level["loss_per_game"]
        assert high >= level["loss_per_game"]


def test_sub_type_levels_skip_untyped_moves_and_share_the_window_total():
    rows = [_row(f"g{g}", 10.0, tag="missed_tactic", sub=SIMPLE_CAPTURE) for g in range(6)]
    rows += [_row(f"g{g}", 30.0, tag="missed_tactic", sub="fork") for g in range(6)]
    rows += [_row(f"g{g}", 60.0, tag="hung_piece") for g in range(6)]
    table = cost_table(rows)
    subs = {level["level"]: level["share_pct"] for level in table["sub"]}
    assert subs == {f"missed_tactic:{SIMPLE_CAPTURE}": 10.0, "missed_tactic:fork": 30.0}
    kinds = {level["level"]: level["share_pct"] for level in table["tactic_kind"]}
    assert kinds == {SIMPLE_CAPTURE: 10.0, "real_tactic": 30.0}


# --- dataset helpers -----------------------------------------------------------------------------

def test_time_buckets():
    assert [time_bucket(s) for s in (0.0, 4.9, 5.0, 9.9, 10.0, 29.9, 30.0, None)] == [
        "<5s",
        "<5s",
        "5-10s",
        "5-10s",
        "10-30s",
        "10-30s",
        "30s+",
        "unknown",
    ]


def test_iso_weeks_run_monday_to_sunday():
    assert iso_week(datetime.date(2026, 11, 29)) == "2026-W48"
    assert iso_week(datetime.date(2026, 11, 30)) == "2026-W49"
    assert week_bounds("2026-W49") == ("2026-11-30", "2026-12-06")


# --- windows and the planner block ---------------------------------------------------------------

def test_a_window_counts_its_games_moves_and_loss_and_ranks_every_factor():
    rows = [_row(f"g{g}", 2.0, tag="hung_piece") for g in range(MIN_GAMES) for _ in range(MIN_MOVES // MIN_GAMES)]
    rows += [_row("g0", 4.0, tag="below_threshold")]
    found = window("all", rows, "2026-11-01", "2026-11-30")
    assert {key: found[key] for key in ("label", "from", "to", "games", "moves", "flagged", "total_loss")} == {
        "label": "all", "from": "2026-11-01", "to": "2026-11-30", "games": MIN_GAMES, "moves": MIN_MOVES + 1,
        "flagged": MIN_MOVES, "total_loss": 64.0,
    }
    assert found["loss_per_game"] == round(64.0 / MIN_GAMES, 2)
    assert found["factors"]["tag"][0]["level"] == "hung_piece" and found["factors"]["tag"][0]["rank"] == 1
    empty = window("last_14_days", [], "2026-11-17", "2026-11-30")
    assert (empty["games"], empty["loss_per_game"], empty["factors"]) == (0, None, {})


def test_the_planner_block_lists_every_tag_and_sub_type_with_rankable_flags():
    rows = [_row(f"g{g}", 2.0, tag="hung_piece") for g in range(MIN_GAMES) for _ in range(MIN_MOVES // MIN_GAMES)]
    rows += [_row("g0", 40.0, tag="missed_tactic", sub="pin")]
    block = planner_inputs({
        "all": window("all", rows, "2026-11-01", "2026-11-30"),
        "last_14_days": window("last_14_days", [], "2026-11-17", "2026-11-30"),
    })
    entries = {(e["tag"], e["sub"]): e for e in block["all"]["entries"]}
    expected = {(tag, None) for tag in PRIMARY_TAGS + (BELOW_THRESHOLD,)}
    expected |= {(tag, sub) for tag, subs in SUB_TYPES.items() for sub in subs}
    assert set(entries) == expected
    assert entries[("hung_piece", None)]["rankable"]
    assert entries[("hung_piece", None)]["moves"] == MIN_MOVES
    assert not entries[("missed_tactic", "pin")]["rankable"]
    assert entries[("missed_tactic", "pin")]["games"] == 1
    assert entries[("allowed_fork", None)] == {
        "tag": "allowed_fork", "sub": None, "share_pct": 0.0, "share_pct_ci": None, "moves": 0, "games": 0,
        "rankable": False,
    }
    assert round(sum(e["share_pct"] for e in block["all"]["entries"] if e["sub"] is None)) == 100
    assert len(block["last_14_days"]["entries"]) == len(expected)


def test_opponent_line_is_parsed_from_the_cached_comment():
    comment = "Win chance 50.0% → 40.0%. Better was d5. Played line: e5 Nf3 Nc6."
    assert opponent_line(comment, AFTER_E4, "e7e5") == ["e7e5", "g1f3", "b8c6"]


def test_opponent_line_falls_back_to_the_timeline_best_move():
    assert opponent_line("Played line: c5 Nf3.", AFTER_E4, "e7e5") == ["e7e5"]
    assert opponent_line("no line here", AFTER_E4, "e7e5") == ["e7e5"]
    assert opponent_line("Played line: e5 Ke7 Nf3.", AFTER_E4, "e7e5") == ["e7e5"]


def test_opening_family_is_the_name_before_the_colon():
    assert opening_family("Italian Game: Two Knights Defense, Knight Attack") == "Italian Game"
    assert opening_family("") == "unknown"
