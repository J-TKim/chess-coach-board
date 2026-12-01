import random
from collections import defaultdict

from server.insights.tagger import SIMPLE_CAPTURE

BOOTSTRAP_SAMPLES = 2000
BOOTSTRAP_SEED = 20261201
CI_LOW = 2.5
CI_HIGH = 97.5
MIN_GAMES = 5
MIN_MOVES = 30
FACTORS = ("tag", "sub", "tactic_kind", "thrown_win", "time_bucket", "phase", "opening", "color")
REAL_TACTIC = "real_tactic"


def resample(n_games, samples=BOOTSTRAP_SAMPLES, seed=BOOTSTRAP_SEED):
    rng = random.Random(seed)
    draws = []
    for _ in range(samples):
        counts = [0] * n_games
        for _ in range(n_games):
            counts[rng.randrange(n_games)] += 1
        draws.append(counts)
    return draws


def percentile(values, q):
    ordered = sorted(values)
    position = (len(ordered) - 1) * q / 100.0
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def interval(values, digits=1):
    if not values:
        return None
    return [round(percentile(values, CI_LOW), digits), round(percentile(values, CI_HIGH), digits)]


def level_of(row, factor):
    if factor == "sub":
        return f"{row['tag']}:{row['sub']}" if row["sub"] else None
    if factor == "tactic_kind":
        if row["tag"] != "missed_tactic":
            return None
        return SIMPLE_CAPTURE if row["sub"] == SIMPLE_CAPTURE else REAL_TACTIC
    value = row[factor]
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def game_positions(rows):
    game_ids = sorted({row["game_id"] for row in rows})
    return game_ids, {game_id: i for i, game_id in enumerate(game_ids)}


def level_stats(level, loss_by_game, moves_by_game, n_games, total, draws, boot_totals):
    games = list(loss_by_game)
    level_total = sum(loss_by_game.values())
    level_moves = sum(moves_by_game.values())
    shares, per_game, per_move = [], [], []
    for weights, boot_total in zip(draws, boot_totals):
        boot_loss = sum(weights[g] * loss_by_game[g] for g in games)
        boot_moves = sum(weights[g] * moves_by_game[g] for g in games)
        per_game.append(boot_loss / n_games)
        if boot_total > 0:
            shares.append(100.0 * boot_loss / boot_total)
        if boot_moves:
            per_move.append(boot_loss / boot_moves)
    return {
        "level": level,
        "n_moves": level_moves,
        "n_games": len(games),
        "total_loss": round(level_total, 1),
        "share_pct": round(100.0 * level_total / total, 1) if total else None,
        "share_pct_ci": interval(shares),
        "loss_per_game": round(level_total / n_games, 2),
        "loss_per_game_ci": interval(per_game, 2),
        "loss_per_move": round(level_total / level_moves, 2),
        "loss_per_move_ci": interval(per_move, 2),
        "not_enough_data": len(games) < MIN_GAMES or level_moves < MIN_MOVES,
        "rank": None,
    }


def bootstrap(game_loss):
    draws = resample(len(game_loss))
    return draws, [sum(w * x for w, x in zip(weights, game_loss)) for weights in draws]


def ranked_levels(levels):
    ranked = sorted((lv for lv in levels if not lv["not_enough_data"]), key=lambda lv: -lv["total_loss"])
    for rank, level in enumerate(ranked, start=1):
        level["rank"] = rank
    return sorted(levels, key=lambda lv: (lv["rank"] is None, lv["rank"] or 0, -lv["total_loss"]))


def factor_table(rows, factor, positions, n_games, total, draws, boot_totals):
    loss = defaultdict(lambda: defaultdict(float))
    moves = defaultdict(lambda: defaultdict(int))
    for row in rows:
        level = level_of(row, factor)
        if level is None:
            continue
        g = positions[row["game_id"]]
        loss[level][g] += row["loss"]
        moves[level][g] += 1
    return ranked_levels([level_stats(level, loss[level], moves[level], n_games, total, draws, boot_totals) for level in loss])


def cost_table(rows, factors=FACTORS):
    game_ids, positions = game_positions(rows)
    if not game_ids:
        return {}
    game_loss = [0.0] * len(game_ids)
    for row in rows:
        game_loss[positions[row["game_id"]]] += row["loss"]
    draws, boot_totals = bootstrap(game_loss)
    total = sum(game_loss)
    return {
        factor: factor_table(rows, factor, positions, len(game_ids), total, draws, boot_totals)
        for factor in factors
    }
