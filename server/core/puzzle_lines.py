from __future__ import annotations

import datetime
import threading
import time
from collections import Counter
from typing import Iterator

import chess

from server import config
from server.core.evaluation import MISTAKE_DROP
from server.insights import dataset, explainer, filters, tactic_cards, tagger

from . import analysis_cache, engine, lines, puzzle_flow, puzzle_mistakes, puzzle_rating, puzzle_safety, puzzle_scan, puzzles

SOURCE = "lines"
DAILY_GOAL = 10
HANGING, REPLY, TAKE = "hanging", "reply", "take"
NONE = "none"
SIDES = (TAKE, TAKE, TAKE, SOURCE, SOURCE)
MISSED_PER_SIDE = 3
MISLEADS, NOTHING, SHOWS = "misleads", "nothing", "shows"
SKIP_FIRST_PLIES = 8
SHORTEST, LONGEST = 2, 5
LEVEL_ANSWERS = 10
LONGER_FROM, SHORTER_TO = 8, 5
_POOL: dict = {}
_POOL_LOCK = threading.Condition()
_CHECK_LOCK = threading.Lock()


def move_text(board: chess.Board, move: chess.Move, us: chess.Color) -> str:
    who = "You" if board.turn == us else "They"
    return f"{who}: {board.san(move)}"


def _hanging(squares: list[str], moves: list[chess.Move], boards: list[chess.Board]) -> tuple[int, list[str]]:
    start = boards[0]
    lost = {sq: sq for sq in map(chess.parse_square, squares) if start.color_at(sq) == start.turn}
    puzzle_safety.follow_move(lost, start, moves[0])
    lost.pop(explainer.captured_square(boards[1], moves[1]), None)
    options = []
    for ply, board in enumerate(boards[2:4], start=2):
        if ply == 3:
            puzzle_safety.follow_move(lost, boards[2], moves[2])
        targets = tagger.hanging_targets(board, chess.WHITE) | tagger.hanging_targets(board, chess.BLACK)
        if targets:
            preferred = targets.intersection(lost)
            ordered = sorted(targets, key=lambda sq: (sq not in preferred, sq))
            options.append((bool(preferred), ply, list(map(chess.square_name, ordered))))
    _, n, names = max(options, default=(False, 0, []))
    return n, names


def line_card(card: dict, best_line: list[str] | None = None) -> dict | None:
    if card["speed"] != dataset.RAPID:
        return None
    if best_line is None:
        if card["expected"] != puzzle_safety.UNSAFE or not card["line"]:
            return None
        key, ucis = card["id"], [card["move"], *card["line"]]
    else:
        key, ucis = card["key"], best_line
    start = chess.Board(card["fen"])
    moves, boards = puzzle_safety.replay(start, ucis[:4])
    if len(moves) < 2:
        return None
    n, squares = 0, []
    if best_line is None:
        if not (start.is_capture(moves[0]) or start.gives_check(moves[0])):
            return None
        n, squares = _hanging(card["squares"], moves, boards)
    if not squares:
        if len(moves) < 3:
            return None
        n = min(3, len(moves) - 1)
    final = boards[n]
    turn = "your" if final.turn == start.turn else "their"
    return {
        "id": f"lines-{key}",
        "fen": card["fen"], "final_fen": final.fen(), "line": ucis[:n],
        "kind": HANGING if squares else REPLY,
        "question": "Which piece is now hanging?" if squares else f"It's {turn} move. Where does the best move go?",
        "expected": squares[0] if squares else ucis[n], "squares": squares,
        "accept_swing": card["accept_swing"],
        "game_id": card["game_id"], "reviewed_side": card["reviewed_side"], "ply": card["ply"],
        "game_url": card["game_url"], "badge": {"white": card["white"], "black": card["black"]},
    }


def _take_card(fields: dict, nodes: list[dict], moves: list[chess.Move], boards: list[chess.Board]) -> dict | None:
    start, final, target = boards[0], boards[-1], moves[-1].to_square
    us = final.turn
    origin = {square: square for square in chess.SquareSet(start.occupied_co[us])}
    for board, move in zip(boards, moves):
        puzzle_safety.follow_move(origin, board, move)
    captures = final.generate_legal_captures(to_mask=chess.BB_SQUARES[target])
    takers = explainer.by_value(final, {move.from_square for move in captures})
    origins = {origin[square] for square in takers}
    attackers = set(start.attackers(us, target))
    if not takers and not attackers:
        return None
    if any(start.color_at(square) == us and square not in origins for square in takers):
        return None
    squares = list(map(chess.square_name, takers))
    ply = nodes[0]["ply"]
    key = puzzle_mistakes.practice_key(fields["game_id"], fields["reviewed_side"], ply)
    return {
        "id": f"lines-{TAKE}-{len(moves)}-{key}",
        "fen": nodes[0]["fen"], "final_fen": nodes[-1]["fen"], "line": [move.uci() for move in moves],
        "kind": TAKE, "question": f"They just took on {chess.square_name(target)}. What can take back?",
        "expected": squares[0] if squares else NONE, "squares": squares,
        "accepted": sorted(map(chess.square_name, origins.union(takers))),
        "look": NOTHING if not takers else SHOWS if attackers and attackers <= origins else MISLEADS,
        "plies": len(moves),
        "game_id": fields["game_id"], "reviewed_side": fields["reviewed_side"], "ply": ply,
        "game_url": fields["game_url"], "badge": {"white": fields["white"], "black": fields["black"]},
    }


def _steady(node: dict, after: dict) -> bool:
    wins = node.get("win_white"), after.get("win_white")
    if None in wins:
        return False
    return dataset.move_loss(*(wins if node["color"] == "white" else wins[::-1])) < MISTAKE_DROP


def take_cards(game: dataset.Game) -> list[dict]:
    fields = tactic_cards.game_fields(game)
    us = fields["reviewed_side"] == "white"
    timeline = game.session.timeline
    ucis = [node["move_uci"] for node in timeline if node.get("move_uci")]
    moves, boards = puzzle_safety.replay(chess.Board(timeline[0]["fen"]), ucis)
    steady = list(map(_steady, timeline, timeline[1:]))
    cards = []
    for end, move in enumerate(moves, start=1):
        final = boards[end]
        if final.turn != us or not boards[end - 1].is_capture(move) or final.is_check() or final.is_game_over():
            continue
        for start in range(max(SKIP_FIRST_PLIES, end - LONGEST), end - SHORTEST + 1):
            if all(steady[start:end]):
                cards.append(_take_card(fields, timeline[start:end + 1], moves[start:end], boards[start:end + 1]))
    return [card for card in cards if card]


def _build_pool() -> dict:
    cards = [found for card in puzzle_safety.pool(refresh=True)["cards"] if (found := line_card(card))]
    rapid = [c for c in puzzle_mistakes._deck_candidates(None) if c["speed"] == dataset.RAPID]
    deck, _ = puzzle_mistakes._canonical_cards(rapid, {})
    reviews = {}
    for card in deck:
        game = card["game_id"], card["reviewed_side"]
        if game not in reviews:
            session = analysis_cache.read(*game)
            reviews[game] = {m.ply: m for m in session.mistakes} if session else {}
        review = reviews[game].get(card["ply"])
        if not review or review.fen_before != card["fen"] or review.best_line_uci[:1] != [card["best_uci"]]:
            continue
        found = line_card(card, review.best_line_uci)
        if found:
            cards.append(found)
    games, _ = dataset.load_games()
    for game in filters.select(games):
        cards += take_cards(game)
    return {"cards": sorted(cards, key=puzzle_safety.shuffle_key)}


def pool(*, refresh: bool = False) -> dict:
    return puzzle_scan.cached_pool(SOURCE, _POOL, _POOL_LOCK, puzzle_safety.replies_path(), _build_pool, refresh)


def daily_goal() -> int:
    return min(DAILY_GOAL, len(pool()["cards"]))


def take_plies(histories: dict[str, list]) -> int:
    firsts = [first for first in puzzle_scan.first_attempts(histories) if first["kind"] == TAKE]
    plies, right = SHORTEST, []
    for first in sorted(firsts, key=lambda attempt: puzzle_mistakes._moment(attempt["at"]).timestamp()):
        if first["plies"] != plies:
            continue
        right.append(first["ok"])
        if len(right) == LEVEL_ANSWERS:
            if sum(right) >= LONGER_FROM:
                plies = min(plies + 1, LONGEST)
            elif sum(right) <= SHORTER_TO:
                plies = max(plies - 1, SHORTEST)
            right = []
    return plies


def _new_takes(cards: list[dict], histories: dict[str, list]) -> Iterator[str]:
    level = take_plies(histories)
    unseen = {card["plies"] for card in cards if not histories.get(card["id"])}
    plies = min(unseen, key=lambda length: (abs(length - level), length), default=level)
    looks = {card["id"]: card["look"] for card in cards if card["plies"] == plies or histories.get(card["id"])}
    return puzzle_mistakes.in_turn(list(looks), looks, (MISLEADS, NOTHING, SHOWS), histories)


def next_card(state: dict) -> dict | None:
    cards = {card["id"]: card for card in pool()["cards"]}
    sides = {card_id: TAKE if card["kind"] == TAKE else SOURCE for card_id, card in cards.items()}
    today = config.training_day(puzzle_mistakes._now()).isoformat()
    histories = puzzle_scan.histories(state, SOURCE)
    due = puzzle_mistakes.missed_due(list(cards), histories, today)
    missed = puzzle_mistakes.missed_today(due, sides, per_kind=MISSED_PER_SIDE)
    side, returning = puzzle_mistakes.next_place(SOURCE, SIDES, missed, histories, today)
    plan = puzzle_mistakes.deck_plan(list(cards), histories, today, cap=len(cards))
    fresh = [card_id for card_id in plan["fresh"] if sides[card_id] == SOURCE]
    fresh += _new_takes([card for card in cards.values() if card["kind"] == TAKE], histories)
    of_side = [card_id for card_id in fresh if sides[card_id] == side]
    ready = [returning] if returning else of_side or fresh or plan["due"]
    if not ready:
        return None
    return {**cards[ready[0]], "source": SOURCE, "phase": puzzle_safety.ASK}


def day_status(state: dict, today: datetime.date | None = None) -> dict:
    return puzzle_safety.goal_status(state, SOURCE, daily_goal(), today or config.training_day(puzzle_mistakes._now()))


def served(puzzle: dict, state: dict) -> dict:
    moves, boards = puzzle_safety.replay(chess.Board(puzzle["fen"]), puzzle["line"])
    us = puzzle["reviewed_side"] == "white"
    return {
        **{k: puzzle[k] for k in (
            "id", "source", "fen", "kind", "question", "game_id", "reviewed_side", "ply", "game_url", "badge",
        )},
        "side_to_move": puzzle["reviewed_side"],
        "words": [move_text(board, move, us) for board, move in zip(boards, moves)],
        "day": day_status(state),
    }


def _deck_accepts(card: dict, uci: str) -> bool:
    if engine.busy() or not _CHECK_LOCK.acquire(blocking=False):
        return False
    accepted = False

    def check():
        nonlocal accepted
        try:
            verdict = puzzle_flow._mistake_verdict(card, uci, engine_ok=True)
            accepted = bool(verdict) and puzzle_mistakes.is_solved(card, verdict)
        except Exception:
            accepted = False
        finally:
            _CHECK_LOCK.release()

    worker = threading.Thread(target=check, daemon=True)
    try:
        worker.start()
    except RuntimeError:
        _CHECK_LOCK.release()
        return False
    worker.join(puzzle_scan.CHECK_SECONDS)
    return accepted


def answer(prog, call: str, value: str | None, *, engine_ok: bool = False) -> dict:
    puzzle = prog.puzzle
    if puzzle["phase"] != puzzle_safety.ASK:
        return {"error": "This card is already answered."}
    if call == NONE and puzzle["kind"] == TAKE:
        value = NONE
    elif call != puzzle["kind"] or not value:
        return {"error": "Answer the question on this card."}
    now = puzzle_mistakes._now()
    secs = round(time.time() - prog.started_at, 1)
    if call == NONE:
        ok = puzzle["expected"] == NONE
    elif call in (HANGING, TAKE):
        if value not in chess.SQUARE_NAMES:
            return {"error": "Tap a square."}
        ok = value in puzzle["accepted" if call == TAKE else "squares"]
    else:
        board = chess.Board(puzzle["final_fen"])
        try:
            move = chess.Move.from_uci(value)
        except ValueError:
            return {"error": "Tap the starting square and then the destination."}
        if not move or move.drop:
            return {"error": "Tap two different squares."}
        if not move.promotion and board.piece_type_at(move.from_square) == chess.PAWN and value[3] in "18":
            move.promotion = chess.QUEEN
            value = move.uci()
        card = {"fen": puzzle["final_fen"], "moves": [puzzle["expected"]], "accept_swing": puzzle["accept_swing"]}
        ok = move in board.legal_moves and (
            puzzles.validate_step(card, 0, value)["correct"] or (engine_ok and _deck_accepts(card, value))
        )
    attempt = {
        "at": now.isoformat(timespec="seconds"), "ok": ok, "kind": puzzle["kind"], "answer": value,
        "expected": puzzle["expected"], "secs": secs,
    }
    if puzzle["kind"] == TAKE:
        attempt["plies"] = puzzle["plies"]

    def record(state):
        if not prog.scored:
            puzzle_scan._file(state, SOURCE, puzzle["id"], attempt)
            puzzle.update(phase=puzzle_safety.DONE, attempt=attempt)
            prog.scored = prog.finished = True

    puzzle_rating.update_state(record)
    return result(puzzle)


def _piece_text(board: chess.Board, square: str) -> str:
    piece = board.piece_type_at(chess.parse_square(square))
    assert piece is not None
    return square if piece == chess.PAWN else chess.piece_symbol(piece).upper() + square


def result(puzzle: dict) -> dict:
    attempt = puzzle["attempt"]
    expected = attempt["expected"]
    board = chess.Board(puzzle["final_fen"])
    ucis = list(puzzle["line"])
    reply = None
    if attempt["kind"] == REPLY:
        reply = attempt["answer"] if attempt["ok"] else expected
        ucis.append(reply)
        text = board.san(chess.Move.from_uci(reply))
    elif attempt["kind"] == TAKE:
        takers = " or ".join(_piece_text(board, square) for square in puzzle["squares"])
        text = f"{takers} takes back" if takers else "nothing can take back"
    else:
        text = _piece_text(board, expected)
    return {
        "phase": puzzle["phase"], "ok": attempt["ok"], "answer": attempt["answer"], "expected": expected,
        "headline": "Right." if attempt["ok"] else f"Not quite: {text}.",
        "line": {"base": puzzle["fen"], "ucis": ucis, "sans": lines.pv_to_san(chess.Board(puzzle["fen"]), ucis)},
        "marks": {"move": reply, "squares": puzzle["squares"]},
        "day": day_status(puzzle_rating.load_state()),
    }


def stats(state: dict) -> dict:
    firsts = puzzle_scan.first_attempts(puzzle_scan.histories(state, SOURCE))
    takes = [a for a in firsts if a["kind"] == TAKE]
    others = [a for a in firsts if a["kind"] != TAKE]
    lines_out = []
    if others:
        totals = Counter(a["kind"] for a in others)
        right = Counter(a["kind"] for a in others if a["ok"])
        split = " · ".join(f"{kind} {right[kind]}/{totals[kind]}" for kind in (HANGING, REPLY))
        lines_out.append(f"Line vision: right {right.total()}/{len(others)} ({split})")
    if takes:
        totals = Counter(a["plies"] for a in takes)
        right = Counter(a["plies"] for a in takes if a["ok"])
        shortest, *longer = [f"{right[plies]}/{totals[plies]} at {plies}" for plies in sorted(totals)]
        lines_out.append("Take back: right " + " · ".join([f"{shortest} half-moves", *longer]))
    return {"n": len(firsts), "lines": lines_out}


def attempt_docs(state: dict) -> dict:
    return puzzle_scan.quiz_attempts(state, SOURCE, pool, daily_goal)
