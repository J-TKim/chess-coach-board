import datetime
import json
import os
import re

import chess

from server import config
from server.core import history
from server.core.lines import material_balance
from server.insights import dataset, explainer, principles
from server.insights.tagger import (
    NET_LOSS_MIN,
    TACTIC_CONDITIONS,
    captured_value,
    condition_count,
    conditions_on,
    creates_threat,
    legal_prefix,
    settled,
    tactic_kind,
)

TACTIC = "tactic"
NO_TACTIC = "no_tactic"
QUIET = "quiet"
QUIET_PLIES = 3
BALANCED = (25.0, 75.0)
ODDS_TOP = 3
DAILY_TACTICS = 5
DAILY_FRESH = 3
DAILY_DECOYS = 5
DAILY_FAILED = 3
REFUTATIONS_FILE = "tactic-refutations.jsonl"
GAME_LINK = re.compile(r"/game/(?:live|daily)/(\d+)(?![\w-])")


def game_ref(game):
    found = GAME_LINK.search(game.url or "") or GAME_LINK.search(game.session.headers.get("Link") or "")
    return found.group(1) if found else game.game_id


def card_id(game_id, ply):
    return f"scn-{game_id}-{ply}"


def position_key(fen: str) -> str:
    return " ".join(fen.split()[:4])


def balanced(win):
    return win is not None and BALANCED[0] <= win <= BALANCED[1]


def balanced_at(rows, ply):
    return balanced(rows.get(ply - 2, {}).get("win_after")) and balanced(rows.get(ply, {}).get("win_before"))


def chip_conditions(board):
    return conditions_on(board, not board.turn, TACTIC_CONDITIONS)


def tempting_try(board, tries):
    best_value = -1
    best_try = None
    for tried in tries:
        move = chess.Move.from_uci(tried["uci"])
        value = captured_value(board, move)
        if value > best_value and (value or tried.get("check")):
            best_value, best_try = value, tried
    return best_try


def hidden_refutation(board, tries):
    best_try = tempting_try(board, tries)
    if not best_try or not best_try.get("refutation_uci"):
        return False
    reply = chess.Move.from_uci(best_try["refutation_uci"][0])
    return reply.to_square != chess.Move.from_uci(best_try["uci"]).to_square


def scan_tempt(board, count, tries=(), hanging=None):
    pieces = board.occupied_co[not board.turn] & ~board.pawns & ~board.kings
    if hanging is None:
        hanging = any(history._is_hanging(board, square) for square in chess.scan_forward(pieces))
    piece_cap = any(captured_value(board, move) >= 3 for move in board.generate_legal_captures(to_mask=pieces))
    check = any(board.gives_check(move) for move in board.legal_moves)
    return check + piece_cap + min(count, 2) + 2 * hanging + 2 * hidden_refutation(board, tries)


def square_names(found):
    return {name: [[chess.square_name(square) for square in find] for find in finds] for name, finds in found.items()}


def setup_of(game, ply):
    node = game.session.timeline[ply - 2] if ply >= 2 else {}
    move = node.get("move_uci")
    if not move:
        return {"prev_fen": None, "setup": None, "setup_san": None}
    return {"prev_fen": node["fen"], "setup": move, "setup_san": chess.Board(node["fen"]).san(chess.Move.from_uci(move))}


def game_fields(game):
    headers = game.session.headers
    return {
        "game_id": game.game_id,
        "reviewed_side": game.session.player,
        "game_url": game.url or None,
        "white": headers.get("White"),
        "black": headers.get("Black"),
        "speed": game.speed,
        "accept_swing": float(game.thresholds[0]),
    }


def mate_ply(board, moves):
    replay = board.copy(stack=False)
    for index, move in enumerate(moves):
        replay.push(move)
        if replay.is_checkmate():
            return index + 1 if replay.turn != board.turn else None
    return None


def gain_after(board, moves, plies):
    return material_balance(settled(board, moves, plies), board.turn) - material_balance(board, board.turn)


def tactic_plies(board, moves):
    mated = mate_ply(board, moves)
    if mated is not None:
        return mated
    ends = list(range(1, min(principles.FOUND_PLIES, len(moves)) + 1, 2))
    for plies in ends:
        if all(gain_after(board, moves, later) >= NET_LOSS_MIN for later in ends if later >= plies):
            return plies
    return ends[-1] if ends else 1


def quiet_win(user_move):
    board, line = user_move.board, user_move.best_line
    return (
        bool(line)
        and principles.quiet(user_move.best_san)
        and "=" not in user_move.best_san
        and not board.is_check()
        and (principles.line_gain(board, line) >= NET_LOSS_MIN or mate_ply(board, line) is not None)
        and tactic_plies(board, line) <= QUIET_PLIES
        and creates_threat(board, line[0])
    )


def tactic_card(game, rows, user_move, chips):
    board = user_move.board
    line = [move.uci() for move in user_move.best_line] or [board.parse_san(user_move.best_san).uci()]
    moves = [chess.Move.from_uci(uci) for uci in line]
    prior = rows.get(user_move.ply - 2, {}).get("win_after")
    mate = user_move.mate_before if user_move.mate_before is not None and user_move.mate_before > 0 else None
    free = sorted(chess.square_name(square) for square in user_move.theirs if board.piece_type_at(square) != chess.PAWN)
    count = condition_count(chips)
    quiet = principles.quiet(user_move.best_san)
    return {
        "id": card_id(game_ref(game), user_move.ply),
        "expected": TACTIC,
        "game": game_ref(game),
        "date": user_move.date,
        "ply": user_move.ply,
        "move_number": user_move.move_number,
        "color": "white" if board.turn == chess.WHITE else "black",
        "fen": board.fen(),
        **setup_of(game, user_move.ply),
        "best": line[0],
        "best_san": board.san(moves[0]),
        "line": line,
        "mate": mate,
        "motif": QUIET if quiet else tactic_kind(board, moves, user_move.mate_before, user_move.recapture),
        "conditions": square_names(chips),
        "count": count,
        "tempt": scan_tempt(board, count, hanging=bool(free)),
        "free": free,
        "fresh": balanced(prior),
        "balanced": balanced_at(rows, user_move.ply),
        "missed": user_move.bad and user_move.san != user_move.best_san,
        "loss": user_move.loss,
        "failed_try": False,
        "note": None,
        "tries": [],
        "recapture": user_move.recapture,
        "plies": tactic_plies(board, moves),
        **game_fields(game),
    }


def game_cards(game):
    cards, odds = [], [[0, 0] for _ in range(ODDS_TOP + 1)]
    rows = [dataset.review_row(game, review) for review in game.session.all_moves]
    by_ply = {row["ply"]: row for row in rows}
    for user_move in principles.user_moves(game, rows):
        chips = chip_conditions(user_move.board)
        won = principles.forcing_win(user_move) or quiet_win(user_move)
        band = odds[min(condition_count(chips), ODDS_TOP)]
        band[0] += 1
        band[1] += won
        if won:
            cards.append(tactic_card(game, by_ply, user_move, chips))
    return cards, odds


def tactic_pool(games):
    cards, odds = {}, [[0, 0] for _ in range(ODDS_TOP + 1)]
    for game in games:
        found, game_odds = dataset.derived(game, ("tactics", game.url, game.speed), lambda: game_cards(game))
        for band, (total, wins) in zip(odds, game_odds):
            band[0] += total
            band[1] += wins
        for card in found:
            key = position_key(card["fen"])
            if key not in cards or pool_rank(card) < pool_rank(cards[key]):
                cards[key] = card
    table = [{"conditions": count, "positions": total, "forcing_wins": wins} for count, (total, wins) in enumerate(odds)]
    return sorted(cards.values(), key=pool_rank), table


def pool_rank(card):
    return (not card["missed"], -(card["loss"] or 0.0), card["id"])


def odds_line(odds, count):
    band = odds[min(count, ODDS_TOP)]
    label = f"{ODDS_TOP}+" if count >= ODDS_TOP else str(count)
    noun = "condition" if count == 1 else "conditions"
    if not band["positions"]:
        return f"With {label} {noun}: no positions in your games yet."
    share = round(100.0 * band["forcing_wins"] / band["positions"])
    return f"With {label} {noun}, {share}% of your positions had a tactic ({band['forcing_wins']}/{band['positions']})."


def refutations_path():
    return os.path.join(config._puzzle_dir(), REFUTATIONS_FILE)


def read_refutations(path=None):
    records = []
    try:
        with open(path or refutations_path(), encoding="utf-8") as fh:
            for line in fh:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict) and not record.get("dry_run"):
                    records.append(record)
    except FileNotFoundError:
        return []
    return records


def game_note(review):
    return f"In the game you played {review.move_san}, and your win chance fell from {explainer.win_text(review.win_before, review.win_after)}."


def decoy_card(record, game):
    board = chess.Board(record["fen"])
    best = board.parse_san(record["sweep_best_san"])
    chips = chip_conditions(board)
    count = condition_count(chips)
    review = review_at(game, record["ply"])
    played = next(principles.user_moves(game, [dataset.review_row(game, review)])) if review is not None else None
    return {
        "id": record["id"],
        "expected": NO_TACTIC,
        "game": record["game"],
        "date": record["date"],
        "ply": record["ply"],
        "move_number": record["move_number"],
        "color": record["color"],
        "fen": record["fen"],
        **setup_of(game, record["ply"]),
        "best": best.uci(),
        "best_san": board.san(best),
        "line": [best.uci()],
        "mate": None,
        "motif": None,
        "conditions": square_names(chips),
        "count": count,
        "tempt": scan_tempt(board, count, record["tries"]),
        "free": [],
        "fresh": False,
        "balanced": bool(record["balanced"]),
        "missed": False,
        "loss": dataset.move_loss(review.win_before, review.win_after) if review is not None else None,
        "win_before": review.win_before if review is not None else None,
        "failed_try": played is not None and principles.failed_try(played),
        "note": game_note(review) if played is not None and played.bad else None,
        "tries": record["tries"],
        "recapture": recapture_of(game, record["ply"]),
        "plies": 0,
        **game_fields(game),
    }


def review_at(game, ply):
    return next((review for review in game.session.all_moves if review.ply == ply), None)


def recapture_of(game, ply):
    review = review_at(game, ply)
    return dataset.recapture_square(game.session, review) if review is not None else None


def plain_recapture(record, game):
    square = recapture_of(game, record["ply"])
    if square is None:
        return False
    board = chess.Board(record["fen"])
    best = board.parse_san(record["sweep_best_san"])
    return board.is_capture(best) and best.to_square == chess.parse_square(square)


def best_line_wins(record, game):
    mate = dataset.mate_for(game.session.timeline[record["ply"] - 1], record["color"])
    if mate is not None and mate > 0:
        return True
    board = chess.Board(record["fen"])
    review = review_at(game, record["ply"])
    return review is not None and principles.line_gain(board, legal_prefix(board, review.best_line_uci)) >= NET_LOSS_MIN


def joined_games(records, games):
    by_ref = {game_ref(game): game for game in games}
    unlinked = {}
    for game in games:
        if game_ref(game) == game.game_id:
            for ply, node in enumerate(game.session.timeline, start=1):
                unlinked.setdefault((node["fen"], ply), []).append(game)
    joined = {}
    for record in records:
        found = by_ref.get(record.get("game"))
        if found is None:
            matches = unlinked.get((record.get("fen"), record.get("ply")), [])
            found = matches[0] if len(matches) == 1 else None
        if found is not None:
            joined[record["id"]] = found
    return joined


def decoy_pool(records, games):
    joined = joined_games(records, games)
    cards = []
    for record in records:
        game = joined.get(record.get("id"))
        if not record.get("clean") or game is None:
            continue
        if not plain_recapture(record, game) and not best_line_wins(record, game):
            cards.append(decoy_card(record, game))
    return cards


def attempt_day(attempt, zone):
    return config.training_day(datetime.datetime.fromisoformat(str(attempt["at"]).replace("Z", "+00:00")).astimezone(zone))


def answered_on(card, attempts, today, zone):
    return any(attempt_day(attempt, zone) == today for attempt in attempts.get(card["id"], []))


def serve_key(card, attempts, index):
    tries = attempts.get(card["id"], [])
    if card["expected"] == NO_TACTIC:
        return (len(tries), -card.get("tempt", 0), not card["balanced"], index)
    return (len(tries), not (tries and not tries[0].get("ok")), not card["missed"], index)


def pick(group, slots, share, favoured, attempts, today, zone, missed=()):
    keys = {card["id"]: serve_key(card, attempts, index) for index, card in enumerate(group)}
    kept = [card for card in group if answered_on(card, attempts, today, zone)]
    waiting = sorted((card for card in group if not answered_on(card, attempts, today, zone)), key=lambda card: keys[card["id"]])
    returning = [card for card_id in missed for card in waiting if card["id"] == card_id]
    kept += returning[:max(0, slots - len(kept))]
    waiting = [card for card in waiting if card not in kept]
    room = max(0, slots - len(kept))
    liked = [card for card in waiting if card[favoured]]
    others = [card for card in waiting if not card[favoured]]
    want_liked = min(room, max(0, share - sum(1 for card in kept if card[favoured])))
    want_others = min(room - want_liked, max(0, slots - share - sum(1 for card in kept if not card[favoured])))
    chosen = liked[:want_liked] + others[:want_others]
    spare = room - len(chosen)
    if spare > 0:
        chosen += sorted(liked[want_liked:] + others[want_others:], key=lambda card: keys[card["id"]])[:spare]
    return kept + chosen


def daily_mix(cards, attempts, today, zone=None, missed=()):
    tactics = [card for card in cards if card["expected"] == TACTIC]
    decoys = [card for card in cards if card["expected"] == NO_TACTIC]
    picked = pick(tactics, DAILY_TACTICS, DAILY_FRESH, "fresh", attempts, today, zone, missed)
    picked += pick(decoys, DAILY_DECOYS, DAILY_FAILED, "failed_try", attempts, today, zone, missed)
    return sorted(picked, key=lambda card: card["id"])
