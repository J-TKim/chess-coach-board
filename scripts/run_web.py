"""Run the web board standalone (without the MCP/Claude Code stdio path).

Two modes:

  - `scripts/run_web.py <pgn> <side> [elo]` — analyse a PGN up front, populate the shared
    ReviewSession, open the browser, then serve. The primary manual-test entry point.
  - `scripts/run_web.py --serve` (or no args) — just serve the board with an empty session and
    open the browser. This is the "app mode" launch used by the double-click launchers (which set
    CHESS_APP_MODE=1): the frontend then auto-loads the user's most recent Lichess game.

Usage:
    uv run python scripts/run_web.py my-game.pgn white [elo]

The optional 3rd arg is the player's Elo (overrides the PGN); omit it to read Elo from the PGN
headers (or fall back to default sensitivity).
"""
from __future__ import annotations

import logging
import sys
import threading
import time
import webbrowser
from pathlib import Path
from urllib.parse import unquote_plus

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import uvicorn
from fastapi import FastAPI

from server import config
from server.core import engine
from server.core import session as session_mod
from server.core import settings
from server.web import jobs
from server.web.pairing import QUERY_PARAM
from server.web.runner import app_for_serving, board_port_in_use


def _redact_pairing_key(record: logging.LogRecord) -> bool:
    args = record.args
    if not isinstance(args, tuple) or len(args) != 5:
        return True
    client, method, target, version, status = args
    if not isinstance(target, str):
        return True
    path, _, query = target.partition("?")
    if query:
        fields = query.split("&")
        for index, field in enumerate(fields):
            if unquote_plus(field.partition("=")[0]) == QUERY_PARAM:
                fields[index] = f"{QUERY_PARAM}=<redacted>"
        record.args = (client, method, path + "?" + "&".join(fields), version, status)
    return True


def _serve(app: FastAPI) -> None:
    logging.getLogger("uvicorn.access").addFilter(_redact_pairing_key)
    uvicorn.run(
        app,
        host=config.WEB_HOST,
        port=config.WEB_PORT,
        log_level="info",
        timeout_keep_alive=config.WEB_KEEP_ALIVE_SECONDS,
    )


def main() -> int:
    config.move_legacy_data_dir()
    settings.apply_saved()  # settings.json (set via the app's Settings panel) overrides env config
    args = sys.argv[1:]
    serve_only = not args or args[0] == "--serve"

    if not serve_only:
        path = args[0]
        player = args[1] if len(args) > 1 else "auto"
        elo = int(args[2]) if len(args) > 2 and args[2].isdigit() else None
        pgn = Path(path).read_text()

        print(f"Analysing {path} (player={player}, elo={elo or 'from PGN/default'}) ...", flush=True)
        t = time.time()
        sess, _ = jobs.analyze(pgn, player=player, elo=elo)
        session_mod.set_session(sess)
        print(
            f"Done in {time.time() - t:.1f}s — {len(sess.mistakes)} mistakes flagged "
            f"(player={sess.player}).",
            flush=True,
        )
    else:
        # App-mode launch: no PGN up front. The frontend auto-loads the most recent Lichess game
        # (it reads /api/app-config; the launcher sets CHESS_APP_MODE=1).
        print("Starting Chess Coach Board (app mode) — your most recent Lichess game opens in the browser.", flush=True)

    if board_port_in_use(config.WEB_HOST, config.WEB_PORT):
        print(f"Port {config.WEB_PORT} is already in use on this computer (another board still "
              "running?). Close it and try again.", flush=True)
        return 1
    url = config.board_url()
    print(f"Serving board at {url}  (keep this window open; close it or press Ctrl-C to quit)", flush=True)
    lan_url = config.lan_board_url()
    if lan_url:
        print(f"Other devices on your network can open {lan_url}", flush=True)
    if config.WEB_OPEN:  # CHESS_WEB_OPEN=0 keeps the browser from opening (e.g. tests/headless)
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()

    try:
        _serve(app_for_serving())
    finally:
        engine.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
