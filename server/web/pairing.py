"""Pairing credential for network access ("Allow other devices on my network to connect").

Bound to loopback, only this computer can reach the board. Bound to the network, anyone on the Wi-Fi
could otherwise call the API (spend the user's Claude quota, read game history). So when the server
listens beyond loopback, every request from ANOTHER device must carry a secret that only the person at
this computer can hand over: it is shown as a QR code / link in the 📱 Phone popover (the token is only
ever returned to this computer). Scanning it sets an HttpOnly, SameSite=Lax cookie on the phone.

Requests from this computer never need it.
"""
from __future__ import annotations

import json
import os
import secrets
import tempfile
import threading

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response

from server import config
from server.core import settings
from server.web.local_client import is_local_client

COOKIE_NAME = "chess_pair"
COOKIE_MAX_AGE = 400 * 24 * 60 * 60
QUERY_PARAM = "pair"

_token: str | None = None
_lock = threading.Lock()


def _path() -> str:
    return os.path.join(config.DATA_DIR, "pairing.json")


def _load() -> str | None:
    try:
        with open(_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    token = data.get("token") if isinstance(data, dict) else None
    return token if isinstance(token, str) and token else None


def _save(token: str) -> None:
    path = _path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".pairing-", suffix=".tmp", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"token": token}, fh)
        try:
            os.chmod(tmp, settings.FILE_MODE)
        except OSError:
            pass
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def get_token() -> str:
    global _token
    with _lock:
        token = _token or _load()
        if token is None:
            token = secrets.token_urlsafe(32)
            try:
                _save(token)
            except OSError:
                pass
        _token = token
        return token


def reset_token() -> str:
    """Issue a fresh token (invalidates every paired device)."""
    global _token
    token = secrets.token_urlsafe(32)
    with _lock:
        _save(token)
        _token = token
    return token


def required() -> bool:
    """True when the server is configured to listen beyond loopback, so remote clients must pair."""
    return config._reachable_from_network(config.WEB_HOST)


def _matches(candidate: str | None) -> bool:
    if not candidate:
        return False
    return secrets.compare_digest(candidate.encode("utf-8"), get_token().encode("utf-8"))


def with_token(url: str | None) -> str | None:
    """The pairing link for the QR code: the board address plus the token. Local callers only."""
    return f"{url}/?{QUERY_PARAM}={get_token()}" if url else None


_UNPAIRED_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Pair this device</title>
<style>html{color-scheme:light;background:#F6F7F0;color:#102D29;font:100%/1.5 system-ui,sans-serif}body{max-width:30rem;margin:clamp(1.5rem,10vh,6rem) auto;padding:0 clamp(18px,5vw,32px);overflow-wrap:anywhere}h1{font:700 2.125rem/2.375rem system-ui,sans-serif;letter-spacing:-.045em;margin:0}</style>
</head><body>
<h1>Pair this device</h1>
<p>This board needs a pairing key before another device can use it.</p>
<p>On the computer running the app, press <b>📱 Phone</b> at the top of the board and scan the QR code
with this device's camera.</p>
<p>(Typing the address by hand isn't enough. If this device was paired before, scan the code again.)</p>
</body></html>"""


def _unpaired(request: Request) -> Response:
    if request.url.path.startswith("/api/"):
        return JSONResponse(
            {"error": "Not paired. On the computer running the app, press 📱 Phone and scan the QR code."},
            status_code=401,
        )
    return HTMLResponse(_UNPAIRED_HTML, status_code=401)


def _origin_matches_host(request: Request) -> bool:
    """For state-changing requests from another device: Origin, if sent, must be the board itself."""
    origin = request.headers.get("origin")
    if origin is None:
        return True  # non-browser client, or an old browser; SameSite=Lax keeps the cookie off cross-site POSTs
    if "://" not in origin:  # "null" and other opaque values
        return False
    host = request.headers.get("host", "").strip().lower()
    return bool(host) and origin.split("://", 1)[1].strip().lower() == host


def check(request: Request) -> Response | None:
    """Gate a request from another device. None = let it through; otherwise the response to send.

    Callers skip this when `required()` is false; this computer's own requests always pass.
    """
    if is_local_client(request):
        return None
    supplied = request.query_params.get(QUERY_PARAM)
    if supplied is not None and request.method in ("GET", "HEAD"):
        if not _matches(supplied):
            return _unpaired(request)
        # Valid: remember it in a cookie and drop the key from the address bar (history, referrers).
        resp = RedirectResponse("/", status_code=303)
        # Lax, not Strict: a Strict cookie is withheld from this same redirect when the link was
        # opened from another app or site, so the phone would land on the "pair" page. Lax still
        # withholds it from cross-site POSTs, and other sites are refused by the Origin checks.
        resp.set_cookie(COOKIE_NAME, supplied, max_age=COOKIE_MAX_AGE, httponly=True, samesite="lax", path="/")
        return resp
    if not _matches(request.cookies.get(COOKIE_NAME)):
        return _unpaired(request)
    if request.method not in ("GET", "HEAD", "OPTIONS") and not _origin_matches_host(request):
        return PlainTextResponse("Forbidden: cross-origin request.", status_code=403)
    return None
