import datetime
from collections import Counter, defaultdict

from server.core import chesscom, history

from server.insights.openings import SCORES, rating_diff
from server.insights.stats import MIN_GAMES, MIN_MOVES, interval, resample, weighted

SESSION_GAP_MINUTES = 60
SESSION_GAMES = 5
HOUR_BUCKETS = ((6, 12), (12, 18), (18, 22), (22, 24), (0, 6))
RATING_STEP = 50
ELO_SCALE = 400.0
FACTORS = ("session_game", "after", "hour", "opponent")
EXPLORATORY = ("hour",)
LEVELS = {
    "session_game": tuple(str(number) for number in range(1, SESSION_GAMES)) + (f"{SESSION_GAMES}+",),
    "after": ("first", "after_win", "after_draw", "after_loss", "after_unknown"),
    "hour": tuple(f"{first:02d}-{last:02d}h" for first, last in HOUR_BUCKETS),
    "opponent": ("weaker", "similar", "stronger"),
}
DEFINITIONS = {
    "session": f"consecutive analysed games (every time class, before any filter) where the next game starts at most {SESSION_GAP_MINUTES} min after the previous one ends; start = PGN UTCDate + UTCTime, end = the PGN end time. Games that are not in your analysed history are invisible, so they neither count nor split a session",
    "session_game": f"the game's number in its session; {SESSION_GAMES} and later are pooled as {SESSION_GAMES}+",
    "after": "the result of the previous game in the same session for you; 'first' for the first game of a session",
    "hour": "local hour of the game's end, in the buckets 06-12, 12-18, 18-22, 22-24 and 00-06; exploratory: five buckets and unadjusted intervals, so one of them can look different by chance (no Holm or other correction, only this label)",
    "opponent": f"opponent rating minus yours from the PGN headers: weaker = {RATING_STEP} or more below you, stronger = {RATING_STEP} or more above you, similar = in between",
    "cost_per_game": "win% lost on your moves, summed per game and averaged over the level's games",
    "score_pct": "(wins + draws / 2) / games",
    "expected_pct": f"the Elo expectation 1 / (1 + 10^((opponent - you) / {ELO_SCALE:g})) averaged over the level's games",
    "vs_expected_pts": "score minus the Elo expectation, in percentage points: the opponent-rating control for score. Cost is not adjusted; rating_diff shows the level's average opponent - you",
    "intervals": "95% percentile bootstrap, resampling the level's games",
    "not_enough_data": f"fewer than {MIN_GAMES} games or {MIN_MOVES} moves in the level",
}


def started(game):
    headers = game.session.headers
    epoch = chesscom._epoch_from_pgn_headers({key: headers[key] for key in ("UTCDate", "UTCTime") if headers.get(key)})
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).astimezone() if epoch else game.played


def hour_bucket(moment):
    first, last = next(bucket for bucket in HOUR_BUCKETS if bucket[0] <= moment.hour < bucket[1])
    return f"{first:02d}-{last:02d}h"


def rating_band(diff):
    if diff is None:
        return None
    if diff <= -RATING_STEP:
        return "weaker"
    return "stronger" if diff >= RATING_STEP else "similar"


def expected_score(diff):
    return 1.0 / (1.0 + 10 ** (diff / ELO_SCALE))


def game_context(games):
    context = {}
    previous, result, number = None, None, 0
    for game in sorted(games, key=lambda game: game.played):
        if previous is None or (started(game) - previous.played).total_seconds() > SESSION_GAP_MINUTES * 60:
            number, after = 1, "first"
        else:
            number, after = number + 1, f"after_{result or 'unknown'}"
        result = history._player_result(game.session.result, game.session.player)
        diff = rating_diff(game.session.headers, game.session.player)
        context[game.game_id] = {
            "session_game": str(number) if number < SESSION_GAMES else f"{SESSION_GAMES}+",
            "after": after,
            "hour": hour_bucket(game.played),
            "opponent": rating_band(diff),
            "result": result,
            "rating_diff": diff,
        }
        previous = game
    return context


def game_records(games, rows, context):
    cost, moves = defaultdict(float), Counter()
    for row in rows:
        cost[row["game_id"]] += row["loss"]
        moves[row["game_id"]] += 1
    records = []
    for game in games:
        found = context[game.game_id]
        if found["result"] is None or found["rating_diff"] is None:
            continue
        records.append(
            dict(
                found,
                game_id=game.game_id,
                date=game.played.date().isoformat(),
                cost=cost[game.game_id],
                moves=moves[game.game_id],
                score=SCORES[found["result"]],
                expected=expected_score(found["rating_diff"]),
            )
        )
    return records


def level_stats(level, records):
    n = len(records)
    moves = sum(record["moves"] for record in records)
    costs = [record["cost"] for record in records]
    scores = [100.0 * record["score"] for record in records]
    expected = [100.0 * record["expected"] for record in records]
    surplus = [score - expectation for score, expectation in zip(scores, expected)]
    draws = resample(n)
    return {
        "level": level,
        "games": n,
        "moves": moves,
        "cost_per_game": round(sum(costs) / n, 1),
        "cost_per_game_ci": interval([weighted(counts, costs) / n for counts in draws]),
        "score_pct": round(sum(scores) / n, 1),
        "score_pct_ci": interval([weighted(counts, scores) / n for counts in draws]),
        "expected_pct": round(sum(expected) / n, 1),
        "vs_expected_pts": round(sum(surplus) / n, 1),
        "vs_expected_pts_ci": interval([weighted(counts, surplus) / n for counts in draws]),
        "rating_diff": round(sum(record["rating_diff"] for record in records) / n, 1),
        "not_enough_data": n < MIN_GAMES or moves < MIN_MOVES,
    }


def factor_table(records, factor):
    members = defaultdict(list)
    for record in records:
        members[record[factor]].append(record)
    return [level_stats(level, members[level]) for level in LEVELS[factor] if members[level]]


def game_factors(records, selected):
    return {
        "games": len(records),
        "games_without_result_or_rating": selected - len(records),
        "overall": level_stats("all", records) if records else None,
        "factors": {factor: factor_table(records, factor) for factor in FACTORS},
        "exploratory": list(EXPLORATORY),
        "constants": {
            "session_gap_minutes": SESSION_GAP_MINUTES,
            "session_games_pooled_from": SESSION_GAMES,
            "hour_buckets": [list(bucket) for bucket in HOUR_BUCKETS],
            "rating_step": RATING_STEP,
            "elo_scale": ELO_SCALE,
            "min_games": MIN_GAMES,
            "min_moves": MIN_MOVES,
        },
        "definitions": DEFINITIONS,
    }
