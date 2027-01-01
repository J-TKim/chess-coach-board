"""Configuration for the Chess Coach Board server.

All tunables live here so the engine, analysis, and MCP layers agree on defaults.
Values can be overridden via environment variables.
"""
from __future__ import annotations

import ctypes
import datetime
import ipaddress
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import time

# Repo root (this file is <repo>/server/config.py), used for repo-relative defaults.
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Public alias for the project root — the install dir the update-checker reasons about (presence of
# a `.git` here decides the update channel; see server.core.updates).
PROJECT_ROOT = _REPO_ROOT


def _read_app_version() -> str:
    """The single canonical app version: pyproject.toml's [project] version.

    pyproject.toml ships in EVERY distribution channel (git checkout, the source zip, and the
    rsynced `.app` bundle), so this one read works everywhere. Python is pinned >=3.11, so tomllib
    is always present; a regex fallback covers a malformed/partial read. Never raises — an unknown
    version degrades to "0.0.0" (the update-check then simply reports no update)."""
    path = os.path.join(_REPO_ROOT, "pyproject.toml")
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError:
        return "0.0.0"
    try:
        import tomllib
        ver = tomllib.loads(raw.decode("utf-8")).get("project", {}).get("version", "")
        if ver:
            return str(ver).strip()
    except Exception:  # noqa: BLE001 - fall through to the regex
        pass
    import re
    m = re.search(rb'(?m)^\s*version\s*=\s*["\']([^"\']+)["\']', raw)
    return m.group(1).decode("utf-8").strip() if m else "0.0.0"


def _default_data_dir() -> str:
    """User-level folder for history/cache/settings — the SHARED store.

    Resolved per-OS to the conventional app-data location so every entry point on a machine lands
    in the same place automatically: the MCP server (Claude Code) and the double-click `.app` thus
    read/write ONE history + analysis cache + coaching profile, with no machine-specific config.
    (The `.app` launcher also exports the macOS path explicitly, belt-and-suspenders.) Overridable
    with CHESS_DATA_DIR; set it to ``<repo>/.chess-review`` to keep data inside a dev checkout.
    """
    return os.path.join(_app_dir("Chess Coach Board", "chess-coach-board"), "data")


def _app_dir(name: str, linux_name: str) -> str:
    home = os.path.expanduser("~")
    if sys.platform == "darwin":
        return os.path.join(home, "Library", "Application Support", name)
    if os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming")
        return os.path.join(base, name)
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    return os.path.join(base, linux_name)


def _legacy_app_dir() -> str:
    return _app_dir("Tintin AI Chess Analysis", "tintin-ai-chess-analysis")


def _resolve_data_dir() -> str:
    """The effective DATA_DIR — the CHESS_DATA_DIR override, else the per-OS default."""
    return os.environ.get("CHESS_DATA_DIR", "").strip() or _default_data_dir()


def move_legacy_data_dir() -> None:
    global STOCKFISH_PATH
    if os.environ.get("CHESS_DATA_DIR", "").strip() or DATA_DIR != _default_data_dir():
        return
    legacy = _legacy_app_dir()
    current = os.path.dirname(_default_data_dir())
    if not os.path.isdir(legacy):
        return
    if os.path.lexists(current):
        print(
            f"[chess-data] Both {legacy} and {current} exist: using {current} and leaving {legacy} as it is.",
            file=sys.stderr,
            flush=True,
        )
        return
    from server.web.runner import board_port_in_use

    if board_port_in_use(WEB_HOST, WEB_PORT):
        raise SystemExit(
            f"[chess-data] A board is still running on port {WEB_PORT} (an older Chess Coach Board or "
            f"Tintin's AI Chess Analysis), so {legacy} was not moved. Close it and start again."
        )
    try:
        os.rename(legacy, current)
    except OSError as exc:
        raise SystemExit(
            f"[chess-data] Could not move {legacy} to {current} ({exc}). "
            "Close every other copy of the board and start it again."
        ) from exc
    STOCKFISH_PATH = _resolve_stockfish()
    print(f"[chess-data] Moved the data folder from {legacy} to {current}.", file=sys.stderr, flush=True)


def _managed_stockfish_path(data_dir: str | None = None) -> str:
    """Where the `.app` / launcher downloads Stockfish when there's no system engine AND no
    Homebrew (a clean Mac). It lives under DATA_DIR so it's shared by every entry point and
    auto-detected here — the launcher also exports STOCKFISH_PATH to it, belt-and-suspenders."""
    name = "stockfish.exe" if os.name == "nt" else "stockfish"
    return os.path.join(data_dir or _resolve_data_dir(), "engine", name)


# Common locations a Stockfish binary lands in across the package managers we point
# users at. Searched (in order) only when STOCKFISH_PATH isn't set and `stockfish`
# isn't on PATH, so a normal `brew`/`apt` install needs zero configuration.
_COMMON_STOCKFISH_PATHS = [
    "/opt/homebrew/bin/stockfish",  # macOS, Apple Silicon Homebrew
    "/usr/local/bin/stockfish",     # macOS Intel Homebrew / manual installs
    "/usr/bin/stockfish",           # Debian/Ubuntu apt
    "/usr/games/stockfish",         # some Linux distros put it here
]


def clean_path(value: str | None) -> str:
    """Normalise a user-entered filesystem path.

    Strips whitespace and any surrounding quotes — Windows Explorer's "Copy as path"
    wraps paths in double-quotes, and pasting that verbatim would make `shutil.which`
    look for a file whose name literally contains the quote characters (so a perfectly
    valid path reads as "not found"). Strips matching single/double quotes once.
    """
    s = (value or "").strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        s = s[1:-1].strip()
    legacy = _legacy_app_dir()
    if s.startswith(legacy + os.sep) and not os.path.exists(s):
        return os.path.join(os.path.dirname(_default_data_dir()), os.path.relpath(s, legacy))
    return s


def _resolve_stockfish() -> str:
    """Best-effort path to the Stockfish binary.

    Priority: an explicit STOCKFISH_PATH (honoured as set, resolved via PATH if it's a
    bare command) -> `stockfish` on PATH -> the common install locations above -> the
    launcher-managed download under DATA_DIR (so a clean-Mac `.app` install that fetched
    its own Stockfish is found with no config). Falls back to the bare name "stockfish" so
    the engine still raises a clear, actionable error (see stockfish_install_hint).
    """
    explicit = clean_path(os.environ.get("STOCKFISH_PATH"))
    if explicit:
        return shutil.which(explicit) or explicit
    found = shutil.which("stockfish")
    if found:
        return found
    for path in _COMMON_STOCKFISH_PATHS:
        if os.path.isfile(path):
            return path
    managed = _managed_stockfish_path()
    if os.path.isfile(managed):
        return managed
    return "stockfish"


def stockfish_install_hint(path: str | None = None) -> str:
    """One-line, copy-pasteable guidance shown when Stockfish can't be launched."""
    tried = path or STOCKFISH_PATH
    return (
        f"Stockfish engine not found (tried '{tried}'). Install it — macOS: "
        "`brew install stockfish`; Debian/Ubuntu: `sudo apt install stockfish` — or "
        "download it from https://stockfishchess.org/download/ and set STOCKFISH_PATH "
        "to the binary. See the README 'Installation' section."
    )


def is_apple_silicon() -> bool:
    """True on Apple Silicon *hardware*, even when this process runs translated under Rosetta 2.

    `platform.machine()` / `uname -m` report ``x86_64`` inside a Rosetta-translated process, so they
    can't be trusted to tell arm64 hardware from Intel here; ``sysctl -n hw.optional.arm64`` reports
    the hardware capability (``1`` on Apple Silicon) regardless of translation.
    """
    if sys.platform != "darwin":
        return False
    try:
        out = subprocess.run(
            ["sysctl", "-n", "hw.optional.arm64"], capture_output=True, text=True, timeout=3
        )
    except Exception:  # noqa: BLE001 - detection is best-effort; assume not-arm on any failure
        return False
    return out.stdout.strip() == "1"


# Mach-O CPU type for arm64 (base type 12 | the 0x01000000 64-bit ABI bit); x86/x86_64 has base 7.
_CPU_TYPE_ARM64 = 0x0100000C


def macho_arch(path: str) -> str:
    """The CPU architecture of a Mach-O binary: ``arm64`` | ``x86_64`` | ``universal`` | ``unknown``.

    Dependency-free: reads the Mach-O header (magic + cputype) directly, so no ``lipo``/``file``
    subprocess is needed. A fat/universal binary reports ``universal`` — it carries a native slice,
    so it is never the Rosetta-mismatch case.
    """
    try:
        with open(path, "rb") as fh:
            header = fh.read(8)
    except OSError:
        return "unknown"
    if len(header) < 8:
        return "unknown"
    magic = header[:4]
    # Fat / universal (FAT_MAGIC / FAT_MAGIC_64 and their byte-swapped forms).
    if magic in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf", b"\xbe\xba\xfe\xca", b"\xbf\xba\xfe\xca"):
        return "universal"
    # Thin Mach-O: the 4-byte cputype follows the magic, in the magic's endianness (64- or 32-bit).
    if magic in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe"):
        cputype = int.from_bytes(header[4:8], "little")
    elif magic in (b"\xfe\xed\xfa\xcf", b"\xfe\xed\xfa\xce"):
        cputype = int.from_bytes(header[4:8], "big")
    else:
        return "unknown"
    if cputype == _CPU_TYPE_ARM64:
        return "arm64"
    if cputype & 0xFF == 0x07:  # x86 / x86_64 (base cputype 7, with or without the 64-bit ABI bit)
        return "x86_64"
    return "unknown"


def stockfish_arch_report(path: str | None = None) -> dict:
    """Whether the resolved Stockfish is running sub-optimally under Rosetta 2 on Apple Silicon.

    An Intel (x86_64) Stockfish still runs on Apple Silicon, but translated under Rosetta 2 — notably
    slower for a search-heavy engine (and the symptom of the old first-run install bug that fetched
    the wrong build). This flags that case so the UI can offer a one-click swap to the native arm64
    build. Best-effort and macOS-only; everywhere else ``suboptimal`` is False.
    """
    resolved = clean_path(path) or STOCKFISH_PATH
    resolved = shutil.which(resolved) or (resolved if os.path.isfile(resolved) else "")
    if not resolved or not is_apple_silicon():
        return {"suboptimal": False, "hardware": "", "binary": "", "path": resolved, "can_fix": False}
    binary = macho_arch(resolved)
    suboptimal = binary == "x86_64"
    return {
        "suboptimal": suboptimal,
        "hardware": "arm64",
        "binary": binary,
        "path": resolved,
        # A native arm64 static Stockfish build (stockfish-macos-m1-apple-silicon) exists to download.
        "can_fix": suboptimal,
    }


# Path to the Stockfish binary. Auto-detected (PATH + common locations) so a standard
# install needs no config; override with the STOCKFISH_PATH env var.
STOCKFISH_PATH: str = _resolve_stockfish()

# Depth used for on-demand single-position analysis (get_engine_line, REPL checks).
# Fixed depth keeps evals reproducible and cacheable.
DEFAULT_DEPTH: int = int(os.environ.get("CHESS_DEFAULT_DEPTH", "18"))

# Depth used when sweeping every ply of a full game. Lower than DEFAULT_DEPTH so a
# full-game review finishes in reasonable time; positions can be re-deepened on
# demand via get_engine_line.
SWEEP_DEPTH: int = int(os.environ.get("CHESS_SWEEP_DEPTH", "16"))
PREPARE_DEPTH: int = int(os.environ.get("CHESS_PREPARE_DEPTH", "14"))

# Engine process pool size. 1-2 is plenty for a single-user local tool. Default 2 so the
# web /evaluate route and a concurrent MCP call don't serialise behind one engine.
ENGINE_POOL_SIZE: int = int(os.environ.get("CHESS_ENGINE_POOL_SIZE", "2"))

# Per-engine UCI options.
ENGINE_THREADS: int = int(os.environ.get("CHESS_ENGINE_THREADS", "2"))
ENGINE_HASH_MB: int = int(os.environ.get("CHESS_ENGINE_HASH_MB", "128"))

# Centipawn magnitude treated as "mate-equivalent" when converting mate scores.
MATE_SCORE_CP: int = 10000

# Identity. USERNAME is the canonical "me" handle (the player_id join key, coaching profile, and
# analyze_game(player="auto") side detection). Default MUST be empty: a non-empty default would
# silently become every fresh install's "me" (the downloadable app's launcher never sets
# CHESS_USERNAME), suppressing the first-run prompt.
#
# LICHESS_USERNAME is specifically the Lichess handle, which is what drives the "open my latest game"
# autoload. CHESSCOM_USERNAME is the chess.com handle; it drives the chess.com game fetch +
# auto-sync (server.core.chesscom) and folds into USERNAME's profile as a chesscom-pinned alias.
# These are derived together by `_compose_identity` (called from env at import and re-applied
# from settings.json), so a chess.com-only user (no Lichess handle) is still canonically identified
# by their chess.com name.
USERNAME: str = ""
LICHESS_USERNAME: str = ""
CHESSCOM_USERNAME: str = ""
# The user-typed "other accounts" string is preserved verbatim in USERNAME_ALIASES_RAW (so the
# Settings form round-trips it); USERNAME_ALIASES is the parsed (platform|None, handle) pairs *plus*
# the derived chesscom alias.
USERNAME_ALIASES_RAW: str = ""
USERNAME_ALIASES: list[tuple[str | None, str]] = []


def _parse_aliases(raw: str) -> list[tuple[str | None, str]]:
    """Parse CHESS_ALIASES into (platform|None, handle_lower) pairs.

    Just a comma-separated list of your other handles, e.g. "my_chesscom_name, my_other_name".
    Each item normally matches on any site; advanced users can pin one to a single platform with
    "platform:handle" ("chesscom:dpdemler"). All of them resolve to CHESS_USERNAME as the canonical
    player_id, so several accounts fold into one coaching profile (and into player="auto" detection).
    """
    pairs: list[tuple[str | None, str]] = []
    for tok in raw.split(","):
        tok = tok.strip()
        if not tok:
            continue
        if ":" in tok:
            plat, name = tok.split(":", 1)
            pairs.append((plat.strip().lower() or None, name.strip().lower()))
        else:
            pairs.append((None, tok.lower()))
    return pairs


def _compose_identity(lichess: str, chesscom: str, aliases_raw: str) -> None:
    """Set the identity globals coherently from the three user-facing inputs.

    Canonical USERNAME = the Lichess handle if given, else the chess.com handle (so a chess.com-only
    user is still attributed and profiled by their chess.com name). The chess.com handle folds into
    USERNAME's profile as a chesscom-pinned alias whenever it isn't already the canonical id. Called
    from the env at import and re-applied live by `settings.apply` (settings.json > env > defaults).
    """
    global USERNAME, LICHESS_USERNAME, CHESSCOM_USERNAME, USERNAME_ALIASES, USERNAME_ALIASES_RAW
    LICHESS_USERNAME = (lichess or "").strip()
    CHESSCOM_USERNAME = (chesscom or "").strip()
    USERNAME = LICHESS_USERNAME or CHESSCOM_USERNAME
    USERNAME_ALIASES_RAW = (aliases_raw or "").strip()
    aliases = _parse_aliases(USERNAME_ALIASES_RAW)
    if CHESSCOM_USERNAME and CHESSCOM_USERNAME.lower() != USERNAME.lower():
        aliases.append(("chesscom", CHESSCOM_USERNAME.lower()))
    USERNAME_ALIASES = aliases


# Identity from the env (.mcp.json setup path). Legacy CHESS_USERNAME is treated as the Lichess
# handle (it has always driven autoload); CHESS_CHESSCOM_USERNAME and CHESS_ALIASES are optional.
_compose_identity(
    os.environ.get("CHESS_USERNAME", ""),
    os.environ.get("CHESS_CHESSCOM_USERNAME", ""),
    os.environ.get("CHESS_ALIASES", ""),
)

# Game history (personalised coaching). Each analysed game is appended as one line to
# <DATA_DIR>/history/games.jsonl, deduped by (game_id, reviewed_side). Identity aliases
# (one person, several lichess/chess.com accounts) live in <DATA_DIR>/identities.json, and
# a rebuildable per-player profile is cached in <DATA_DIR>/profiles/<player_id>.json.
# CHESS_DATA_DIR overrides the location; CHESS_HISTORY=0 disables recording entirely.
# (_default_data_dir / _resolve_data_dir are defined near the top so Stockfish detection can
# also see the managed-engine path under DATA_DIR.)
DATA_DIR: str = _resolve_data_dir()
HISTORY_ENABLED: bool = os.environ.get("CHESS_HISTORY", "1") != "0"

# Disk cache of fully-analysed games (<DATA_DIR>/analysis-cache/<game_id>_<side>.json), keyed by
# the same (game_id, reviewed_side) history dedupes on. Reopening a game already analysed on this
# machine — even in a previous app session — then loads from disk instead of re-running the
# ~20-45s Stockfish sweep. Best-effort; CHESS_ANALYSIS_CACHE=0 disables it. The entry cap bounds
# disk growth (least-recently-used pruned); CHESS_ANALYSIS_CACHE_MAX=0 means unbounded.
ANALYSIS_CACHE_ENABLED: bool = os.environ.get("CHESS_ANALYSIS_CACHE", "1") != "0"
ANALYSIS_CACHE_MAX: int = int(os.environ.get("CHESS_ANALYSIS_CACHE_MAX", "1000"))

# The engine-grounded templated coaching blurb (history.coach_summary) is always attached to a
# session summary — it's free (no engine/Claude work). The richer, Claude-WRITTEN summary is
# generated on demand via /api/coach (a button in the UI), so it only spends the user's Claude
# subscription when asked. This flag controls whether the UI presses that button AUTOMATICALLY for
# each game opened; off by default (CHESS_COACH_AI_AUTO=1 to default it on).
COACH_AI_AUTO: bool = os.environ.get("CHESS_COACH_AI_AUTO", "0") == "1"

# Whether a generated AI coach summary is REMEMBERED across app restarts (persisted into the
# analysis cache alongside the game) so reopening a game shows the saved summary instead of
# spending the user's Claude subscription to regenerate it. On by default to save tokens; a
# Settings → Advanced toggle and CHESS_COACH_AI_PERSIST=0 turn it off (regenerate each session).
# The refresh (⟳) button on the summary card always forces a fresh write regardless.
COACH_AI_PERSIST: bool = os.environ.get("CHESS_COACH_AI_PERSIST", "1") == "1"

# Whether the in-browser "Ask your AI coach" chat injects the player's cross-game coaching profile
# (recurring patterns from history) into the prompt. On by default; a Settings-panel toggle and
# CHESS_PERSONALIZE_HISTORY=0 turn it off to send fewer tokens.
PERSONALIZE_HISTORY: bool = os.environ.get("CHESS_PERSONALIZE_HISTORY", "1") == "1"

# Self-terminate the server process after this many seconds of inactivity (no MCP tool call
# and no board request), so an abandoned session doesn't linger as a process forever. Activity
# resets the timer. Default 24h; CHESS_SESSION_TTL=0 disables the watchdog.
SESSION_TTL_SECONDS: int = int(os.environ.get("CHESS_SESSION_TTL", str(24 * 60 * 60)))


def _parse_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except ValueError:
        return default


def _parse_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)))
    except ValueError:
        return default


# Coaching profile is a HYBRID of two views so it adapts as a player improves:
#   - "recent form" = the last CHESS_PROFILE_RECENT games (a sliding window; <=0 means all games).
#   - "lifetime"    = CHESS_PROFILE_LIFETIME: unset/"all" -> all history (default); a positive N ->
#                     the last N games; "0" -> DISABLED, leaving only the recent window (i.e. a pure
#                     sliding window). Both are recomputed from the full games.jsonl, so widening a
#                     window later loses nothing.
PROFILE_RECENT_WINDOW: int = _parse_int("CHESS_PROFILE_RECENT", 100)


def _parse_lifetime(raw: str | None) -> int | None:
    raw = (raw or "").strip().lower()
    if raw in ("", "all"):
        return None  # all history
    try:
        return max(int(raw), 0)  # 0 disables the lifetime view; positive caps it
    except ValueError:
        return None


PROFILE_LIFETIME: int | None = _parse_lifetime(os.environ.get("CHESS_PROFILE_LIFETIME"))


def _parse_elo(raw: str | None) -> int | None:
    """Optional player strength (normalized ~chess.com/FIDE Elo). Blank/garbled -> None (Auto)."""
    raw = (raw or "").strip()
    if not raw or raw.lower() == "auto":
        return None
    try:
        return int(raw)
    except ValueError:
        return None


# The reviewed player's skill, used to tune how strict mistake detection is (stronger players get
# smaller win%-drop cutoffs flagged + a deeper sweep). None = "Auto": read each game's Elo from the
# PGN headers. A set value overrides the PGN. Surfaced editably in the Settings panel ("Skill level").
PLAYER_ELO: int | None = _parse_elo(os.environ.get("CHESS_PLAYER_ELO"))

# Lichess game import (so users don't paste PGNs). The fetch_games/fetch_game tools call the
# public Lichess API. Auth is OPTIONAL: set LICHESS_TOKEN to a Personal Access Token
# (https://lichess.org/account/oauth/token, no scopes needed for public game export) and requests
# are throttled per-token instead of per-IP — the escape hatch for heavy users who hit rate limits.
# Anonymous (no token) works fine for public games. LICHESS_API_BASE is overridable for testing.
LICHESS_TOKEN: str = os.environ.get("LICHESS_TOKEN", "").strip()
LICHESS_API_BASE: str = os.environ.get("LICHESS_API_BASE", "https://lichess.org").rstrip("/")
# How many recent games fetch_games returns when a count isn't given.
LICHESS_DEFAULT_MAX: int = int(os.environ.get("CHESS_LICHESS_MAX", "3"))
# HTTP timeout (seconds) for Lichess requests.
LICHESS_TIMEOUT: float = float(os.environ.get("CHESS_LICHESS_TIMEOUT", "20"))

# Chess.com game import (server.core.chesscom). Uses the public published-data API (no auth).
# CHESSCOM_API_BASE is overridable for testing. The auto-sync (POST /api/sync/chesscom) checks the
# configured user's newest CHESSCOM_SYNC_MAX games on app launch and analyses any not yet in
# history; CHESS_CHESSCOM_SYNC=0 disables the automatic sync (manual fetch still works). Both the
# on/off flag and the count are user-editable in the Settings panel (settings.json wins over env).
CHESSCOM_API_BASE: str = os.environ.get("CHESS_CHESSCOM_API_BASE", "https://api.chess.com").rstrip("/")
CHESSCOM_TIMEOUT: float = float(os.environ.get("CHESS_CHESSCOM_TIMEOUT", "20"))
CHESSCOM_SYNC_ENABLED: bool = os.environ.get("CHESS_CHESSCOM_SYNC", "1") != "0"
CHESSCOM_SYNC_MAX: int = int(os.environ.get("CHESS_CHESSCOM_SYNC_MAX", "5"))

SUPABASE_URL: str = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
SUPABASE_PUBLISHABLE_KEY: str = os.environ.get("SUPABASE_PUBLISHABLE_KEY", "").strip()
SUPABASE_TIMEOUT: float = float(os.environ.get("CHESS_SUPABASE_TIMEOUT", "20"))

# Endgame tablebase (server.core.tablebase). For <=7-man positions the in-browser chat / AI coach
# facts include the EXACT theoretical result (win/draw/loss + DTZ/DTM) from the public Lichess
# tablebase API, so endgame advice is precise instead of trusting a depth-limited eval. Best-effort
# (any network/parse failure is silently omitted). Endgame drills also probe, as do game reviews
# for marked player moves and the board timeline for marked opponent moves. CHESS_TABLEBASE=0
# disables it. The API base is overridable for tests.
TABLEBASE_ENABLED: bool = os.environ.get("CHESS_TABLEBASE", "1") != "0"
TABLEBASE_API_BASE: str = os.environ.get(
    "CHESS_TABLEBASE_API_BASE", "https://tablebase.lichess.ovh"
).rstrip("/")
TABLEBASE_TIMEOUT: float = float(os.environ.get("CHESS_TABLEBASE_TIMEOUT", "6"))

# Web board (Phase 4). The FastAPI server runs in the same process as the MCP server,
# sharing the one engine pool and ReviewSession. WEB_AUTOSTART=0 disables the autostart
# (e.g. when driving the web server standalone via scripts/run_web.py).
WEB_HOST: str = os.environ.get("CHESS_WEB_HOST", "127.0.0.1")
WEB_PORT: int = int(os.environ.get("CHESS_WEB_PORT", "8765"))
WEB_KEEP_ALIVE_SECONDS: int = 15 * 60
WEB_AUTOSTART: bool = os.environ.get("CHESS_WEB_AUTOSTART", "1") != "0"
# Auto-open the board in the default browser the first time a game is analysed, so a
# first-time user never has to be told the URL. Set CHESS_WEB_OPEN=0 to disable.
WEB_OPEN: bool = os.environ.get("CHESS_WEB_OPEN", "1") != "0"

# Binding to one of these listens on every interface, so other devices on the network can connect
# (the Settings panel's "Allow other devices on my network to connect" option saves "0.0.0.0").
WILDCARD_HOSTS = ("0.0.0.0", "::")


def normalize_web_host(value: object) -> str | None:
    """Clean a bind address from settings.json or the Settings API.

    Blank/None -> loopback; an IP literal (brackets allowed) or "localhost" -> its canonical form;
    anything else (a typo, a non-string from a hand-edited settings.json) -> None, so callers can
    reject it instead of saving a host the server can never bind (which would stop the app starting).
    """
    if value is None:
        return "127.0.0.1"
    if not isinstance(value, str):
        return None
    host = value.strip()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1].strip()
    if not host:
        return "127.0.0.1"
    if host.lower() == "localhost":
        return "localhost"
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        return None


def _browsable_host(host: str) -> str:
    """The address a browser on THIS computer uses for a server bound to `host`. A wildcard bind is
    not a connectable address (Windows browsers refuse http://0.0.0.0), so it maps to loopback."""
    host = (host or "").strip()
    if not host or host in WILDCARD_HOSTS:
        return "127.0.0.1"
    return f"[{host}]" if ":" in host else host


# The host the running web server actually bound, set just before uvicorn starts. A saved web_host
# only takes effect on the next launch, so "what works right now" reads this rather than WEB_HOST.
WEB_BOUND_HOST: str | None = None


def _live_host() -> str:
    return WEB_BOUND_HOST if WEB_BOUND_HOST is not None else WEB_HOST


def board_url() -> str:
    """URL to open/print for the board on this computer (never http://0.0.0.0)."""
    return f"http://{_browsable_host(_live_host())}:{WEB_PORT}"


_TUNNEL_PREFIXES = ("utun", "ipsec", "ppp", "tun", "wg")
_NEIGHBOURS = (4, 17, 0, 2, 2, 0x400)
_NETWORK_CHECK_INTERVAL = 3.0
_NETWORK_CACHE: tuple[float, list[tuple[str, str]], list[tuple[str, str]]] | None = None


def _command_output(*argv: str) -> str:
    return subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=3).stdout


def _words_after(text: str, key: str) -> set[str]:
    return {words[words.index(key) + 1] for words in map(str.split, text.splitlines()) if key in words[:-1]}


def _darwin_network() -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    defaults = _words_after(_command_output("route", "-n", "get", "default"), "interface:")
    interfaces: list[tuple[str, str]] = []
    name = ""
    for line in _command_output("ifconfig").splitlines():
        words = line.split()
        if words and not line[0].isspace():
            name = words[0].rstrip(":")
        elif words[:1] == ["inet"] and len(words) > 1:
            interfaces.append((name, words[1]))
    return [i for i in interfaces if i[0] in defaults], interfaces


def _linux_network() -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    defaults = _words_after(_command_output("ip", "-4", "route", "show", "default"), "dev")
    interfaces = [
        (words[1].split("@")[0], words[3].split("/")[0])
        for words in map(str.split, _command_output("ip", "-o", "-4", "addr", "show").splitlines())
        if len(words) > 3 and words[2] == "inet"
    ]
    return [i for i in interfaces if i[0] in defaults], interfaces


def _windows_routes() -> list[tuple[int, bool, str, str]]:
    return sorted(
        (int(words[-1]), words[0] == words[1] == "0.0.0.0", words[-2], words[-3])
        for words in map(str.split, _command_output("route", "print", "-4").splitlines())
        if len(words) > 4 and words[-1].isdigit()
    )


def _windows_network() -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    routes = _windows_routes()
    defaults = [("", ip) for _, is_default, ip, _ in routes if is_default]
    return defaults, [("", ip) for ip in dict.fromkeys(ip for _, _, ip, _ in routes)]


def _is_lan_ipv4(ip: str) -> bool:
    try:
        address = ipaddress.IPv4Address(ip)
    except ValueError:
        return False
    return not (address.is_loopback or address.is_unspecified)


def _read_network() -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    try:
        if sys.platform == "darwin":
            defaults, interfaces = _darwin_network()
        elif sys.platform.startswith("linux"):
            defaults, interfaces = _linux_network()
        elif sys.platform == "win32":
            defaults, interfaces = _windows_network()
        else:
            return [], []
    except (OSError, subprocess.SubprocessError):
        return [], []
    return [i for i in defaults if _is_lan_ipv4(i[1])], [i for i in interfaces if _is_lan_ipv4(i[1])]


def _network() -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    global _NETWORK_CACHE
    if _NETWORK_CACHE is None or time.monotonic() - _NETWORK_CACHE[0] >= _NETWORK_CHECK_INTERVAL:
        defaults, interfaces = _read_network()
        _NETWORK_CACHE = (time.monotonic(), defaults, interfaces)
    return _NETWORK_CACHE[1], _NETWORK_CACHE[2]


def _is_tunnel(interface: str) -> bool:
    return interface.startswith(_TUNNEL_PREFIXES)


def _neighbour_table() -> bytes:
    sysctl = ctypes.CDLL(None, use_errno=True).sysctl
    name = (ctypes.c_int * len(_NEIGHBOURS))(*_NEIGHBOURS)
    size = ctypes.c_size_t()
    if sysctl(name, len(name), None, ctypes.byref(size), None, 0):
        raise OSError(ctypes.get_errno(), "sysctl")
    table = ctypes.create_string_buffer(size.value)
    if sysctl(name, len(name), table, ctypes.byref(size), None, 0):
        raise OSError(ctypes.get_errno(), "sysctl")
    return table.raw[:size.value]


def _neighbour(table: bytes, ip: str) -> str:
    address = ipaddress.IPv4Address(ip).packed
    while len(table) >= 92:
        size, version, _, _, _, parts = struct.unpack_from("HBBHii", table)
        if version != 5 or not 92 <= size <= len(table):
            break
        entry, table = table[92:size], table[size:]
        if parts & 3 != 3 or entry[4:8] != address or entry[0] < 8 or entry[1] != 2:
            continue
        link = entry[(entry[0] + 3) & ~3:]
        if len(link) >= 8 and link[1] == 18 and link[6] == 6:
            start = 8 + link[5]
            if start + 6 <= link[0] <= len(link):
                return link[start:start + 6].hex(":")
    return ""


def hardware_address(ip: str) -> str | None:
    if not _is_lan_ipv4(ip):
        return None
    try:
        if sys.platform == "darwin":
            output = _neighbour(_neighbour_table(), ip)
            pattern = r"^(\S+)$"
        elif sys.platform.startswith("linux"):
            output = _command_output("ip", "neigh", "show", ip)
            pattern = rf"^{re.escape(ip)}\s+(?!.*\b(?:FAILED|INCOMPLETE)\b).*\blladdr\s+(\S+)"
        elif sys.platform == "win32":
            output = _command_output("arp", "-a", ip)
            pattern = rf"^\s*{re.escape(ip)}\s+(\S+)"
        else:
            return None
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(pattern, output, re.MULTILINE)
    address = match[1].lower().replace("-", ":") if match else ""
    if not re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", address) or address.endswith(":00:00:00:00:00"):
        return None
    return address


def router_address() -> str | None:
    try:
        if sys.platform == "darwin":
            route = _command_output("route", "-n", "get", "default")
            interfaces = _words_after(route, "interface:")
            gateway = next(iter(_words_after(route, "gateway:")), "")
        elif sys.platform.startswith("linux"):
            route = _command_output("ip", "-4", "route", "show", "default").partition("\n")[0]
            interfaces = _words_after(route, "dev")
            gateway = next(iter(_words_after(route, "via")), "")
        elif sys.platform == "win32":
            interfaces = set()
            gateway = next((gw for _, default, _, gw in _windows_routes() if default), "")
        else:
            return None
    except (OSError, subprocess.SubprocessError):
        return None
    if any(map(_is_tunnel, interfaces)) or not _is_lan_ipv4(gateway):
        return None
    return hardware_address(gateway)


def lan_addresses() -> set[str]:
    return {ip for name, ip in _network()[1] if not _is_tunnel(name)}


def lan_ip() -> str | None:
    """Best-effort LAN IPv4 of this computer (what a phone on the same Wi-Fi would type), or None.

    Connecting a UDP socket only selects the outbound interface; no packet is sent.
    """
    defaults, interfaces = _network()
    if not defaults:
        return _probe_lan_ip()
    return next((ip for name, ip in defaults + interfaces if not _is_tunnel(name)), None)


def _probe_lan_ip() -> str | None:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()
    return None if ip.startswith("127.") or ip == "0.0.0.0" else ip


def _reachable_from_network(host: str | None) -> bool:
    """True if a server bound to `host` accepts connections from other devices (not loopback-only)."""
    host = (host or "").strip()
    if host in WILDCARD_HOSTS:
        return True
    if not host or host == "localhost":
        return False
    try:
        return not ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def phone_access() -> dict:
    """Can a phone or tablet on the same network open the board, and at what address?

    `active`: the running server listens beyond loopback right now. `enabled`: the saved setting asks
    for it (it only takes effect on restart, so the two differ until then). `url`: the address to open
    on the phone: the live one when active, otherwise the one it will have after turning it on and
    restarting (None when this computer has no network address). Shared by Settings → Phone and
    the AI chat, so both always give the same answer.
    """
    active = _reachable_from_network(_live_host())
    enabled = _reachable_from_network(WEB_HOST)
    if active:
        ip = _lan_host()
    elif enabled:
        ip = _lan_host(WEB_HOST)
    else:
        ip = lan_ip()
    interfaces = _network()[1]
    return {
        "active": active,
        "enabled": enabled,
        "restart_needed": active != enabled,
        "url": f"http://{ip}:{WEB_PORT}" if ip else None,
        "port": WEB_PORT,
        "interface": next((name for name, address in interfaces if address == ip and name), None),
        "vpn": any(_is_tunnel(name) for name, _ in interfaces),
    }


def _lan_host(host: str | None = None) -> str | None:
    host = ((_live_host() if host is None else host) or "").strip()
    if host in WILDCARD_HOSTS:
        return lan_ip()
    if not host or host == "localhost":
        return None
    try:
        return None if ipaddress.ip_address(host).is_loopback else _browsable_host(host)
    except ValueError:
        return None


def lan_board_url(host: str | None = None) -> str | None:
    """URL other devices use to reach a board bound to `host` (default: the live bind), else None."""
    ip = _lan_host(host)
    return f"http://{ip}:{WEB_PORT}" if ip else None
# "App mode": set by the double-click launcher (Chess Coach Board.command / .bat) when serving the
# board standalone for users who never touch a terminal. The frontend reads it via
# /api/app-config and, when on, auto-loads the user's most recent Lichess game on open. Left off
# (0) for the MCP-driven board and dev `run_web.py <pgn>` runs, so neither gets a surprise autoload.
APP_MODE: bool = os.environ.get("CHESS_APP_MODE", "0") == "1"

# Local / self-hosted LLM for the in-browser chat + AI coach summary. When LOCAL_LLM_BASE_URL is
# set, the chat/coach are served by DIRECT HTTP to that server (see server.core.local_llm) — no
# `claude` CLI and no login needed — instead of the user's Claude subscription. Any server with an
# OpenAI-compatible /v1/chat/completions endpoint works (Ollama, LM Studio, llama.cpp, a LiteLLM
# proxy). LOCAL_LLM_MODEL names the model to request (e.g. "qwen2.5-coder"); required for the local
# path. Both are editable in the Settings panel. Leave the base URL blank to keep the default
# subscription path (headless `claude -p`).
LOCAL_LLM_BASE_URL: str = os.environ.get("CHESS_LOCAL_LLM_BASE_URL", "").strip()
LOCAL_LLM_MODEL: str = os.environ.get("CHESS_LOCAL_LLM_MODEL", "").strip()
# Optional credentials for the same path, so a *hosted* OpenAI-compatible provider works directly
# (OpenRouter, Together, Groq, DeepSeek, Mistral, Azure OpenAI, a remote LiteLLM proxy, ...) instead
# of needing a local gateway in front of it purely to attach the header. Blank for a truly local
# server (Ollama, LM Studio), which wants no auth. LOCAL_LLM_API_KEY_HEADER selects how the key is
# sent: blank/"auto" means `Authorization: Bearer <key>`, except Azure-looking hosts, which get
# Azure OpenAI's `api-key: <key>`; "bearer"/"authorization" or "api-key" force one of those; any
# other value is used as a literal header name (e.g. "X-Api-Key") carrying the raw key.
LOCAL_LLM_API_KEY: str = os.environ.get("CHESS_LOCAL_LLM_API_KEY", "").strip()
LOCAL_LLM_API_KEY_HEADER: str = os.environ.get("CHESS_LOCAL_LLM_API_KEY_HEADER", "").strip()

# "Bring your own Claude": the chat/coach over the Anthropic Messages API with the user's own key
# (see server.core.anthropic_api), billed per token instead of riding the Claude subscription that
# headless `claude -p` uses. Opt-in only: blank means the default subscription path.
# NOTE the CHESS_ prefix. We deliberately do NOT read ANTHROPIC_API_KEY, because a developer with
# that exported would otherwise be silently switched onto per-token billing; claude_bridge strips
# it from the `claude -p` child env for the same reason.
ANTHROPIC_API_KEY: str = os.environ.get("CHESS_ANTHROPIC_API_KEY", "").strip()
ANTHROPIC_MODEL: str = os.environ.get("CHESS_ANTHROPIC_MODEL", "").strip()

# --- Puzzle mode (server.core.puzzles / puzzle_rating) ------------------------------------------
# A tactical-trainer built on the same substrate (board, engine, claude_bridge, DATA_DIR). Puzzles
# ship as small compressed JSONL: a committed offline baseline (server/data/puzzles/baseline.jsonl.gz,
# >=100/band) plus dense per-band shards downloaded on demand (P3) from a SEPARATE data repo so the
# app's Releases tab stays app-versions-only. Per-user state (rating, seen_ids, streak) lives in
# <DATA_DIR>/puzzles/state.json. CHESS_PUZZLES=0 hides the feature entirely.
PUZZLES_ENABLED: bool = os.environ.get("CHESS_PUZZLES", "1") != "0"
# Dedicated puzzle-DATA repo (NOT the app repo) hosting the dense band shards as release assets.
PUZZLE_SHARD_REPO: str = os.environ.get(
    "CHESS_PUZZLE_SHARD_REPO", "Chess-analysis-mcp/tintins-chess-puzzles"
).strip()
PUZZLE_SHARD_TAG: str = os.environ.get("CHESS_PUZZLE_SHARD_TAG", "puzzles-v1").strip()
# Allow the background shard fetch (P3). 0 = baseline-only / fully offline. On first puzzle use the
# whole set (~16 MB / 23 bands) downloads in the background and is kept — no windowing, no LRU.
PUZZLE_DOWNLOAD: bool = os.environ.get("CHESS_PUZZLE_DOWNLOAD", "1") != "0"
# How long (seconds) a cached puzzle manifest.json is trusted before re-fetching from the data-repo
# release (P3), mirroring UPDATE_CHECK_INTERVAL. Best-effort; a failed refresh keeps the stale copy.
PUZZLE_MANIFEST_INTERVAL: int = _parse_int("CHESS_PUZZLE_MANIFEST_INTERVAL", 6 * 3600)
# Mix missed tactics from reviewed rapid games into Tactics. On by default, requires the engine.
PUZZLE_MISTAKE_INTERLEAVE: bool = os.environ.get("CHESS_PUZZLE_MISTAKE_INTERLEAVE", "1") != "0"
# Chance of trying a swap for a due or new tactic (0.2 = about one in five).
PUZZLE_MISTAKE_INTERLEAVE_PROB: float = _parse_float("CHESS_PUZZLE_MISTAKE_INTERLEAVE_PROB", 0.2)
# Only let an attempt move the Glicko rating when the puzzle's own RatingDeviation is below this
# (mirrors Lichess: well-established puzzles only). Higher-RD puzzles still play, but unrated.
# Kept generous: Glicko already down-weights a high-RD puzzle in the update, so a low gate here
# needlessly leaves a big slice of perfectly good puzzles unrated (at 90, ~1/3 of the baseline).
PUZZLE_MAX_RD: int = _parse_int("CHESS_PUZZLE_MAX_RD", 130)
# Show the solve/miss board animations (square flash, ripple ring, confetti, shake). Off = the
# result is conveyed by the verdict text colour alone (green / orange / red). Settings toggle.
PUZZLE_ANIMATIONS: bool = os.environ.get("CHESS_PUZZLE_ANIMATIONS", "1") != "0"
# Auto-load the next puzzle a beat after a solve (flow-state grinding) instead of waiting for the
# "Next puzzle" button. The frontend still holds long enough for the solve animations to finish
# before advancing. Only fires on a solve, never after "Show solution". Settings toggle; OFF by
# default (opt in via Settings) so a solve leaves you on the board until you press "Next puzzle".
PUZZLE_AUTO_ADVANCE: bool = os.environ.get("CHESS_PUZZLE_AUTO_ADVANCE", "0") != "0"
# "Puzzle storm" timed rush (P4): solve as many as you can before the clock runs out. Base clock in
# seconds; a combo run grants a small time bonus and a wrong move costs time (see puzzle_storm.py).
# Unrated by design (fast, ramping difficulty) - it only tracks a best-score highscore in state.json.
PUZZLE_STORM_DURATION: int = _parse_int("CHESS_PUZZLE_STORM_DURATION", 180)
DAY_START_HOUR: int = _parse_int("CHESS_DAY_START_HOUR", 3)


def training_day(moment: datetime.datetime) -> datetime.date:
    return (moment - datetime.timedelta(hours=DAY_START_HOUR)).date()


def _puzzle_dir() -> str:
    """Per-user puzzle state + downloaded shards (under DATA_DIR, shared by every entry point)."""
    return os.path.join(DATA_DIR, "puzzles")


# --- Auto-update (server.core.updates) ----------------------------------------------------------
# The app version (canonical = pyproject.toml). Surfaced via /api/app-config and compared against
# the latest GitHub release tag so the board can show a non-blocking "update available" notice.
APP_VERSION: str = _read_app_version()
# GitHub repo that publishes Releases (the update source of truth). "owner/name".
UPDATE_REPO: str = os.environ.get("CHESS_UPDATE_REPO", "J-TKim/chess-coach-board").strip()
USER_AGENT: str = "chess-coach-board (github.com/J-TKim/chess-coach-board)"
# Master switch for the update check (the network call to GitHub). 0 disables it entirely.
UPDATE_CHECK_ENABLED: bool = os.environ.get("CHESS_UPDATE_CHECK", "1") != "0"
# Min seconds between GitHub release lookups (cached in-process + on disk so restarts don't re-hit).
UPDATE_CHECK_INTERVAL: float = float(os.environ.get("CHESS_UPDATE_CHECK_INTERVAL", str(6 * 3600)))
# HTTP timeout (seconds) for the GitHub API call.
UPDATE_TIMEOUT: float = float(os.environ.get("CHESS_UPDATE_TIMEOUT", "8"))
