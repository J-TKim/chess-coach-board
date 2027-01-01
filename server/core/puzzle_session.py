"""In-memory state for the puzzle currently being solved.

A process singleton, mirroring `session.py`'s ReviewSession, so the board and a future MCP tool
share one "current puzzle". Holds the puzzle plus solve progress (which ply the solver is on,
attempts, whether hints were used, and whether it has already been failed/scored).
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import Iterator, Optional

from . import puzzle_rating
from .puzzle_ahead import SearchAhead


class PuzzleProgress:
    """The puzzle in front of the user right now + how the attempt is going."""

    def __init__(self, puzzle: dict) -> None:
        self.puzzle: dict = puzzle
        self.ply_index: int = puzzle.get("start", 1)  # as a rule moves[0] is the auto-played setup
        self.attempts: int = 0
        # Every move the solver submitted, in order: {uci, fen_before, correct, ply_index, secs}. Lets the
        # coach discuss what the player actually tried (engine-grounded), not just the failing move.
        self.tried: list[dict] = []
        self.hints_used: int = 0
        self.failed: bool = False  # the solver played at least one wrong move (rating already lost)
        self.scored: bool = False  # guard so one puzzle moves the rating at most once
        self.finished: bool = False  # solving is over (solved, or the solution was revealed)
        self.started_at: float = time.time()
        self.stop = threading.Event()
        self.search: Optional[SearchAhead] = None
        self.judging = threading.Lock()
        self.answers: dict[float, tuple[dict, bytes]] = {}

    @property
    def id(self) -> str:
        return self.puzzle.get("id", "")

    @property
    def first_try(self) -> bool:
        return self.attempts == 0 and self.hints_used == 0

    def record_try(self, uci: str, fen_before: str, correct: bool) -> None:
        self.tried.append({
            "uci": uci,
            "fen_before": fen_before,
            "correct": correct,
            "ply_index": self.ply_index,
            "secs": round(time.time() - self.started_at, 1),
        })

    @contextmanager
    def all_or_nothing(self) -> Iterator[None]:
        with self.judging:
            puzzle = {key: value.copy() if isinstance(value, list) else value for key, value in self.puzzle.items()}
            before = {**vars(self), "puzzle": puzzle, "tried": self.tried.copy()}
            try:
                yield
            except puzzle_rating.StateError:
                vars(self).update(before)
                raise


_CURRENT: Optional[PuzzleProgress] = None


def _change_to(prog: Optional[PuzzleProgress]) -> None:
    global _CURRENT
    left, _CURRENT = _CURRENT, prog
    if left is not None:
        left.stop.set()


def set_current(puzzle: dict) -> PuzzleProgress:
    prog = PuzzleProgress(puzzle)
    if _CURRENT is not None and _CURRENT.id == prog.id:
        prog.judging, prog.answers = _CURRENT.judging, _CURRENT.answers
    _change_to(prog)
    return prog


def get_current() -> Optional[PuzzleProgress]:
    return _CURRENT


def clear_current() -> None:
    _change_to(None)
