"""Background full-game analysis for the web board.

The board lets a user reopen a past game (local history) or a fetched Lichess game. Analysis is
the slow part (~20-45s engine sweep), so we run it in a daemon thread and expose a tiny status
machine the frontend polls — meanwhile the board navigates the moves from a client-side PGN replay
(see frontend `openGame`). When the job finishes it populates the SAME singleton `ReviewSession`
the MCP tools use, so `/api/session` and `/api/timeline` then serve the real analysis.

Single-user, single-engine-pool tool ⇒ at most one analysis at a time. A monotonically increasing
`token` gives superseding semantics: if a newer open arrives, the older thread's result is dropped
rather than clobbering the session. Mirrors `mcp_server.analyze_game` (set_session + record_game),
minus the browser-open (the board is already open).
"""
from __future__ import annotations

import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from server import config
from server.core import analysis_cache
from server.core import chesscom
from server.core import history
from server.core import multipgn
from server.core import power
from server.core import puzzle_mistakes
from server.core import puzzle_rating
from server.core import puzzle_endgame, puzzle_safety, puzzle_scan
from server.core import session as session_mod
from server.core.game_analysis import analyze_game as _analyze_game
from server.core.game_analysis import resolve_player

_lock = threading.Lock()
_NO_GAME = {"white": None, "black": None, "side": None}
_state: dict = {
    "status": "idle",
    "error": None,
    "game_id": None,
    "token": 0,
    # Progress of the in-flight sweep (one fixed-depth engine call per ply ⇒ roughly linear):
    "done": 0,  # positions evaluated so far
    "total": 0,  # positions to evaluate (plies + 1); 0 until the first report
    "eta_seconds": None,  # projected time remaining, once we have a stable per-ply rate
    # Batch (multi-game upload) progress; total_games == 1 for a normal single-game open.
    "total_games": 1,  # games in the current job
    "done_games": 0,  # games fully analysed + recorded so far
    "current_game": 1,  # 1-based index of the game being analysed now
    "failed_games": 0,
    **_NO_GAME,
}


def _eta(started: float, done: int, total: int) -> Optional[float]:
    elapsed = time.monotonic() - started
    return (elapsed / done) * (total - done) if done >= 2 and total > done else None


def _set(**kw) -> None:
    with _lock:
        _state.update(kw)


def status() -> dict:
    """Current job status: one of idle | pending | ready | error (+ error/game_id)."""
    with _lock:
        return dict(_state)


def _names(pgn: str, player: str) -> dict:
    headers = multipgn.headers_of(pgn)
    white, black = (name if name != "?" else None for name in (headers.get("White"), headers.get("Black")))
    return {"white": white or None, "black": black or None, "side": resolve_player(headers, player)}


def _run(pgn: str, player: str, token: int) -> None:
    started = time.monotonic()

    def _progress(done: int, total: int) -> None:
        # Project ETA from the average per-position time so far. We wait for a couple of positions
        # before trusting the rate (the engine pool warms up on the first call), leaving eta=None
        # until then so the frontend can show an indeterminate bar.
        with _lock:
            if token == _state["token"]:  # ignore reports from a superseded job
                _state.update(done=done, total=total, eta_seconds=_eta(started, done, total))

    try:
        sess = _analyze_game(pgn, player=player, on_progress=_progress)
    except Exception as exc:  # analysis failed — surface a friendly message, never crash the server
        with _lock:
            if token == _state["token"]:  # ignore if a newer job superseded us
                _state.update(status="error", error=str(exc), **_NO_GAME)
        return
    with _lock:
        if token != _state["token"]:
            return  # superseded; drop this result
        session_mod.set_session(sess)
    save(sess)
    with _lock:
        if token == _state["token"]:
            _state.update(status="ready", error=None, **_NO_GAME)


def record(sess: session_mod.ReviewSession, *, if_missing: bool = False, metadata: dict | None = None) -> Optional[dict]:
    if not config.HISTORY_ENABLED:
        return None
    try:
        if if_missing and history.has_record(sess):
            return None
        return history.record_game(sess, metadata=metadata)
    except Exception as exc:
        print(f"[chess-history] could not record game: {exc}", file=sys.stderr, flush=True)
        return None


def save(sess: session_mod.ReviewSession, *, if_missing: bool = False, metadata: dict | None = None) -> Optional[dict]:
    if not if_missing or analysis_cache.read(history._game_id(sess), sess.player) is None:
        analysis_cache.store(sess)
    return record(sess, if_missing=if_missing, metadata=metadata)


def analyze(
    pgn: str, player: str = "auto", *, metadata: dict | None = None, **kwargs
) -> tuple[session_mod.ReviewSession, Optional[dict]]:
    sess = _analyze_game(pgn, player=player, **kwargs)
    return sess, save(sess, metadata=metadata)


@dataclass
class PendingGame:
    game: chesscom.GameSummary
    game_id: str | None
    side: str


def normalized_url(url: str | None) -> str:
    return (url or "").strip().rstrip("/")


def select_new_games(
    username: str, limit: int, *, perf: str | None = None, games: list[chesscom.GameSummary] | None = None,
) -> tuple[int, list[tuple[str | tuple[str, str], chesscom.GameSummary]], list[PendingGame]]:
    name = chesscom._resolve_username(username)
    if games is None:
        games = chesscom.fetch_user_games(name, max=limit, perf=perf)
    records = history.load_records()
    urls = {normalized_url(r.get("game_url")) for r in records}
    urls.discard("")
    keys = {(r.get("game_id"), r.get("reviewed_side")) for r in records}
    matched = []
    pending = []
    for game in games:
        url = normalized_url(game.url)
        if url in urls:
            matched.append((url, game))
        elif game.pgn:
            game_id, side = analysis_cache.key_from_pgn(game.pgn, self_handle=name)
            if game_id is not None and (game_id, side) in keys:
                matched.append(((game_id, side), game))
            else:
                pending.append(PendingGame(game, game_id, side))
    return len(games), matched, pending


def review_game(
    pgn: str, side: str, *, accept_session: Callable[[session_mod.ReviewSession], bool] | None = None,
    metadata: dict | None = None, **kwargs,
) -> bool:
    sess = analysis_cache.load(pgn, side)
    from_cache = sess is not None
    if sess is None:
        sess, _ = analyze(pgn, player=side, metadata=metadata, **kwargs)
    accepted = accept_session is None or accept_session(sess)
    if from_cache and accepted:
        record(sess, if_missing=True, metadata=metadata)
    return from_cache


def start(pgn: str, player: str = "auto") -> dict:
    """Kick off a background analysis, superseding any in-flight one. Returns the new status.

    If this exact game+side was analysed before (disk cache hit), the stored session is loaded
    synchronously and the job lands on ``ready`` immediately — no engine sweep, no polling wait.
    """
    cached = analysis_cache.load(pgn, player)
    if cached is not None:
        result = show(cached)
        record(cached, if_missing=True)
        return result
    names = _names(pgn, player)
    with _lock:
        _state["token"] += 1
        token = _state["token"]
        _state.update(
            status="pending", error=None, game_id=None, done=0, total=0, eta_seconds=None,
            total_games=1, done_games=0, current_game=1, failed_games=0, **names,
        )
    threading.Thread(
        target=_run, args=(pgn, player, token), name="chess-analyze", daemon=True
    ).start()
    return status()


def show(sess: session_mod.ReviewSession) -> dict:
    with _lock:
        _state["token"] += 1
        _state.update(
            status="ready", error=None, game_id=None, done=0, total=0, eta_seconds=None,
            total_games=1, done_games=1, current_game=1, failed_games=0, **_NO_GAME,
        )
        session_mod.set_session(sess)
        return dict(_state)


def _run_batch(
    games: list[str], sides: list[str], self_handle: str | None,
    platform: str | None, token: int, metadata: list[dict] | None = None,
) -> None:
    """Analyse a list of games sequentially (one engine pool), recording each to history so the
    whole upload lands in "My games". The board is switched to the first game that analyses, so the
    user has something live to step through while the rest run."""
    if self_handle and config.HISTORY_ENABLED:
        try:
            history.ensure_self_alias(self_handle, platform)  # fold the uploader's handle into "me"
        except Exception:  # pragma: no cover - identity write must never break the batch
            pass

    first_set = False

    def show_first(sess: session_mod.ReviewSession) -> bool:
        nonlocal first_set
        with _lock:
            if token != _state["token"]:
                return False
            if not first_set:
                session_mod.set_session(sess)
                first_set = True
        return True

    for i, (pgn, side) in enumerate(zip(games, sides)):
        names = _names(pgn, side)
        with _lock:
            if token != _state["token"]:
                return  # superseded by a newer open
            _state.update(current_game=i + 1, done=0, total=0, eta_seconds=None, **names)
        started = time.monotonic()

        def _progress(done: int, total: int, _started=started) -> None:
            with _lock:
                if token == _state["token"]:
                    _state.update(done=done, total=total, eta_seconds=_eta(_started, done, total))

        try:
            review_game(pgn, side, accept_session=show_first, on_progress=_progress,
                        metadata=metadata[i] if metadata is not None else None)
        except Exception as exc:
            with _lock:
                if token == _state["token"]:
                    _state.update(error=str(exc), failed_games=_state["failed_games"] + 1)
            continue
        with _lock:
            if token != _state["token"]:
                return
            _state.update(done_games=i + 1)

    with _lock:
        if token == _state["token"]:
            if first_set:
                _state.update(status="ready", **_NO_GAME)
            else:  # every game failed: "ready" would show whatever game was open before
                _state.update(status="error", error=_state.get("error") or "No game could be analysed.", **_NO_GAME)


def start_batch(
    games: list[str], sides: list[str], *, self_handle: str | None = None,
    platform: str | None = None, metadata: list[dict] | None = None,
) -> dict:
    """Kick off a sequential background analysis of several games, superseding any in-flight job."""
    with _lock:
        _state["token"] += 1
        token = _state["token"]
        _state.update(
            status="pending", error=None, game_id=None, done=0, total=0, eta_seconds=None,
            total_games=len(games), done_games=0, current_game=1, failed_games=0, **_NO_GAME,
        )
    threading.Thread(
        target=_run_batch, args=(games, sides, self_handle, platform, token, metadata),
        name="chess-analyze-batch", daemon=True,
    ).start()
    return status()


_PREPARE_POLL_SECONDS = 1.0
_PREPARE_DEFAULT_SECONDS = 3.0

_prepare_lock = threading.Lock()
_prepare_state: dict = {
    "status": "idle",
    "error": None,
    "token": 0,
    "done": 0,
    "total": 0,
    "eta_seconds": None,
    "paused": False,
}


def prepare_status() -> dict:
    with _prepare_lock:
        return dict(_prepare_state)


def prepare_plan(state: dict) -> dict:
    pending = len(puzzle_mistakes.prepare_targets(state))
    return {"pending": pending, "estimate_seconds": round(pending * state.get("prepare_seconds", _PREPARE_DEFAULT_SECONDS))}


def _prepare_current(token: int) -> bool:
    with _prepare_lock:
        return token == _prepare_state["token"]


def _prepare_set(token: int, **kw) -> None:
    with _prepare_lock:
        if token == _prepare_state["token"]:
            _prepare_state.update(kw)


def _yield_to_analysis(token: int) -> bool:
    while status()["status"] == "pending":
        if not _prepare_current(token):
            return False
        _prepare_set(token, paused=True)
        time.sleep(_PREPARE_POLL_SECONDS)
    _prepare_set(token, paused=False)
    return _prepare_current(token)


def _run_prepare(cards: list[dict], token: int) -> None:
    started = time.monotonic()
    for index, card in enumerate(cards):
        if not _yield_to_analysis(token):
            return
        try:
            if power.on_battery():
                _prepare_set(token, status="error", error="Stopped: the computer is on battery power.", paused=False)
                return
            if puzzle_mistakes.needs_prepare(puzzle_rating.load_state(), card):
                found: dict = {}
                puzzle_mistakes.prepare_card(found, card)
                puzzle_rating.update_state(lambda state: state.setdefault("accepts", {}).update(found.get("accepts", {})))
        except Exception as exc:
            _prepare_set(token, status="error", error=str(exc), paused=False)
            return
        done = index + 1
        _prepare_set(token, done=done, eta_seconds=_eta(started, done, len(cards)))
    seconds = (time.monotonic() - started) / max(1, len(cards))
    puzzle_rating.update_state(lambda state: state.update(prepare_seconds=seconds))
    _prepare_set(token, status="ready", error=None, eta_seconds=0.0)


def start_prepare(cards: list[dict]) -> dict:
    with _prepare_lock:
        _prepare_state["token"] += 1
        token = _prepare_state["token"]
        _prepare_state.update(
            status="pending", error=None, done=0, total=len(cards), eta_seconds=None, paused=False,
        )
    threading.Thread(target=_run_prepare, args=(cards, token), name="chess-prepare", daemon=True).start()
    return prepare_status()


def cancel_prepare() -> dict:
    with _prepare_lock:
        _prepare_state["token"] += 1
        _prepare_state.update(status="idle", error=None, eta_seconds=None, paused=False)
    return prepare_status()


_pool_modes = {mode.SOURCE: mode for mode in (puzzle_scan, puzzle_safety, puzzle_endgame)}
_pool_lock = threading.Lock()
_refreshing: set[str] = set()


def _run_pool(source: str) -> None:
    mode = _pool_modes[source]
    try:
        try:
            mode.pool(refresh=True)
        finally:
            with _pool_lock:
                _refreshing.remove(source)
        mode.pool()
    except Exception as exc:
        print(f"[chess-pool] could not refresh {source}: {exc}", file=sys.stderr, flush=True)


def _start_pool_thread(sources: tuple[str, ...], name: str) -> None:
    pending = tuple(source for source in sources if source not in _refreshing)
    if not pending:
        return
    _refreshing.update(pending)

    def run() -> None:
        for source in pending:
            _run_pool(source)

    try:
        threading.Thread(target=run, name=f"chess-pool-{name}", daemon=True).start()
    except RuntimeError as exc:
        _refreshing.difference_update(pending)
        print(f"[chess-pool] could not start {name}: {exc}", file=sys.stderr, flush=True)


def _start_pool(source: str) -> None:
    with _pool_lock:
        _start_pool_thread((source,), source)


def warm_pools() -> None:
    with _pool_lock:
        puzzle_scan.pool_refresher = _start_pool
        _start_pool_thread(tuple(_pool_modes), "warmup")
