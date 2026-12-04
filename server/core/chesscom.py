"""Fetch games from the public Chess.com API so users don't have to paste PGNs.

Mirrors `server.core.lichess`: two entry points returning data that flows straight into
`analyze_game` (each game's `pgn` is exactly what Chess.com serves — full headers including a
`Link`/`Site` for platform normalisation, plus `[%clk]` comments so time-trouble motifs work):

  - fetch_user_games(username, max=5, ...) -> list[GameSummary]  (newest first)
  - fetch_game(game_id_or_url)             -> GameSummary  (from the configured user's archives)

The published-data API (https://api.chess.com/pub/...) is public and needs no auth. Games are
organised into monthly archives, so we walk the archive list newest-first until we have enough.
"""
from __future__ import annotations

import datetime
import json
import re
from dataclasses import asdict, dataclass

import httpx

from server import config
from server.core import analysis_cache, history, multipgn
from server.core.evaluation import classify_speed


class ChesscomError(RuntimeError):
    """A user-facing problem talking to Chess.com (network, bad username, rate limit, ...)."""


@dataclass
class GameSummary:
    """One game's metadata plus its full PGN (same shape as lichess.GameSummary)."""

    game_id: str
    url: str
    white: str
    black: str
    white_elo: int | None
    black_elo: int | None
    result: str
    speed: str
    opening: str | None
    date: str | None
    pgn: str
    end_time: int = 0  # epoch seconds; used to sort newest-first across archives
    rated: bool | None = None
    accuracies: dict | None = None

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("end_time", None)
        d.pop("rated", None)
        if d["accuracies"] is None:
            d.pop("accuracies")
        return d


def _headers() -> dict[str, str]:
    # Chess.com blocks requests without a real User-Agent; identify ourselves politely.
    return {"User-Agent": config.USER_AGENT}


def _get_json(url: str) -> dict:
    """GET with friendly, user-facing errors mapped from Chess.com status codes."""
    try:
        resp = httpx.get(url, headers=_headers(), timeout=config.CHESSCOM_TIMEOUT, follow_redirects=True)
    except httpx.HTTPError as exc:  # network / timeout / DNS
        raise ChesscomError(f"Could not reach Chess.com: {exc}") from exc

    if resp.status_code == 404:
        raise ChesscomError("Chess.com returned 404 — no such username.")
    if resp.status_code == 429:
        raise ChesscomError("Chess.com rate limit hit (HTTP 429). Wait a minute and try again.")
    if resp.status_code >= 400:
        raise ChesscomError(f"Chess.com error (HTTP {resp.status_code}): {resp.text[:200]}")
    try:
        return resp.json()
    except json.JSONDecodeError as exc:
        raise ChesscomError("Chess.com returned an unreadable response.") from exc


def _date_from(epoch: int | None) -> str | None:
    if not epoch:
        return None
    return datetime.datetime.fromtimestamp(epoch, tz=datetime.timezone.utc).strftime("%Y.%m.%d")


_RESULT_WORDS_WIN = ("win",)


def _result_from(white_result: str, black_result: str) -> str:
    if white_result in _RESULT_WORDS_WIN:
        return "1-0"
    if black_result in _RESULT_WORDS_WIN:
        return "0-1"
    if white_result or black_result:  # both non-win codes (agreed, repetition, stalemate, ...)
        return "1/2-1/2"
    return "*"


_MOVE_LIST_SUFFIX = re.compile(r"(?:-\d+)?\.\.\.|-\d+\.")


def _opening_from_pgn(pgn: str) -> str | None:
    """A readable opening name from the PGN's ECOUrl (bulk exports omit an Opening header)."""
    for line in pgn.splitlines():
        if line.startswith('[ECOUrl "'):
            tail = line.split('"')[1].rstrip("/").rsplit("/", 1)[-1]
            return _MOVE_LIST_SUFFIX.split(tail, 1)[0].replace("-", " ").strip() or None
        if not line.startswith("["):
            break
    return None


def _summary_from_json(g: dict) -> GameSummary:
    white = g.get("white", {}) or {}
    black = g.get("black", {}) or {}
    url = g.get("url", "") or ""
    pgn = g.get("pgn", "") or ""
    return GameSummary(
        game_id=url.rstrip("/").rsplit("/", 1)[-1] or url,
        url=url,
        white=white.get("username", "?"),
        black=black.get("username", "?"),
        white_elo=white.get("rating"),
        black_elo=black.get("rating"),
        result=_result_from(white.get("result", ""), black.get("result", "")),
        speed=g.get("time_class", "unknown"),
        opening=_opening_from_pgn(pgn),
        date=_date_from(g.get("end_time")),
        pgn=pgn,
        end_time=int(g.get("end_time") or 0),
        rated=g.get("rated"),
        accuracies=g.get("accuracies") or None,
    )


def _int_or_none(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _epoch_from_pgn_headers(h: dict) -> int:
    """UTC epoch seconds from a Chess.com PGN's End/UTC/Start date+time headers (0 if unreadable)."""
    date = (h.get("EndDate") or h.get("UTCDate") or h.get("Date") or "").strip()
    if not date:
        return 0
    time = (h.get("EndTime") or h.get("UTCTime") or h.get("StartTime") or "00:00:00").strip()
    for fmt in ("%Y.%m.%d %H:%M:%S", "%Y.%m.%d %H:%M"):
        try:
            dt = datetime.datetime.strptime(f"{date} {time}", fmt)
            return int(dt.replace(tzinfo=datetime.timezone.utc).timestamp())
        except ValueError:
            continue
    return 0


def _summary_from_pgn_game(game_pgn: str) -> GameSummary | None:
    """Build a GameSummary from one game's PGN (the /pgn archive-export fallback path).

    Chess.com's per-month JSON archive occasionally 404s with an internal-error body even though
    the games exist; the `/pgn` export of the same month still works, so we parse its headers here.
    """
    h = multipgn.headers_of(game_pgn)
    if not h:
        return None
    if (h.get("Variant") or "").strip():  # chess960 etc. — only standard chess is reviewable
        return None
    url = (h.get("Link") or h.get("Site") or "").strip()
    end_time = _epoch_from_pgn_headers(h)
    return GameSummary(
        game_id=url.rstrip("/").rsplit("/", 1)[-1] or url,
        url=url,
        white=(h.get("White") or "?").strip() or "?",
        black=(h.get("Black") or "?").strip() or "?",
        white_elo=_int_or_none(h.get("WhiteElo")),
        black_elo=_int_or_none(h.get("BlackElo")),
        result=(h.get("Result") or "*").strip() or "*",
        speed=classify_speed(h.get("TimeControl"), h.get("Event")),
        opening=_opening_from_pgn(game_pgn),
        date=_date_from(end_time) or (h.get("EndDate") or h.get("Date") or "").strip() or None,
        pgn=game_pgn if game_pgn.endswith("\n") else game_pgn + "\n",
        end_time=end_time,
    )


def _pgn_fallback_games(archive_url: str) -> list[GameSummary]:
    """Fetch a month's games via the `/pgn` export endpoint (best-effort; [] on any failure)."""
    try:
        resp = httpx.get(
            archive_url.rstrip("/") + "/pgn",
            headers=_headers(),
            timeout=config.CHESSCOM_TIMEOUT,
            follow_redirects=True,
        )
    except httpx.HTTPError:
        return []
    text = getattr(resp, "text", "") or ""
    if resp.status_code != 200 or not text.strip():
        return []
    out: list[GameSummary] = []
    for game_pgn in multipgn.split_pgn(text):
        summary = _summary_from_pgn_game(game_pgn)
        if summary is not None:
            out.append(summary)
    return out


def _fetch_month_games(archive_url: str) -> list[GameSummary]:
    """One month's standard-chess games, newest-first. Never aborts the whole walk.

    A monthly archive URL is listed in the index yet can still 404: either a genuinely-empty/
    phantom future month (skip it), or Chess.com's own broken-archive error where the games
    really exist (an "internal error" body) — for the latter the `/pgn` export still serves them,
    so we fall back to it rather than silently dropping the (often newest) month.
    """
    try:
        resp = httpx.get(
            archive_url, headers=_headers(), timeout=config.CHESSCOM_TIMEOUT, follow_redirects=True
        )
    except httpx.HTTPError:
        return []
    if resp.status_code == 200:
        try:
            month_games = resp.json().get("games", [])
        except json.JSONDecodeError:
            return []
        month = [
            _summary_from_json(g)
            for g in month_games
            if g.get("pgn") and g.get("rules", "chess") == "chess"
        ]
    elif resp.status_code == 404 and "future" not in (getattr(resp, "text", "") or "").lower():
        # Not a "Date cannot be set in the future" phantom month — a real archive that errored.
        month = _pgn_fallback_games(archive_url)
    else:
        month = []  # phantom future month, or a transient error we skip rather than abort on
    month.sort(key=lambda g: g.end_time, reverse=True)
    return month


def _resolve_username(username: str | None) -> str:
    name = (username or "").strip()
    if not name or name.lower() == "me":
        name = (config.CHESSCOM_USERNAME or "").strip()
    if not name:
        raise ChesscomError("A Chess.com username is required (set it in ⚙ Settings).")
    return name


def fetch_user_games(
    username: str,
    max: int | None = None,
    *,
    rated: bool | None = None,
    perf: str | None = None,
    color: str | None = None,
    since_days: int | None = None,
) -> list[GameSummary]:
    """Fetch a user's most recent games (newest first) as GameSummary objects.

    Walks the monthly archives newest-first until `max` games are collected (or, with
    `since_days`, until games get older than the window). Skips variants/odd games with no PGN.
    """
    name = _resolve_username(username)
    n = max if (max and max > 0) else config.LICHESS_DEFAULT_MAX
    cutoff = None
    if since_days and since_days > 0:
        cutoff = datetime.datetime.now(tz=datetime.timezone.utc).timestamp() - since_days * 86400
    speeds = {s.strip().lower() for s in (perf or "").split(",") if s.strip()}

    base = config.CHESSCOM_API_BASE
    # A 404 on the archives *index* means the username really doesn't exist; let it propagate.
    archives = _get_json(f"{base}/pub/player/{name}/games/archives").get("archives", [])
    games: list[GameSummary] = []
    for archive_url in reversed(archives):  # newest month first
        # A listed monthly archive can still 404 — a phantom/empty future month, or Chess.com's
        # own broken-archive error on a real month. `_fetch_month_games` skips the former and
        # falls back to the `/pgn` export for the latter, and never aborts the whole walk (so a
        # single bad newest-month archive can't hide every earlier month's games).
        month = _fetch_month_games(archive_url)
        for g in month:
            if cutoff is not None and g.end_time and g.end_time < cutoff:
                return games  # rest of history is older than the window
            if rated is not None and g.rated is not rated:
                continue
            if speeds and g.speed not in speeds:
                continue
            if color in ("white", "black") and getattr(g, color).lower() != name.lower():
                continue
            games.append(g)
            if len(games) >= n:
                return games
    return games


@dataclass
class PendingGame:
    game: GameSummary
    moves_id: str | None
    side: str


def select_new_games(username: str, limit: int, *, perf: str | None = None) -> tuple[int, int, list[PendingGame]]:
    name = _resolve_username(username)
    games = fetch_user_games(name, max=limit, perf=perf)
    records = history.load_records()
    urls = {(r.get("game_url") or "").strip().rstrip("/") for r in records}
    urls.discard("")
    keys = {(r.get("game_id"), r.get("reviewed_side")) for r in records}
    already = 0
    pending = []
    for game in games:
        if (game.url or "").strip().rstrip("/") in urls:
            already += 1
        elif game.pgn:
            moves_id, side = analysis_cache.key_from_pgn(game.pgn, self_handle=name)
            if moves_id is not None and (moves_id, side) in keys:
                already += 1
            else:
                pending.append(PendingGame(game, moves_id, side))
    return len(games), already, pending


_GAME_LOOKUP_MONTHS = 12


def _extract_game_id(raw: str) -> str:
    return (raw or "").strip().split("?")[0].split("#")[0].rstrip("/").rsplit("/", 1)[-1]


def fetch_game(game_id_or_url: str) -> GameSummary:
    gid = _extract_game_id(game_id_or_url)
    if not gid:
        raise ChesscomError("A Chess.com game id or URL is required.")
    name = _resolve_username("")
    base = config.CHESSCOM_API_BASE
    archives = _get_json(f"{base}/pub/player/{name}/games/archives").get("archives", [])
    for archive_url in list(reversed(archives))[:_GAME_LOOKUP_MONTHS]:
        for g in _fetch_month_games(archive_url):
            if g.game_id == gid:
                return g
    raise ChesscomError(
        f"Chess.com game {gid} was not found in {name}'s games from the last "
        f"{_GAME_LOOKUP_MONTHS} months."
    )
