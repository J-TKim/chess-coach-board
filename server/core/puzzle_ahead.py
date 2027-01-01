from __future__ import annotations

import sys
import threading
from dataclasses import dataclass, field
from typing import Callable, Optional

import chess

from server import config
from server.insights.tagger import play

from . import engine

THREAD_NAME = "chess-ahead"
QUICK_DEPTH = 8
_IDLE_SECONDS = 0.05
_PAUSE_SECONDS = 1.0


@dataclass
class Place:
    fen: str
    moves: list[str]
    limits: dict = field(default_factory=dict)
    itself: bool = True
    found: Optional[dict[str, engine.AnalysisResult]] = None


@dataclass(eq=False)
class _Look:
    place: Place
    turn: tuple[int, int]
    uci: Optional[str] = None
    quick: bool = False
    aside: threading.Event = field(default_factory=threading.Event)


def likely_first(place: Place, **stops) -> list[str]:
    if len(place.moves) < 2:
        return place.moves
    count = chess.Board(place.fen).legal_moves.count()
    quick = engine.analyse(place.fen, depth=QUICK_DEPTH, multipv=count, **stops)
    ranks = {line.pv_uci[0]: rank for rank, line in enumerate(quick.lines) if line.pv_uci}
    return sorted(place.moves, key=lambda uci: ranks.get(uci, count))


class SearchAhead:
    def __init__(self, places: Callable[[], list[Place]], stop: threading.Event, free: Callable[[], bool]) -> None:
        self._places = places
        self._stop = stop
        self._free = free
        self._change = threading.Condition()
        self._looks: list[_Look] = []
        self._running: list[_Look] = []
        self._dropped: Optional[str] = None
        self._over = False

    def start(self) -> None:
        self._start_thread(self._begin)

    def _start_thread(self, work: Callable[[], None]) -> None:
        threading.Thread(target=self._guarded, args=(work,), name=THREAD_NAME, daemon=True).start()

    def first(self, uci: str) -> None:
        with self._change:
            self._dropped = uci
            moves = [look for look in self._running if look.uci]
            if moves and any(self._is_dropped(look) for look in self._looks):
                moves[-1].aside.set()

    def leave(self) -> None:
        with self._change:
            self._over = True
            for look in self._running:
                look.aside.set()
            self._change.notify_all()

    def _guarded(self, work: Callable[[], None]) -> None:
        try:
            work()
        except Exception as exc:
            with self._change:
                told, self._over = self._over, True
            if not told:
                print(f"[chess-engine] could not search ahead: {exc!r}", file=sys.stderr, flush=True)

    def _begin(self) -> None:
        looks = []
        for index, place in enumerate(self._places()):
            if place.itself:
                looks.append(_Look(place, (index, -2)))
            if place.moves:
                looks.append(_Look(place, (index, -1), quick=True))
        if not looks:
            return
        with self._change:
            self._looks = looks
        for _ in range(1, config.ENGINE_POOL_SIZE):
            self._start_thread(self._work)
        self._work()

    def _work(self) -> None:
        while self._may_search() and (look := self._next()) is not None:
            found: list[_Look] = []
            try:
                found = self._search(look)
            except engine.SearchStopped:
                found = [look] if look.aside.is_set() else []
            finally:
                with self._change:
                    self._running.remove(look)
                    self._looks += found
                    self._change.notify_all()

    def _may_search(self) -> bool:
        while not self._free():
            if self._stop.wait(_PAUSE_SECONDS):
                return False
        return True

    def _next(self) -> Optional[_Look]:
        with self._change:
            while self._looks or self._running:
                if self._over or self._stop.is_set():
                    return None
                look = min(self._looks, key=lambda look: (not self._is_dropped(look), look.turn), default=None)
                if look is not None and not self._comes_later(look):
                    self._looks.remove(look)
                    look.aside = threading.Event()
                    self._running.append(look)
                    return look
                self._change.wait(_IDLE_SECONDS)
        return None

    def _comes_later(self, look: _Look) -> bool:
        return any(running.quick and running.turn[0] < look.turn[0] for running in self._running)

    def _is_dropped(self, look: _Look) -> bool:
        return look.uci is not None and look.uci == self._dropped

    def _search(self, look: _Look) -> list[_Look]:
        place = look.place
        if look.quick:
            moves = likely_first(place, stop=self._stop, aside=look.aside)
            return [_Look(place, (look.turn[0], rank), uci) for rank, uci in enumerate(moves)]
        fen = play(chess.Board(place.fen), [chess.Move.from_uci(look.uci)]).fen() if look.uci else place.fen
        result = engine.analyse(fen, **place.limits, stop=self._stop, aside=look.aside)
        if place.found is not None and result.lines and result.best.pv_uci:
            place.found[fen] = result
        return []
