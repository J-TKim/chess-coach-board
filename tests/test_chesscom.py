"""Tests for the Chess.com fetch layer (network mocked — never hits chess.com)."""
from __future__ import annotations

import httpx
import pytest

from server import config
from server.core import chesscom

_PGN = (
    '[Event "Live Chess"]\n[Site "Chess.com"]\n'
    '[White "alice"]\n[Black "bob"]\n[WhiteElo "1600"]\n[BlackElo "1550"]\n'
    '[TimeControl "300"]\n[Result "1-0"]\n'
    '[ECOUrl "https://www.chess.com/openings/Petrovs-Defense-3.Nxe5"]\n'
    '[Link "https://www.chess.com/game/live/123456789"]\n\n1. e4 e5 2. Nf3 1-0\n'
)


def _game(gid: str = "123456789", end_time: int = 1_700_000_000, white_result: str = "win") -> dict:
    return {
        "url": f"https://www.chess.com/game/live/{gid}",
        "pgn": _PGN,
        "time_class": "blitz",
        "end_time": end_time,
        "rules": "chess",
        "white": {"username": "alice", "rating": 1600, "result": white_result},
        "black": {"username": "bob", "rating": 1550, "result": "checkmated" if white_result == "win" else "win"},
    }


@pytest.fixture
def fake_api(monkeypatch):
    """Programmable fake: maps URL substrings to JSON payloads."""
    box: dict = {"routes": {}, "urls": []}

    class _Resp:
        def __init__(self, payload):
            self._payload = payload
            self.status_code = 200
            self.text = ""

        def json(self):
            return self._payload

    def fake_get(url, headers=None, timeout=None, follow_redirects=None):
        box["urls"].append(url)
        for frag, payload in box["routes"].items():
            if frag in url:
                return _Resp(payload)
        raise AssertionError(f"unexpected URL {url}")

    monkeypatch.setattr(chesscom.httpx, "get", fake_get)
    return box


def test_requests_name_the_app_in_a_non_empty_user_agent():
    # Chess.com refuses requests without a real User-Agent.
    assert config.USER_AGENT == "chess-coach-board (github.com/J-TKim/chess-coach-board)"
    assert chesscom._headers() == {"User-Agent": config.USER_AGENT}


def test_fetch_user_games_newest_first_across_archives(fake_api):
    fake_api["routes"] = {
        "/games/archives": {
            "archives": [
                "https://api.chess.com/pub/player/alice/games/2023/10",
                "https://api.chess.com/pub/player/alice/games/2023/11",
            ]
        },
        "/2023/11": {"games": [_game("new1", 1_700_000_000), _game("new2", 1_700_100_000)]},
        "/2023/10": {"games": [_game("old1", 1_690_000_000)]},
    }
    games = chesscom.fetch_user_games("alice", max=3)
    assert [g.game_id for g in games] == ["new2", "new1", "old1"]  # newest month + newest first
    g = games[0]
    assert g.white == "alice" and g.black == "bob"
    assert g.result == "1-0" and g.speed == "blitz"
    assert g.opening == "Petrovs Defense"  # ECOUrl tail, move-suffix trimmed
    assert g.pgn == _PGN
    assert g.to_dict()["url"].endswith("/new2")
    assert "end_time" not in g.to_dict()


def test_max_caps_and_skips_older_archives(fake_api):
    fake_api["routes"] = {
        "/games/archives": {
            "archives": [
                "https://api.chess.com/pub/player/alice/games/2023/10",
                "https://api.chess.com/pub/player/alice/games/2023/11",
            ]
        },
        "/2023/11": {"games": [_game("a", 2), _game("b", 3)]},
        "/2023/10": {"games": [_game("c", 1)]},
    }
    games = chesscom.fetch_user_games("alice", max=2)
    assert len(games) == 2
    # The older month should never have been fetched.
    assert not any("/2023/10" in u for u in fake_api["urls"])


def test_variants_and_pgnless_games_skipped(fake_api):
    odd = _game("odd")
    odd["rules"] = "chess960"
    empty = _game("empty")
    empty["pgn"] = ""
    fake_api["routes"] = {
        "/games/archives": {"archives": ["https://api.chess.com/pub/player/alice/games/2023/11"]},
        "/2023/11": {"games": [odd, empty, _game("ok")]},
    }
    games = chesscom.fetch_user_games("alice", max=10)
    assert [g.game_id for g in games] == ["ok"]


_PGN_FALLBACK = (
    '[Event "Live Chess"]\n[Site "Chess.com"]\n[Date "2026.06.26"]\n'
    '[White "alice"]\n[Black "carol"]\n[WhiteElo "1700"]\n[BlackElo "1680"]\n'
    '[TimeControl "600"]\n[Result "1-0"]\n'
    '[ECOUrl "https://www.chess.com/openings/Scandinavian-Defense-Mieses-Kotrc-Variation"]\n'
    '[EndDate "2026.06.26"]\n[EndTime "23:36:58"]\n'
    '[Link "https://www.chess.com/game/live/999888777"]\n\n1. e4 d5 2. exd5 1-0\n'
)


class _StatusResp:
    """A fake httpx response with a settable status_code/text/json."""

    def __init__(self, status_code=200, text="", payload=None):
        self.status_code = status_code
        self.text = text
        self._payload = payload

    def json(self):
        if self._payload is None:
            import json as _json

            raise _json.JSONDecodeError("no json", "", 0)
        return self._payload


def test_broken_archive_404_falls_back_to_pgn_export(monkeypatch):
    """A real month whose JSON archive 404s with an internal-error body is served via /pgn."""
    def fake_get(url, headers=None, timeout=None, follow_redirects=None):
        if url.endswith("/games/archives"):
            return _StatusResp(payload={"archives": ["https://api.chess.com/pub/player/alice/games/2026/06"]})
        if url.endswith("/2026/06/pgn"):
            return _StatusResp(text=_PGN_FALLBACK)
        if url.endswith("/2026/06"):
            return _StatusResp(status_code=404, text='{"code":0,"message":"An internal error has occurred."}')
        raise AssertionError(f"unexpected URL {url}")

    monkeypatch.setattr(chesscom.httpx, "get", fake_get)
    games = chesscom.fetch_user_games("alice", max=5)
    assert [g.game_id for g in games] == ["999888777"]
    g = games[0]
    assert g.white == "alice" and g.black == "carol"
    assert g.white_elo == 1700 and g.result == "1-0"
    assert g.speed == "rapid"  # 600s -> rapid, derived from TimeControl
    assert g.opening == "Scandinavian Defense Mieses Kotrc Variation"
    assert g.date == "2026.06.26"


def test_phantom_future_month_404_is_skipped_not_fetched_via_pgn(monkeypatch):
    """A 'Date cannot be set in the future' 404 is a real phantom month — no /pgn fallback."""
    urls: list[str] = []

    def fake_get(url, headers=None, timeout=None, follow_redirects=None):
        urls.append(url)
        if url.endswith("/games/archives"):
            return _StatusResp(payload={
                "archives": [
                    "https://api.chess.com/pub/player/alice/games/2023/11",
                    "https://api.chess.com/pub/player/alice/games/2027/01",
                ]
            })
        if url.endswith("/2027/01"):
            return _StatusResp(status_code=404, text='{"code":0,"message":"Date cannot be set in the future"}')
        if url.endswith("/2023/11"):
            return _StatusResp(payload={"games": [_game("real", 1_700_000_000)]})
        raise AssertionError(f"unexpected URL {url}")

    monkeypatch.setattr(chesscom.httpx, "get", fake_get)
    games = chesscom.fetch_user_games("alice", max=5)
    assert [g.game_id for g in games] == ["real"]
    assert not any(u.endswith("/2027/01/pgn") for u in urls)  # no wasted /pgn probe on a future month


def test_result_mapping():
    draw = _game(white_result="agreed")
    draw["black"]["result"] = "agreed"
    assert chesscom._summary_from_json(draw).result == "1/2-1/2"
    black_win = _game(white_result="checkmated")
    black_win["black"]["result"] = "win"
    assert chesscom._summary_from_json(black_win).result == "0-1"


def test_username_me_resolves_to_config(fake_api, monkeypatch):
    monkeypatch.setattr(chesscom.config, "CHESSCOM_USERNAME", "myhandle")
    fake_api["routes"] = {"/games/archives": {"archives": []}}
    chesscom.fetch_user_games("me")
    assert any("/pub/player/myhandle/" in u for u in fake_api["urls"])


def test_empty_username_errors(monkeypatch):
    monkeypatch.setattr(chesscom.config, "CHESSCOM_USERNAME", "")
    with pytest.raises(chesscom.ChesscomError, match="username is required"):
        chesscom.fetch_user_games("")


def test_network_error_wrapped(monkeypatch):
    def boom(*a, **k):
        raise httpx.ConnectError("dns fail")

    monkeypatch.setattr(chesscom.httpx, "get", boom)
    with pytest.raises(chesscom.ChesscomError, match="Could not reach Chess.com"):
        chesscom.fetch_user_games("alice")


def test_404_is_friendly(monkeypatch):
    class _Resp:
        status_code = 404
        text = ""

    monkeypatch.setattr(chesscom.httpx, "get", lambda *a, **k: _Resp())
    with pytest.raises(chesscom.ChesscomError, match="404"):
        chesscom.fetch_user_games("nobody")


def _played(gid: str, end_time: int, *, time_class: str = "blitz", rated: bool = True,
            white: str = "alice", black: str = "bob", accuracies: dict | None = None) -> dict:
    g = _game(gid, end_time)
    g["time_class"] = time_class
    g["rated"] = rated
    g["white"]["username"] = white
    g["black"]["username"] = black
    if accuracies is not None:
        g["accuracies"] = accuracies
    return g


def test_perf_rated_color_filters_walk_only_needed_months(fake_api):
    fake_api["routes"] = {
        "/games/archives": {
            "archives": [
                "https://api.chess.com/pub/player/alice/games/2023/09",
                "https://api.chess.com/pub/player/alice/games/2023/10",
                "https://api.chess.com/pub/player/alice/games/2023/11",
            ]
        },
        "/2023/11": {"games": [
            _played("blitz", 30),
            _played("casual", 29, time_class="rapid", rated=False),
            _played("as-black", 28, time_class="rapid", white="bob", black="alice"),
            _played("hit1", 27, time_class="rapid", white="Alice"),
        ]},
        "/2023/10": {"games": [_played("hit2", 20, time_class="rapid")]},
        "/2023/09": {"games": [_played("never", 10, time_class="rapid")]},
    }
    games = chesscom.fetch_user_games(
        "alice", max=2, rated=True, perf="Rapid, daily", color="white"
    )
    assert [g.game_id for g in games] == ["hit1", "hit2"]
    # The handle match is case-insensitive, and the oldest month is never requested.
    assert not any("/2023/09" in u for u in fake_api["urls"])


def test_color_black_and_casual_only(fake_api):
    fake_api["routes"] = {
        "/games/archives": {"archives": ["https://api.chess.com/pub/player/alice/games/2023/11"]},
        "/2023/11": {"games": [
            _played("w-casual", 3, rated=False),
            _played("b-rated", 2, white="bob", black="alice"),
            _played("b-casual", 1, rated=False, white="bob", black="alice"),
        ]},
    }
    games = chesscom.fetch_user_games("alice", max=5, rated=False, color="black")
    assert [g.game_id for g in games] == ["b-casual"]


def test_since_days_stops_before_older_months(fake_api):
    import time

    now = int(time.time())
    fake_api["routes"] = {
        "/games/archives": {
            "archives": [
                "https://api.chess.com/pub/player/alice/games/2023/10",
                "https://api.chess.com/pub/player/alice/games/2023/11",
            ]
        },
        "/2023/11": {"games": [_played("recent", now - 86400), _played("stale", now - 10 * 86400)]},
        "/2023/10": {"games": [_played("older", now - 40 * 86400)]},
    }
    games = chesscom.fetch_user_games("alice", max=10, since_days=5)
    assert [g.game_id for g in games] == ["recent"]
    assert not any("/2023/10" in u for u in fake_api["urls"])


def test_accuracies_included_only_when_present_and_rated_stays_internal():
    with_acc = chesscom._summary_from_json(
        _played("a", 1, accuracies={"white": 81.2, "black": 64.5})
    ).to_dict()
    without_acc = chesscom._summary_from_json(_played("b", 1)).to_dict()
    assert with_acc["accuracies"] == {"white": 81.2, "black": 64.5}
    assert "accuracies" not in without_acc
    assert "rated" not in with_acc and "rated" not in without_acc
    # Apart from accuracies, the Chess.com shape matches the Lichess summary shape.
    from server.core import lichess

    lichess_keys = set(lichess.GameSummary.__dataclass_fields__)
    assert set(without_acc) == lichess_keys
    assert set(with_acc) == lichess_keys | {"accuracies"}


@pytest.mark.parametrize(
    "eco_url,expected",
    [
        ("https://www.chess.com/openings/Petrovs-Defense-3.Nxe5", "Petrovs Defense"),
        (
            "https://www.chess.com/openings/Scandinavian-Defense-Mieses-Kotrc-Main-Line...6.Nf3-Nf6",
            "Scandinavian Defense Mieses Kotrc Main Line",
        ),
        ("https://www.chess.com/openings/Philidor-Defense...4.O-O-Nf6", "Philidor Defense"),
        ("https://www.chess.com/openings/Anderssen-Opening-1...e5", "Anderssen Opening"),
        ("https://www.chess.com/openings/Modern-Defense-with-1-e4", "Modern Defense with 1 e4"),
    ],
)
def test_opening_name_drops_move_list_suffix(eco_url, expected):
    pgn = f'[Event "Live Chess"]\n[ECOUrl "{eco_url}"]\n\n1. e4 *\n'
    assert chesscom._opening_from_pgn(pgn) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("https://www.chess.com/game/live/123456789012", "123456789012"),
        ("https://www.chess.com/game/live/123456789012/", "123456789012"),
        ("https://www.chess.com/game/live/123456789012?move=12", "123456789012"),
        ("https://www.chess.com/analysis/game/live/123456789012?tab=review#x", "123456789012"),
        ("https://www.chess.com/game/daily/987654321", "987654321"),
        ("123456789012", "123456789012"),
    ],
)
def test_extract_game_id(raw, expected):
    assert chesscom._extract_game_id(raw) == expected


def test_fetch_game_finds_url_in_configured_users_archives_newest_first(fake_api, monkeypatch):
    monkeypatch.setattr(chesscom.config, "CHESSCOM_USERNAME", "alice")
    fake_api["routes"] = {
        "/games/archives": {
            "archives": [
                "https://api.chess.com/pub/player/alice/games/2023/09",
                "https://api.chess.com/pub/player/alice/games/2023/10",
                "https://api.chess.com/pub/player/alice/games/2023/11",
            ]
        },
        "/2023/11": {"games": [_played("111", 30)]},
        "/2023/10": {"games": [_played("222", 20, accuracies={"white": 90.0, "black": 70.0})]},
        "/2023/09": {"games": [_played("333", 10)]},
    }
    g = chesscom.fetch_game("https://www.chess.com/game/live/222?move=4")
    assert g.game_id == "222" and g.pgn == _PGN
    assert g.to_dict()["accuracies"] == {"white": 90.0, "black": 70.0}
    month_urls = [u for u in fake_api["urls"] if not u.endswith("/archives")]
    assert month_urls == [
        "https://api.chess.com/pub/player/alice/games/2023/11",
        "https://api.chess.com/pub/player/alice/games/2023/10",
    ]
    assert "/pub/player/alice/games/archives" in fake_api["urls"][0]


def test_fetch_game_lookup_is_bounded_and_reports_not_found(fake_api, monkeypatch):
    monkeypatch.setattr(chesscom.config, "CHESSCOM_USERNAME", "alice")
    months = [f"https://api.chess.com/pub/player/alice/games/2022/{m:02d}" for m in range(1, 13)]
    months += [f"https://api.chess.com/pub/player/alice/games/2023/{m:02d}" for m in range(1, 13)]
    fake_api["routes"] = {"/games/archives": {"archives": months}}
    fake_api["routes"].update({u.split("/games")[1]: {"games": [_played("other", 1)]} for u in months})
    with pytest.raises(chesscom.ChesscomError, match="not found"):
        chesscom.fetch_game("https://www.chess.com/game/live/404404")
    fetched = [u for u in fake_api["urls"] if not u.endswith("/archives")]
    assert len(fetched) == chesscom._GAME_LOOKUP_MONTHS
    assert fetched[0].endswith("/2023/12") and not any("/2022/" in u for u in fetched)


def test_fetch_game_needs_configured_username(monkeypatch):
    monkeypatch.setattr(chesscom.config, "CHESSCOM_USERNAME", "")
    with pytest.raises(chesscom.ChesscomError, match="username is required"):
        chesscom.fetch_game("https://www.chess.com/game/live/1")


def test_410_is_an_error(monkeypatch):
    class _Resp:
        status_code = 410
        text = '{"code":0,"message":"gone"}'

    monkeypatch.setattr(chesscom.httpx, "get", lambda *a, **k: _Resp())
    with pytest.raises(chesscom.ChesscomError, match="410"):
        chesscom.fetch_user_games("closed_account")


# --- MCP tools: platform selection + error results --------------------------------------------

def test_mcp_fetch_games_defaults_to_lichess(monkeypatch):
    from server import mcp_server

    calls = {}

    def fake_lichess(username, **kw):
        calls["lichess"] = (username, kw)
        return []

    def no_chesscom(*a, **k):
        raise AssertionError("chess.com must not be called by default")

    monkeypatch.setattr(mcp_server.lichess, "fetch_user_games", fake_lichess)
    monkeypatch.setattr(mcp_server.chesscom, "fetch_user_games", no_chesscom)
    assert mcp_server.fetch_games(perf="blitz") == {"count": 0, "games": []}
    assert calls["lichess"][0] == "me" and calls["lichess"][1]["perf"] == "blitz"


@pytest.mark.parametrize("platform", ["chesscom", "chess.com", "Chess.com"])
def test_mcp_fetch_games_chesscom_with_filters(fake_api, monkeypatch, platform):
    from server import mcp_server

    monkeypatch.setattr(chesscom.config, "CHESSCOM_USERNAME", "alice")
    fake_api["routes"] = {
        "/games/archives": {"archives": ["https://api.chess.com/pub/player/alice/games/2023/11"]},
        "/2023/11": {"games": [
            _played("r1", 3, time_class="rapid", accuracies={"white": 75.0, "black": 60.0}),
            _played("b1", 2),
            _played("r2", 1, time_class="rapid"),
        ]},
    }
    out = mcp_server.fetch_games(max=3, perf="rapid", platform=platform)
    assert out["count"] == 2
    assert [g["game_id"] for g in out["games"]] == ["r1", "r2"]
    assert out["games"][0]["speed"] == "rapid" and out["games"][0]["accuracies"]["white"] == 75.0
    assert "accuracies" not in out["games"][1]
    assert any("/pub/player/alice/" in u for u in fake_api["urls"])


def test_mcp_fetch_games_chesscom_errors_become_error_results(monkeypatch):
    from server import mcp_server

    def boom(*a, **k):
        raise httpx.ConnectError("dns fail")

    monkeypatch.setattr(chesscom.httpx, "get", boom)
    out = mcp_server.fetch_games("alice", platform="chesscom")
    assert set(out) == {"error"} and "Could not reach Chess.com" in out["error"]

    class _Resp:
        status_code = 404
        text = ""

    monkeypatch.setattr(chesscom.httpx, "get", lambda *a, **k: _Resp())
    out = mcp_server.fetch_games("nobody", platform="chesscom")
    assert set(out) == {"error"} and "404" in out["error"]


def test_mcp_fetch_game_routes_chesscom_urls_and_keeps_lichess_ids(fake_api, monkeypatch):
    from server import mcp_server

    monkeypatch.setattr(chesscom.config, "CHESSCOM_USERNAME", "alice")
    fake_api["routes"] = {
        "/games/archives": {"archives": ["https://api.chess.com/pub/player/alice/games/2023/11"]},
        "/2023/11": {"games": [_played("123456789012", 5)]},
    }
    out = mcp_server.fetch_game("https://www.chess.com/game/live/123456789012")
    assert out["game_id"] == "123456789012" and out["pgn"] == _PGN

    seen = []

    def fake_lichess_game(gid):
        seen.append(gid)
        return chesscom._summary_from_json(_game())

    monkeypatch.setattr(mcp_server.lichess, "fetch_game", fake_lichess_game)
    mcp_server.fetch_game("abcd1234")
    mcp_server.fetch_game("https://lichess.org/abcd1234/black")
    assert seen == ["abcd1234", "https://lichess.org/abcd1234/black"]


def test_mcp_fetch_game_chesscom_not_found_is_error_result(fake_api, monkeypatch):
    from server import mcp_server

    monkeypatch.setattr(chesscom.config, "CHESSCOM_USERNAME", "alice")
    fake_api["routes"] = {
        "/games/archives": {"archives": ["https://api.chess.com/pub/player/alice/games/2023/11"]},
        "/2023/11": {"games": [_played("1", 5)]},
    }
    out = mcp_server.fetch_game("https://www.chess.com/game/live/2")
    assert set(out) == {"error"} and "not found" in out["error"]


# --- analyze_game accepts the fetched Chess.com PGN as-is -------------------------------------

_PGN_LIVE = (
    '[Event "Live Chess"]\n[Site "Chess.com"]\n[Date "2026.11.30"]\n[Round "-"]\n'
    '[White "alice"]\n[Black "bob"]\n[Result "0-1"]\n'
    '[CurrentPosition "rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3"]\n'
    '[Timezone "UTC"]\n[ECO "C11"]\n'
    '[ECOUrl "https://www.chess.com/openings/French-Defense-Classical-Variation"]\n'
    '[UTCDate "2026.11.30"]\n[UTCTime "15:23:57"]\n[WhiteElo "482"]\n[BlackElo "521"]\n'
    '[TimeControl "300"]\n[Termination "bob won by checkmate"]\n[StartTime "15:23:57"]\n'
    '[EndDate "2026.11.30"]\n[EndTime "15:29:36"]\n'
    '[Link "https://www.chess.com/game/live/123456789013"]\n\n'
    '1. f3 {[%clk 0:04:59.9]} 1... e5 {[%clk 0:04:58.4]} 2. g4 {[%clk 0:04:55.7]} '
    '2... Qh4# {[%clk 0:04:54.2]} 0-1\n'
)


def test_fetched_pgn_is_accepted_by_analyze_game(monkeypatch):
    from server.core import game_analysis

    monkeypatch.setattr(game_analysis.config, "PLAYER_ELO", None)
    monkeypatch.setattr(
        game_analysis,
        "_evaluate_position",
        lambda board, *, depth: game_analysis._PosEval(
            win_stm=50.0, cp_stm=0.0, best_pv_uci=[], is_terminal=False
        ),
    )
    g = chesscom._summary_from_json({**_played("123456789013", 1), "pgn": _PGN_LIVE})
    sess = game_analysis.analyze_game(g.pgn, player="white")
    assert sess.speed == "blitz"
    assert sess.elo_source == "chesscom" and sess.review_elo == 482
    # Chess.com's decimal [%clk] comments are read, so time spent per move is available.
    assert [m.clock_after for m in sess.all_moves] == [299.9, 295.7]
    assert [m.seconds_spent for m in sess.all_moves] == [0.1, 4.2]
