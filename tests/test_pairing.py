"""Pairing key for network access: with the board listening beyond loopback, another device must
present the key (scanned from the QR code in Settings → Phone) before it can use any route."""
from __future__ import annotations

import asyncio
import importlib
import json
import os
import stat
import subprocess
import sys
from http.cookies import SimpleCookie
from textwrap import dedent

import pytest
from fastapi.responses import Response, StreamingResponse
from fastapi.testclient import TestClient
from starlette.middleware.gzip import GZipMiddleware

from server import config
from server.core import history
from server.web import app as app_module
from server.web import pairing

PHONE = ("192.168.1.50", 50000)
BOARD = "192.168.1.20:8765"


@pytest.fixture
def lan(monkeypatch):
    """Network access on (bound to every interface) with a known pairing key."""
    monkeypatch.setattr(config, "WEB_HOST", "0.0.0.0")
    monkeypatch.setattr(config, "WEB_BOUND_HOST", "0.0.0.0")
    monkeypatch.setattr(config, "WEB_PORT", 8765)
    monkeypatch.setattr(config, "lan_ip", lambda: "192.168.1.20")
    monkeypatch.setattr(pairing, "_token", "test-key")
    return monkeypatch


def _phone():
    return TestClient(
        app_module.create_app(), client=PHONE, base_url=f"http://{BOARD}", follow_redirects=False
    )


def _computer():
    return TestClient(app_module.create_app(), follow_redirects=False)


def _paired():
    c = _phone()
    assert c.get("/?pair=test-key").status_code == 303
    return c


def test_unpaired_device_is_refused(lan):
    c = _phone()
    r = c.get("/api/app-config")
    assert r.status_code == 401 and "Not paired" in r.json()["error"]
    page = c.get("/")
    assert page.status_code == 401 and "QR code" in page.text


def test_valid_key_sets_cookie_and_redirects_without_the_key(lan):
    r = _phone().get("/", params={pairing.QUERY_PARAM: "test-key"})
    assert r.status_code == 303 and r.headers["location"] == "/"
    cookie = SimpleCookie(r.headers["set-cookie"])[pairing.COOKIE_NAME]
    assert cookie.value == "test-key"
    assert cookie["max-age"] == "34560000"
    assert cookie["httponly"] and cookie["samesite"].lower() == "lax"
    assert cookie["path"] == "/" and not cookie["secure"]


def test_standalone_access_log_redacts_pairing_keys():
    targets = {
        "/?pair=SECRET": "/?pair=<redacted>",
        "/board?mode=a%20b&pair=SECRET%26x=y&turn=1+2": "/board?mode=a%20b&pair=<redacted>&turn=1+2",
        "/?pair=SECRET&&p%61ir=SECOND": "/?pair=<redacted>&&pair=<redacted>",
        "/?repair=one&next=/?pair=two": "/?repair=one&next=/?pair=two",
        "/board": "/board",
    }
    # Uvicorn's dictConfig replaces process-wide logging handlers. Keep pytest's handlers isolated.
    probe = dedent("""
        import logging
        import sys
        from unittest.mock import patch

        import uvicorn
        from fastapi import FastAPI
        from scripts.run_web import _serve

        def emit(server):
            server.started = True
            logger = logging.getLogger("uvicorn.access")
            for target in sys.argv[1:]:
                logger.info('%s - "%s %s HTTP/%s" %d', "192.0.2.1:50000", "GET", target, "1.1", 303)

        with patch.object(uvicorn.Server, "run", emit):
            _serve(FastAPI())
    """)
    result = subprocess.run([sys.executable, "-c", probe, *targets], capture_output=True, text=True, check=True)
    assert "SECRET" not in result.stdout and "SECOND" not in result.stdout
    assert result.stdout.splitlines() == [
        f'INFO:     192.0.2.1:50000 - "GET {target} HTTP/1.1" 303 See Other' for target in targets.values()
    ]


def test_paired_device_can_use_the_board(lan):
    assert _paired().get("/api/app-config").status_code == 200


@pytest.mark.parametrize("bad", ["wrong", "", "test-key-extra", "tést"])
def test_wrong_key_is_refused(lan, bad):
    c = _phone()
    r = c.get("/api/app-config", params={"pair": bad})
    assert r.status_code == 401
    assert "set-cookie" not in r.headers
    assert c.get("/api/app-config").status_code == 401


def test_forged_cookie_is_refused(lan):
    c = _phone()
    c.cookies.set("chess_pair", "guess")
    assert c.get("/api/app-config").status_code == 401


def test_key_in_query_does_not_authorize_posts(lan):
    assert _phone().post("/api/chat-reset?pair=test-key").status_code == 401


def test_cross_origin_post_from_paired_device_is_blocked(lan):
    c = _paired()
    assert c.post("/api/chat-reset", headers={"Origin": "http://evil.example"}).status_code == 403
    assert c.post("/api/chat-reset", headers={"Origin": "null"}).status_code == 403
    assert c.post("/api/chat-reset", headers={"Origin": f"http://{BOARD}"}).status_code == 200


def test_this_computer_never_needs_the_key(lan):
    c = _computer()
    assert c.get("/api/app-config").status_code == 200
    assert c.post("/api/chat-reset").status_code == 200


def _rebound(base_url="http://evil.example:8765"):
    """A browser on this computer after DNS rebinding: loopback client, attacker's hostname."""
    return TestClient(
        app_module.create_app(), client=("127.0.0.1", 50001), base_url=base_url, follow_redirects=False
    )


def test_rebound_request_from_this_computer_is_refused(lan):
    c = _rebound()
    assert c.get("/api/settings").status_code == 403
    assert c.get("/api/phone-access").status_code == 403
    assert c.post("/api/chat-reset").status_code == 403


def test_cross_site_post_from_this_computer_is_refused(lan):
    c = _computer()
    assert c.post("/api/chat-reset", headers={"Origin": "https://evil.example"}).status_code == 403
    assert c.post("/api/chat-reset", headers={"Origin": "null"}).status_code == 403


def test_this_computer_can_use_any_of_its_own_names(lan):
    lan.setattr(app_module.socket, "gethostname", lambda: "My-Mac.local")
    for base in ("http://127.0.0.1:8765", "http://localhost:8765", f"http://{BOARD}", "http://my-mac.local:8765"):
        c = _rebound(base)
        assert c.get("/api/app-config").status_code == 200, base
        assert c.post("/api/chat-reset", headers={"Origin": base}).status_code == 200, base


def test_phone_with_unknown_host_is_refused_even_when_paired(lan):
    c = _paired()
    c.base_url = "http://evil.example:8765"
    assert c.get("/api/app-config").status_code == 403


def test_loopback_only_board_does_not_require_pairing(monkeypatch):
    monkeypatch.setattr(config, "WEB_HOST", "127.0.0.1")
    r = TestClient(app_module.create_app(), client=PHONE).get("/api/app-config")
    # Unchanged behaviour: the Host/Origin guard handles loopback, no pairing involved.
    assert r.status_code == 200


def test_this_computer_gets_the_pairing_link(lan):
    body = _computer().get("/api/phone-access").json()
    assert body["url"] == f"http://{BOARD}/?pair=test-key"
    assert body["address"] == f"http://{BOARD}"


def test_key_is_never_sent_to_other_devices(lan):
    c = _paired()
    body = c.get("/api/phone-access")
    assert "test-key" not in body.text
    assert body.json()["url"] == f"http://{BOARD}"
    for path in ("/api/settings", "/api/app-config", "/api/doctor"):
        assert "test-key" not in c.get(path).text


# --- a paired phone gets a large API answer compressed, this computer never does -----------------


@pytest.fixture
def long_history(lan):
    """One made-up game whose PGN makes /api/history a large answer."""
    history.append_record({"game_id": "made-up", "reviewed_side": "white", "pgn": "1. e4 * " * 2000})


def test_a_large_answer_is_compressed_for_a_paired_phone_only(long_history):
    computer, phone = (device().get("/api/history") for device in (_computer, _paired))
    assert "content-encoding" not in computer.headers
    assert phone.headers["content-encoding"] == "gzip" and phone.headers["vary"] == "Accept-Encoding"
    assert int(phone.headers["content-length"]) == phone.num_bytes_downloaded < len(phone.content)
    assert phone.json() == computer.json()


@pytest.mark.parametrize("device, path, headers, status", [
    (_paired, "/api/history", {"Accept-Encoding": "identity"}, 200),
    (_paired, "/api/settings", {}, 200),
    (_paired, "/main.js", {}, 200),
    (_paired, "/main.js", {"Range": "bytes=0-19999"}, 206),  # longer than minimum_size
    (_phone, "/api/history", {}, 401),
], ids=["no-gzip", "small", "static", "range", "not-paired"])
def test_any_other_answer_is_not_compressed(long_history, device, path, headers, status):
    r = device().get(path, headers=headers)
    assert r.status_code == status
    assert "content-encoding" not in r.headers


def _send_to_phone(answer, sent, method="GET"):
    """Send `answer`, an ASGI app, to a phone through the compression as create_app() sets it up. `sent` gets each
    message as it goes out; TestClient would collect the whole answer first and unpack it."""
    compression = next(m for m in app_module.create_app().user_middleware if issubclass(m.cls, GZipMiddleware))
    scope = {
        "type": "http", "asgi": {"spec_version": "2.4"}, "method": method, "path": "/api/made-up", "client": PHONE,
        "headers": [(b"accept-encoding", b"gzip")],
    }

    async def send(message):
        sent.append(message)

    asyncio.run(compression.cls(answer, *compression.args, **compression.kwargs)(scope, None, send))


def test_an_event_stream_reaches_a_phone_piece_by_piece():
    sent, sent_before_the_second = [], []

    async def events():
        yield "data: 1\n\n"
        sent_before_the_second.extend(sent)
        yield "data: 2\n\n"

    _send_to_phone(StreamingResponse(events(), media_type="text/event-stream"), sent)
    start, *pieces = sent
    assert b"content-encoding" not in dict(start["headers"])
    assert [piece["body"] for piece in pieces] == [b"data: 1\n\n", b"data: 2\n\n", b""]
    assert sent_before_the_second == [start, pieces[0]]


@pytest.mark.parametrize("method, answer", [
    ("GET", Response(b"x" * 20_000, headers={"Content-Encoding": "br"})),
    ("GET", Response(status_code=304, headers={"ETag": '"made-up"'})),
    ("HEAD", Response(headers={"Content-Length": "20000"})),
], ids=["encoded-already", "not-modified", "head"])
def test_an_answer_with_nothing_to_compress_stays_as_it_is(method, answer):
    before = answer.status_code, list(answer.raw_headers), answer.body  # a copy: the headers are changed in place
    sent = []
    _send_to_phone(answer, sent, method)
    start, body = sent
    assert (start["status"], start["headers"], body["body"]) == before


# --- the key is kept in the data folder, so a paired phone stays paired across restarts ----------


@pytest.fixture
def fresh(lan, tmp_path):
    """Network access on, an empty data folder and no key in memory: the board's first start."""
    lan.setattr(config, "DATA_DIR", str(tmp_path))
    lan.setattr(pairing, "_token", None)
    return tmp_path


def _restart():
    # A new process: the module starts again with no key in memory; the data folder stays.
    importlib.reload(pairing)


def _saved(folder):
    return json.loads((folder / "pairing.json").read_text(encoding="utf-8"))["token"]


def _pair(url):
    phone = _phone()
    assert phone.get(url).status_code == 303
    return phone


def _after_restart(phone):
    # The same phone (same cookie) talking to the restarted board.
    restarted = _phone()
    restarted.cookies.set(pairing.COOKIE_NAME, phone.cookies[pairing.COOKIE_NAME])
    return restarted


def test_first_start_saves_the_key_and_a_restart_keeps_it(fresh):
    app_module.create_app()
    key = _saved(fresh)
    assert _computer().get("/api/phone-access").json()["url"] == f"http://{BOARD}/?pair={key}"
    _restart()
    assert pairing.get_token() == key
    assert _computer().get("/api/phone-access").json()["url"] == f"http://{BOARD}/?pair={key}"


def test_a_paired_phone_stays_paired_after_a_restart(fresh):
    phone = _pair(_computer().get("/api/phone-access").json()["url"])
    assert phone.get("/api/app-config").status_code == 200
    _restart()
    assert _after_restart(phone).get("/api/app-config").status_code == 200


def test_new_key_unpairs_old_phones_and_the_new_code_pairs(fresh):
    computer = _computer()
    old_url = computer.get("/api/phone-access").json()["url"]
    old_phone = _pair(old_url)

    r = computer.post("/api/phone-access/new-key")
    assert r.status_code == 200 and r.json() == {"ok": True}  # the key itself is never in the reply

    assert old_phone.get("/api/app-config").status_code == 401
    assert _phone().get(old_url).status_code == 401  # the old code no longer pairs
    new_url = computer.get("/api/phone-access").json()["url"]
    assert new_url != old_url and new_url == f"http://{BOARD}/?pair={_saved(fresh)}"
    new_phone = _pair(new_url)
    assert new_phone.get("/api/app-config").status_code == 200

    # The new key is the saved one: it outlives a restart, and the old one stays dead.
    _restart()
    assert _after_restart(new_phone).get("/api/app-config").status_code == 200
    assert _after_restart(old_phone).get("/api/app-config").status_code == 401


def test_a_phone_cannot_make_a_new_key(fresh):
    key = pairing.get_token()
    phone = _pair(f"http://{BOARD}/?pair={key}")
    r = phone.post("/api/phone-access/new-key", headers={"Origin": f"http://{BOARD}"})
    assert r.status_code == 403 and "computer running the app" in r.json()["error"]
    assert _phone().post("/api/phone-access/new-key").status_code == 401  # not even paired
    assert pairing.get_token() == key == _saved(fresh)
    assert phone.get("/api/app-config").status_code == 200


def test_the_key_file_is_owner_only(fresh):
    # The most permissive umask: a plain open() would leave the file readable by everyone.
    previous = os.umask(0)
    try:
        pairing.get_token()
        first = stat.S_IMODE(os.stat(fresh / "pairing.json").st_mode)
        pairing.reset_token()
        rotated = stat.S_IMODE(os.stat(fresh / "pairing.json").st_mode)
    finally:
        os.umask(previous)
    if os.name == "posix":
        assert (oct(first), oct(rotated)) == (oct(0o600), oct(0o600))
    assert os.access(fresh / "pairing.json", os.W_OK)
    # Written through a temp file and renamed into place: nothing is left beside it.
    assert [p.name for p in fresh.iterdir()] == ["pairing.json"]


@pytest.mark.parametrize(
    "content",
    [b"", b"   ", b'{"token": "abc', b"\xff\xfe\x00garbage", b"[]", b"{}", b'{"token": ""}', b'{"token": 5}'],
)
def test_a_corrupt_or_empty_key_file_gets_a_fresh_key(fresh, content):
    (fresh / "pairing.json").write_bytes(content)
    key = pairing.get_token()
    assert len(key) >= 43
    assert _saved(fresh) == key  # rewritten, so the next start reads the same key
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(fresh / "pairing.json").st_mode) == 0o600
    _restart()
    assert pairing.get_token() == key


def test_the_key_is_saved_where_chmod_is_refused(fresh, lan):
    # Windows (os.chmod only toggles read-only), network shares, exotic filesystems: tightening the
    # mode is best-effort and must never stop the key from being saved.
    def refuse(*args, **kwargs):
        raise OSError("chmod is not supported here")

    lan.setattr(pairing.os, "chmod", refuse)
    key = pairing.get_token()
    assert _saved(fresh) == key
    assert pairing.reset_token() == _saved(fresh) != key


def test_a_data_folder_that_cannot_be_written(fresh, lan):
    (fresh / "a-file").write_text("")
    lan.setattr(config, "DATA_DIR", str(fresh / "a-file" / "data"))
    # The board still starts and pairs: the key lives in memory for this run, as it used to.
    phone = _pair(_computer().get("/api/phone-access").json()["url"])
    assert phone.get("/api/app-config").status_code == 200
    # A new key it can't save is refused rather than lost on the next restart: the old one stays.
    r = _computer().post("/api/phone-access/new-key")
    assert r.status_code == 500 and r.json()["ok"] is False
    assert phone.get("/api/app-config").status_code == 200


# A VPN routes 0/1 through utun8 while the default route stays on en0 (the Wi-Fi). en7 is a second,
# wired interface. The route/interface lists are faked; no test reads this computer's network.
VPN_NETWORK = (
    [("en0", "192.168.1.20")],
    [("en0", "192.168.1.20"), ("en7", "192.168.2.30"), ("utun8", "10.8.0.2")],
)


@pytest.fixture
def vpn(monkeypatch):
    """Network access on, with lan_ip() reading VPN_NETWORK instead of a stubbed address."""
    monkeypatch.setattr(config, "WEB_HOST", "0.0.0.0")
    monkeypatch.setattr(config, "WEB_BOUND_HOST", "0.0.0.0")
    monkeypatch.setattr(config, "WEB_PORT", 8765)
    monkeypatch.setattr(config, "_read_network", lambda: VPN_NETWORK)
    monkeypatch.setattr(pairing, "_token", "test-key")
    return monkeypatch


def test_wifi_address_is_this_computer_while_a_vpn_is_up(vpn):
    assert config.lan_ip() == "192.168.1.20"
    assert app_module._is_own_host("192.168.1.20")
    # Any other non-tunnel interface is this computer too.
    assert app_module._is_own_host("192.168.2.30")
    # The tunnel's address is not how a phone on the same Wi-Fi reaches it.
    assert not app_module._is_own_host("10.8.0.2")
    assert not app_module._is_own_host("192.168.1.21")


def test_phone_pairs_and_uses_the_board_over_wifi_while_a_vpn_is_up(vpn):
    c = _paired()
    assert c.get("/api/app-config").status_code == 200
    assert c.post("/api/chat-reset", headers={"Origin": f"http://{BOARD}"}).status_code == 200


def test_phone_using_the_tunnel_address_is_refused(vpn):
    c = TestClient(
        app_module.create_app(), client=PHONE, base_url="http://10.8.0.2:8765", follow_redirects=False
    )
    assert c.get("/?pair=test-key").status_code == 403
