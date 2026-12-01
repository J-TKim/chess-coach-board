from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timedelta, timezone
from typing import Optional

from server import config
from server.core import history
from server.core.puzzle_mistakes import practice_key
from server.core.session import ReviewSession

CHECK_FIELDS = ("feedback", "covered", "skipped", "facts")
_LOCK = threading.Lock()


def _path() -> str:
    return os.path.join(config.DATA_DIR, "notes.jsonl")


def note_key(sess: ReviewSession, ply: int) -> str:
    return practice_key(history._game_id(sess), sess.player, ply)


def _latest() -> dict[str, dict]:
    latest: dict[str, dict] = {}
    try:
        with open(_path(), encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    note = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(note, dict) and note.get("key"):
                    latest[note["key"]] = note
    except FileNotFoundError:
        return {}
    return latest


def get(sess: ReviewSession) -> list[dict]:
    game_id = history._game_id(sess)
    notes = [
        note
        for note in _latest().values()
        if note.get("game_id") == game_id and note.get("side") == sess.player and note.get("note")
    ]
    return sorted(notes, key=lambda note: note["ply"])


def record(sess: ReviewSession, ply: int, note: str, **check) -> Optional[dict]:
    node = sess.timeline[ply - 1]
    key = note_key(sess, ply)
    with _LOCK:
        previous = _latest().get(key)
        if not check and (previous or {}).get("note", "") == note:
            return previous
        now = history._now_iso()
        entry = {
            "key": key,
            "game_id": history._game_id(sess),
            "side": sess.player,
            "ply": ply,
            "move_san": node["move_san"],
            "fen_before": node["fen"],
            "note": note,
            "saved_at": now,
        }
        if check:
            entry.update({field: check[field] for field in CHECK_FIELDS}, checked_at=now)
        path = _path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def load(since_days: Optional[int] = None) -> list[dict]:
    notes = [note for note in _latest().values() if note.get("note")]
    if since_days and since_days > 0:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=since_days)).isoformat(timespec="seconds")
        notes = [note for note in notes if note.get("saved_at", "").replace("Z", "+00:00") >= cutoff]
    return sorted(notes, key=lambda note: note.get("saved_at", ""), reverse=True)
