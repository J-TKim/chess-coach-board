import datetime
import math
import statistics
from collections import Counter, defaultdict
from itertools import pairwise

from server import config
from server.core import multipgn, puzzle_books, puzzle_rating, puzzle_safety, puzzle_scan, session
from server.insights import dataset, principles, stats, tactic_cards
from server.insights.openings import ALL, SCORES


def rated_games(records, time_class=ALL, today=None):
    latest = {}
    for index, record in enumerate(records):
        speed = record.get("time_class") or record.get("speed")
        elo = record.get("player_elo")
        if not isinstance(elo, int) or elo <= 0:
            continue
        if not speed or speed == dataset.UNKNOWN or time_class not in (ALL, speed):
            continue
        rated = record.get("rated")
        headers = None
        if rated is None and record.get("platform") == "lichess":
            headers = multipgn.headers_of(record.get("pgn") or "")
            rated = headers.get("Event", "").lower().startswith("rated ")
        if rated is not True:
            continue
        end_time = record.get("end_time")
        if end_time:
            try:
                played = datetime.datetime.fromtimestamp(int(end_time)).astimezone()
            except (ValueError, TypeError, OverflowError, OSError):
                continue
        else:
            headers = headers if headers is not None else multipgn.headers_of(record.get("pgn") or "")
            played = dataset.played_at(headers, record.get("analyzed_at"))
        key = record.get("game_id") or index
        if key in latest and (record.get("analyzed_at") or "") < (latest[key].get("analyzed_at") or ""):
            continue
        if played:
            latest[key] = dict(record, played=played, day=config.training_day(played), time_class=speed)
    games = sorted(latest.values(), key=lambda game: game["played"])
    if games and time_class == ALL:
        today = today or config.training_day(datetime.datetime.now().astimezone())
        recent = Counter(g["time_class"] for g in reversed(games) if 0 <= (today - g["day"]).days < 30)
        time_class = recent.most_common(1)[0][0] if recent else games[-1]["time_class"]
        games = [g for g in games if g["time_class"] == time_class]
    return games


def _one_game_changes(games):
    changes = [
        (game["player_elo"] - previous["player_elo"], game.get("player_result"))
        for previous, game in pairwise(games)
    ]
    limit = 4 * statistics.median(abs(delta) for delta, _ in changes[-100:]) if changes else 0
    return [
        delta if abs(delta) <= limit and not (result == "win" and delta < 0 or result == "loss" and delta > 0) else None
        for delta, result in changes
    ]


def game_ratings(records):
    pools = defaultdict(list)
    for record in records:
        if record.get("platform") != "lichess":
            player = record.get("player_name") or record.get("player_id")
            game_and_side = record.get("game_id"), record.get("reviewed_side")
            pools[player, record.get("time_class") or record.get("speed")].append(dict(record, game_id=game_and_side))
    ratings = {}
    for (_, speed), pool in pools.items():
        games = rated_games(pool, speed)
        for game, change in zip(games, [None, *_one_game_changes(games)]):
            after = game["player_elo"]
            before = None if change is None else after - change
            ratings[game["game_id"]] = {"before": before, "after": after}
    return ratings


def noise_band(games, n, change):
    valid = [delta for delta in _one_game_changes(games[-101:]) if delta is not None]
    sigma = band = verdict = None
    if len(valid) >= 10:
        sigma = math.sqrt(statistics.mean(delta ** 2 for delta in valid))
        band = round(2 * sigma * math.sqrt(n))
        if change is not None:
            if abs(change) <= band:
                verdict = "Inside normal swing"
            else:
                verdict = "Above normal swing" if change > 0 else "Below normal swing"
    return {"sigma": sigma, "changes": len(valid), "band": band, "verdict": verdict}


def day_block(games):
    if not games:
        return None
    latest = games[-1]
    day = latest["day"]
    results = Counter(g.get("player_result") for g in games if g["day"] == day)
    n = results.total()
    start = games[-n - 1]["player_elo"] if n < len(games) else None
    end = latest["player_elo"]
    change = end - start if start is not None else None
    return {
        "date": day.isoformat(), "time_class": latest["time_class"], "games": n,
        "results": {name: results[name] for name in SCORES},
        "start": start, "end": end, "change": change,
        **noise_band(games, n, change),
    }


def with_drills(report):
    state = puzzle_rating.load_state(read_only=True)
    totals = defaultdict(Counter)
    for source in state.get("quizzes") or {}:
        if source == puzzle_books.SOURCE:
            continue
        for attempts in puzzle_scan.histories(state, source).values():
            for attempt in attempts:
                if not isinstance(attempt.get("ok"), bool):
                    continue
                try:
                    week = dataset.iso_week(tactic_cards.attempt_day(attempt, None))
                except (KeyError, ValueError):
                    continue
                totals[week][attempt["ok"]] += 1
    weeks = []
    for week in report["weeks"]:
        answers = totals[week["week"]]
        weeks.append({**week, "drills": {"right": answers[True], "answered": answers.total()}})
    return {**report, "weeks": weeks}


def _habits():
    try:
        catalog = principles.load_catalog()
    except (OSError, ValueError):
        return {}
    labels = {
        "safe_move": "Moves without a hung piece",
        "clock_checkpoints": "Clock checkpoints on plan",
        "forcing_with_mate": "Best forcing moves played",
        "free_piece_no_recapture": "No mistake when a piece was free",
    }
    studied = {}
    for entry in catalog:
        if entry["status"] != principles.AUTO:
            continue
        detector = entry["detector"]
        if detector.startswith("safe_move"):
            detector = "safe_move"
        if detector in labels:
            studied[detector] = min(entry["studied_on"], studied.get(detector, entry["studied_on"]))
    return {key: (label, studied[key]) for key, label in labels.items() if key in studied}


def _verdicts(game, rows, detectors):
    counts = defaultdict(Counter)
    if "safe_move" in detectors:
        for row in rows:
            counts["safe_move"][principles.MISSED if row["tag"] == "hung_piece" else principles.KEPT] += 1
    if "clock_checkpoints" in detectors:
        usage = session.time_usage(game.session)
        for point in (usage or {}).get("checkpoints", []):
            if point.get("status") in ("on plan", "fast", "slow"):
                counts["clock_checkpoints"][principles.KEPT if point["status"] == "on plan" else principles.MISSED] += 1
    checks = {
        "forcing_with_mate": principles.forcing_with_mate,
        "free_piece_no_recapture": principles.free_piece_no_recapture,
    }
    active = detectors.intersection(checks)
    if active:
        for move in principles.user_moves(game, rows):
            for key in active:
                verdict = checks[key](move)
                if verdict in (principles.KEPT, principles.MISSED):
                    counts[key][verdict] += 1
    return counts


def _rate(count, n, hits, draws, sizes):
    samples = [100 * stats.weighted(weights, hits) / size for weights, size in zip(draws, sizes) if size]
    return {"count": count, "n": n, "rate": dataset.percent_of(count, n), "ci": stats.interval(samples)}


def _week(week, rating, rows, verdicts):
    window = stats.window(week, rows, *dataset.week_bounds(week), factors=())
    ids, positions = stats.game_positions(rows)
    moves, flagged, hung_mate = [0] * len(ids), [0] * len(ids), [0] * len(ids)
    for row in rows:
        index = positions[row["game_id"]]
        moves[index] += 1
        flagged[index] += row["flagged"]
        hung_mate[index] += row["tag"] in puzzle_safety.TAGS
    kept = [verdicts[key][principles.KEPT] for key in ids]
    judged = [verdicts[key].total() for key in ids]
    draws, move_samples = stats.bootstrap(moves) if ids else ([], [])
    judgment_samples = [stats.weighted(weights, judged) for weights in draws] if any(judged) else []
    return {
        "week": week, "rating": rating, "games": window["games"], "moves": window["moves"],
        "loss_per_game": stats.half_up(window["total_loss"] / window["games"]) if window["games"] else None,
        "errors": _rate(window["flagged"], window["moves"], flagged, draws, move_samples),
        "hung_mate": _rate(sum(hung_mate), window["moves"], hung_mate, draws, move_samples),
        "adherence": _rate(sum(kept), sum(judged), kept, draws, judgment_samples),
    }


def game_progress(games):
    day = day_block(games)
    if not day:
        return {"day": None, "weeks": []}
    by_week = defaultdict(list)
    for game in games:
        by_week[dataset.iso_week(game["day"])].append(game)
    weeks = list(by_week)[-12:]
    recent = [g for week in weeks for g in by_week[week]]
    by_id = {g["game_id"]: g for g in recent}
    reviews, _ = dataset.load_games(recent)
    habits = _habits()
    daily = defaultdict(Counter)
    verdicts = defaultdict(Counter)
    weekly = defaultdict(list)
    for game in reviews:
        record = by_id[game.game_id]
        game.played = record["played"]
        rows = dataset.move_rows(game, with_old_tags=False)
        weekly[dataset.iso_week(record["day"])].extend(rows)
        date = record["day"].isoformat()
        detectors = frozenset(key for key, (_, studied) in habits.items() if studied <= date)
        found = dataset.derived(game, ("verdicts", detectors), lambda: _verdicts(game, rows, detectors))
        for key, counts in found.items():
            verdicts[game.game_id].update(counts)
            if date == day["date"]:
                daily[key].update(counts)
    day["habits"] = [
        {"label": label, "kept": daily[key][principles.KEPT], "n": daily[key].total(),
         "rate": dataset.percent_of(daily[key][principles.KEPT], daily[key].total())}
        for key, (label, studied) in habits.items() if studied <= day["date"]
    ]
    return {"day": day, "weeks": [_week(w, by_week[w][-1]["player_elo"], weekly[w], verdicts) for w in weeks]}
