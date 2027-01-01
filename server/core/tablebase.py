"""Endgame tablebase probe via the public Lichess tablebase API (Syzygy, <=7 men).

In the endgame a depth-limited eval is fuzzy — "+1.2" tells the coach almost nothing about
whether a position is actually *won*. A tablebase gives the EXACT theoretical result
(win/draw/loss) plus distance-to-zeroing/mate for any position with <=7 pieces, so coaching in
those positions is precise instead of a guess. We hit the free public Lichess tablebase
(https://tablebase.lichess.ovh) — same dependency (`httpx`) and best-effort posture as
`lichess.py`: any failure (offline, rate limit, parse) returns None and the caller simply omits
the fact. Chat and coach summaries probe via `engine_line`. Endgame drills probe directly.
Game reviews check marked player moves and the board timeline checks marked opponent moves.

`CHESS_TABLEBASE=0` disables it entirely.
"""
from __future__ import annotations

import functools
import threading
from collections import defaultdict

import chess
import httpx

from server import config

# Syzygy tablebases cover up to 7 pieces (kings included).
PIECE_LIMIT = 7

# Categories the Lichess API returns, all from the side-to-move's perspective.
_VALID = {
    "win",
    "cursed-win",
    "maybe-win",
    "draw",
    "blessed-loss",
    "maybe-loss",
    "loss",
    "unknown",
}

# Mirror a result to the opposite side's perspective: a win for one side is a loss for the other,
# a 50-move-rule "cursed win" becomes a "blessed loss", a draw stays a draw. DTZ/DTM flip sign.
_FLIP = {
    "win": "loss",
    "loss": "win",
    "cursed-win": "blessed-loss",
    "blessed-loss": "cursed-win",
    "maybe-win": "maybe-loss",
    "maybe-loss": "maybe-win",
    "draw": "draw",
    "unknown": "unknown",
}

# Successful probes only (a transient failure must NOT be cached as a permanent "no data").
_cache: dict[str, dict] = {}
_asking: defaultdict[str, threading.Lock] = defaultdict(threading.Lock)


@functools.lru_cache(maxsize=1)
def _client() -> httpx.Client:
    return httpx.Client()


def count_men(board: chess.Board) -> int:
    """Total pieces on the board (kings included) — the tablebase coverage check."""
    return chess.popcount(board.occupied)


def _category(data: dict) -> str:
    cat = (data.get("category") or "unknown").strip()
    return cat if cat in _VALID else "unknown"


def _normalize(data: dict, board: chess.Board) -> dict:
    castling = {board.uci(move, chess960=True): move.uci() for move in board.generate_castling_moves()}
    return {
        "category": _category(data),
        "dtz": data.get("dtz"),
        "dtm": data.get("dtm"),
        "men": count_men(board),
        "checkmate": bool(data.get("checkmate")),
        "stalemate": bool(data.get("stalemate")),
        "moves": {castling.get(move.get("uci"), move.get("uci")): _category(move) for move in data.get("moves", [])},
    }


def probe(fen: str) -> dict | None:
    """Exact tablebase result for `fen` (side-to-move perspective), or None.

    None on: tablebase disabled, an unparseable FEN, more than `PIECE_LIMIT` pieces, or any
    network/parse failure. Successful lookups are memoised for the process lifetime.
    """
    if not config.TABLEBASE_ENABLED or not fen:
        return None
    if fen in _cache:
        return _cache[fen]
    try:
        board = chess.Board(fen)
    except ValueError:
        return None
    if count_men(board) > PIECE_LIMIT:
        return None
    asking = _asking[fen]
    if not asking.acquire(blocking=False):
        with asking:
            return _cache.get(fen)
    try:
        resp = _client().get(
            f"{config.TABLEBASE_API_BASE}/standard",
            params={"fen": fen},
            headers={"User-Agent": config.USER_AGENT},
            timeout=config.TABLEBASE_TIMEOUT,
        )
        resp.raise_for_status()
        result = _normalize(resp.json(), board)
        _cache[fen] = result
    except (httpx.HTTPError, ValueError, AttributeError, TypeError):
        return None
    finally:
        asking.release()
    return result


def flip(result: dict | None) -> dict | None:
    """Re-express a probe result from the opposite side's perspective (None passes through)."""
    if not result:
        return None
    out = dict(result)
    out["category"] = _FLIP.get(result.get("category", "unknown"), "unknown")
    out["dtz"] = -result["dtz"] if result.get("dtz") is not None else None
    out["dtm"] = -result["dtm"] if result.get("dtm") is not None else None
    return out


def exact_result(verdict: dict | None) -> str | None:
    category = (verdict or {}).get("category")
    if category in ("cursed-win", "blessed-loss"):
        return "draw"
    return category if category in ("win", "draw", "loss") else None


def result_after(verdict: dict | None, uci: str) -> str | None:
    return exact_result(flip({"category": (verdict or {}).get("moves", {}).get(uci)}))


def exact_results(verdict: dict | None, uci: str) -> tuple[str, str] | None:
    before, after = exact_result(verdict), result_after(verdict, uci)
    return (before, after) if before and after else None


def keeps_result(fen: str, uci: str, *, game_drawn: bool = False) -> bool:
    before, after = exact_results(probe(fen), uci) or (None, None)
    return before is not None and before == ("draw" if game_drawn else after)
