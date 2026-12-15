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
import threading
from dataclasses import dataclass, field
from queue import Queue

import chess
import chess.engine

from server import config
from server.core.evaluation import win_percent_from_score


# The eval cache lives for the whole (up to 24h) server session and gains an entry per position,
# depth and multipv the board explores, so bound it. Oldest entries go first (dicts keep order).
_CACHE_MAX = 50_000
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
        eng.configure({"Threads": config.ENGINE_THREADS, "Hash": config.ENGINE_HASH_MB})
        self._identity = (eng.id.get("name", "unknown"), config.ENGINE_THREADS, config.ENGINE_HASH_MB)
        return eng

    def _ensure_started(self) -> None:
        if self._started:
            return
        with self._lock:
            if self._started:
                return
            for _ in range(max(1, config.ENGINE_POOL_SIZE)):
                self._pool.put(self._spawn_one())
            self._started = True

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

    def analyse(
        self,
        fen: str,
        *,
        depth: int = config.DEFAULT_DEPTH,
        multipv: int = 1,
        persist: bool = False,
        seconds: float | None = None,
        threads: int | None = None,
    ) -> AnalysisResult:
        multipv = max(1, multipv)
        # Normalise FEN for stable cache keys (en passant / move counters matter to
        # the engine, so keep the full FEN as-is).
        key = (fen, depth, multipv)
        cached = self._cache.get(key)
        if cached is None:
            self._ensure_started()
            cached = self._stored(fen, depth, multipv)
            if cached is not None:
                self._remember(key, cached)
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
            eng = self._pool.get()
            try:
                limit = chess.engine.Limit(depth=depth, time=seconds)
                if threads is None:
                    infos = eng.analyse(board, limit, multipv=multipv)
                else:
                    try:
                        infos = eng.analyse(board, limit, multipv=multipv, options={"Threads": threads})
                    finally:
                        eng.configure({"Threads": config.ENGINE_THREADS})
            except chess.engine.EngineError as exc:
                last_exc = exc
                try:
                    eng.quit()  # best-effort; the process is likely already gone
                except chess.engine.EngineError:
                    pass
                self._pool.put(self._spawn_one())  # replace, keep the pool size constant
                continue
            except Exception:
                self._pool.put(eng)
                raise
            try:
                if isinstance(infos, dict):  # multipv=1 may return a single dict
                    infos = [infos]
                lines: list[EngineLine] = []
                for info in infos:
                    pov_score = info.get("score")
                    assert pov_score is not None
                    score = pov_score.pov(board.turn)  # side-to-move relative
                    lines.append(
                        EngineLine(
                            cp=score.score(),  # None if mate
                            mate=score.mate(),  # None if cp
                            pv_uci=[m.uci() for m in info.get("pv", [])],
                        )
                    )
                reached = min(int(info.get("depth", depth)) for info in infos)
                result = AnalysisResult(fen=fen, depth=depth, lines=lines)
            finally:
                self._pool.put(eng)
            if seconds is not None and reached < depth:
                return AnalysisResult(fen=fen, depth=reached, lines=lines)
            self._remember(key, result)
            if persist:
                self._persist(result, multipv)
            return result

        raise RuntimeError(f"Stockfish engine failed: {last_exc}") from last_exc

    def shutdown(self) -> None:
        with self._lock:
            while not self._pool.empty():
                eng = self._pool.get()
                try:
                    eng.quit()
                except chess.engine.EngineError:
                    pass
            self._started = False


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
) -> AnalysisResult:
    """Analyse a FEN at fixed depth. Cached and reproducible."""
    return _POOL.analyse(fen, depth=depth, multipv=multipv, persist=persist, seconds=seconds, threads=threads)


def store_path() -> str:
    return os.path.join(config.DATA_DIR, STORE_FILE)


def stored_count() -> int:
    return _POOL.stored_count()


def identity() -> tuple[str, int, int] | None:
    return _POOL._identity


def busy() -> bool:
    return _POOL._lock.locked() or (_POOL._started and _POOL._pool.empty())


def shutdown() -> None:
    """Quit all engine processes. Call on server shutdown."""
    _POOL.shutdown()


def restart() -> None:
    """Quit engines and drop cached evals so the next analyse() respawns with the current
    config.STOCKFISH_PATH. Used when the engine path is changed at runtime via Settings."""
    with _POOL._lock:
        _POOL._cache.clear()
    _POOL.shutdown()
