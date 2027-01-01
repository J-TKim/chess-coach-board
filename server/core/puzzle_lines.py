from __future__ import annotations

import datetime
import json
import os
import threading
import time
from collections import Counter
from itertools import islice
from typing import Iterator

import chess

from server import config
from server.insights import explainer
from server.insights.tagger import simple_capture

from . import lichess, lines, puzzle_mistakes, puzzle_rating, puzzle_safety, puzzle_scan, puzzles

SOURCE = "lines"
DAILY_GOAL = 10
REPLY = "reply"
QUESTION = "Your move. Where does the best move go?"
LADDER = (
    (3, -400), (3, -300), (4, -300), (4, -200), (5, -200), (5, -100), (6, -100), (6, 0), (7, 0), (7, 100),
)
START = 2
LEVEL_ANSWERS = 10
UP_FROM, DOWN_TO = 8, 5
MIN_MOVES = 4
MIX = {**puzzles._MIX, "kind": {"quiet move": 4, "capture": 3, "check": 3}}
GAMES_FILE = "line-games.jsonl"
GAME_PLIES = LADDER[-1][0] - 1
GAMES_PER_CARD = 3
RETRY_SECONDS = 60
LOADING = "Loading new cards. Try again in a moment."
UNREACHABLE = "No cards left. Lichess can't be reached."

_LOCK = threading.Lock()
_INFLIGHT = False
_RETRY_AT = 0.0


def move_text(board: chess.Board, move: chess.Move, us: chess.Color) -> str:
    who = "You" if board.turn == us else "They"
    return f"{who}: {board.san(move)}"


def _fits(puzzle: dict) -> bool:
    if len(puzzle["moves"]) < MIN_MOVES:
        return False
    setup, move = map(chess.Move.from_uci, puzzle["moves"][:2])
    board = chess.Board(puzzle["fen"])
    taken = chess.square_name(setup.to_square) if board.is_capture(setup) else None
    board.push(setup)
    return move.promotion in (None, chess.QUEEN) and not simple_capture(board, move, taken)


def line_card(puzzle: dict, game: dict, step: int) -> dict | None:
    plies = LADDER[step][0]
    setup, expected, *rest = puzzle["moves"]
    ucis = [*game["moves"], setup]
    if len(ucis) < plies or not _fits(puzzle):
        return None
    _, boards = puzzle_safety.replay(chess.Board(game["fen"]), ucis)
    shown, final = boards[-1 - plies], boards[-1]
    ours = shown.copy(stack=False)
    ours.turn = final.turn
    if ours.is_pseudo_legal(chess.Move.from_uci(expected)):
        return None
    return {
        "id": f"{SOURCE}-{puzzle['id']}", "source": SOURCE, "phase": puzzle_safety.ASK,
        "fen": shown.fen(), "final_fen": final.fen(), "line": ucis[-plies:], "plies": plies, "step": step,
        "kind": REPLY, "question": QUESTION, "expected": expected, "rest": rest,
    }


def games_path() -> str:
    return os.path.join(config._puzzle_dir(), GAMES_FILE)


def read_games() -> dict[str, dict]:
    games = {}
    try:
        with open(games_path(), "rb") as fh:
            for line in fh:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if (
                    isinstance(record, dict)
                    and isinstance(record.get("id"), str)
                    and isinstance(record.get("fen"), str)
                    and isinstance(record.get("moves"), list)
                    and all(isinstance(move, str) for move in record["moves"])
                ):
                    games[record["id"]] = record
    except FileNotFoundError:
        return {}
    return games


def game_record(puzzle: dict, sans: list[str]) -> dict:
    start = chess.Board(puzzle["fen"])
    board = chess.Board()
    try:
        for san in sans[:start.ply()]:
            board.push_san(san)
        if board == start and board.parse_san(sans[start.ply()]).uci() == puzzle["moves"][0]:
            moves = [board.pop().uci() for _ in range(min(GAME_PLIES, start.ply()))]
            return {"id": puzzle["id"], "fen": board.fen(), "moves": moves[::-1]}
    except (ValueError, IndexError):
        pass
    return {"id": puzzle["id"], "fen": puzzle["fen"], "moves": []}


def daily_goal() -> int:
    return DAILY_GOAL


def _new_firsts(histories: dict[str, list]) -> list[dict]:
    return [first for first in puzzle_scan.first_attempts(histories) if first["kind"] == REPLY and "plies" in first]


def level(histories: dict[str, list]) -> int:
    step, right = START, []
    for first in sorted(_new_firsts(histories), key=lambda attempt: puzzle_mistakes._moment(attempt["at"]).timestamp()):
        if first.get("step") != step:
            continue
        right.append(first["ok"])
        if len(right) == LEVEL_ANSWERS:
            if sum(right) >= UP_FROM:
                step = min(step + 1, len(LADDER) - 1)
            elif sum(right) <= DOWN_TO:
                step = max(step - 1, 0)
            right = []
    return step


def _ranges(
    state: dict, histories: dict[str, list], step: int, pool: list[dict] | None = None,
) -> Iterator[list[dict]]:
    met = {card_id.removeprefix(f"{SOURCE}-") for card_id in histories}.union(state["seen_ids"])
    return puzzles._ranges(state["rating"] + LADDER[step][1], (), met, pool)


def _new_card(state: dict, histories: dict[str, list], pool: list[dict], games: dict[str, dict]) -> dict | None:
    step = level(histories)

    def card(puzzle: dict) -> dict | None:
        return line_card(puzzle, games[puzzle["id"]], step)

    chosen = puzzles._draw(
        lambda: _ranges(state, histories, step, pool),
        f"{state['user_seed']}:{len(histories)}",
        MIX,
        lambda puzzle: card(puzzle) is not None,
    )
    return card(chosen) if chosen else None


def next_card(state: dict) -> dict | None:
    games = read_games()
    loaded = {puzzle["id"]: puzzle for puzzle in puzzles._merged_pool() if puzzle["id"] in games}
    known = {f"{SOURCE}-{puzzle_id}": loaded[puzzle_id] for puzzle_id in games if puzzle_id in loaded}
    today = config.training_day(puzzle_mistakes._now()).isoformat()
    histories = puzzle_scan.histories(state, SOURCE)
    ids = [card_id for card_id, history in histories.items() if card_id in known and "step" in history[0]]
    missed = puzzle_mistakes.missed_today(
        puzzle_mistakes.missed_due(ids, histories, today), dict.fromkeys(ids, SOURCE),
    )
    _, returning = puzzle_mistakes.next_place(SOURCE, (SOURCE,), missed, histories, today)
    if not returning:
        if card := _new_card(state, histories, list(known.values()), games):
            return card
        returning = next(iter(puzzle_mistakes.deck_plan(ids, histories, today)["due"]), None)
    if not returning:
        return None
    puzzle = known[returning]
    return line_card(puzzle, games[puzzle["id"]], histories[returning][0]["step"])


def _wanted(state: dict) -> dict[str, dict]:
    games = read_games()
    histories = puzzle_scan.histories(state, SOURCE)
    step = level(histories)
    goals = {(kind, phase): MIX["kind"][kind] * MIX["phase"][phase] for kind in MIX["kind"] for phase in MIX["phase"]}

    def usable(puzzle: dict) -> bool:
        return line_card(puzzle, games[puzzle["id"]], step) is not None

    for near in _ranges(state, histories, step):
        loaded = [puzzle for puzzle in near if puzzle["id"] in games]
        ready = {
            (kind, phase): len(list(puzzles._fitting(loaded, kind, {phase}, usable))) for kind, phase in goals
        }
        if sum(ready.values()) >= sum(goals.values()) / 2:
            return {}
        others = sorted((puzzle for puzzle in near if puzzle["id"] not in games), key=puzzle_safety.shuffle_key)
        wanted = []
        for (kind, phase), goal in goals.items():
            asked = GAMES_PER_CARD * max(0, goal - ready[kind, phase])
            wanted.extend(islice(puzzles._fitting(others, kind, {phase}, _fits), asked))
        if wanted:
            return {lichess._extract_game_id(puzzle["game_url"]): puzzle for puzzle in wanted}
    return {}


def _load_games() -> None:
    wanted = _wanted(puzzle_rating.load_state(read_only=True))
    if not wanted:
        return
    found = lichess.fetch_moves(wanted)
    if wanted.keys().isdisjoint(found):
        raise lichess.LichessError("Lichess returned none of the games.")
    for record in [game_record(puzzle, found.get(game_id, [])) for game_id, puzzle in wanted.items()]:
        puzzle_scan.append_record(games_path(), record)


def _load_games_worker() -> None:
    global _INFLIGHT, _RETRY_AT
    try:
        _load_games()
    except Exception:
        _RETRY_AT = time.monotonic() + RETRY_SECONDS
    finally:
        with _LOCK:
            _INFLIGHT = False


def ensure_games() -> bool:
    global _INFLIGHT
    if not config.PUZZLE_DOWNLOAD:
        return False
    with _LOCK:
        if _INFLIGHT:
            return True
        if time.monotonic() < _RETRY_AT:
            return False
        _INFLIGHT = True
    threading.Thread(target=_load_games_worker, daemon=True).start()
    return True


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
    attempt = {
        "at": now.isoformat(timespec="seconds"), "ok": value == puzzle["expected"], "kind": puzzle["kind"],
        "answer": value, "expected": puzzle["expected"], "secs": secs, "plies": puzzle["plies"], "step": puzzle["step"],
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
    final, plies = chess.Board(puzzle["final_fen"]), puzzle["plies"]
    text = final.san(chess.Move.from_uci(expected))
    ucis = [*puzzle["line"], expected, *puzzle["rest"]]
    sans = lines.pv_to_san(chess.Board(puzzle["fen"]), ucis, max_plies=len(ucis))
    line = {"base": puzzle["fen"], "ucis": ucis, "sans": sans}
    best = explainer.shown_line(puzzle["final_fen"], [expected, *puzzle["rest"]], chess.COLOR_NAMES[final.turn])
    return {
        "phase": puzzle["phase"], "ok": attempt["ok"], "answer": attempt["answer"], "expected": expected,
        "headline": "Right." if attempt["ok"] else f"Not quite: {text}.",
        "line": line,
        "show": {
            **line,
            "scenes": [
                {"label": f"After {plies} moves", "plies": plies},
                {"label": "Your move" if attempt["ok"] else "Best move", "plies": plies + 1},
            ],
            "story": best["story"],
        },
        "marks": {"move": expected, "squares": []},
        "day": day_status(puzzle_rating.load_state(read_only=True)),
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
    found = puzzle_scan.quiz_attempts(state, SOURCE, lambda: {"cards": []})
    return {**found, "queue": dict.fromkeys(found["queue"], daily_goal())}
