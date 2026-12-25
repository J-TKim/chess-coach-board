import functools
import math
import operator
import random
from array import array
from collections import defaultdict

from server.insights.tagger import BELOW_THRESHOLD, PRIMARY_TAGS, SIMPLE_CAPTURE, SUB_TYPES

BOOTSTRAP_SAMPLES = 2000
BOOTSTRAP_SEED = 20261201
CI_LOW = 2.5
CI_HIGH = 97.5
MIN_GAMES = 5
MIN_MOVES = 30
FACTORS = ("tag", "sub", "tactic_kind", "thrown_win", "time_bucket", "phase", "opening", "color")
REAL_TACTIC = "real_tactic"


def resample(n_games, samples=BOOTSTRAP_SAMPLES, seed=BOOTSTRAP_SEED):
    return _resample(n_games, samples, seed)


@functools.lru_cache(maxsize=64)
def _resample(n_games, samples, seed):
    getrandbits = random.Random(seed).getrandbits
    bits = n_games.bit_length()
    draws = []
    for _ in range(samples):
        counts = [0] * n_games
        for _ in range(n_games):
            game = getrandbits(bits)
            while game >= n_games:
                game = getrandbits(bits)
            counts[game] += 1
        draws.append(bytes(counts) if n_games < 256 else array("H", counts))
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


def weighted(weights, values):
    return sum(map(operator.mul, values, weights))


def half_up(value):
    return math.floor(value + 0.5)


def mean_of(rows, key):
    return sum(r[key] for r in rows) / len(rows)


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
    pick = operator.itemgetter(*games) if len(games) > 1 else lambda weights: [weights[g] for g in games]
    losses, moves = pick(loss_by_game), pick(moves_by_game)
    level_total = sum(loss_by_game.values())
    level_moves = sum(moves_by_game.values())
    shares, per_game, per_move = [], [], []
    for weights, boot_total in zip(draws, boot_totals):
        picked = pick(weights)
        boot_loss = weighted(picked, losses)
        boot_moves = weighted(picked, moves)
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
    return draws, [weighted(weights, game_loss) for weights in draws]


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


def planner_entry(tag, sub, level):
    return {
        "tag": tag,
        "sub": sub,
        "share_pct": level["share_pct"] if level else 0.0,
        "share_pct_ci": level["share_pct_ci"] if level else None,
        "moves": level["n_moves"] if level else 0,
        "games": level["n_games"] if level else 0,
        "rankable": bool(level) and not level["not_enough_data"],
    }


def planner_window(window):
    factors = window["factors"]
    tags = {level["level"]: level for level in factors.get("tag", [])}
    subs = {level["level"]: level for level in factors.get("sub", [])}
    entries = [planner_entry(tag, None, tags.get(tag)) for tag in PRIMARY_TAGS + (BELOW_THRESHOLD,)]
    entries += [
        planner_entry(tag, sub, subs.get(f"{tag}:{sub}")) for tag, names in SUB_TYPES.items() for sub in names
    ]
    return {"from": window["from"], "to": window["to"], "games": window["games"], "moves": window["moves"], "entries": entries}


def planner_inputs(windows):
    return {
        "rankable_rule": {"min_games": MIN_GAMES, "min_moves": MIN_MOVES},
        "share_of": "the window's total win% loss on the user's moves; 95% bootstrap interval over games",
        "last_14_days": planner_window(windows["last_14_days"]),
        "all": planner_window(windows["all"]),
    }


def window(label, rows, start, end, *, factors=FACTORS):
    games = {row["game_id"] for row in rows}
    total = sum(row["loss"] for row in rows)
    return {
        "label": label,
        "from": start,
        "to": end,
        "games": len(games),
        "moves": len(rows),
        "flagged": sum(1 for row in rows if row["flagged"]),
        "total_loss": round(total, 1),
        "loss_per_game": round(total / len(games), 2) if games else None,
        "factors": cost_table(rows, factors) if factors else {},
    }
