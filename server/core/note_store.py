from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timedelta, timezone
from typing import Optional

import chess

from server import config
from server.core import analysis_cache, history, puzzle_scan
from server.core.puzzle_mistakes import practice_key
from server.core.session import ReviewSession

NOTES_FILE = "notes.jsonl"
COACH_NOTES_FILE = "coach-notes.jsonl"
CHECK_FIELDS = ("feedback", "covered", "skipped", "facts")
STEP_FIELDS = ("line", "marks", "text")
STEPS_MAX = 6
TITLE_MAX_CHARS = 40
TEXT_MAX_CHARS = 130
MARK = re.compile(r"(green|red|yellow) ([a-h][1-8])([a-h][1-8])?")
LONE_SURROGATE = re.compile("[\ud800-\udfff]")
_LOCK = threading.Lock()


def _path(file_name: str) -> str:
    return os.path.join(config.DATA_DIR, file_name)


def note_key(sess: ReviewSession, ply: int) -> str:
    return practice_key(history._game_id(sess), sess.player, ply)


def own_move_node(sess: ReviewSession, ply: int) -> dict:
    node = sess.timeline[ply - 1] if 1 <= ply < len(sess.timeline) else {}
    if not node.get("move_uci") or node.get("color") != sess.player:
        raise ValueError("Notes are for the reviewed player's own moves.")
    return node


def _latest(file_name: str) -> dict[str, dict]:
    latest: dict[str, dict] = {}
    try:
        with open(_path(file_name), "rb") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    note = json.loads(line)
                except ValueError:
                    continue
                if isinstance(note, dict) and note.get("key"):
                    latest[note["key"]] = note
    except FileNotFoundError:
        return {}
    return latest


def get(sess: ReviewSession, file_name: str = NOTES_FILE) -> list[dict]:
    game_id = history._game_id(sess)
    notes = [
        note
        for note in _latest(file_name).values()
        if note.get("game_id") == game_id and note.get("side") == sess.player
        and (note.get("note") or note.get("steps"))
    ]
    return sorted(notes, key=lambda note: note["ply"])


def coach_title(key: str) -> Optional[str]:
    return _latest(COACH_NOTES_FILE).get(key, {}).get("title") or None


def _entry(sess: ReviewSession, ply: int, node: dict, **content) -> dict:
    return {
        "key": note_key(sess, ply),
        "game_id": history._game_id(sess),
        "side": sess.player,
        "ply": ply,
        "move_san": node["move_san"],
        "fen_before": node["fen"],
        **content,
        "saved_at": history._now_iso(),
    }


def record(sess: ReviewSession, ply: int, note: str, **check) -> Optional[dict]:
    node = sess.timeline[ply - 1]
    with _LOCK:
        previous = _latest(NOTES_FILE).get(note_key(sess, ply))
        if not check and (previous or {}).get("note", "") == note:
            return previous
        entry = _entry(sess, ply, node, note=note)
        if check:
            entry.update({field: check[field] for field in CHECK_FIELDS}, checked_at=entry["saved_at"])
        puzzle_scan.append_record(_path(NOTES_FILE), entry)
    return entry


def _coach_text(value, name: str, max_chars: int) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        raise ValueError(f"{name} must be a non-empty string.")
    if len(text) > max_chars:
        raise ValueError(f"{name} has {len(text)} characters, at most {max_chars} are allowed.")
    if LONE_SURROGATE.search(text):
        raise ValueError(f"{name} has a broken character (a lone surrogate).")
    return text


def _coach_line(node: dict, line) -> tuple[list[dict], str]:
    if not isinstance(line, str):
        raise ValueError("the line must be a string like 'Bxe6 fxe6 Nxe6'.")
    board = chess.Board(node["fen"])
    moves, played = [], []
    for san in line.split():
        place = f"after {' '.join(played)}" if played else f"in the position before {node['move_san']}"
        try:
            move = board.parse_san(san)
        except chess.AmbiguousMoveError:
            raise ValueError(f"{san} is ambiguous {place}.") from None
        except ValueError:
            move = chess.Move.null()
        if not move:
            raise ValueError(f"{san} is not a legal move {place}.")
        moves.append({"uci": move.uci(), "san": board.san_and_push(move)})
        played.append(san)
    return moves, board.fen()


def _coach_mark(mark) -> dict:
    found = MARK.fullmatch(mark) if isinstance(mark, str) else None
    if not found:
        raise ValueError(
            "a mark is green, red or yellow and one or two squares, like 'green e6d8' or 'yellow e6', "
            f"not {mark!r}."
        )
    color, start, end = found.groups()
    if start == end:
        raise ValueError(f"the mark {mark!r} names the same square twice.")
    return {"from": start, "to": end, "color": color} if end else {"from": start, "color": color}


def _coach_step(node: dict, step) -> dict:
    if not isinstance(step, dict):
        raise ValueError("a step must be an object with 'text' and, if needed, 'line' and 'marks'.")
    unknown = [field for field in step if field not in STEP_FIELDS]
    if unknown:
        raise ValueError(f"{unknown[0]!r} does not belong in a step, only 'line', 'marks' and 'text' do.")
    marks = step.get("marks") or []
    if not isinstance(marks, list):
        raise ValueError("the marks must be a list like ['green e6d8', 'yellow e6'].")
    moves, fen = _coach_line(node, step.get("line") or "")
    return {
        "text": _coach_text(step.get("text"), "the text", TEXT_MAX_CHARS),
        "moves": moves,
        "marks": [_coach_mark(mark) for mark in marks],
        "fen": fen,
    }


def save_coach_note(game_id: str, side: str, ply: int, title: str, steps: list[dict]) -> dict:
    sess = analysis_cache.read(game_id, side)
    if sess is None:
        raise ValueError(f"Game {game_id} has no saved analysis for {side}.")
    if type(ply) is not int:
        raise ValueError(f"The ply must be a whole number, not {ply!r}.")
    node = own_move_node(sess, ply)
    if not isinstance(steps, list):
        raise ValueError("The steps must be a list.")
    if len(steps) > STEPS_MAX:
        raise ValueError(f"A note has at most {STEPS_MAX} steps, not {len(steps)}.")
    stored_title = _coach_text(title, "The title", TITLE_MAX_CHARS) if steps else ""
    stored_steps = []
    for number, step in enumerate(steps, start=1):
        try:
            stored_steps.append(_coach_step(node, step))
        except ValueError as exc:
            raise ValueError(f"Step {number}: {exc}") from None
    with _LOCK:
        entry = _entry(sess, ply, node, title=stored_title, steps=stored_steps)
        puzzle_scan.append_record(_path(COACH_NOTES_FILE), entry)
    return entry


def load(since_days: Optional[int] = None) -> list[dict]:
    notes = [note for note in _latest(NOTES_FILE).values() if note.get("note")]
    if since_days and since_days > 0:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=since_days)).isoformat(timespec="seconds")
        notes = [note for note in notes if note.get("saved_at", "").replace("Z", "+00:00") >= cutoff]
    return sorted(notes, key=lambda note: note.get("saved_at", ""), reverse=True)
