import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import chess

from server import config
from server.core import engine
from server.core.evaluation import RUSHED_CLOCK_SHARE, RUSHED_SECONDS

from server.insights.stats import game_positions, interval, mean_of, resample, weighted

CRITICAL_DEPTH = 12
THREAT_CP = 200
FAST_SECONDS = RUSHED_SECONDS
CLOCK_SPLIT_PCT = 100.0 * RUSHED_CLOCK_SHARE
DEFINITIONS = ("threat", "only_move", "non_critical")
CLOCK_SPLITS = ("all", "clock_over_half", "clock_half_or_less")


def is_threat(real, null):
    if null.mate is not None and null.mate > 0:
        return not (real.mate is not None and real.mate < 0)
    if real.mate is not None or null.mate is not None:
        return False
    return null.cp + real.cp >= THREAT_CP


def threat_gain_cp(real, null):
    if real.mate is not None or null.mate is not None:
        return None
    return null.cp + real.cp


def only_move_gap(lines):
    if len(lines) < 2:
        return None
    return round(lines[0].win_percent - lines[1].win_percent, 1)


def null_move_fen(fen):
    board = chess.Board(fen)
    if board.is_check():
        return None
    board.push(chess.Move.null())
    return board.fen()


def position_evals(fen, depth):
    real = engine.analyse(fen, depth=depth, multipv=2, persist=True).lines
    null_fen = null_move_fen(fen)
    null = engine.analyse(null_fen, depth=depth, multipv=1, persist=True).lines[0] if null_fen else None
    return real, null


def annotate(rows, depth, log):
    started = time.monotonic()
    fens = sorted({row["fen_before"] for row in rows})
    evals = {}
    with ThreadPoolExecutor(max_workers=max(1, config.ENGINE_POOL_SIZE)) as pool:
        futures = {pool.submit(position_evals, fen, depth): fen for fen in fens}
        for done, future in enumerate(as_completed(futures), start=1):
            evals[futures[future]] = future.result()
            if done % 250 == 0 or done == len(fens):
                log(f"engine {done}/{len(fens)} positions ({time.monotonic() - started:.0f}s)")
    for row in rows:
        real, null = evals[row["fen_before"]]
        gap = only_move_gap(real)
        row["only_move_gap"] = gap
        row["only_move"] = None if gap is None else gap >= row["mistake_threshold"]
        row["in_check"] = null is None
        row["threat_gain_cp"] = None if null is None else threat_gain_cp(real[0], null)
        row["threat"] = None if null is None else is_threat(real[0], null)
    return {
        "positions": len(fens),
        "searches": len(fens) + sum(1 for real, null in evals.values() if null is not None),
        "seconds": round(time.monotonic() - started, 1),
    }


def members(rows, definition):
    if definition == "non_critical":
        return [r for r in rows if r["threat"] is False and r["only_move"] is False]
    return [r for r in rows if r[definition] is True]


def clock_split(rows, split):
    if split == "clock_over_half":
        return [r for r in rows if r["clock_before_pct"] is not None and r["clock_before_pct"] > CLOCK_SPLIT_PCT]
    if split == "clock_half_or_less":
        return [r for r in rows if r["clock_before_pct"] is not None and r["clock_before_pct"] <= CLOCK_SPLIT_PCT]
    return rows


def per_game(rows, positions, n_games):
    count, misses, loss = [0] * n_games, [0] * n_games, [0.0] * n_games
    for row in rows:
        g = positions[row["game_id"]]
        count[g] += 1
        misses[g] += row["miss"]
        loss[g] += row["loss"]
    return count, misses, loss


def group(rows, sums, draws):
    count, misses, loss = sums
    rates, means = [], []
    for weights in draws:
        n = weighted(weights, count)
        if n:
            rates.append(100.0 * weighted(weights, misses) / n)
            means.append(weighted(weights, loss) / n)
    n = len(rows)
    return {
        "n_moves": n,
        "n_games": len({r["game_id"] for r in rows}),
        "misses": sum(r["miss"] for r in rows),
        "miss_rate_pct": round(100.0 * sum(r["miss"] for r in rows) / n, 1) if n else None,
        "miss_rate_pct_ci": interval(rates),
        "mean_loss": round(sum(r["loss"] for r in rows) / n, 2) if n else None,
        "mean_loss_ci": interval(means, 2),
    }


def fast_vs_slow(rows):
    timed = [r for r in rows if r["seconds_spent"] is not None]
    game_ids, positions = game_positions(timed)
    draws = resample(len(game_ids)) if game_ids else []
    fast_rows = [r for r in timed if r["seconds_spent"] < FAST_SECONDS]
    slow_rows = [r for r in timed if r["seconds_spent"] >= FAST_SECONDS]
    fast_sums = per_game(fast_rows, positions, len(game_ids))
    slow_sums = per_game(slow_rows, positions, len(game_ids))
    miss_diffs, loss_diffs = [], []
    for weights in draws:
        fast_n, slow_n = weighted(weights, fast_sums[0]), weighted(weights, slow_sums[0])
        if not fast_n or not slow_n:
            continue
        miss_diffs.append(
            100.0 * (weighted(weights, slow_sums[1]) / slow_n - weighted(weights, fast_sums[1]) / fast_n)
        )
        loss_diffs.append(weighted(weights, slow_sums[2]) / slow_n - weighted(weights, fast_sums[2]) / fast_n)
    both = bool(fast_rows and slow_rows)
    return {
        "fast": group(fast_rows, fast_sums, draws),
        "slow": group(slow_rows, slow_sums, draws),
        "slow_minus_fast": {
            "miss_rate_pct": round(100.0 * (mean_of(slow_rows, "miss") - mean_of(fast_rows, "miss")), 1) if both else None,
            "miss_rate_pct_ci": interval(miss_diffs),
            "mean_loss": round(mean_of(slow_rows, "loss") - mean_of(fast_rows, "loss"), 2) if both else None,
            "mean_loss_ci": interval(loss_diffs, 2),
            "valid_resamples": len(miss_diffs),
        },
    }


def time_test(rows):
    result = {}
    for definition in DEFINITIONS:
        chosen = members(rows, definition)
        undefined = [r for r in rows if definition != "non_critical" and r[definition] is None]
        result[definition] = {
            "moves": len(chosen),
            "games": len({r["game_id"] for r in chosen}),
            "undefined_moves": len(undefined),
            "cells": {split: fast_vs_slow(clock_split(chosen, split)) for split in CLOCK_SPLITS},
        }
    return result
