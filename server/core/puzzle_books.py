from __future__ import annotations

import functools
import json
import os
import sys
import time

import chess

from server import config
from server.insights import dataset, explainer
from server.insights.tagger import legal_prefix

from . import puzzle_flow, puzzle_mistakes, puzzle_rating, puzzle_safety, puzzle_scan, puzzles

SOURCE = "books"
BOOKS_FILE = "books.jsonl"
MISSING = f"No problems found in puzzles/{BOOKS_FILE}."
ALL_SOLVED = "You have solved every problem. Choose a chapter to practise it again."
STILL_WINS = "That wins too, but there is better."
GOALS = ("win", "draw")


def books_path() -> str:
    return os.path.join(config._puzzle_dir(), BOOKS_FILE)


def _text(record: dict, key: str) -> str:
    value = record[key]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"no text in {key}")
    return value


def _card(record: dict) -> dict:
    board = chess.Board(_text(record, "fen"))
    if not board.is_valid():
        raise ValueError("not a position of a game")
    moves, boards = puzzle_safety.replay(board, record["moves"])
    if not moves or len(moves) < len(record["moves"]):
        raise ValueError("no moves or an illegal move")
    if len(moves) % 2 == 0 and not boards[-1].is_game_over():
        raise ValueError("the last move is theirs and the game goes on")
    others = {
        key: {2 * turn: list(found) for turn, found in enumerate(record.get(key) or [])} for key in ("also", "wins")
    }
    if not all(
        legal_prefix(boards[ply], [uci]) for turns in others.values() for ply, found in turns.items() for uci in found
    ):
        raise ValueError("another good move is illegal")
    goal = record.get("goal")
    if goal is not None and goal not in GOALS:
        raise ValueError("an unknown goal")
    ucis = [move.uci() for move in moves]
    if not puzzles.only_queens(ucis[::2]):
        raise ValueError("a promotion to another piece than a queen")
    own = len(ucis) - 1 + len(ucis) % 2
    return {
        "id": f"{SOURCE}-{_text(record, 'id')}", "source": SOURCE, "start": 0, "fen": board.fen(), "themes": [],
        "side_to_move": chess.COLOR_NAMES[board.turn], "moves": ucis[:own], "last_reply": ucis[own:], "goal": goal,
        **others,
    }


@functools.lru_cache(maxsize=1)
def _load(path: str, key: tuple[int, int] | None) -> tuple[dict[str, dict], list[dict]]:
    cards: dict[str, dict] = {}
    books: dict[str, dict[str, list[str]]] = {}
    with open(path, "rb") as fh:
        for number, line in enumerate(fh, 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
                card, book, chapter = _card(record), _text(record, "book"), _text(record, "chapter")
                if card["id"] in cards:
                    raise ValueError("the id stands in an earlier line")
            except (ValueError, KeyError, TypeError, IndexError) as exc:
                print(f"[chess-books] line {number} left out: {exc!r}", file=sys.stderr, flush=True)
                continue
            cards[card["id"]] = card
            books.setdefault(book, {}).setdefault(chapter, []).append(card["id"])
    chapters = [
        {"id": f"{book}: {title}", "book": book, "title": title, "cards": ids}
        for book, found in books.items() for title, ids in found.items()
    ]
    return cards, chapters


def _shelf() -> tuple[dict[str, dict], list[dict]]:
    path = books_path()
    try:
        return _load(path, dataset._file_key(path))
    except OSError:
        return {}, []


def find(card_id: str) -> dict | None:
    return _shelf()[0].get(card_id)


def attempt_docs(state: dict) -> dict:
    docs = puzzle_scan.quiz_docs(state, SOURCE, "kind")
    _, chapters = _shelf()
    records = {
        card_id: {"id": card_id, "book": chapter["book"], "chapter": chapter["title"], "place": place}
        for chapter in chapters
        for place, card_id in enumerate(chapter["cards"], 1)
    }
    return {"mode": SOURCE, "docs": docs, "records": records, "queue": {}}


def _last_tries(state: dict) -> dict[str, dict]:
    ordered = {
        card_id: puzzle_mistakes._ordered_history(history)
        for card_id, history in puzzle_scan.histories(state, SOURCE).items()
    }
    return {card_id: history[-1] for card_id, history in ordered.items() if history}


def _solved(last: dict[str, dict], card_id: str) -> bool:
    return card_id in last and last[card_id]["ok"]


def _statuses(chapters: list[dict], last: dict[str, dict]) -> list[dict]:
    return [
        {
            "id": chapter["id"], "title": chapter["title"],
            "done": sum(_solved(last, card_id) for card_id in chapter["cards"]), "total": len(chapter["cards"]),
        }
        for chapter in chapters
    ]


def _totals(statuses: list[dict]) -> dict:
    return {key: sum(status[key] for status in statuses) for key in ("done", "total")}


def _next_open(statuses: list[dict], number: int) -> dict | None:
    others = [*statuses[number + 1:], *statuses[:number]]
    return next((status for status in others if status["done"] < status["total"]), None)


def overview(state: dict) -> dict:
    _, chapters = _shelf()
    statuses = _statuses(chapters, _last_tries(state))
    books: dict[str, list[dict]] = {}
    for chapter, status in zip(chapters, statuses):
        books.setdefault(chapter["book"], []).append(status)
    return {**_totals(statuses), "books": [{"title": title, "chapters": found} for title, found in books.items()]}


def next_card(state: dict, chosen: str | None, prog) -> dict | None:
    cards, chapters = _shelf()
    last = _last_tries(state)
    served_last = state["books_open"]
    here = next((number for number, chapter in enumerate(chapters) if served_last in chapter["cards"]), 0)
    numbers = {chapter["id"]: number for number, chapter in enumerate(chapters)}
    if chosen in numbers:
        here = numbers[chosen]
    elif all(_solved(last, card_id) for card_id in chapters[here]["cards"]):
        following = _next_open(_statuses(chapters, last), here)
        if following is None:
            return None
        here = numbers[following["id"]]
    ids = chapters[here]["cards"]
    start = ids.index(served_last) if served_last in ids else 0

    def place(card_id: str) -> tuple[bool, float]:
        if card_id in last:
            return True, puzzle_mistakes._moment(last[card_id]["at"]).timestamp()
        return False, (ids.index(card_id) - start) % len(ids)

    left = [card_id for card_id in ids if not _solved(last, card_id)]
    ordered = sorted(left or ids, key=place)
    at = 0
    if prog is not None and prog.id in ordered:
        at = (ordered.index(prog.id) + 1) % len(ordered)
    return {**cards[ordered[at]], "chapters": chapters, "chapter": here, "again": not left}


def served(puzzle: dict, state: dict) -> dict:
    return {
        "id": puzzle["id"],
        "source": SOURCE,
        "side_to_move": puzzle["side_to_move"],
        "themes": puzzle["themes"],
        "your_rating": int(round(state["rating"])),
        "chapter": _statuses(puzzle["chapters"], _last_tries(state))[puzzle["chapter"]],
    }


def _store(prog) -> None:
    if prog.finished:
        return
    tried = [move["uci"] for move in prog.tried]
    if prog.scored:
        puzzle_flow.store_proof(prog.puzzle, {"tried": tried})
        return
    at = puzzle_rating._now().isoformat(timespec="seconds")
    ok = not prog.failed and not prog.hints_used
    secs = prog.tried[0]["secs"] if tried else round(time.time() - prog.started_at, 1)
    attempt = {"id": f"{prog.id}@{at}", "at": at, "ok": ok, "secs": secs, "tried": tried}
    puzzle_rating.update_state(lambda state: puzzle_scan._file(state, SOURCE, prog.id, attempt))
    prog.puzzle["attempt"] = attempt
    prog.scored = True


def _finish(prog) -> list[dict]:
    _store(prog)
    prog.finished = True
    return _statuses(prog.puzzle["chapters"], _last_tries(puzzle_rating.load_state(read_only=True)))


def _answers(puzzle: dict, ply: int) -> dict[str, dict]:
    right, expected = puzzles.right_answers(puzzle, ply), puzzle["moves"][ply]
    if puzzle["last_reply"] and right[expected]["is_complete"]:
        right[expected] = {**right[expected], "opponent_reply_uci": puzzle["last_reply"][0]}
    return {
        **dict.fromkeys(puzzle["wins"].get(ply, ()), {**puzzles.WRONG, "still_wins": STILL_WINS}),
        **dict.fromkeys(puzzle["also"].get(ply, ()), puzzles.RIGHT),
        **right,
    }


def ahead(puzzle: dict, ply: int) -> list[dict]:
    return puzzles.answers_ahead(puzzle, ply, _answers)


def apply_move(prog, uci: str) -> dict:
    puzzle, ply = prog.puzzle, prog.ply_index
    fen, expected = puzzles.position_fen(puzzle, ply), puzzle["moves"][ply]
    answer = _answers(puzzle, ply).get(uci)
    prog.record_try(uci, fen, answer is not None)
    retry = {"can_retry": True, "rating": None}
    if answer is None:
        prog.failed = True
        _store(prog)
        return {**puzzles.WRONG, **retry, "clue": puzzle_flow.clue(puzzle, ply)}
    if not answer["is_complete"]:
        if prog.scored:
            _store(prog)
        if not answer["correct"]:
            return {**answer, **retry}
        prog.ply_index += 2
        return answer

    statuses = _finish(prog)
    chapter = statuses[puzzle["chapter"]]
    result = {**answer, "rating": None, "chapter": chapter, "books": _totals(statuses)}
    if uci != expected:
        result["repeat"] = f"That works too. Main line: {chess.Board(fen).san(chess.Move.from_uci(expected))}."
    if chapter["done"] == chapter["total"] and not puzzle["again"]:
        following = _next_open(statuses, puzzle["chapter"])
        result["next_chapter"] = following and {
            "id": following["id"], "title": following["title"], "cards": following["total"] - following["done"],
        }
    return result


def solution(puzzle: dict) -> dict:
    ucis = [*puzzle["moves"], *puzzle["last_reply"]]
    show = explainer.shown_line(puzzle["fen"], ucis, puzzle["side_to_move"])
    return {"solve_fen": puzzle["fen"], "solution_uci": ucis, "solution_san": show["sans"], "show": show}


def reveal(prog) -> dict:
    prog.failed = True
    statuses = _finish(prog)
    shown = solution(prog.puzzle)
    return {
        "solution_uci": shown["solution_uci"][prog.ply_index:], "solution_san": shown["solution_san"][prog.ply_index:],
        "chapter": statuses[prog.puzzle["chapter"]], "books": _totals(statuses),
    }
