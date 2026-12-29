"""Cloud (Supabase) games source: the read-only client, its routes, and opening a stored analysis.

Supabase is faked by replacing `httpx.post` (the same way the Lichess and Chess.com tests fake
`httpx.get`), every game id and player name is made up, and an autouse spy fails any test that
launches Stockfish or starts an analysis.
"""
from __future__ import annotations

import datetime
import json

import chess.engine
import httpx
import pytest
from fastapi.testclient import TestClient

from server import config
from server.core import analysis_cache
from server.core import game_analysis
from server.core import history
from server.core import session as session_mod
from server.core.puzzle_mistakes import practice_key
from server.core import settings as settings_mod
from server.core import supabase
from server.web import app as app_module
from server.web import jobs
from server.web import pairing

URL = "https://fake-project.supabase.co"
KEY = "sb_publishable_fake_key_for_tests"
GAME_ID = "100000000001"
PHONE = ("192.168.1.50", 50000)
BOARD = "192.168.1.20:8765"

# Fool's mate with clocks: White (the reviewed side) blunders with 2. g4 after one second.
PGN = (
    '[Event "Live Chess"]\n[Site "Chess.com"]\n[Date "2026.11.30"]\n'
    '[White "alice"]\n[Black "bob"]\n[Result "0-1"]\n[WhiteElo "700"]\n[BlackElo "710"]\n'
    '[TimeControl "600"]\n[UTCDate "2026.11.30"]\n[Termination "bob won by checkmate"]\n'
    f'[Link "https://www.chess.com/game/live/{GAME_ID}"]\n\n'
    "1. f3 {[%clk 0:09:58]} 1... e5 {[%clk 0:09:55]} 2. g4 {[%clk 0:09:57]} "
    "2... Qh4# {[%clk 0:09:50]} 0-1\n"
)

# Evals by ply, from the side to move: (win%, centipawns, principal variation, mate-in).
_EVALS = {
    0: (50.0, 0.0, ["e2e4", "e7e5"], None),
    1: (60.0, 40.0, ["e7e5", "g2g4"], None),
    2: (40.0, -40.0, ["e2e4", "d8h4"], None),
    3: (100.0, 10000.0, ["d8h4"], 1),
}


def _fake_eval(board, *, depth):
    if board.is_checkmate():
        return game_analysis._PosEval(win_stm=0.0, cp_stm=-10000.0, best_pv_uci=[], is_terminal=True)
    win, cp, pv, mate = _EVALS[board.ply()]
    return game_analysis._PosEval(
        win_stm=win, cp_stm=cp, best_pv_uci=pv, is_terminal=False, mate=mate
    )


@pytest.fixture(scope="module")
def stored_session() -> dict:
    """The `session` JSON exactly as the review cache (and so `chess_games.session`) stores it."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(config, "PLAYER_ELO", None)
        mp.setattr(game_analysis, "_evaluate_position", _fake_eval)
        sess = game_analysis.analyze_game(PGN, player="white")
    return json.loads(sess.model_dump_json())


@pytest.fixture(autouse=True)
def no_engine(monkeypatch, tmp_path):
    """Fresh board state, and a record of any attempt to launch Stockfish or run an analysis."""
    started: list = []

    def refuse_engine(*args, **kwargs):
        started.append(("engine", args))
        raise FileNotFoundError("Stockfish launch attempted")

    def refuse_analysis(*args, **kwargs):
        started.append(("analysis", args))
        raise AssertionError("analysis started")

    monkeypatch.setattr(chess.engine.SimpleEngine, "popen_uci", refuse_engine)
    monkeypatch.setattr(jobs, "_analyze_game", refuse_analysis)
    monkeypatch.setattr(config, "STOCKFISH_PATH", "/nonexistent/stockfish")
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "HISTORY_ENABLED", False)
    session_mod.clear_session()
    yield started
    session_mod.clear_session()
    assert started == [], f"an engine or analysis was started: {started}"


class _Resp:
    def __init__(self, status_code: int, payload=None, text: str | None = None):
        self.status_code = status_code
        self.text = text if text is not None else json.dumps(payload)

    def json(self):
        return json.loads(self.text)


@pytest.fixture
def fake_supabase(monkeypatch):
    """Configured board + a programmable fake for `POST <url>/rest/v1/rpc/<name>`."""
    box: dict = {"calls": [], "rpc": {}}

    def fake_post(url, **kwargs):
        box["calls"].append({"url": url, **kwargs})
        reply = box["rpc"][url.rsplit("/rpc/", 1)[-1]]
        return reply(kwargs["json"]) if callable(reply) else _Resp(200, reply)

    monkeypatch.setattr(supabase.httpx, "post", fake_post)
    monkeypatch.setattr(config, "SUPABASE_URL", URL)
    monkeypatch.setattr(config, "SUPABASE_PUBLISHABLE_KEY", KEY)
    return box


def _row(game_id: str = GAME_ID, **over) -> dict:
    row = {
        "game_id": game_id,
        "played_at": "2026-11-30T15:29:36+00:00",
        "time_class": "rapid",
        "time_control": "600",
        "color": "white",
        "result": "loss",
        "opponent": "bob",
        "rating": 700,
        "opponent_rating": 710,
        "opening": "Barnes Opening",
        "eco": "A00",
        "accuracy": 41.2,
        "has_session": True,
    }
    row.update(over)
    return row


def _game(session: dict | None, game_id: str = GAME_ID) -> dict:
    return {
        **_row(game_id, has_session=session is not None),
        "platform": "chesscom",
        "url": f"https://www.chess.com/game/live/{game_id}",
        "pgn": PGN,
        "analysis": {},
        "session": session,
    }


def _client() -> TestClient:
    return TestClient(app_module.create_app())


# --- list: filters, defaults, paging ----------------------------------------------------------


def test_list_sends_every_filter_and_the_page_to_the_rpc(fake_supabase):
    page = {"total": 1, "games": [_row()]}
    fake_supabase["rpc"]["chess_list_games"] = page
    r = _client().get(
        "/api/supabase/games",
        params={
            "time_class": "rapid",
            "color": "white",
            "result": "loss",
            "from": "2026-11-01",
            "to": "2026-11-30",
            "opening": " Barnes ",
            "limit": 20,
            "offset": 40,
        },
    )
    assert r.status_code == 200 and r.json() == page
    (call,) = fake_supabase["calls"]
    assert call["url"] == f"{URL}/rest/v1/rpc/chess_list_games"
    assert call["json"] == {
        "p_filter": {
            "time_class": "rapid",
            "color": "white",
            "result": "loss",
            "from": "2026-11-01T00:00:00+00:00",
            "to": "2026-12-01T00:00:00+00:00",
            "opening": "Barnes",
        },
        "p_limit": 20,
        "p_offset": 40,
    }
    # Publishable keys belong in the apikey header, never in Authorization: Bearer.
    assert call["headers"] == {"apikey": KEY}
    assert call["timeout"] == config.SUPABASE_TIMEOUT


@pytest.mark.parametrize(
    "day_from, day_to, sent_from, sent_to",
    [
        ("2026-11-30", "2026-11-30", "2026-11-30T00:00:00+00:00", "2026-12-01T00:00:00+00:00"),
        ("2026-12-01", "2026-12-31", "2026-12-01T00:00:00+00:00", "2027-01-01T00:00:00+00:00"),
        ("", "2028-02-28", None, "2028-02-29T00:00:00+00:00"),
        ("2026-11-01", "", "2026-11-01T00:00:00+00:00", None),
    ],
)
def test_dates_become_utc_day_bounds_with_the_to_day_included(
    fake_supabase, day_from, day_to, sent_from, sent_to
):
    # The RPC filters played_at >= from and played_at < to, so `to` must be the start of the
    # day after the chosen to-day. Days are UTC days, as everywhere else on the board.
    fake_supabase["rpc"]["chess_list_games"] = {"total": 0, "games": []}
    _client().get("/api/supabase/games", params={"from": day_from, "to": day_to})
    sent = fake_supabase["calls"][0]["json"]["p_filter"]
    assert (sent.get("from"), sent.get("to")) == (sent_from, sent_to)


def test_a_one_day_range_keeps_the_whole_day_and_nothing_else(fake_supabase):
    played = [
        "2026-11-29T23:59:59+00:00",
        "2026-11-30T00:00:00+00:00",
        "2026-11-30T23:59:59+00:00",
        "2026-12-01T00:00:00+00:00",
    ]
    rows = [_row(f"10000000020{i}", played_at=at) for i, at in enumerate(played)]

    def sql_like(args):
        # The same comparison the real function makes on timestamptz values.
        lo = datetime.datetime.fromisoformat(args["p_filter"]["from"])
        hi = datetime.datetime.fromisoformat(args["p_filter"]["to"])
        hits = [r for r in rows if lo <= datetime.datetime.fromisoformat(r["played_at"]) < hi]
        return _Resp(200, {"total": len(hits), "games": hits})

    fake_supabase["rpc"]["chess_list_games"] = sql_like
    body = _client().get("/api/supabase/games", params={"from": "2026-11-30", "to": "2026-11-30"})
    assert [g["played_at"] for g in body.json()["games"]] == played[1:3]


@pytest.mark.parametrize("bad", ["2026-13-01", "30.11.2026", "yesterday"])
def test_an_unreadable_date_is_refused_before_calling_supabase(fake_supabase, bad):
    r = _client().get("/api/supabase/games", params={"to": bad})
    assert r.status_code == 400 and "2026-11-30" in r.json()["error"]
    assert fake_supabase["calls"] == []


def test_blank_filters_are_left_out_and_the_rpc_defaults_apply(fake_supabase):
    fake_supabase["rpc"]["chess_list_games"] = {"total": 0, "games": []}
    r = _client().get("/api/supabase/games", params={"color": "", "opening": "   "})
    assert r.status_code == 200
    assert fake_supabase["calls"][0]["json"] == {"p_filter": {}, "p_limit": 50, "p_offset": 0}


@pytest.mark.parametrize(
    "params, expected",
    [({"limit": 500}, (200, 0)), ({"limit": 0, "offset": -5}, (1, 0)), ({"limit": 7}, (7, 0))],
)
def test_limit_and_offset_stay_within_what_the_rpc_accepts(fake_supabase, params, expected):
    fake_supabase["rpc"]["chess_list_games"] = {"total": 0, "games": []}
    _client().get("/api/supabase/games", params=params)
    sent = fake_supabase["calls"][0]["json"]
    assert (sent["p_limit"], sent["p_offset"]) == expected


def test_paging_walks_every_game_once_in_order(fake_supabase):
    rows = [_row(f"1000000001{i:02d}") for i in range(45)]

    def page(args):
        start = args["p_offset"]
        return _Resp(200, {"total": len(rows), "games": rows[start : start + args["p_limit"]]})

    fake_supabase["rpc"]["chess_list_games"] = page
    client = _client()
    # Same walk as the tab's "Show more": next offset = games shown so far, until total.
    shown: list = []
    total = None
    while total is None or len(shown) < total:
        body = client.get("/api/supabase/games", params={"limit": 20, "offset": len(shown)}).json()
        total = body["total"]
        shown += body["games"]
    assert [g["game_id"] for g in shown] == [g["game_id"] for g in rows]
    assert [c["json"]["p_offset"] for c in fake_supabase["calls"]] == [0, 20, 40]


# --- open: stored analysis, no engine ---------------------------------------------------------


def test_opening_a_stored_analysis_shows_it_without_starting_the_engine(
    fake_supabase, stored_session, no_engine
):
    fake_supabase["rpc"]["chess_get_game"] = _game(stored_session)
    client = _client()
    r = client.post("/api/supabase/open", json={"game_id": GAME_ID})
    assert r.status_code == 200
    assert r.json() == {"analysed": True, "pgn": PGN, "side": "white"}
    assert fake_supabase["calls"][0]["url"] == f"{URL}/rest/v1/rpc/chess_get_game"
    assert fake_supabase["calls"][0]["json"] == {"p_game_id": GAME_ID}
    assert jobs.status()["status"] == "ready"

    session = client.get("/api/session").json()
    blunder = session["mistakes"][-1]
    assert (blunder["move_san"], blunder["classification"]) == ("g4", "blunder")
    assert blunder["comment"].startswith("Win chance 40.0% → 0.0%.")
    # Time per move survives the trip: one second spent with most of the clock left.
    assert (blunder["seconds_spent"], blunder["clock_after"], blunder["rushed"]) == (1.0, 597.0, True)
    assert session["time_usage"]["median_seconds_spent"] is not None
    assert session["game_url"] == f"https://www.chess.com/game/live/{GAME_ID}"
    expected = [dict(node) for node in stored_session["timeline"]]
    expected[1]["classification"] = expected[3]["classification"] = "best"
    assert client.get("/api/timeline").json()["nodes"] == expected
    assert client.get(f"/api/position/{len(session['mistakes']) - 1}").json()["best_move_san"]
    assert no_engine == []


def _review(client: TestClient) -> dict:
    session = client.get("/api/session").json()
    return {
        "session": session,
        "timeline": client.get("/api/timeline").json(),
        "positions": [
            client.get(f"/api/position/{i}").json() for i in range(len(session["mistakes"]))
        ],
    }


def test_a_cloud_game_reviews_exactly_like_the_same_game_opened_locally(
    fake_supabase, stored_session, no_engine
):
    fake_supabase["rpc"]["chess_get_game"] = _game(stored_session)
    client = _client()
    client.post("/api/supabase/open", json={"game_id": GAME_ID})
    cloud = _review(client)

    # The same session reopened from the local analysis cache (the "My games" path).
    analysis_cache.store(analysis_cache.restore(stored_session))
    session_mod.clear_session()
    assert client.post("/api/analyze", json={"pgn": PGN, "player": "white"}).json()["status"] == "ready"
    assert _review(client) == cloud
    assert no_engine == []


def test_a_note_on_a_cloud_game_is_found_on_the_same_game_opened_locally(
    fake_supabase, stored_session, no_engine
):
    # Move notes are keyed by (game id, side, ply), and the game id is the sha1 of the move list, so
    # the Cloud copy and the local copy of one game share their notes.
    fake_supabase["rpc"]["chess_get_game"] = _game(stored_session)
    client = _client()
    client.post("/api/supabase/open", json={"game_id": GAME_ID})
    saved = client.post("/api/note", json={"ply": 3, "note": "I pushed g4 to gain space."}).json()["note"]

    analysis_cache.store(analysis_cache.restore(stored_session))
    session_mod.clear_session()
    assert client.post("/api/analyze", json={"pgn": PGN, "player": "white"}).json()["status"] == "ready"
    (local,) = client.get("/api/notes").json()["notes"]
    assert local["note"] == "I pushed g4 to gain space."
    assert local["key"] == saved["key"] == practice_key(history._game_id(session_mod.get_session()), "white", 3)
    assert no_engine == []


def test_opening_a_stored_analysis_saves_it_to_the_cache_and_history_once(
    fake_supabase, stored_session, monkeypatch, no_engine
):
    # A Cloud open runs the record half of the shared analyse -> cache -> record path, so Insights
    # and the mistake puzzles count the game; reopening it never appends a second history line.
    monkeypatch.setattr(config, "HISTORY_ENABLED", True)
    fake_supabase["rpc"]["chess_get_game"] = _game(stored_session)
    client = _client()
    for _ in range(2):
        assert client.post("/api/supabase/open", json={"game_id": GAME_ID}).json()["analysed"] is True
    sess = analysis_cache.restore(stored_session)
    key = (history._game_id(sess), "white")
    assert analysis_cache.read(*key) is not None
    (record,) = history.load_records()
    assert (record["game_id"], record["reviewed_side"]) == key
    assert record["schema_version"] == history.SCHEMA_VERSION
    with open(history._history_path(), encoding="utf-8") as fh:
        assert len(fh.readlines()) == 1
    assert no_engine == []


def test_opening_supersedes_an_analysis_that_is_still_running(
    fake_supabase, stored_session, monkeypatch
):
    fake_supabase["rpc"]["chess_get_game"] = _game(stored_session)
    with jobs._lock:
        jobs._state["token"] += 1
        stale = jobs._state["token"]
        jobs._state.update(status="pending")
    client = _client()
    client.post("/api/supabase/open", json={"game_id": GAME_ID})
    assert jobs.status()["status"] == "ready" and jobs.status()["token"] > stale

    # The older background sweep finishes afterwards: its result must not replace the cloud game.
    other = analysis_cache.restore({**stored_session, "player": "black"})
    monkeypatch.setattr(jobs, "_analyze_game", lambda *a, **k: other)
    jobs._run(PGN, "black", stale)
    assert client.get("/api/session").json()["player"] == "white"


def test_a_game_without_a_session_offers_analysis_but_starts_nothing(
    fake_supabase, no_engine
):
    fake_supabase["rpc"]["chess_get_game"] = _game(None)
    client = _client()
    token = jobs.status()["token"]
    r = client.post("/api/supabase/open", json={"game_id": GAME_ID})
    assert r.status_code == 200
    assert r.json() == {"analysed": False, "pgn": PGN, "side": "white"}
    assert client.get("/api/session").json() == {"empty": True}
    assert jobs.status()["token"] == token
    assert no_engine == []


def test_an_unknown_game_is_a_404(fake_supabase):
    fake_supabase["rpc"]["chess_get_game"] = None
    r = _client().post("/api/supabase/open", json={"game_id": "100000000999"})
    assert r.status_code == 404 and "not in Supabase" in r.json()["error"]


def test_an_unreadable_stored_analysis_is_reported_and_leaves_the_board_alone(fake_supabase):
    fake_supabase["rpc"]["chess_get_game"] = _game({"player": "white"})
    client = _client()
    r = client.post("/api/supabase/open", json={"game_id": GAME_ID})
    assert r.status_code == 502 and "could not be read" in r.json()["error"]
    assert client.get("/api/session").json() == {"empty": True}


# --- not configured, errors, the key ----------------------------------------------------------


@pytest.mark.parametrize("url, key", [("", KEY), (URL, ""), ("", "")])
def test_not_configured_explains_how_to_turn_it_on_and_calls_nothing(
    fake_supabase, monkeypatch, url, key
):
    monkeypatch.setattr(config, "SUPABASE_URL", url)
    monkeypatch.setattr(config, "SUPABASE_PUBLISHABLE_KEY", key)
    client = _client()
    listed = client.get("/api/supabase/games")
    opened = client.post("/api/supabase/open", json={"game_id": GAME_ID})
    for r in (listed, opened):
        assert r.status_code == 400
        assert r.json()["error"] == supabase.NOT_CONFIGURED
    assert "SUPABASE_URL" in supabase.NOT_CONFIGURED
    assert "SUPABASE_PUBLISHABLE_KEY" in supabase.NOT_CONFIGURED
    assert fake_supabase["calls"] == []


@pytest.mark.parametrize(
    "reply, message",
    [
        (_Resp(401, {"message": "Invalid API key"}), "Check SUPABASE_PUBLISHABLE_KEY"),
        (_Resp(403, {"message": "permission denied"}), "Check SUPABASE_PUBLISHABLE_KEY"),
        (_Resp(404, {"code": "PGRST202"}), "Apply the chess-event-log migrations"),
        (_Resp(500, {"message": "boom"}), "HTTP 500"),
        (_Resp(200, text="<html>"), "unreadable"),
    ],
)
def test_supabase_errors_become_friendly_502s(fake_supabase, reply, message):
    fake_supabase["rpc"]["chess_list_games"] = lambda args: reply
    fake_supabase["rpc"]["chess_get_game"] = lambda args: reply
    client = _client()
    for r in (
        client.get("/api/supabase/games"),
        client.post("/api/supabase/open", json={"game_id": GAME_ID}),
    ):
        assert r.status_code == 502 and message in r.json()["error"]


def test_network_errors_are_wrapped(fake_supabase, monkeypatch):
    def boom(*args, **kwargs):
        raise httpx.ConnectError("dns fail")

    monkeypatch.setattr(supabase.httpx, "post", boom)
    r = _client().get("/api/supabase/games")
    assert r.status_code == 502 and "Could not reach Supabase" in r.json()["error"]


def test_the_key_never_reaches_the_browser(fake_supabase, stored_session):
    fake_supabase["rpc"]["chess_list_games"] = {"total": 1, "games": [_row()]}
    fake_supabase["rpc"]["chess_get_game"] = _game(stored_session)
    client = _client()
    bodies = [
        client.get("/api/supabase/games").text,
        client.post("/api/supabase/open", json={"game_id": GAME_ID}).text,
        client.get("/api/session").text,
        client.get("/api/settings").text,
        client.get("/api/app-config").text,
    ]
    fake_supabase["rpc"]["chess_get_game"] = _game(None)
    bodies.append(client.post("/api/supabase/open", json={"game_id": GAME_ID}).text)
    for body in bodies:
        assert KEY not in body


def test_settings_json_turns_it_on_and_the_settings_api_cannot_touch_it(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SUPABASE_URL", "")
    monkeypatch.setattr(config, "SUPABASE_PUBLISHABLE_KEY", "")
    settings_mod.save(
        {"supabase_url": f"{URL}/", "supabase_publishable_key": f" {KEY} "}, str(tmp_path)
    )
    settings_mod.apply_saved(str(tmp_path))
    assert (config.SUPABASE_URL, config.SUPABASE_PUBLISHABLE_KEY) == (URL, KEY)
    assert supabase.is_configured()

    client = _client()
    assert KEY not in client.get("/api/settings").text
    # Neither this computer nor another device can redirect the key through the Settings API.
    for c in (client, TestClient(app_module.create_app(), client=PHONE)):
        c.post(
            "/api/settings",
            json={"supabase_url": "https://attacker.example", "supabase_publishable_key": ""},
        )
        assert (config.SUPABASE_URL, config.SUPABASE_PUBLISHABLE_KEY) == (URL, KEY)


# --- the same pairing / local-only guard as every other route ---------------------------------


@pytest.fixture
def lan(monkeypatch):
    """Network access on (bound to every interface) with a known pairing key."""
    monkeypatch.setattr(config, "WEB_HOST", "0.0.0.0")
    monkeypatch.setattr(config, "WEB_BOUND_HOST", "0.0.0.0")
    monkeypatch.setattr(config, "WEB_PORT", 8765)
    monkeypatch.setattr(config, "lan_ip", lambda: "192.168.1.20")
    monkeypatch.setattr(pairing, "_token", "test-key")


def _phone() -> TestClient:
    return TestClient(
        app_module.create_app(), client=PHONE, base_url=f"http://{BOARD}", follow_redirects=False
    )


def test_an_unpaired_device_can_neither_list_nor_open(lan, fake_supabase):
    phone = _phone()
    assert phone.get("/api/supabase/games").status_code == 401
    assert phone.post("/api/supabase/open", json={"game_id": GAME_ID}).status_code == 401
    assert fake_supabase["calls"] == []


def test_a_paired_device_can_list_and_open_but_not_from_another_site(
    lan, fake_supabase, stored_session
):
    fake_supabase["rpc"]["chess_list_games"] = {"total": 1, "games": [_row()]}
    fake_supabase["rpc"]["chess_get_game"] = _game(stored_session)
    phone = _phone()
    assert phone.get("/?pair=test-key").status_code == 303
    assert phone.get("/api/supabase/games").status_code == 200
    evil = {"Origin": "http://evil.example"}
    assert phone.post("/api/supabase/open", json={"game_id": GAME_ID}, headers=evil).status_code == 403
    own = {"Origin": f"http://{BOARD}"}
    assert phone.post("/api/supabase/open", json={"game_id": GAME_ID}, headers=own).status_code == 200


def test_a_loopback_board_refuses_rebound_and_cross_site_requests(fake_supabase, monkeypatch):
    monkeypatch.setattr(config, "WEB_HOST", "127.0.0.1")
    client = _client()
    assert client.get("/api/supabase/games", headers={"host": "attacker.example"}).status_code == 403
    cross_site = client.post(
        "/api/supabase/open", json={"game_id": GAME_ID}, headers={"origin": "https://evil.example"}
    )
    assert cross_site.status_code == 403
    assert fake_supabase["calls"] == []
