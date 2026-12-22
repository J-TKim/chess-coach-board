from __future__ import annotations

import datetime
import time
from collections import Counter

import chess

from server import config

from . import lines, puzzle_mistakes, puzzle_rating, puzzle_safety, puzzle_scan, puzzle_shards, puzzles

SOURCE = "lines"
DAILY_GOAL = 10
REPLY = "reply"
QUESTION = "Your move. Where does the best move go?"
SHORTEST, START, LONGEST = 3, 4, 7
LEVEL_ANSWERS = 10
LONGER_FROM, SHORTER_TO = 8, 5
RATING_MIN, RATING_MAX = 800, 1399
LONG_FROM, LONG_RATING_MAX = 6, 1599


def move_text(board: chess.Board, move: chess.Move, us: chess.Color) -> str:
    who = "You" if board.turn == us else "They"
    return f"{who}: {board.san(move)}"


def _fits(puzzle: dict, plies: int) -> bool:
    top = LONG_RATING_MAX if plies >= LONG_FROM else RATING_MAX
    return len(puzzle["moves"]) == plies + 2 - plies % 2 and RATING_MIN <= puzzle["rating"] <= top


def line_card(puzzle: dict, plies: int) -> dict | None:
    ucis = puzzle["moves"]
    moves, boards = puzzle_safety.replay(chess.Board(puzzle["fen"]), ucis)
    shown, final, move = boards[-2 - plies], boards[-2], moves[-1]
    if move.promotion not in (None, chess.QUEEN) or not (final.is_capture(move) or final.gives_check(move)):
        return None
    if puzzle_safety.recaptured(boards, moves, len(moves) - 1) and not boards[-1].is_checkmate():
        return None
    ours = shown.copy(stack=False)
    ours.turn = final.turn
    if ours.is_pseudo_legal(move):
        return None
    return {
        "id": f"{SOURCE}-{puzzle['id']}", "source": SOURCE, "phase": puzzle_safety.ASK,
        "fen": shown.fen(), "final_fen": final.fen(), "line": ucis[-1 - plies:-1], "plies": plies,
        "kind": REPLY, "question": QUESTION, "expected": ucis[-1],
    }


def daily_goal() -> int:
    return DAILY_GOAL


def _new_firsts(histories: dict[str, list]) -> list[dict]:
    return [first for first in puzzle_scan.first_attempts(histories) if first["kind"] == REPLY and "plies" in first]


def level(histories: dict[str, list]) -> int:
    plies, right = START, []
    for first in sorted(_new_firsts(histories), key=lambda attempt: puzzle_mistakes._moment(attempt["at"]).timestamp()):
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


def _new_card(pool: list[dict], met: set[str], now: int) -> dict | None:
    for plies in sorted(range(SHORTEST, LONGEST + 1), key=lambda length: (abs(length - now), length)):
        fresh = [puzzle for puzzle in pool if _fits(puzzle, plies) and puzzle["id"] not in met]
        for puzzle in sorted(fresh, key=puzzle_safety.shuffle_key):
            if card := line_card(puzzle, plies):
                return card
    return None


def next_card(state: dict) -> dict | None:
    puzzle_shards.ensure_all_bands()
    pool = puzzles._merged_pool()
    today = config.training_day(puzzle_mistakes._now()).isoformat()
    histories = puzzle_scan.histories(state, SOURCE)
    met = {card_id.removeprefix(f"{SOURCE}-") for card_id in histories}
    known = {f"{SOURCE}-{puzzle['id']}": puzzle for puzzle in pool if puzzle["id"] in met}
    ids = [card_id for card_id in histories if card_id in known]
    missed = puzzle_mistakes.missed_today(
        puzzle_mistakes.missed_due(ids, histories, today), dict.fromkeys(ids, SOURCE),
    )
    _, returning = puzzle_mistakes.next_place(SOURCE, (SOURCE,), missed, histories, today)
    if not returning:
        if card := _new_card(pool, met.union(state["seen_ids"]), level(histories)):
            return card
        returning = next(iter(puzzle_mistakes.deck_plan(ids, histories, today)["due"]), None)
    return line_card(known[returning], histories[returning][0]["plies"]) if returning else None


def day_status(state: dict, today: datetime.date | None = None) -> dict:
    return puzzle_safety.goal_status(state, SOURCE, daily_goal(), today or config.training_day(puzzle_mistakes._now()))


def served(puzzle: dict, state: dict) -> dict:
    moves, boards = puzzle_safety.replay(chess.Board(puzzle["fen"]), puzzle["line"])
    us = boards[-1].turn
    return {
        **{k: puzzle[k] for k in ("id", "source", "fen", "kind", "question")},
        "side_to_move": chess.COLOR_NAMES[us],
        "words": [move_text(board, move, us) for board, move in zip(boards, moves)],
        "day": day_status(state),
    }


def answer(prog, call: str, value: str | None) -> dict:
    puzzle = prog.puzzle
    if puzzle["phase"] != puzzle_safety.ASK:
        return {"error": "This card is already answered."}
    if call != puzzle["kind"] or not value:
        return {"error": "Answer the question on this card."}
    now = puzzle_mistakes._now()
    secs = round(time.time() - prog.started_at, 1)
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
    card = {"fen": puzzle["final_fen"], "moves": [puzzle["expected"]]}
    attempt = {
        "at": now.isoformat(timespec="seconds"), "ok": puzzles.validate_step(card, 0, value)["correct"],
        "kind": puzzle["kind"], "answer": value, "expected": puzzle["expected"], "secs": secs, "plies": puzzle["plies"],
    }

    def record(state):
        if not prog.scored:
            puzzle_scan._file(state, SOURCE, puzzle["id"], attempt)
            puzzle.update(phase=puzzle_safety.DONE, attempt=attempt)
            prog.scored = prog.finished = True

    puzzle_rating.update_state(record)
    return result(puzzle)


def result(puzzle: dict) -> dict:
    attempt = puzzle["attempt"]
    expected = attempt["expected"]
    reply = attempt["answer"] if attempt["ok"] else expected
    text = chess.Board(puzzle["final_fen"]).san(chess.Move.from_uci(reply))
    ucis = [*puzzle["line"], reply]
    return {
        "phase": puzzle["phase"], "ok": attempt["ok"], "answer": attempt["answer"], "expected": expected,
        "headline": "Right." if attempt["ok"] else f"Not quite: {text}.",
        "line": {"base": puzzle["fen"], "ucis": ucis, "sans": lines.pv_to_san(chess.Board(puzzle["fen"]), ucis)},
        "marks": {"move": reply, "squares": []},
        "day": day_status(puzzle_rating.load_state()),
    }


def stats(state: dict) -> dict:
    firsts = _new_firsts(puzzle_scan.histories(state, SOURCE))
    lines_out = []
    if firsts:
        totals = Counter(a["plies"] for a in firsts)
        right = Counter(a["plies"] for a in firsts if a["ok"])
        shortest, *longer = [f"{right[plies]}/{totals[plies]} at {plies}" for plies in sorted(totals)]
        lines_out.append("Line vision: right " + " · ".join([f"{shortest} half-moves", *longer]))
    return {"n": len(firsts), "lines": lines_out}


def attempt_docs(state: dict) -> dict:
    found = puzzle_scan.quiz_attempts(state, SOURCE, lambda: {"cards": []}, daily_goal)
    return {**found, "queue": dict.fromkeys(found["queue"], daily_goal())}
