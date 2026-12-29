"""Board API routes.

Handlers are plain `def` (not `async def`) on purpose: the engine calls are blocking, so
Starlette runs these in its threadpool and they don't stall the event loop. Only `/best-moves`
and `/threats` are `async def`: they send their search to the threadpool themselves and stop it
when the client has gone. All read/write the same singleton ReviewSession + engine pool the MCP
tools use.
"""
from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import chess
from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from server import config
from server.core import app_liveness
from server.core import engine
from server.core import lines
from server.core import local_llm
from server.core import tablebase
from server.core import history as history_mod
from server.core import session as session_mod
from server.core.evaluation import DEFAULT_THRESHOLDS, classify
from server.insights import critical
from server.insights import dataset
from server.insights import explainer
from server.web.local_client import is_local_client

router = APIRouter()

# Cached internet-reachability probe (see /connectivity). A miss means "offline", which gates the
# closable banner warning that the Lichess/tablebase/Claude network features won't work. Kept cheap:
# one short HEAD per TTL window, best-effort (any failure -> offline), never raised to the page.
# Upper bounds for client-chosen search effort. The board asks for depth <= 22 and multipv 3; an
# unbounded value (a typo, or another device on the network) would pin an engine for minutes and
# stall every other analysis queued behind it.
_MAX_DEPTH = 24
_MAX_MULTIPV = 5
_TABLEBASE_SECONDS = 3.0
_TABLEBASE_POOL = ThreadPoolExecutor()


def _search_args(body: "BestMovesBody") -> tuple[int, int]:
    depth = min(max(1, body.depth or config.DEFAULT_DEPTH), _MAX_DEPTH)
    return depth, min(max(1, body.multipv), _MAX_MULTIPV)


_CONN_CACHE: dict[str, float | bool] = {}
_CONN_TTL = 30.0  # seconds


def _probe_online() -> bool:
    import httpx

    now = time.monotonic()
    cached_at = _CONN_CACHE.get("checked_at")
    if isinstance(cached_at, float) and (now - cached_at) < _CONN_TTL:
        return bool(_CONN_CACHE.get("online"))
    online = False
    try:
        # Probe the Lichess host the network features actually depend on; a quick HEAD is enough.
        resp = httpx.head(config.LICHESS_API_BASE, timeout=3.0, follow_redirects=True)
        online = resp.status_code < 500
    except Exception:  # noqa: BLE001 - any failure (DNS/timeout/refused) means "treat as offline"
        online = False
    _CONN_CACHE["checked_at"] = now
    _CONN_CACHE["online"] = online
    return online


@router.post("/ping")
def post_ping(request: Request) -> dict:
    """App-mode heartbeat (backstop): the open tab calls this periodically. A long silence means the
    tab is gone; the app-liveness watchdog then shuts the standalone server down. No-op otherwise.
    Only this computer's tab counts: the app's lifetime follows its own window, not a phone's."""
    if is_local_client(request):
        app_liveness.beat()
    return {"ok": True}


@router.post("/closing")
def post_closing(request: Request) -> dict:
    """App-mode close beacon: the tab fires this on `pagehide` (close/refresh). After a short grace
    with no heartbeat (i.e. not a refresh) the server exits. Sent via navigator.sendBeacon.
    Ignored from other devices, so closing the board on a phone never quits the app."""
    if is_local_client(request):
        app_liveness.closing()
    return {"ok": True}


class FenBody(BaseModel):
    fen: str


class EvaluateBody(BaseModel):
    fen: str
    move: str
    played: str | None = None


class BestMovesBody(BaseModel):
    fen: str
    depth: int | None = None
    multipv: int = 3


@router.get("/doctor")
def get_doctor() -> dict:
    """Structured environment self-check for the UI setup banner (Python / Stockfish / claude CLI).
    Mirrors `python -m server.doctor`; best-effort, never raises."""
    from server import doctor

    try:
        return {"checks": doctor.status()}
    except Exception:  # noqa: BLE001 - a self-check must never break the page
        return {"checks": {}}


@router.get("/app-config")
def get_app_config() -> dict:
    """Frontend bootstrap: whether this is the standalone "app mode" launch (auto-load the user's
    most recent Lichess game on open) and the default username to use for that (CHESS_USERNAME)."""
    return {
        "app_mode": config.APP_MODE,
        "default_username": config.USERNAME or "",  # canonical "me" (Lichess if set, else chess.com)
        "lichess_username": config.LICHESS_USERNAME or "",  # autoloadable handle (drives first-run)
        "chesscom_username": config.CHESSCOM_USERNAME or "",  # configured chess.com handle (if any)
        "chesscom_sync": config.CHESSCOM_SYNC_ENABLED,  # auto-analyze new chess.com games on launch?
        "chesscom_sync_max": config.CHESSCOM_SYNC_MAX,  # how many recent games auto-sync checks
        "coach_ai_auto": config.COACH_AI_AUTO,  # auto-press the AI-summary button on each game?
        "personalize_history": config.PERSONALIZE_HISTORY,  # inject coaching profile into chat?
        "puzzle_animations": config.PUZZLE_ANIMATIONS,  # play the puzzle solve/miss board animations?
        "puzzle_auto_advance": config.PUZZLE_AUTO_ADVANCE,  # auto-load the next puzzle after a solve?
        "current_version": config.APP_VERSION,  # for the update notice (cheap, local)
        # Is the in-browser AI served by a local LLM (works offline) vs. Claude over the network?
        # Drives the offline banner's wording (AI still works offline only with a local LLM).
        "local_llm": local_llm.is_enabled(),
    }


@router.get("/connectivity")
def get_connectivity() -> dict:
    """Is the machine online? Drives a closable banner warning that the network-only features
    (Lichess game fetch + endgame tablebase, and Claude-backed AI when no local LLM is configured)
    won't work offline. Best-effort + cached; never raised to the page."""
    return {"online": _probe_online(), "local_llm": local_llm.is_enabled()}


@router.get("/session")
def get_session() -> dict:
    """The current review summary, or {empty: true} if nothing has been analysed yet."""
    sess = session_mod.get_session()
    if sess is None:
        return {"empty": True}
    summary = session_mod.summarize_session(sess)
    summary["time_view"] = session_mod.time_view(sess, summary["time_usage"])
    summary["explore_fen"] = sess.explore_fen
    # The raw PGN, so the board can re-analyse this same game from the other side without a refetch.
    # Web-only (kept off summarize_session so the MCP tool output stays compact).
    summary["pgn"] = sess.pgn
    # A link back to the game on Lichess/Chess.com (from the PGN's Site/Link header), so the board
    # header can offer an "open on the source site" arrow. Web-only.
    summary["game_url"] = history_mod.game_url_from_headers(sess.headers)
    # An already-generated AI coach summary (from this session or restored from cache), so reopening
    # a game shows it immediately instead of making the user press "Generate". Web-only.
    summary["coach_ai_text"] = sess.coach_ai_text
    try:
        summary["explain"] = explainer.mistake_lines(sess)
    except Exception:
        summary["explain"] = []
    summary["compare"] = [_compared(explainer.compared, sess, review) for review in sess.mistakes]
    return summary


def _compared(compare, *args) -> dict:
    try:
        return compare(*args)
    except Exception:
        return {"played": None, "better": None}


def _keeps_result(nodes, i, probe_until):
    node = nodes[i]
    if tablebase.count_men(chess.Board(node["fen"])) > tablebase.PIECE_LIMIT or time.monotonic() >= probe_until:
        return False
    board = chess.Board(nodes[i + 1]["fen"])
    if i == len(nodes) - 2:
        board = chess.Board(nodes[0]["fen"])
        for played in nodes[:-1]:
            board.push(chess.Move.from_uci(played["move_uci"]))
    answer = _TABLEBASE_POOL.submit(
        tablebase.keeps_result, node["fen"], node["move_uci"], game_drawn=board.is_game_over(claim_draw=True)
    )
    try:
        return answer.result(probe_until - time.monotonic())
    except TimeoutError:
        return False


def _opponent_grade(sess, i, thresholds, probe_until):
    node, after = sess.timeline[i], sess.timeline[i + 1]
    win_before, win_after = node.get("win_white"), after.get("win_white")
    if win_before is None or win_after is None:
        return None
    if sess.player == "white":
        win_before, win_after = 100 - win_before, 100 - win_after
    if win_before - win_after >= thresholds[0] and _keeps_result(sess.timeline, i, probe_until):
        win_after = win_before
    return classify(win_before, win_after, is_best=node["move_uci"] == node.get("best_uci"), thresholds=thresholds)


@router.get("/timeline")
def get_timeline() -> dict:
    """The full per-node game timeline (eval/fen/move/best move) for graph + navigation."""
    sess = session_mod.get_session()
    if sess is None:
        return {"empty": True}
    nodes = [node.copy() for node in sess.timeline]
    thresholds = dataset.thresholds_of(sess)
    probe_until = time.monotonic() + _TABLEBASE_SECONDS
    for i, node in enumerate(nodes[:-1]):
        opponent = node.get("is_my_move") is False
        if opponent:
            node["classification"] = _opponent_grade(sess, i, thresholds, probe_until)
        grade = node.get("classification")
        if grade == "good" or (opponent and grade in dataset.FLAGGED):
            best, reply = node.get("best_uci"), nodes[i + 1].get("best_uci")
            node["compare"] = _compared(
                explainer.compare_moves, node["fen"], node["move_uci"], [best] if best else [],
                [reply] if reply else [], sess.player, nodes[i - 1] if i else None,
            )
            if grade == "good":
                node["compare"]["played"] = None
    return {"player": sess.player, "result": sess.result, "nodes": nodes}


@router.post("/best-move")
def best_move(body: FenBody) -> JSONResponse:
    """Engine's top move for a position (used by the board's best-move arrow toggle)."""
    try:
        chess.Board(body.fen)
    except ValueError as exc:
        return JSONResponse({"error": f"Invalid FEN: {exc}"}, status_code=400)
    res = lines.engine_line(body.fen)
    return JSONResponse(
        {
            "uci": res["line_uci"][0] if res["line_uci"] else None,
            "san": res["best_san"],
            "win_percent": res["win_percent"],
            "eval": res["eval"],  # e.g. "#5" for a forced mate (drives the eval-bar mate label)
            "side_to_move": res["side_to_move"],
        }
    )


@router.post("/best-moves")
async def best_moves(body: BestMovesBody, request: Request) -> JSONResponse:
    """Top-N engine moves (multipv) for a position, for the live best-move arrows.

    Called repeatedly at increasing depth by the board so the arrows refine over time.
    """
    try:
        chess.Board(body.fen)
    except ValueError as exc:
        return JSONResponse({"error": f"Invalid FEN: {exc}"}, status_code=400)

    depth, multipv = _search_args(body)
    try:
        info = await _line_while_connected(request, body.fen, depth, multipv)
    except engine.SearchStopped:
        return JSONResponse({"moves": []})
    src = info.get("lines") or [
        {
            "line_uci": info["line_uci"],
            "line_san": info["line_san"],
            "win_percent": info["win_percent"],
            "eval": info["eval"],
        }
    ]
    moves = [
        {
            "uci": ln["line_uci"][0],
            "san": ln["line_san"][0] if ln.get("line_san") else None,
            "win_percent": ln["win_percent"],
            "eval": ln["eval"],
        }
        for ln in src
        if ln.get("line_uci")
    ]
    return JSONResponse({"side_to_move": info["side_to_move"], "depth": depth, "moves": moves})


@router.post("/threats")
async def threats(body: BestMovesBody, request: Request) -> JSONResponse:
    """Top-N threats in a position: the moves the side NOT to move is threatening to play.

    Implemented as a null-move search (the standard "threat" analysis): pass the turn to the
    side that just moved and ask the engine for its best moves. In check there is no legal
    null move (the "threat" is the check itself), so we return no threats.
    """
    try:
        board = chess.Board(body.fen)
    except ValueError as exc:
        return JSONResponse({"error": f"Invalid FEN: {exc}"}, status_code=400)
    if board.is_game_over():
        return JSONResponse({"moves": []})
    null_fen = critical.null_move_fen(body.fen)
    if null_fen is None:
        return JSONResponse({"moves": []})

    return await best_moves(body.model_copy(update={"fen": null_fen}), request)


async def _line_while_connected(request: Request, fen: str, depth: int, multipv: int) -> dict:
    stop = threading.Event()
    watch = asyncio.create_task(_stop_when_gone(request, stop))
    try:
        return await run_in_threadpool(lines.engine_line, fen, depth=depth, multipv=multipv, stop=stop)
    finally:
        watch.cancel()


async def _stop_when_gone(request: Request, stop: threading.Event) -> None:
    while (await request.receive())["type"] != "http.disconnect":
        pass
    stop.set()


@router.get("/position/{index}")
def get_position(index: int) -> JSONResponse:
    """FEN one move before mistake `index`, plus metadata. Moves the review cursor."""
    res = session_mod.goto_core(index)
    status = 404 if "error" in res else 200
    return JSONResponse(res, status_code=status)


@router.post("/legal-moves")
def legal_moves(body: FenBody) -> JSONResponse:
    """Legal destination map for a FEN (parity/validation against client-side chess.js)."""
    try:
        board = chess.Board(body.fen)
    except ValueError as exc:
        return JSONResponse({"error": f"Invalid FEN: {exc}"}, status_code=400)

    dests: dict[str, list[str]] = {}
    for mv in board.legal_moves:
        dests.setdefault(chess.square_name(mv.from_square), []).append(
            chess.square_name(mv.to_square)
        )
    return JSONResponse(
        {
            "dests": dests,
            "turn": "white" if board.turn == chess.WHITE else "black",
            "check": board.is_check(),
        }
    )


@router.post("/evaluate")
def evaluate(body: EvaluateBody) -> JSONResponse:
    """Evaluate a candidate move — the SAME path the terminal's get_engine_line uses."""
    try:
        chess.Board(body.fen)  # validate before handing to the engine
    except ValueError as exc:
        return JSONResponse({"error": f"Invalid FEN: {exc}"}, status_code=400)
    sess = session_mod.get_session()
    info = explainer.review_line(sess, body.fen, body.move, settle_material=True, persist=True)
    if info.get("move"):
        game = _game_move(body.fen, body.played, info) if body.played else None
        graded = explainer.review_grade(sess, body.fen, body.played) if sess is not None and game else None
        if graded and info["move"]["classification"] != "best":
            info["move"]["classification"] = explainer.grade_beside(info["move"], game, graded)
        threshold = dataset.thresholds_of(sess)[1] if sess is not None else DEFAULT_THRESHOLDS[1]
        player = sess.player if sess is not None else None
        try:
            info["facts"] = explainer.engine_facts(body.fen, info, threshold, player)
        except Exception:
            info["facts"] = None
        if info["facts"] is not None and body.played:
            info["facts"]["game_move"] = game
        info["answer"] = _answer(body.fen, info["move"], player)
    return JSONResponse(info)


def _answer(fen: str, move: dict, player: str | None) -> str | None:
    try:
        return explainer.reply_text(chess.Board(fen), chess.Move.from_uci(move["move_uci"]), move["refutation_line_uci"], player)
    except Exception:
        return None


def _game_move(fen: str, played: str, info: dict) -> dict | None:
    try:
        game = lines.engine_line(fen, move=played, depth=info["depth"], persist=True)
    except Exception:
        return None
    move = game.get("move")
    if not move or move["move_uci"] == info["move"]["move_uci"]:
        return None
    return {"move_san": move["move_san"], "win_after": move["win_after"], "depth": game["depth"]}
