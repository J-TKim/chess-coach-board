"""Pairing credential for network access ("Allow other devices on my network to connect").

Bound to loopback, only this computer can reach the board. Bound to the network, anyone on the Wi-Fi
could otherwise call the API (spend the user's Claude quota, read game history). So when the server
listens beyond loopback, requests from ANOTHER device normally need a secret that only the person at
this computer can hand over: it is shown as a QR code / link in Settings → Phone (the token is only
ever returned to this computer). Scanning it sets an HttpOnly, SameSite=Lax cookie on the phone.

On the chosen network, a remembered phone can also start the page and get the cookie by its
hardware address. The default router identifies the network and can never count as a phone.
Requests from this computer never need the key.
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
from server.web.local_client import client_ip, is_local_client

COOKIE_NAME = "chess_pair"
COOKIE_MAX_AGE = 400 * 24 * 60 * 60
QUERY_PARAM = "pair"

_token: str | None = None
_lock = threading.Lock()


def _path() -> str:
    return os.path.join(config.DATA_DIR, "pairing.json")


def _load() -> tuple[str | None, str | None, list[str]]:
    try:
        with open(_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None, None, []
    token = data.get("token") if isinstance(data, dict) else None
    if not isinstance(token, str) or not token:
        return None, None, []
    network = data.get("network")
    devices = data.get("devices")
    return token, network, devices if isinstance(devices, list) else []


def _save(token: str, network: str | None = None, devices: list[str] | None = None) -> None:
    data: dict = {"token": token}
    if network:
        data.update(network=network, devices=devices or [])
    path = _path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".pairing-", suffix=".tmp", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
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
        token = _token or _load()[0]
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
        _save(token, _load()[1])
        _token = token
    return token


def remember_status() -> dict:
    _, network, devices = _load()
    on = network is not None and network == config.router_address()
    return {"remember": on, "remembered": len(devices) if on else 0}


def set_remember(on: bool) -> dict | None:
    network = config.router_address() if on else None
    if on and not network:
        return None
    with _lock:
        token, current, devices = _load()
        if network != current:
            devices = []
            _save(_token or token or secrets.token_urlsafe(32), network)
        return {"remember": on, "remembered": len(devices)}


def _remember_or_recognize(request: Request, credential: str | None) -> str | None:
    ip = client_ip(request)
    if ip is None or ip.version != 4:
        return None
    _, network, _ = _load()
    if not network or str(ip) in config.lan_addresses() or network != config.router_address():
        return None
    device = config.hardware_address(str(ip))
    if not device or device == network:
        return None
    with _lock:
        _, current, devices = _load()
        if current != network:
            return None
        if device in devices:
            return _token
        if credential and credential == _token:
            try:
                _save(credential, network, [*devices, device])
            except OSError:
                pass
    return None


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
<style>html{color-scheme:light;background:#FBFBF6;color:#132D26;font:100%/1.5 system-ui,sans-serif}body{max-width:30rem;margin:clamp(1.5rem,10vh,6rem) auto;padding:0 clamp(18px,5vw,32px);overflow-wrap:anywhere}h1{font:700 2.125rem/2.375rem system-ui,sans-serif;letter-spacing:-.045em;margin:0}</style>
</head><body>
<h1>Pair this device</h1>
<p>This board needs a pairing key before another device can use it.</p>
<p>On the computer running the app, open <b>Settings → Phone</b> and scan the QR code
with this device's camera.</p>
<p>(Typing the address by hand isn't enough. If this device was paired before, scan the code again.)</p>
</body></html>"""


def _unpaired(request: Request) -> Response:
    if request.url.path.startswith("/api/"):
        return JSONResponse(
            {"error": "Not paired. On the computer running the app, open Settings → Phone and scan the QR code."},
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


def set_cookie(response: Response, token: str) -> None:
    # Lax, not Strict: a Strict cookie is withheld from this same redirect when the link was
    # opened from another app or site, so the phone would land on the "pair" page. Lax still
    # withholds it from cross-site POSTs, and other sites are refused by the Origin checks.
    response.set_cookie(COOKIE_NAME, token, max_age=COOKIE_MAX_AGE, httponly=True, samesite="lax", path="/")


def check(request: Request) -> Response | None:
    """Gate a request from another device. None = let it through; otherwise the response to send.

    Callers skip this when `required()` is false; this computer's own requests always pass.
    """
    if is_local_client(request):
        return None
    reading = request.method in ("GET", "HEAD")
    supplied = request.query_params.get(QUERY_PARAM) if reading else None
    credential = supplied if supplied is not None else request.cookies.get(COOKIE_NAME)
    paired = _matches(credential)
    if supplied is not None and not paired:
        return _unpaired(request)
    if reading and request.url.path == "/":
        known = _remember_or_recognize(request, credential if paired else None)
        if known and not paired:
            request.state.pairing_token = known
            request.scope["headers"] = [
                (key, value) for key, value in request.scope["headers"]
                if key.lower() not in (b"if-none-match", b"if-modified-since")
            ]
            return None
    if supplied is not None:
        # Valid: remember it in a cookie and drop the key from the address bar (history, referrers).
        resp = RedirectResponse("/", status_code=303)
        set_cookie(resp, supplied)
        return resp
    if not paired:
        return _unpaired(request)
    if request.method not in ("GET", "HEAD", "OPTIONS") and not _origin_matches_host(request):
        return PlainTextResponse("Forbidden: cross-origin request.", status_code=403)
    return None
