from __future__ import annotations

import json
import os
import re
import secrets
import tempfile
import threading
from contextlib import suppress
from pathlib import Path

import chess

from server import config

MAX_BYTES = 25 * 1024 * 1024
_ID = re.compile("[0-9a-f]{16}")
_WRITE_LOCK = threading.Lock()


def _folder() -> Path:
    return Path(config._puzzle_dir()) / "book-photos"


def enabled() -> bool:
    return _folder().is_dir()


def _write(path: Path, data: bytes | bytearray) -> None:
    fd, tmp = tempfile.mkstemp(suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        with suppress(OSError):
            os.remove(tmp)
        raise


def store(data: bytearray) -> str:
    photo_id = secrets.token_hex(8)
    _write(_folder() / f"{photo_id}.photo", data)
    return photo_id


def state(photo_id: str) -> dict | None:
    if not _ID.fullmatch(photo_id):
        return None
    base = _folder() / photo_id
    done = base.with_suffix(".done.json")
    if done.is_file():
        return {"state": "done", **json.loads(done.read_bytes())}
    if base.with_suffix(".add.json").is_file():
        return {"state": "adding"}
    read = base.with_suffix(".read.json")
    if read.is_file():
        return json.loads(read.read_bytes())
    if base.with_suffix(".photo").is_file():
        return {"state": "waiting"}
    return None


def _validate(boards: list[dict], numbers: set[str]) -> None:
    if not boards:
        raise ValueError("Select at least one problem.")
    seen = set()
    for board in boards:
        number = board["number"]
        if number not in numbers:
            raise ValueError("Choose only problems found in this photo.")
        if number in seen:
            raise ValueError(f"Select {number} only once.")
        seen.add(number)
        try:
            valid = chess.Board(board["fen"]).is_valid()
        except ValueError:
            valid = False
        if not valid:
            raise ValueError(f"{number} is not a possible position. Check its pieces and the side to move.")


def add(photo_id: str, boards: list[dict]) -> dict | None:
    with _WRITE_LOCK:
        current = state(photo_id)
        if current is None:
            return None
        if current["state"] != "read":
            raise RuntimeError("There is nothing left to add from this photo.")
        _validate(boards, {b["number"] for b in current["boards"]})
        _write(_folder() / f"{photo_id}.add.json", json.dumps({"boards": boards}).encode())
        return {"state": "adding"}
