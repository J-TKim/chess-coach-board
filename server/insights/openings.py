import statistics
from collections import Counter, defaultdict

import chess

from server.core import history
from server.core.openings import classify_from_fens

from server.insights.dataset import NO_TACTIC, RESIDUAL_TAGS, UNKNOWN, derived, opening_family, percent_of
from server.insights.stats import MIN_GAMES, cost_table, interval, mean_of, resample, weighted

SIDES = ("white", "black")
OPENING = "opening"
ALL = "all"
SCORES = {"win": 1.0, "draw": 0.5, "loss": 0.0}
LINE_PLIES = 8
TREE_MIN_GAMES = 3
REPEAT_MIN_GAMES = 2
WORSE_THAN = 40.0
LEAK_LIMIT = 20
WEAKEST = 3
BRANCH_MIN_PLIES = 2
DEFINITIONS = {
    "windows": "the last N selected games by end time with both colours together, then split by the colour you played; 'all' is every selected game (every analysed rapid game when no filter is set)",
    "naming": "session.resolve_opening: the PGN Opening header when present, else the Lichess chess-openings lookup over the game's positions (EPD keys, deepest match kept), else the ECO header",
    "family": "the resolved name before ':'; variation = the full resolved name",
    "transpositions": "names and leak positions are keyed by position (EPD), so another move order into a named position gets that name and a late deeper match can relabel a game; the tree is keyed by move order, so transposed games sit on different branches",
    "line": "the first 8 plies of the game (both sides) in SAN",
    "phase": "history._phase (move number <= 12 and not yet an endgame by material), the same phase every other block uses",
    "score_pct": "(wins + draws / 2) / games; 95% percentile bootstrap resampling games",
    "rating_diff": "opponent rating minus your rating from the PGN headers, averaged over games",
    "opening_cost_per_game": "sum of max(0, win_before - win_after) over your opening-phase moves, averaged over games; 95% bootstrap over games",
    "win_after_opening": "your win% after your last opening-phase move, averaged; worse_after_opening_pct = share of those games below worse_than",
    "opening_mistake": "an opening-phase move of yours classified mistake or blunder (each game's own thresholds)",
    "first_mistake_move_median": "median move number of the first opening mistake, over the games that had one",
    "leak_position": "the FEN before your move without the move counters (python-chess EPD); reached_games = games of the window where you were to move there",
    "repeated": "positions with an opening mistake in >= repeat_min_games games, ranked by the total win% lost there; line = the latest mistake game's move order, move_orders = distinct orders among the mistake games",
    "costliest": "single opening mistakes ranked by win% lost",
    "tree": "first 8 plies by move order, branches with >= tree_min_games games; each node has the same stats as a family (W-D-L, score and opening cost with their 95% bootstrap intervals), game_id = the latest game through it, label = its move with the move number, name = the deepest book name along its line (server.core.openings)",
    "weakest_branches": "tree nodes at least branch_min_plies deep with >= min_games games, highest opening cost per game first, skipping a node on the same path as one already listed",
    "not_enough_data": "fewer than min_games games",
}


def position(fen):
    return chess.Board(fen).epd()


def numbered(start, ucis):
    return chess.Board(start).variation_san([chess.Move.from_uci(uci) for uci in ucis])


def rating_diff(headers, side):
    white = history._int_or_none(headers.get("WhiteElo"))
    black = history._int_or_none(headers.get("BlackElo"))
    if white is None or black is None:
        return None
    return black - white if side == "white" else white - black


def mistake(row, start, ucis):
    return {
        "game_id": row["game_id"],
        "date": row["date"],
        "side": row["color"],
        "position": position(row["fen_before"]),
        "fen": row["fen_before"],
        "move_number": row["move_number"],
        "line": numbered(start, ucis[: row["ply"] - 1]),
        "played": row["san"],
        "best": row["best_san"],
        "classification": row["classification"],
        "loss": row["loss"],
        "win_before": row["win_before"],
        "win_after": row["win_after"],
    }


def game_record(game, rows):
    sess = game.session
    result = history._player_result(sess.result, sess.player)
    if result is None:
        return None
    moves = [node for node in sess.timeline if node.get("move_uci")]
    start = sess.timeline[0]["fen"]
    ucis = [node["move_uci"] for node in moves]
    opening = [row for row in rows if row["phase"] == OPENING]
    misses = [row for row in opening if row["miss"]]
    return {
        "game_id": game.game_id,
        "date": game.played.date().isoformat(),
        "side": sess.player,
        "family": opening_family(game.opening_name),
        "variation": game.opening_name or UNKNOWN,
        "result": result,
        "score": SCORES[result],
        "rating_diff": rating_diff(sess.headers, sess.player),
        "cost": sum(row["loss"] for row in opening),
        "win_after_opening": opening[-1]["win_after"] if opening else None,
        "first_mistake_move": misses[0]["move_number"] if misses else None,
        "start": start,
        "ucis": ucis[:LINE_PLIES],
        "sans": [node["move_san"] for node in moves[:LINE_PLIES]],
        "fens": [node["fen"] for node in sess.timeline[1 : LINE_PLIES + 1]],
        "positions": {position(row["fen_before"]) for row in rows},
        "mistakes": [mistake(row, start, ucis) for row in misses],
    }


def game_records(games, rows):
    by_game = defaultdict(list)
    for row in rows:
        by_game[row["game_id"]].append(row)
    records = [derived(game, "opening", lambda: game_record(game, by_game[game.game_id])) for game in games]
    return [record for record in records if record is not None]


def group_stats(records):
    n = len(records)
    scores = [record["score"] for record in records]
    costs = [record["cost"] for record in records]
    results = Counter(record["result"] for record in records)
    rated = [record for record in records if record["rating_diff"] is not None]
    finished = [record for record in records if record["win_after_opening"] is not None]
    worse = sum(1 for record in finished if record["win_after_opening"] < WORSE_THAN)
    firsts = [record["first_mistake_move"] for record in records if record["first_mistake_move"] is not None]
    draws = resample(n)
    return {
        "games": n,
        "wins": results["win"],
        "draws": results["draw"],
        "losses": results["loss"],
        "score_pct": percent_of(sum(scores), n),
        "score_pct_ci": interval([100.0 * weighted(counts, scores) / n for counts in draws]),
        "rating_diff": round(mean_of(rated, "rating_diff"), 1) if rated else None,
        "opening_cost_per_game": round(mean_of(records, "cost"), 2),
        "opening_cost_per_game_ci": interval([weighted(counts, costs) / n for counts in draws], 2),
        "win_after_opening": round(mean_of(finished, "win_after_opening"), 1) if finished else None,
        "worse_after_opening_pct": percent_of(worse, len(finished)),
        "mistake_games": len(firsts),
        "mistake_games_pct": percent_of(len(firsts), n),
        "first_mistake_move_median": float(statistics.median(firsts)) if firsts else None,
        "not_enough_data": n < MIN_GAMES,
    }


def grouped(records, key):
    members = defaultdict(list)
    for record in records:
        members[record[key]].append(record)
    groups = [{"family": chosen[0]["family"], key: name, **group_stats(chosen)} for name, chosen in members.items()]
    return sorted(groups, key=lambda group: (-group["games"], group[key]))


def side_block(records):
    if not records:
        return None
    return {**group_stats(records), "families": grouped(records, "family"), "variations": grouped(records, "variation")}


def leak(key, entries, reached):
    latest = entries[-1]
    games = {entry["game_id"] for entry in entries}
    return {
        "side": latest["side"],
        "position": key,
        "fen": latest["fen"],
        "move_number": latest["move_number"],
        "line": latest["line"],
        "move_orders": len({entry["line"] for entry in entries}),
        "best": Counter(entry["best"] for entry in entries).most_common(1)[0][0],
        "played": dict(Counter(entry["played"] for entry in entries).most_common()),
        "reached_games": len(reached),
        "mistake_games": len(games),
        "mistake_rate_pct": percent_of(len(games), len(reached)),
        "total_cost": round(sum(entry["loss"] for entry in entries), 1),
        "dates": [entry["date"] for entry in entries],
        "mistakes": [
            {
                name: entry[name]
                for name in ("game_id", "date", "fen", "move_number", "played", "best", "classification", "loss")
            }
            for entry in entries
        ],
    }


def leaks(records):
    reached = defaultdict(set)
    at = defaultdict(list)
    singles = []
    for record in records:
        for key in record["positions"]:
            reached[key].add(record["game_id"])
        for entry in record["mistakes"]:
            at[entry["position"]].append(entry)
            singles.append({**entry, "family": record["family"], "variation": record["variation"]})
    repeated = [
        leak(key, entries, reached[key])
        for key, entries in at.items()
        if len({entry["game_id"] for entry in entries}) >= REPEAT_MIN_GAMES
    ]
    repeated.sort(key=lambda item: (-item["total_cost"], item["line"]))
    holes = {item["position"] for item in repeated}
    singles.sort(key=lambda entry: (-entry["loss"], entry["date"], entry["game_id"]))
    return {
        "opening_mistakes": len(singles),
        "positions": len(at),
        "repeated_positions": len(repeated),
        "repeated": repeated[:LEAK_LIMIT],
        "costliest": [{**entry, "repeated": entry["position"] in holes} for entry in singles[:LEAK_LIMIT]],
    }


def tag_levels(rows):
    chosen = [
        {**row, "tag": NO_TACTIC if row["tag"] in RESIDUAL_TAGS else row["tag"]}
        for row in rows
        if row["phase"] == OPENING
    ]
    return cost_table(chosen, ("tag",)).get("tag", [])


def branches(records, depth=0):
    children = defaultdict(list)
    for record in records:
        if depth < len(record["ucis"]):
            children[record["ucis"][depth]].append(record)
    nodes = []
    for chosen in children.values():
        if len(chosen) < TREE_MIN_GAMES:
            continue
        sample = chosen[0]
        before = sample["fens"][depth - 1] if depth else sample["start"]
        nodes.append(
            {
                "move": sample["sans"][depth],
                "fen": sample["fens"][depth],
                "uci": sample["ucis"][depth],
                "ucis": sample["ucis"][: depth + 1],
                "label": numbered(before, sample["ucis"][depth : depth + 1]),
                "line": numbered(sample["start"], sample["ucis"][: depth + 1]),
                "name": classify_from_fens(sample["fens"][: depth + 1])[1],
                "plies": depth + 1,
                "game_id": chosen[-1]["game_id"],
                **group_stats(chosen),
                "children": branches(chosen, depth + 1),
            }
        )
    return sorted(nodes, key=lambda node: (-node["games"], node["line"]))


def flatten(nodes):
    for node in nodes:
        yield node
        yield from flatten(node["children"])


def same_path(node, other):
    first, second = node["line"].split(), other["line"].split()
    shorter = min(len(first), len(second))
    return first[:shorter] == second[:shorter]


def weakest(nodes, count=WEAKEST):
    candidates = sorted(
        (node for node in flatten(nodes) if node["games"] >= MIN_GAMES and node["plies"] >= BRANCH_MIN_PLIES),
        key=lambda node: (-node["opening_cost_per_game"], node["line"]),
    )
    chosen = []
    for node in candidates:
        if len(chosen) == count:
            break
        if not any(same_path(node, other) for other in chosen):
            chosen.append(node)
    return [{name: value for name, value in node.items() if name != "children"} for node in chosen]


def window_block(label, size, records):
    by_side = {side: [record for record in records if record["side"] == side] for side in SIDES}
    tree = {side: branches(by_side[side]) for side in SIDES}
    return {
        "label": label,
        "size": size,
        "games": len(records),
        "from": records[0]["date"] if records else None,
        "to": records[-1]["date"] if records else None,
        "overall": group_stats(records) if records else None,
        "sides": {side: side_block(by_side[side]) for side in SIDES},
        "leaks": leaks(records),
        "tree": tree,
        "weakest_branches": {side: weakest(tree[side]) for side in SIDES},
    }


def window_blocks(records, sizes):
    blocks = {f"last_{size}": window_block(f"last_{size}", size, records[-size:]) for size in sizes}
    blocks[ALL] = window_block(ALL, None, records)
    return blocks


def repertoire(games, rows, sizes):
    records = game_records(games, rows)
    return {
        "games": len(records),
        "games_without_result": len(games) - len(records),
        "pgn_opening_header_games": sum(1 for game in games if game.session.headers.get("Opening")),
        "constants": {
            "window_sizes": list(sizes),
            "min_games": MIN_GAMES,
            "line_plies": LINE_PLIES,
            "tree_min_games": TREE_MIN_GAMES,
            "repeat_min_games": REPEAT_MIN_GAMES,
            "worse_than": WORSE_THAN,
            "leak_limit": LEAK_LIMIT,
            "weakest_branches": WEAKEST,
            "branch_min_plies": BRANCH_MIN_PLIES,
        },
        "definitions": DEFINITIONS,
        "windows": window_blocks(records, sizes),
    }
