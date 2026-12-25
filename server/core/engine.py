"""Stockfish engine pool with reproducible, cached, fixed-depth analysis.

Design notes:
- Engine processes are *reused*, never spawned per call (a bounded pool guarded by a
  lock). Spawning Stockfish per request is the main performance trap.
- Analysis is at fixed depth so results are reproducible, and cached by
  (fen, depth, multipv) so repeat calls are free and deterministic.
"""
from __future__ import annotations

import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from itertools import pairwise
from queue import Empty, Queue

import chess
import chess.engine

from server import config
from server.core.evaluation import win_percent_from_score


# The eval cache lives for the whole (up to 24h) server session and gains an entry per position,
# depth and multipv the board explores, so bound it. Oldest entries go first (dicts keep order).
_CACHE_MAX = 50_000
_TAKE_POLL_SECONDS = 1.0
_STOPPABLE_POLL_SECONDS = 0.02
STORE_FILE = "engine-cache.jsonl"
_STORE_KEY = ("engine", "threads", "hash_mb", "depth", "multipv", "fen")


@dataclass
class EngineLine:
    """One principal variation from the engine, side-to-move relative."""

    cp: int | None  # centipawns (None if mate)
    mate: int | None  # mate-in-N (None if cp)
    pv_uci: list[str] = field(default_factory=list)

    @property
    def win_percent(self) -> float:
        return win_percent_from_score(self.cp, self.mate)


@dataclass
class AnalysisResult:
    """Result of analysing one FEN. lines[0] is the best line."""

    fen: str
    depth: int
    lines: list[EngineLine]

    @property
    def best(self) -> EngineLine:
        return self.lines[0]


class SearchStopped(Exception):
    pass


class _EnginePool:
    """A tiny bounded pool of reusable SimpleEngine processes."""

    def __init__(self) -> None:
        self._pool: Queue[chess.engine.SimpleEngine] = Queue()
        self._lock = threading.Lock()
        self._started = False
        self._cache: dict[tuple[str, int, int], AnalysisResult] = {}
        self._identity: tuple[str, int, int] | None = None
        self._store_lock = threading.Lock()
        self._store_path: str | None = None
        self._store_read = 0
        self._store: dict[tuple, list[EngineLine]] = {}

    def _spawn_one(self) -> chess.engine.SimpleEngine:
        """Start and configure one Stockfish process."""
        try:
            eng = chess.engine.SimpleEngine.popen_uci(config.STOCKFISH_PATH)
        except FileNotFoundError as exc:
            raise RuntimeError(config.stockfish_install_hint()) from exc
        try:
            eng.configure({"Threads": config.ENGINE_THREADS, "Hash": config.ENGINE_HASH_MB})
            self._identity = (eng.id.get("name", "unknown"), config.ENGINE_THREADS, config.ENGINE_HASH_MB)
        except BaseException:
            _quit(eng)
            raise
        return eng

    def _ensure_started(self) -> None:
        if self._started:
            return
        with self._lock:
            if self._started:
                return
            size = max(1, config.ENGINE_POOL_SIZE)
            engines: list[chess.engine.SimpleEngine] = []
            try:
                with ThreadPoolExecutor(max_workers=size) as starters:
                    for start in [starters.submit(lambda: engines.append(self._spawn_one())) for _ in range(size)]:
                        start.result()
            except BaseException:
                for eng in engines:
                    _quit(eng)
                raise
            for eng in engines:
                self._pool.put(eng)
            self._started = True

    def _take(self, stop: threading.Event | None) -> tuple[Queue[chess.engine.SimpleEngine], chess.engine.SimpleEngine]:
        while stop is None or not stop.is_set():
            self._ensure_started()
            pool = self._pool
            try:
                return pool, pool.get(timeout=_TAKE_POLL_SECONDS if stop is None else _STOPPABLE_POLL_SECONDS)
            except Empty:
                continue
        raise SearchStopped

    def any_free(self) -> bool:
        return not self._started or not self._pool.empty()

    def _give_back(self, pool: Queue[chess.engine.SimpleEngine], eng: chess.engine.SimpleEngine) -> None:
        with self._lock:
            if pool is self._pool:
                pool.put(eng)
                return
        _quit(eng)

    def _replace(self, pool: Queue[chess.engine.SimpleEngine], eng: chess.engine.SimpleEngine) -> None:
        try:
            _quit(eng)
            eng = self._spawn_one()
        finally:
            self._give_back(pool, eng)

    def _load_store(self) -> None:
        path = store_path()
        if path != self._store_path:
            self._store, self._store_path, self._store_read = {}, path, 0
        try:
            size = os.path.getsize(path)
            if size < self._store_read:
                self._store, self._store_read = {}, 0
            if size == self._store_read:
                return
            with open(path, "rb") as fh:
                fh.seek(self._store_read)
                chunk = fh.read(size - self._store_read)
        except OSError:
            return
        complete = chunk.rfind(b"\n") + 1
        for raw in chunk[:complete].splitlines():
            entry = _stored_entry(raw)
            if entry is not None:
                self._store.setdefault(*entry)
        self._store_read += complete

    def _store_key(self, fen: str, depth: int, multipv: int) -> tuple:
        identity = self._identity
        assert identity is not None
        return (*identity, depth, multipv, fen)

    def _stored(self, fen: str, depth: int, multipv: int) -> AnalysisResult | None:
        with self._store_lock:
            self._load_store()
            lines = self._store.get(self._store_key(fen, depth, multipv))
        if lines is None:
            return None
        return AnalysisResult(fen=fen, depth=depth, lines=list(lines))

    def _persist(self, result: AnalysisResult, multipv: int) -> None:
        key = self._store_key(result.fen, result.depth, multipv)
        lines = [EngineLine(cp=line.cp, mate=line.mate, pv_uci=list(line.pv_uci)) for line in result.lines]
        entry = {
            **dict(zip(_STORE_KEY, key)),
            "lines": [{"cp": line.cp, "mate": line.mate, "pv_uci": line.pv_uci} for line in lines],
        }
        text = json.dumps(entry) + "\n"
        with self._store_lock:
            self._load_store()
            if key in self._store:
                return
            store_file = self._store_path
            assert store_file is not None
            try:
                os.makedirs(os.path.dirname(store_file), exist_ok=True)
                with open(store_file, "ab+") as fh:
                    fh.seek(0, os.SEEK_END)
                    if fh.tell():
                        fh.seek(-1, os.SEEK_END)
                        if fh.read(1) != b"\n":
                            text = "\n" + text
                    fh.write(text.encode("utf-8"))
            except OSError:
                return
            self._store[key] = lines

    def stored_count(self) -> int:
        with self._store_lock:
            self._load_store()
            return len(self._store)

    def _remember(self, key: tuple[str, int, int], result: AnalysisResult) -> None:
        self._cache[key] = result
        if len(self._cache) > _CACHE_MAX:
            for old_key in list(self._cache)[: _CACHE_MAX // 10]:
                self._cache.pop(old_key, None)

    def _known(self, key: tuple[str, int, int]) -> AnalysisResult | None:
        result = self._cache.get(key)
        if result is None:
            self._ensure_started()
            result = self._stored(*key)
            if result is not None:
                self._remember(key, result)
        return result

    def analyse(
        self,
        fen: str,
        *,
        depth: int = config.DEFAULT_DEPTH,
        multipv: int = 1,
        persist: bool = False,
        seconds: float | None = None,
        threads: int | None = None,
        stop: threading.Event | None = None,
    ) -> AnalysisResult:
        multipv = max(1, multipv)
        # Normalise FEN for stable cache keys (en passant / move counters matter to
        # the engine, so keep the full FEN as-is).
        key = (fen, depth, multipv)
        cached = self._known(key)
        if cached is not None:
            if persist:
                self._persist(cached, multipv)
            return cached

        board = chess.Board(fen)
        # A pooled engine whose process has died (crash, OOM, a stray `pkill stockfish`)
        # raises EngineTerminatedError on use. If we just put it back, it poisons every
        # later call. So on an engine-level failure we discard the broken process, spawn a
        # fresh one, and retry once — the pool self-heals instead of getting stuck.
        # Retry enough times to cycle past every engine in the pool, in case more than one
        # process died at once (e.g. the whole pool was killed).
        last_exc: chess.engine.EngineError | None = None
        for attempt in range(max(1, config.ENGINE_POOL_SIZE) + 1):
            pool, eng = self._take(stop)
            try:
                limit = chess.engine.Limit(depth=depth, time=seconds)
                if threads is None:
                    infos = _search(eng, stop, board, limit, multipv=multipv)
                else:
                    try:
                        infos = _search(eng, stop, board, limit, multipv=multipv, options={"Threads": threads})
                    finally:
                        eng.configure({"Threads": config.ENGINE_THREADS})
            except chess.engine.EngineError as exc:
                last_exc = exc
                self._replace(pool, eng)
                continue
            except BaseException:
                self._give_back(pool, eng)
                raise
            try:
                result, reached = _result_from_infos(fen, depth, board.turn, infos)
            finally:
                self._give_back(pool, eng)
            if seconds is not None and reached < depth:
                return AnalysisResult(fen=fen, depth=reached, lines=result.lines)
            self._remember(key, result)
            if persist:
                self._persist(result, multipv)
            return result

        raise RuntimeError(f"Stockfish engine failed: {last_exc}") from last_exc

    def sweep(self, fens: list[str], *, depth: int, engines: int) -> None:
        missing = [fen for fen in dict.fromkeys(fens) if self._known((fen, depth, 1)) is None]
        pool = self._pool
        count = min(engines, len(missing), pool.qsize())
        if count < 1:
            return
        cuts = [len(missing) * i // count for i in range(count + 1)]
        with ThreadPoolExecutor(max_workers=count) as workers:
            blocks = [
                workers.submit(self._sweep_block, pool, missing[start:end], depth) for start, end in pairwise(cuts)
            ]
        for block in blocks:
            exc = block.exception()
            if exc is not None:
                print(f"[chess-engine] gave up a block of positions: {exc!r}", file=sys.stderr, flush=True)

    def _sweep_block(self, pool: Queue[chess.engine.SimpleEngine], fens: list[str], depth: int) -> None:
        eng = pool.get_nowait()
        game = object()
        try:
            for fen in fens:
                board = chess.Board(fen)
                infos = eng.analyse(board, chess.engine.Limit(depth=depth), multipv=1, game=game)
                result, _ = _result_from_infos(fen, depth, board.turn, infos)
                self._remember((fen, depth, 1), result)
        except chess.engine.EngineError:
            self._replace(pool, eng)
            raise
        except BaseException:
            self._give_back(pool, eng)
            raise
        self._give_back(pool, eng)

    def shutdown(self) -> None:
        with self._lock:
            pool, self._pool = self._pool, Queue()
            self._started = False
            while True:
                try:
                    eng = pool.get_nowait()
                except Empty:
                    return
                _quit(eng)


def _search(
    eng: chess.engine.SimpleEngine, stop: threading.Event | None, board: chess.Board, limit: chess.engine.Limit, **options,
) -> chess.engine.InfoDict | list[chess.engine.InfoDict]:
    if stop is None:
        return eng.analyse(board, limit, **options)
    with eng.analysis(board, limit, **options) as running:
        while not stop.is_set():
            if running.would_block():
                stop.wait(_STOPPABLE_POLL_SECONDS)
            elif running.next() is None:
                return running.multipv
    raise SearchStopped


def _quit(eng: chess.engine.SimpleEngine) -> None:
    try:
        eng.quit()
    except chess.engine.EngineError:
        pass
    except TimeoutError:
        eng.close()


def _result_from_infos(
    fen: str, depth: int, turn: chess.Color, infos: chess.engine.InfoDict | list[chess.engine.InfoDict],
) -> tuple[AnalysisResult, int]:
    if isinstance(infos, dict):
        infos = [infos]
    lines: list[EngineLine] = []
    for info in infos:
        pov_score = info.get("score")
        assert pov_score is not None
        score = pov_score.pov(turn)
        lines.append(EngineLine(cp=score.score(), mate=score.mate(), pv_uci=[m.uci() for m in info.get("pv", [])]))
    reached = min(int(info.get("depth", depth)) for info in infos)
    return AnalysisResult(fen=fen, depth=depth, lines=lines), reached


def _stored_entry(raw: bytes) -> tuple[tuple, list[EngineLine]] | None:
    try:
        item = json.loads(raw)
        key = tuple(item[name] for name in _STORE_KEY)
        hash(key)
        lines = [
            EngineLine(cp=line["cp"], mate=line["mate"], pv_uci=[str(move) for move in line["pv_uci"]])
            for line in item["lines"]
        ]
    except (ValueError, KeyError, TypeError):
        return None
    scores = [(line.cp, line.mate) for line in lines]
    if not scores or any(
        (cp is None) == (mate is None) or not isinstance(cp if mate is None else mate, int) for cp, mate in scores
    ):
        return None
    return key, lines


# Process-wide singleton pool.
_POOL = _EnginePool()


def analyse(
    fen: str,
    *,
    depth: int = config.DEFAULT_DEPTH,
    multipv: int = 1,
    persist: bool = False,
    seconds: float | None = None,
    threads: int | None = None,
    stop: threading.Event | None = None,
) -> AnalysisResult:
    """Analyse a FEN at fixed depth. Cached and reproducible."""
    return _POOL.analyse(fen, depth=depth, multipv=multipv, persist=persist, seconds=seconds, threads=threads, stop=stop)


def sweep(fens: list[str], *, depth: int, engines: int) -> None:
    _POOL.sweep(fens, depth=depth, engines=engines)


def any_free() -> bool:
    return _POOL.any_free()


def store_path() -> str:
    return os.path.join(config.DATA_DIR, STORE_FILE)


def stored_count() -> int:
    return _POOL.stored_count()


def identity() -> tuple[str, int, int] | None:
    return _POOL._identity


def shutdown() -> None:
    """Quit all engine processes. Call on server shutdown."""
    _POOL.shutdown()


def restart() -> None:
    """Quit engines and drop cached evals so the next analyse() respawns with the current
    config.STOCKFISH_PATH. Used when the engine path is changed at runtime via Settings."""
    with _POOL._lock:
        _POOL._cache.clear()
    _POOL.shutdown()
