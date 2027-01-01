from __future__ import annotations

import datetime
import hashlib
import json
import os
import threading
import time
from collections import Counter, defaultdict
from itertools import islice
from typing import Optional

import chess

from server import config
from server.core.session import format_seconds
from server.insights import dataset, explainer, filters, tactic_cards
from server.insights.tagger import MINOR_PIECE, NET_LOSS_MIN, legal_prefix, play, recaptured

from . import engine
from . import history
from . import lines
from . import puzzle_ahead
from . import puzzle_flow
from . import puzzle_mistakes
from . import puzzle_rating
from . import puzzle_scan

SOURCE = "safety"
QUEUE = "safety_queue"
SAFE, UNSAFE = "safe", "unsafe"
CALLS = (SAFE, UNSAFE)
ASK, PROVE, DONE = "ask", "prove", "done"
TAGS = ("hung_piece", "allowed_mate")
PROOF_PLIES = (explainer.LINE_PLIES, 5)
MATE_TAG = "allowed_mate"
KIND_LABELS = {"hung_piece": "hung a piece", "allowed_mate": "allowed mate"}
ORIGIN_LABELS = {"already": "their threat was already there", "created": "your move created it"}
WAS_WINNING = "was winning"
SAFE_SKIP_MOVES = 3
TURNS = {UNSAFE: (True, True, False), SAFE: (True, False, False)}
UNSAFE_MISSED_PER_DAY = 2
DAILY_GOAL = 10
REST_DAYS = 14
DECIDED_CP = 500
SAFE_LOSS_MAX = 2.0
ENGINE, LONG = "engine", "long"
REPLIES_FILE = "safety-replies.jsonl"
SAFE_REASON = "nothing hangs and there is no mate in one."
TAKE_BACK = "You can take back"
PICK_ERROR = "Tap the piece you lose, or the arrow's end square."
CAUGHT, TRUSTED, MISSED, WRONG_PIECE, FALSE_ALARM = "caught", "trusted", "missed", "wrong_piece", "false_alarm"
CARD_FIELDS = (
    "id", "game", "date", "ply", "move_number", "color", "fen", "prev_fen", "setup", "setup_san", "recapture",
    "game_id", "reviewed_side", "game_url", "white", "black", "speed", "accept_swing",
)
HEADLINES = {
    CAUGHT: "Correct. You spotted the danger",
    TRUSTED: "Correct. It's a safe move",
    MISSED: "This move was unsafe. See the marked squares",
    WRONG_PIECE: "Unsafe, yes, but not that piece. See the marked squares",
    FALSE_ALARM: "This move was safe",
}
PROVE_LEADS = {MISSED: "Not safe.", WRONG_PIECE: "Not that piece."}

_POOL: dict = {}
_POOL_LOCK = threading.Condition()


def _now() -> datetime.datetime:
    return datetime.datetime.now().astimezone()


def card_id(game, ply: int) -> str:
    return f"saf-{tactic_cards.game_ref(game)}-{ply}"


def shuffle_key(card: dict) -> str:
    return hashlib.sha1(card["id"].encode("utf-8")).hexdigest()


def takes_piece(board: chess.Board, square: int) -> bool:
    return history._val(board.piece_at(square)) >= MINOR_PIECE


def replay(board: chess.Board, ucis: list[str]) -> tuple[list[chess.Move], list[chess.Board]]:
    moves = legal_prefix(board, ucis)
    boards = [board]
    for move in moves:
        boards.append(play(boards[-1], [move]))
    return moves, boards


def settled_at(boards: list[chess.Board], moves: list[chess.Move], n: int) -> bool:
    if recaptured(boards, moves, n):
        return False
    if n < len(moves) or not boards[n - 1].is_capture(moves[n - 1]):
        return True
    return not boards[n].attackers(boards[n].turn, moves[n - 1].to_square)


def wins_piece(boards: list[chess.Board], moves: list[chess.Move], n: int) -> bool:
    return any(
        boards[i].is_capture(moves[i]) and takes_piece(boards[i], explainer.captured_square(boards[i], moves[i]))
        for i in range(0, n, 2)
    )


def refutation(
    before: chess.Board, after: chess.Board, reply: list[str], kind: str, max_plies: int = explainer.LINE_PLIES
) -> dict:
    moves, boards = replay(after, reply)
    if kind == MATE_TAG:
        mated = next(
            (n for n in range(1, len(moves) + 1) if boards[n].is_checkmate() and boards[n].turn == before.turn), None
        )
        if mated is not None:
            if mated > max_plies:
                return {"held": LONG}
            return {"kind": MATE_TAG, "moves": moves[:mated], "boards": boards[: mated + 1], "final": None}
    us = before.turn
    base = lines.material_balance(before, us)
    points = [n for n in range(1, len(moves) + 1) if settled_at(boards, moves, n)]
    losing = [
        n for n in points
        if wins_piece(boards, moves, n) and lines.material_balance(boards[n], us) - base <= -NET_LOSS_MIN
    ]
    if not losing:
        return {"held": ENGINE}
    shown = losing[0]
    final = lines.material_balance(boards[points[-1]], us) - base
    if final > -NET_LOSS_MIN:
        return {"held": ENGINE}
    if shown > max_plies:
        return {"held": LONG}
    return {"kind": "hung_piece", "moves": moves[:shown], "boards": boards[: shown + 1], "final": final}


def answered(before: chess.Board, ucis: list[str]) -> list[str]:
    moves, boards = replay(before, ucis)
    return ucis[: 3 if recaptured(boards, moves, 2) else 2]


def any_refutation(
    before: chess.Board, after: chess.Board, reply: list[str], max_plies: int = explainer.LINE_PLIES
) -> dict:
    reason = ENGINE
    for kind in reversed(TAGS):
        found = refutation(before, after, reply, kind, max_plies)
        if "moves" in found:
            return found
        if found["held"] == LONG:
            reason = LONG
    return {"held": reason}


def punished(before: chess.Board, ucis: list[str]) -> tuple[list[str], bool]:
    after = play(before, [chess.Move.from_uci(ucis[0])])
    found = any_refutation(before, after, ucis[1:])
    if "moves" in found:
        return [ucis[0], *(move.uci() for move in found["moves"])], True
    return answered(before, ucis), False


def castling_rook_squares(board: chess.Board, move: chess.Move) -> tuple[int, int]:
    rank = chess.square_rank(move.from_square)
    if board.is_kingside_castling(move):
        return chess.square(7, rank), chess.square(5, rank)
    return chess.square(0, rank), chess.square(3, rank)


def follow_move(origin: dict[int, int], board: chess.Board, move: chess.Move) -> None:
    moved = {move.from_square: move.to_square}
    if board.is_castling(move):
        rook_from, rook_to = castling_rook_squares(board, move)
        moved[rook_from] = rook_to
    for src, dst in moved.items():
        if src in origin:
            origin[dst] = origin.pop(src)


def attacked_targets(board: chess.Board, after: chess.Board, origins: list[int], victim: chess.Color) -> list[int]:
    hit: set[int] = set()
    for square in origins:
        hit |= set(after.attacks(square))
    found = [
        square
        for square, piece in after.piece_map().items()
        if piece.color == victim
        and piece.piece_type != chess.KING
        and history._val(piece) >= MINOR_PIECE
        and (square in hit or (after.is_attacked_by(not victim, square) and not board.is_attacked_by(not victim, square)))
    ]
    return sorted(found, key=lambda square: (-history._val(after.piece_at(square)), square))


def lost_squares(
    before: chess.Board, move: chess.Move, moves: list[chess.Move], boards: list[chess.Board], mated: bool
) -> list[str]:
    us = before.turn
    if mated:
        king = before.king(us)
        assert king is not None
        kings = {king, move.to_square} if move.from_square == king else {king}
        return sorted(chess.square_name(square) for square in kings)
    origin = {square: square for square in chess.SquareSet(before.occupied_co[us])}
    follow_move(origin, before, move)
    gained = Counter([history._val(before.piece_at(explainer.captured_square(before, move)))] if before.is_capture(move) else [])
    lost: list[tuple[int, int]] = []
    threatened: list[tuple[int, int]] = []
    for ply, (board, reply) in enumerate(zip(boards, moves)):
        if ply % 2 == 1:
            if board.is_capture(reply):
                gained[history._val(board.piece_at(explainer.captured_square(board, reply)))] += 1
            follow_move(origin, board, reply)
        elif board.is_capture(reply):
            square = explainer.captured_square(board, reply)
            lost.append((history._val(board.piece_at(square)), origin.pop(square, square)))
        else:
            after = boards[ply + 1]
            hit = attacked_targets(board, after, [reply.to_square], us)
            threatened += [(history._val(after.piece_at(square)), origin.get(square, square)) for square in hit]
    taken = Counter(value for value, _ in lost)
    short = {value for value in taken if taken[value] > gained[value]}
    targets = (
        [square for value, square in lost + threatened if value in short and value >= MINOR_PIECE]
        or [square for value, square in lost if value in short]
        or [square for _, square in lost]
    )
    squares = set(targets)
    if move.from_square in squares:
        squares.add(move.to_square)
    return sorted(chess.square_name(square) for square in squares)


def taken_by_mate(
    before: chess.Board, move: chess.Move, moves: list[chess.Move], boards: list[chess.Board]
) -> list[str]:
    if not boards[-2].is_capture(moves[-1]):
        return []
    origin = {square: square for square in chess.SquareSet(before.occupied_co[before.turn])}
    follow_move(origin, before, move)
    for board, reply in zip(boards[1::2], moves[1::2]):
        follow_move(origin, board, reply)
    squares = {origin[explainer.captured_square(boards[-2], moves[-1])]}
    if move.from_square in squares:
        squares.add(move.to_square)
    return sorted(chess.square_name(square) for square in squares)


def threat_origin(before: chess.Board, move: chess.Move, line: list[str], squares: list[str], mated: bool) -> str:
    if before.is_check():
        return "created"
    null = play(before, [chess.Move.null()])
    if mated:
        moves = legal_prefix(null, line)
        end = play(null, moves)
        if len(moves) == len(line) and end.turn == before.turn and end.is_checkmate():
            return "already"
        return "created"
    for square in map(chess.parse_square, squares):
        if square == move.from_square or null.color_at(square) != before.turn:
            continue
        if takes_piece(null, square) and history._is_hanging(null, square):
            return "already"
    return "created"


def played_text(played_san: str, mated: bool, net: int, short: dict, extra: dict, row: dict) -> str:
    head = f"After your move in the game ({played_san})"
    if mated:
        return f"{head} you get mated."
    if net <= -1:
        if short and not extra:
            return f"{head} you lose {explainer.piece_counts(short)}."
        return f"{head} you end up {-net} points down."
    return f"{head} your winning chances drop from {explainer.win_text(row['win_before'], row['win_after'])}."


def played_note(secs: Optional[float], san: str) -> str:
    return f"In the game you played {san} in {format_seconds(secs)}." if secs is not None else f"In the game you played {san}."


def candidate(game, review, row: dict) -> dict:
    after_node = game.session.timeline[review.ply]
    return {
        "id": card_id(game, review.ply),
        "game": tactic_cards.game_ref(game),
        "date": row["date"],
        "ply": review.ply,
        "move_number": review.move_number,
        "color": review.color,
        "fen": review.fen_before,
        "played": review.move_uci,
        "played_san": review.move_san,
        "best_line": list(review.best_line_uci),
        "eval_before": review.eval_before,
        "secs": review.seconds_spent,
        "reply": dataset.opponent_line(review.comment, review.fen_after, after_node.get("best_uci")),
        "recapture": dataset.recapture_square(game.session, review),
        "row": row,
        **tactic_cards.setup_of(game, review.ply),
        **tactic_cards.game_fields(game),
    }


def safety_card(cand: dict, move_uci: str, expected: str, outcome: dict) -> dict:
    row = cand["row"]
    unsafe = expected == UNSAFE
    return {
        **{key: cand[key] for key in CARD_FIELDS},
        "move": move_uci,
        "move_san": chess.Board(cand["fen"]).san(chess.Move.from_uci(move_uci)),
        "expected": expected,
        "tag": row.get("tag"),
        "tags": (
            [KIND_LABELS[outcome["kind"]], ORIGIN_LABELS[outcome["origin"]]]
            + (["their reply was a check"] if outcome["check"] else [])
        ) if unsafe else [],
        "thrown_win": bool(row["thrown_win"]) if unsafe else False,
        "win_before": row["win_before"],
        **outcome,
        "note": played_note(cand["secs"], cand["played_san"]),
        "pair": None,
    }


def safety_refutation(before: chess.Board, after: chess.Board, cand: dict, stored: Optional[list[str]]) -> dict:
    replies = [cand["reply"]] if stored is None else [cand["reply"], stored]
    found = {"held": ENGINE}
    for max_plies in PROOF_PLIES:
        for reply in replies:
            if cand["row"]["tag"] == MATE_TAG:
                found = refutation(before, after, reply, MATE_TAG, max_plies)
                if found.get("kind") == "hung_piece" and len(found["moves"]) > explainer.LINE_PLIES:
                    found = {"held": LONG}
            else:
                found = any_refutation(before, after, reply, max_plies)
            if "moves" in found:
                return found
    return {"held": "dropped"} if stored is not None else found


def unsafe_card(cand: dict, stored: Optional[list[str]] = None) -> tuple[Optional[dict], Optional[str]]:
    row = cand["row"]
    before = chess.Board(cand["fen"])
    move = chess.Move.from_uci(cand["played"])
    after = play(before, [move])
    found = safety_refutation(before, after, cand, stored)
    if "held" in found:
        return None, found["held"]
    moves, boards = found["moves"], found["boards"]
    us = before.turn
    mated = found["kind"] == MATE_TAG
    net = lines.material_balance(boards[-1], us) - lines.material_balance(before, us)
    short, extra = explainer.lost_and_gained(before, boards[-1], us)
    explain = played_text(cand["played_san"], mated, net, short, extra, row)
    if mated:
        explain += f" They mate in {len(moves) // 2 + 1}."
    else:
        explain += f" Your winning chances drop from {explainer.win_text(row['win_before'], row['win_after'])}."
    if found["final"] is not None and found["final"] != net:
        explain += f" Played out, you end up {-found['final']} points down."
    ucis = [m.uci() for m in moves]
    squares = lost_squares(before, move, moves, boards, mated)
    if mated:
        squares = sorted({*squares, *taken_by_mate(before, move, moves, boards)})
    outcome = {
        "kind": found["kind"],
        "loss": row["loss"],
        "win_after": row["win_after"],
        "squares": squares,
        "origin": threat_origin(before, move, ucis, squares, mated),
        "check": boards[1].is_check(),
        "line": ucis,
        "line_san": lines.pv_to_san(after, ucis),
        "explain": explain,
        "why_line": [],
    }
    return safety_card(cand, cand["played"], UNSAFE, outcome), None


def safe_card(cand: dict) -> Optional[tuple[dict, bool]]:
    row = cand["row"]
    before = chess.Board(cand["fen"])
    if cand["move_number"] <= SAFE_SKIP_MOVES or before.is_check():
        return None
    if cand["eval_before"] is None or abs(cand["eval_before"]) > DECIDED_CP:
        return None
    if not row["flagged"] and row["loss"] <= SAFE_LOSS_MAX:
        best, uci, loss, win_after, reply = False, cand["played"], row["loss"], row["win_after"], cand["reply"][:1]
    elif cand["best_line"]:
        best, uci, loss, win_after, reply = True, cand["best_line"][0], 0.0, row["win_before"], cand["best_line"][1:2]
    else:
        return None
    move = chess.Move.from_uci(uci)
    if move not in before.legal_moves:
        return None
    after = play(before, [move])
    if after.is_game_over() or history._allowed_mate_in_1(after) is not None:
        return None
    us = before.turn
    mine = [square for square in chess.SquareSet(after.occupied_co[us]) if takes_piece(after, square) and square != after.king(us)]
    if any(history._is_hanging(after, square) for square in mine):
        return None
    moves, boards = replay(after, reply)
    if moves and boards[0].is_capture(moves[0]) and not boards[1].attackers(us, moves[0].to_square):
        return None
    if moves and not (
        boards[0].is_capture(moves[0]) or boards[1].is_check() or attacked_targets(boards[0], boards[1], [moves[0].to_square], us)
    ):
        moves = []
    follow = cand["best_line"][1:] if best else cand["reply"]
    why_line = [m.uci() for m in legal_prefix(before, ([uci] + follow)[: explainer.LINE_PLIES])]
    if best:
        explain = f"Safe. It is the engine's best move, so your winning chances stay at {round(row['win_before'])}%. After it {SAFE_REASON}"
    elif round(row["win_before"]) == round(win_after):
        explain = f"Safe. After this move {SAFE_REASON} Your winning chances stay at {round(win_after)}%."
    else:
        explain = f"Safe. After this move {SAFE_REASON} Your winning chances barely move: {explainer.win_text(row['win_before'], win_after)}."
    ucis = [m.uci() for m in moves]
    outcome = {
        "kind": None,
        "loss": loss,
        "win_after": win_after,
        "squares": [],
        "origin": None,
        "check": bool(moves) and boards[1].is_check(),
        "line": ucis,
        "line_san": lines.pv_to_san(after, ucis, max_plies=explainer.LINE_PLIES),
        "explain": explain,
        "why_line": why_line,
    }
    tense = any(after.is_attacked_by(after.turn, square) for square in mine)
    return safety_card(cand, uci, SAFE, outcome), tense


def replies_path() -> str:
    return os.path.join(config._puzzle_dir(), REPLIES_FILE)


def read_replies() -> dict[tuple[str, str, int], list[str]]:
    latest = {}
    try:
        with open(replies_path(), "rb") as fh:
            for line in fh:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if (
                    isinstance(record, dict)
                    and isinstance(record.get("game_id"), str)
                    and isinstance(record.get("side"), str)
                    and type(record.get("ply")) is int
                    and isinstance(record.get("reply"), list)
                    and all(isinstance(move, str) for move in record["reply"])
                ):
                    latest[record["game_id"], record["side"], record["ply"]] = record["reply"]
    except FileNotFoundError:
        return {}
    return latest


def append_reply(target: dict, reply: list[str], seconds: float) -> None:
    record = {key: target[key] for key in ("game_id", "side", "ply")}
    record.update(depth=config.PREPARE_DEPTH, reply=reply, seconds=seconds)
    puzzle_scan.append_record(replies_path(), record)


def engine_reply(target: dict) -> list[str]:
    return engine.analyse(target["after_fen"], depth=config.PREPARE_DEPTH, multipv=1, persist=True).best.pv_uci


def unsafe_candidates(game):
    sess = game.session
    tags = dataset.session_tags(sess)
    for review in sess.mistakes:
        if review.ply >= len(sess.timeline):
            continue
        row = dataset.review_row(game, review)
        row["tag"] = tags[review.ply].primary
        if row["tag"] in TAGS or row["loss"] >= row["mistake_threshold"]:
            yield review, candidate(game, review, row)


def prepare_targets(games, replies) -> list[dict]:
    targets = []
    for game in sorted(games, key=lambda game: game.played, reverse=True):
        sess = game.session
        for review, cand in unsafe_candidates(game):
            if (game.game_id, sess.player, review.ply) in replies:
                continue
            _, reason = unsafe_card(cand)
            if reason and (reason == LONG or cand["row"]["tag"] in (*TAGS, "allowed_fork", "delayed_material")):
                targets.append({
                    "game_id": game.game_id, "side": sess.player, "ply": review.ply, "after_fen": review.fen_after,
                })
    return targets


def tagged_loss(card: dict) -> bool:
    return card["tag"] in TAGS and len(card["line"]) <= explainer.LINE_PLIES


def pair_cards(unsafe: list[dict], safe: list[dict]) -> None:
    early = [card for card in safe if card["move_number"] <= puzzle_scan.SKIP_FIRST_MOVES]
    late = [card for card in safe if card["move_number"] > puzzle_scan.SKIP_FIRST_MOVES]
    for found in unsafe:
        partners = early if early and found["move_number"] <= puzzle_scan.SKIP_FIRST_MOVES else late
        if partners:
            partners.pop(0)["pair"] = found["id"]


def game_cards(game, replies=None) -> tuple[list[dict], list[dict], Counter]:
    sess = game.session
    unsafe, safe, held, candidates = [], [], Counter(), {}
    for review, cand in unsafe_candidates(game):
        candidates[review.ply] = cand
        key = (game.game_id, sess.player, review.ply)
        found, reason = unsafe_card(cand, replies.get(key) if replies else None)
        if found:
            unsafe.append(found)
        else:
            held[reason] += 1
    if unsafe:
        for review in sess.all_moves:
            cand = candidates.get(review.ply)
            if review.ply >= len(sess.timeline) or (cand and cand["row"]["tag"] in TAGS):
                continue
            paired = safe_card(cand or candidate(game, review, dataset.review_row(game, review)))
            if paired:
                safe.append(paired)
    safe.sort(key=lambda paired: (not paired[1], shuffle_key(paired[0])))
    partners = [found for found, _ in safe]
    pair_cards([card for card in unsafe if tagged_loss(card)], partners)
    reserved = {card["id"] for card in partners if card["pair"]}
    unsafe = [card for card in unsafe if card["id"] not in reserved]
    partners = [card for card in partners if card["pair"] or card["tag"] is None]
    pair_cards([card for card in unsafe if not tagged_loss(card)], [card for card in partners if not card["pair"]])
    return unsafe, partners, held


def safety_pool(games, replies=None) -> tuple[list[dict], Counter]:
    cards, added, held, own = [], [], Counter(), defaultdict(dict)
    for key, reply in (replies or {}).items():
        own[key[:2]][key] = reply
    for game in games:
        stored = own.get((game.game_id, game.session.player), {})
        kind = ("safety", game.url, game.speed, tuple(sorted((key, tuple(reply)) for key, reply in stored.items())))
        unsafe, safe, game_held = dataset.derived(game, kind, lambda: game_cards(game, stored))
        held.update(game_held)
        partners = {card["pair"]: card for card in safe if card["pair"]}
        for found in unsafe:
            group = cards if tagged_loss(found) else added
            if partner := partners.get(found["id"]):
                group += sorted([found, partner], key=shuffle_key)
            else:
                group.append(found)
    return cards + added, held


def serving_order(cards: list[dict]) -> list[dict]:
    canonical: dict[tuple, str] = {}
    served = []
    for found in cards:
        key = (*puzzle_mistakes.merge_key(found["fen"], found["move"]), found["expected"])
        if canonical.setdefault(key, found["id"]) == found["id"]:
            served.append(found)
    by_id = {found["id"]: found for found in served}

    def order(item: tuple[int, dict]) -> tuple:
        index, found = item
        lead = by_id.get(found["pair"], found) if found["expected"] == SAFE else found
        return (not lead["thrown_win"], -(lead["loss"] or 0.0), lead["id"], index)

    return [found for _, found in sorted(enumerate(served), key=order)]


def _build_pool() -> dict:
    games, _ = dataset.load_games()
    rapid = filters.select(games)
    cards, held = safety_pool(rapid, read_replies())
    deciding = {
        card_id(game, row["ply"]): config.training_day(game.played).isoformat()
        for game in rapid
        if (row := dataset.deciding_row(game)) is not None
    }
    return {"cards": serving_order(cards), "held": dict(held), "deciding": deciding}


def pool(*, refresh: bool = False) -> dict:
    return puzzle_scan.cached_pool(SOURCE, _POOL, _POOL_LOCK, replies_path(), _build_pool, refresh)


def serve_key(attempts: list[dict], index: int, recent: bool = False) -> tuple:
    ordered = puzzle_mistakes._ordered_history(attempts)
    if not ordered:
        return (0, 1, not recent, "", index)
    missed = not ordered[0].get("ok")
    return (len(ordered), 0 if missed else 1, not recent, str(ordered[0]["at"]) if missed else "", index)


def daily_goal() -> int:
    return min(DAILY_GOAL, len(pool()["cards"]))


def pick_next(
    cards: list[dict], attempts: dict[str, list], recent: set[str] | frozenset[str] = frozenset(),
) -> Optional[dict]:
    if not cards:
        return None
    _, found = min(
        (
            (serve_key(attempts.get(card["id"], []), index, (card.get("pair") or card["id"]) in recent), card)
            for index, card in enumerate(cards)
        ),
        key=lambda keyed: keyed[0],
    )
    return found


def needs_two_moves(card: dict) -> bool:
    line = card["line"]
    return len(line) >= 3 and (card["kind"] == MATE_TAG or len({move[2:4] for move in line[::2]}) > 1)


def pick_daily(
    cards: list[dict], attempts: dict[str, list], today: datetime.date,
    recent: set[str] | frozenset[str] = frozenset(),
) -> Optional[dict]:
    kinds = {card["id"]: card["expected"] for card in cards}
    due = puzzle_mistakes.missed_due(list(kinds), attempts, today.isoformat())
    missed = puzzle_mistakes.missed_today(due, kinds)
    if unsafe := [card_id for card_id in due if kinds[card_id] == UNSAFE]:
        by_id = {card["id"]: card for card in cards}
        groups = {card_id: needs_two_moves(by_id[card_id]) for card_id in unsafe}
        ordered = puzzle_mistakes.in_turn(unsafe, groups, (True, False), {})
        missed = {card_id: kind for card_id, kind in missed.items() if kind == SAFE}
        missed.update(dict.fromkeys(islice(ordered, UNSAFE_MISSED_PER_DAY), UNSAFE))
    side, returning = puzzle_mistakes.next_place(SOURCE, (UNSAFE, SAFE), missed, attempts, today.isoformat())
    if returning:
        return next(card for card in cards if card["id"] == returning)
    own = {card["id"]: card for card in cards if card["expected"] == side}
    groups = {card_id: needs_two_moves(card) if side == UNSAFE else card["check"] for card_id, card in own.items()}
    three_moves = {card_id for card_id, card in own.items() if len(card["line"][::2]) == 3}
    ids = sorted(own, key=three_moves.__contains__)
    if unseen := [own[card_id] for card_id in puzzle_mistakes.in_turn(ids, groups, TURNS[side], attempts)]:
        return pick_next(unseen, attempts, recent - three_moves)
    waiting = [card for card in cards if not tactic_cards.answered_on(card, attempts, today, None)] or cards
    return pick_next([card for card in waiting if card["expected"] == side] or waiting, attempts, recent)


def rests(card: dict, scanned: dict[str, list], today: datetime.date) -> bool:
    answers = scanned.get(tactic_cards.card_id(card["game"], card["ply"]), [])
    return any((today - tactic_cards.attempt_day(attempt, None)).days in range(REST_DAYS) for attempt in answers)


def next_card(state: dict, today: Optional[datetime.date] = None) -> Optional[dict]:
    today = today or config.training_day(_now())
    data = pool()
    recent = {
        card_id for card_id, day in data["deciding"].items()
        if 0 <= (today - datetime.date.fromisoformat(day)).days < puzzle_mistakes.RECENT_DAYS
    }
    attempts, scanned = puzzle_scan.histories(state, SOURCE), puzzle_scan.histories(state, puzzle_scan.SOURCE)
    cards = [card for card in data["cards"] if attempts.get(card["id"]) or not rests(card, scanned, today)]
    if all(tactic_cards.answered_on(card, attempts, today, None) for card in cards):
        cards = data["cards"]
    found = pick_daily(cards, attempts, today, recent)
    if found is None:
        return None
    return {**found, "source": SOURCE, "phase": ASK, "answer": None}


def day_status(state: dict, today: Optional[datetime.date] = None) -> dict:
    today = today or config.training_day(_now())
    return goal_status(state, SOURCE, daily_goal(), today)


def goal_status(state: dict, mode: str, goal: int, today: datetime.date) -> dict:
    firsts = [puzzle_scan._first_today(attempts, today) for attempts in puzzle_scan.histories(state, mode).values()]
    answered = [first for first in firsts if first]
    clean = sum(1 for first in answered if first.get("ok"))
    return format_goal(len(answered), goal, clean)


def format_goal(done: int, goal: int, clean: int) -> dict:
    text = (
        f"Today {done}/{goal}" + (" done" if done >= goal > 0 else "")
        + (f" · right first try {clean}/{done}" if done else "")
    )
    return {"done": done, "goal": goal, "clean": clean, "text": text}


def question(puzzle: dict) -> str:
    board = chess.Board(puzzle["fen"])
    move = chess.Move.from_uci(puzzle["move"])
    piece = board.piece_type_at(move.from_square)
    assert piece is not None
    name, square = explainer.piece_name(piece), chess.square_name(move.to_square)
    if board.is_capture(move):
        return f"Safe to take on {square} with your {name} ({puzzle['move_san']})?"
    return f"Safe to play your {name} to {square} ({puzzle['move_san']})?"


def served(puzzle: dict, state: dict) -> dict:
    setup = puzzle["setup"] if puzzle["prev_fen"] else None
    return {
        "id": puzzle["id"],
        "source": SOURCE,
        "fen": puzzle["prev_fen"] if setup else puzzle["fen"],
        "setup_move": setup,
        "setup_san": puzzle["setup_san"] if setup else None,
        "solve_fen": puzzle["fen"],
        "side_to_move": puzzle["color"],
        "move": puzzle["move"],
        "move_san": puzzle["move_san"],
        "question": question(puzzle),
        "day": day_status(state),
        "game_id": puzzle["game_id"],
        "reviewed_side": puzzle["reviewed_side"],
        "ply": puzzle["ply"],
        "game_url": puzzle["game_url"],
        "badge": {"white": puzzle["white"], "black": puzzle["black"], "speed": puzzle["speed"], "date": puzzle["date"]},
    }


def pickable(puzzle: dict, square: Optional[str]) -> bool:
    if square not in chess.SQUARE_NAMES:
        return False
    board = chess.Board(puzzle["fen"])
    piece = board.piece_at(chess.parse_square(square))
    return (piece is not None and piece.color == board.turn) or square == puzzle["move"][2:4]


def answer(prog, call: str, square: Optional[str], *, engine_ok: bool) -> dict:
    puzzle = prog.puzzle
    if puzzle["phase"] != ASK:
        return {"error": "This card is already answered."}
    if call not in CALLS:
        return {"error": f"call must be {' or '.join(CALLS)}, got {call!r}"}
    if call == UNSAFE and not pickable(puzzle, square):
        return {"error": PICK_ERROR}
    puzzle["answer"] = SAFE if call == SAFE else square
    attempts = puzzle_scan.histories(puzzle_rating.load_state(), SOURCE).get(puzzle["id"], [])
    missed_today = puzzle_scan._first_today([a for a in attempts if not a.get("ok")], config.training_day(_now()))
    return finish(prog, prove=engine_ok and not missed_today)


def _attempt(prog, at: str) -> dict:
    puzzle = prog.puzzle
    choice = puzzle["answer"]
    ok = choice == SAFE if puzzle["expected"] == SAFE else choice != SAFE and choice in puzzle["squares"]
    return {
        "id": f"{puzzle['id']}@{at}",
        "at": at,
        "ok": ok,
        "expected": puzzle["expected"],
        "answer": choice,
        "kind": puzzle["kind"],
        "origin": puzzle["origin"],
        "move": puzzle["move"],
        "move_san": puzzle["move_san"],
        "secs": round(time.time() - prog.started_at, 1),
    }


def _reply_card(puzzle: dict, fen: str) -> dict:
    return {"fen": fen, "moves": puzzle["line"][:1], "accept_swing": puzzle["accept_swing"]}


def places(prog) -> list[puzzle_ahead.Place]:
    puzzle = prog.puzzle
    if puzzle["expected"] != UNSAFE or not puzzle.get("line") or puzzle.get("held"):
        return []
    after = play(chess.Board(puzzle["fen"]), [chess.Move.from_uci(puzzle["move"])])
    return [puzzle_flow.judged_place(_reply_card(puzzle, after.fen()), puzzle["line"][0])]


def finish(prog, *, prove: bool = False) -> dict:
    puzzle = prog.puzzle
    puzzle["phase"] = DONE
    if not prog.scored:
        attempt = _attempt(prog, _now().isoformat(timespec="seconds"))
        puzzle["attempt"] = attempt
        puzzle_rating.update_state(lambda state: puzzle_scan._file(state, SOURCE, puzzle["id"], attempt))
        prog.scored = True
        if not puzzle.get("line"):
            puzzle.update(line=[], line_san=[])
        elif prove and (lead := PROVE_LEADS.get(outcome_of(attempt))) and not puzzle.get("held"):
            after = play(chess.Board(puzzle["fen"]), [chess.Move.from_uci(puzzle["move"])])
            puzzle["proof_fen"] = after.fen()
            puzzle["legal_moves"] = [move.uci() for move in after.legal_moves]
            puzzle["proof_started_at"] = time.time()
            puzzle["phase"] = PROVE
            return {
                "phase": PROVE, "fen": puzzle["proof_fen"], "legal_moves": puzzle["legal_moves"],
                "prompt": f"{lead} You are the opponent now: play the move that punishes it.",
            }
    prog.finished = True
    prog.stop.set()
    return result(prog)


def apply_move(prog, uci: str, *, engine_ok: bool) -> dict:
    puzzle = prog.puzzle
    if puzzle["phase"] != PROVE:
        return {"error": "This card is not waiting for a reply."}
    if uci not in puzzle["legal_moves"]:
        return {"error": "Illegal or unparseable move."}
    puzzle["phase"] = DONE
    secs = round(time.time() - puzzle["proof_started_at"], 1)
    card = _reply_card(puzzle, puzzle["proof_fen"])
    proof = {"found": puzzle_flow.judge_reply(card, uci, engine_ok=engine_ok), "proof_uci": uci, "proof_secs": secs}
    puzzle_flow.store_proof(puzzle, proof)
    return finish(prog)


def outcome_of(attempt: dict) -> str:
    if attempt.get("expected") == SAFE:
        return TRUSTED if attempt.get("answer") == SAFE else FALSE_ALARM
    if attempt.get("answer") == SAFE:
        return MISSED
    return CAUGHT if attempt.get("ok") else WRONG_PIECE


def steps(puzzle: dict) -> list[str]:
    found = explainer.described(puzzle["fen"], [puzzle["move"]] + puzzle["line"], puzzle["recapture"], puzzle["color"])[1:]
    if found and puzzle["expected"] == SAFE:
        after = play(chess.Board(puzzle["fen"]), [chess.Move.from_uci(puzzle["move"])])
        if after.is_capture(chess.Move.from_uci(puzzle["line"][0])):
            found[0] += f". {TAKE_BACK}"
    return found


def can_take_back(before: chess.Board, ucis: list[str]) -> bool:
    (move, reply, *_), boards = replay(before, ucis)
    there = reply.to_square
    return (
        boards[1].is_capture(reply)
        and explainer.take_back_square(before, move) != chess.square_name(there)
        and any(boards[2].generate_legal_captures(to_mask=chess.BB_SQUARES[there]))
    )


def _show(puzzle: dict) -> dict:
    before, known = chess.Board(puzzle["fen"]), puzzle["why_line"]
    ucis, unsafe = [puzzle["move"], *puzzle["line"]], puzzle["expected"] == UNSAFE
    if puzzle["line"] and not unsafe:
        ucis = answered(before, known)
    shown = explainer.shown_line(puzzle["fen"], ucis, puzzle["color"], first=puzzle["move_san"], lost=unsafe)
    if len(known) == 2 and can_take_back(before, known):
        shown["story"].append(f"{TAKE_BACK}.")
    return shown


def result(prog) -> dict:
    puzzle = prog.puzzle
    attempt = puzzle["attempt"]
    outcome = outcome_of(attempt)
    unsafe = puzzle["expected"] == UNSAFE
    reveal = {
        "phase": DONE,
        "ok": attempt["ok"],
        "expected": puzzle["expected"],
        "answer": attempt["answer"],
        "outcome": outcome,
        "headline": HEADLINES[outcome],
        "title": f"{'Unsafe' if unsafe else 'Safe'} move: {puzzle['move_san']}",
        "tags": puzzle["tags"] + ([WAS_WINNING] if puzzle["thrown_win"] else []),
        "explain": puzzle["explain"],
        "steps_lead": "What follows" if unsafe else "Their best reply",
        "steps": steps(puzzle),
        "why": explainer.described(puzzle["fen"], puzzle["why_line"], puzzle["recapture"], puzzle["color"]),
        "note": puzzle["note"],
        "line": {
            "base": puzzle["fen"],
            "ucis": [puzzle["move"]] + puzzle["line"],
            "sans": [puzzle["move_san"]] + puzzle["line_san"],
        },
        "show": _show(puzzle),
        "marks": {
            "move": puzzle["move"],
            "threat": puzzle["line"][0] if unsafe and puzzle["line"] else None,
            "squares": puzzle["squares"],
            "pick": None if attempt["answer"] == SAFE else attempt["answer"],
            "pick_ok": attempt["ok"],
        },
        "times": puzzle_scan._times(attempt),
        "day": day_status(puzzle_rating.load_state(read_only=True)),
    }
    if "found" in attempt:
        reveal.update(puzzle_flow.reply_result(attempt["found"], puzzle["line"][0], puzzle["line_san"][0]))
    return reveal


def stats(state: dict) -> dict:
    histories = puzzle_scan.histories(state, SOURCE)
    firsts = [ordered[0] for ordered in map(puzzle_mistakes._ordered_history, histories.values()) if ordered]
    if not firsts:
        return {"n": 0, "lines": []}
    unsafe = [a for a in firsts if a.get("expected") == UNSAFE]
    safe = [a for a in firsts if a.get("expected") == SAFE]
    caught = sum(1 for a in unsafe if a.get("ok"))
    seen = sum(1 for a in unsafe if a.get("answer") != SAFE)
    trusted = sum(1 for a in safe if a.get("ok"))
    lines_out = [
        f"Unsafe moves: right first try {puzzle_scan._share(caught, len(unsafe))} · saw the danger {seen}/{len(unsafe)}",
        f"Safe moves: right first try {puzzle_scan._share(trusted, len(safe))}",
    ]
    kinds = Counter(a["kind"] for a in unsafe if a.get("kind"))
    right = Counter(a["kind"] for a in unsafe if a.get("kind") and a.get("ok"))
    if kinds:
        ranked = sorted(kinds.items(), key=lambda item: (-item[1], KIND_LABELS.get(item[0], item[0])))
        lines_out.append("By kind (right/seen): " + " · ".join(f"{KIND_LABELS.get(kind, kind)} {right[kind]}/{n}" for kind, n in ranked))
    by_origin = []
    for origin, label in ORIGIN_LABELS.items():
        group = [a for a in unsafe if a.get("origin") == origin]
        if group:
            right_first = sum(1 for a in group if a.get("ok"))
            by_origin.append(f"{label} {right_first}/{len(group)}")
    if by_origin:
        lines_out.append("Right first try by origin: " + " · ".join(by_origin))
    checked = puzzle_scan.first_attempts({
        card["id"]: histories.get(card["id"], []) for card in pool()["cards"] if card["expected"] == UNSAFE and card["check"]
    })
    if checked:
        lines_out.append(f"Their reply is a check: right {sum(1 for a in checked if a.get('ok'))}/{len(checked)}")
    attempts = [a for found in histories.values() for a in found]
    secs = puzzle_scan._median([a.get("secs") for a in attempts])
    if secs is not None:
        lines_out.append(f"Time per card: median {secs:.1f} s (n={len(attempts)})")
    proved = [a["found"] for a in unsafe if not a.get("ok") and isinstance(a.get("found"), bool)]
    if proved:
        lines_out.append(f"After a miss, found their reply {puzzle_scan._share(sum(proved), len(proved))}")
    return {"n": len(firsts), "lines": lines_out}


def attempt_docs(state: dict) -> dict:
    docs = puzzle_scan.quiz_docs(state, SOURCE, "kind")
    records = {}
    for card_id, doc in docs.items():
        last = doc["last"]
        records[card_id] = {
            "id": card_id, "expected": last.get("expected"), "move": last.get("move"),
            "move_san": last.get("move_san"), "kind": last.get("kind"),
            "kind_label": KIND_LABELS.get(last["kind"], last["kind"]) if last.get("kind") else None,
            "origin": last.get("origin"), "origin_label": ORIGIN_LABELS.get(last.get("origin")),
        }
    return {"mode": SOURCE, "docs": docs, "records": records, "queue": puzzle_mistakes.day_queue(state, QUEUE)}
