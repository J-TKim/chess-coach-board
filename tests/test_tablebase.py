"""Tests for the endgame tablebase probe + its chat-fact formatting (network mocked)."""
from __future__ import annotations

import http.server
import io
import json
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import chess
import chess.pgn
import httpx
import pytest

from server import claude_bridge
from server.core import game_analysis, session, tablebase
from server.web import routes_board
from test_engine_ahead import until

# KQ vs K, White to move — a textbook tablebase win.
_FEN_KQK = "8/8/8/4k3/8/8/3Q4/4K3 w - - 0 1"


class _FakeResponse:
    def __init__(self, payload: dict):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


@pytest.fixture(autouse=True)
def _clear_cache(monkeypatch):
    tablebase._cache.clear()
    monkeypatch.setattr(tablebase.config, "TABLEBASE_ENABLED", True)
    yield
    tablebase._cache.clear()


def _ask(monkeypatch, get):
    monkeypatch.setattr(tablebase, "_client", lambda: SimpleNamespace(get=get))


def _mock_response(monkeypatch, payload: dict, box: dict | None = None):
    def fake_get(url, params=None, headers=None, timeout=None):
        if box is not None:
            box["url"] = url
            box["params"] = params or {}
        return _FakeResponse(payload)

    _ask(monkeypatch, fake_get)


def test_probe_normalises_win(monkeypatch):
    box: dict = {}
    _mock_response(monkeypatch, {"category": "win", "dtz": 21, "dtm": 17}, box)
    res = tablebase.probe(_FEN_KQK)
    assert res["category"] == "win"
    assert res["dtz"] == 21 and res["dtm"] == 17
    assert res["men"] == 3
    # Hits the configured tablebase endpoint with the FEN.
    assert box["url"].endswith("/standard")
    assert box["params"]["fen"] == _FEN_KQK


def test_a_category_that_nobody_knows_is_unknown(monkeypatch):
    moves = [{"uci": "d2d3", "category": "never heard of"}, {"uci": "d2d4", "category": "loss"}, {"uci": "d2d5"}]
    _mock_response(monkeypatch, {"category": "never heard of", "moves": moves})
    res = tablebase.probe(_FEN_KQK)
    assert res["category"] == "unknown"
    assert res["moves"] == {"d2d3": "unknown", "d2d4": "loss", "d2d5": "unknown"}


# The tablebase names castling by the square of the rook.
@pytest.mark.parametrize(("fen", "named", "moves"), [
    ("4k3/8/8/8/8/8/4P3/R3K2R w KQ - 0 1", ["e1h1", "e1a1", "e1d1"], ["e1g1", "e1c1", "e1d1"]),
    ("r3k2r/4p3/8/8/8/8/8/4K3 b kq - 0 1", ["e8h8", "e8a8", "e8d8"], ["e8g8", "e8c8", "e8d8"]),
    ("4k3/8/8/8/8/8/4P3/K3R3 w - - 0 1", ["e1h1", "e1b1"], ["e1h1", "e1b1"]),
], ids=["white", "black", "a move of the rook"])
def test_castling_has_the_name_that_the_board_gives_it(monkeypatch, fen, named, moves):
    _mock_response(monkeypatch, {"category": "win", "moves": [{"uci": uci, "category": "loss"} for uci in named]})
    assert list(tablebase.probe(fen)["moves"]) == moves
    assert all(tablebase.keeps_result(fen, uci) for uci in moves)


def test_probe_skips_when_too_many_men(monkeypatch):
    called = {"n": 0}

    def fake_get(*a, **k):
        called["n"] += 1
        return _FakeResponse({"category": "draw"})

    _ask(monkeypatch, fake_get)
    # Standard start position has 32 pieces — never probed.
    assert tablebase.probe("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1") is None
    assert called["n"] == 0


def test_probe_disabled_returns_none(monkeypatch):
    monkeypatch.setattr(tablebase.config, "TABLEBASE_ENABLED", False)
    res = tablebase.probe(_FEN_KQK)
    assert res is None


def test_network_failure_is_none_and_not_cached(monkeypatch):
    def boom(*a, **k):
        raise httpx.ConnectError("offline")

    _ask(monkeypatch, boom)
    assert tablebase.probe(_FEN_KQK) is None
    assert _FEN_KQK not in tablebase._cache  # a transient failure must not poison the cache


@pytest.mark.parametrize("answer", [
    None, [], ["win"], "win", 7, {"category": 7}, {"category": "win", "moves": None}, {"category": "win", "moves": 7},
    {"category": "win", "moves": [None]}, {"category": "win", "moves": [{"uci": ["d2d3"], "category": "loss"}]},
    {"category": "win", "moves": [{"uci": "d2d3", "category": ["loss"]}]},
], ids=str)
def test_a_strange_answer_counts_as_no_answer(monkeypatch, answer):
    _mock_response(monkeypatch, answer)
    assert tablebase.probe(_FEN_KQK) is None
    assert tablebase.keeps_result(_FEN_KQK, "d2d3") is False
    assert _FEN_KQK not in tablebase._cache


class Watched:
    # A lock that counts who found it taken.
    def __init__(self):
        self._lock, self.refused = threading.Lock(), 0

    def acquire(self, blocking=True):
        taken = self._lock.acquire(blocking)
        self.refused += not taken
        return taken

    def release(self):
        self._lock.release()

    def __enter__(self):
        self.acquire()

    def __exit__(self, *error):
        self.release()


@pytest.mark.parametrize("answer", [{"category": "win"}, None], ids=["answer", "no answer"])
def test_a_question_that_is_on_its_way_is_not_asked_a_second_time(monkeypatch, answer):
    another = _FEN_KQK.replace(" w ", " b ")
    asked, arrives, asking = [], threading.Event(), defaultdict(Watched)

    def get(url, params, **options):
        asked.append(params["fen"])
        assert params["fen"] == another or len(asked) > 1 or arrives.wait(10)
        return _FakeResponse(answer)

    _ask(monkeypatch, get)
    monkeypatch.setattr(tablebase, "_asking", asking)
    with ThreadPoolExecutor() as pool:
        answers = [pool.submit(tablebase.probe, _FEN_KQK) for _ in range(3)]
        try:
            until(lambda: asking[_FEN_KQK].refused == 2)
            pool.submit(tablebase.probe, another).result(10)  # a question about another position waits for nobody
        finally:
            arrives.set()
        found = [item.result(10) for item in answers]
    assert asked == [_FEN_KQK, another]
    assert found == 3 * [tablebase._cache.get(_FEN_KQK)] and (found[0] is None) == (answer is None)
    # A question that stayed without an answer is asked again by the next one who needs it.
    tablebase.probe(_FEN_KQK)
    assert len(asked) == (3 if answer is None else 2)


# Most of the time of a request goes into the connection, and a review may ask several questions in a row.
def test_requests_that_follow_one_another_share_one_connection(monkeypatch):
    connections = []

    class Tables(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self):
            connections.append(self.client_address)
            super().setup()

        def do_GET(self):
            answer = json.dumps({"category": "win"}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, *args):
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Tables) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        monkeypatch.setattr(tablebase.config, "TABLEBASE_API_BASE", f"http://127.0.0.1:{server.server_port}")
        answers = [tablebase.probe(_FEN_KQK.replace(" 0 1", f" 0 {move}")) for move in (1, 2, 3)]
        server.shutdown()
        tablebase._client().close()  # the server's thread waits for another question until then
        tablebase._client.cache_clear()
    assert [answer and answer["category"] for answer in answers] == ["win"] * 3
    assert len(connections) == 1


def test_a_position_with_an_answer_is_not_asked_again(monkeypatch):
    questions = []

    def fake_get(url, params, **kwargs):
        questions.append(params["fen"])
        return _FakeResponse({"category": "win"})

    _ask(monkeypatch, fake_get)
    assert [tablebase.probe(_FEN_KQK)["category"] for _ in range(2)] == ["win", "win"]
    assert questions == [_FEN_KQK]


def test_flip_inverts_perspective():
    res = {"category": "win", "dtz": 10, "dtm": 8, "men": 4}
    flipped = tablebase.flip(res)
    assert flipped["category"] == "loss"
    assert flipped["dtz"] == -10 and flipped["dtm"] == -8
    # Draw and cursed/blessed map symmetrically.
    assert tablebase.flip({"category": "draw"})["category"] == "draw"
    assert tablebase.flip({"category": "cursed-win"})["category"] == "blessed-loss"


# --- the marks of a game review ---------------------------------------------------------------

# A made-up ending. The engine sees every move lose 20 points of win chance, so each one gets a mark.
_ENDING = '[SetUp "1"]\n[FEN "8/8/4k3/8/8/4K3/4P3/8 w - - 0 1"]\n\n1. Kd4 Kd6 2. e4 Ke6 3. e5 Ke7 *'
_REPETITION = f'[SetUp "1"]\n[FEN "{_FEN_KQK}"]\n\n1. Qd3 Kf4 2. Qd2+ Ke5 3. Qd3 Kf4 4. Qd2+ Ke5 5. Qd3 1/2-1/2'


def _review(monkeypatch, verdicts, player="white", pgn=_ENDING, win=60, seconds=0.0):
    """The review, and the positions that the tables were asked about. `verdicts` has their answers in order: what the position is
    for the side to move, and what it is for the other side after the move of the game. None is a request that fails."""
    game = chess.pgn.read_game(io.StringIO(pgn))
    played = {node.parent.board().fen(): node.move.uci() for node in game.mainline()}
    answers, asked, clock = iter(verdicts), [], [0.0]

    def get(url, params=None, headers=None, timeout=None):
        fen = params["fen"]
        asked.append(fen)
        clock[0] += seconds
        verdict = next(answers)
        if verdict is None:
            raise httpx.ConnectError("offline")
        others = [move.uci() for move in chess.Board(fen).legal_moves if move.uci() != played[fen]]
        moves = [{"uci": uci, "category": "win"} for uci in others] + [{"uci": played[fen], "category": verdict[1]}]
        return _FakeResponse({"category": verdict[0], "moves": moves})

    judge = game_analysis._evaluate_position

    def evaluate(board, *, depth):
        clock[0] += 100  # the engine has its own time
        if board.outcome(claim_draw=True):
            return judge(board, depth=depth)
        best = next(move.uci() for move in board.legal_moves if move.uci() != played.get(board.fen()))
        return game_analysis._PosEval(win, 55, [best], False)

    monkeypatch.setattr(tablebase.config, "PLAYER_ELO", None)
    _ask(monkeypatch, get)
    monkeypatch.setattr(game_analysis, "_evaluate_position", evaluate)
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    return game_analysis.analyze_game(pgn, player=player), asked


@pytest.mark.parametrize("player", ["white", "black"])
@pytest.mark.parametrize("before, after", [
    ("win", "loss"), ("draw", "draw"), ("loss", "win"),
    # Under the 50-move rule these are draws.
    ("cursed-win", "draw"), ("draw", "cursed-win"), ("blessed-loss", "blessed-loss"),
])
def test_a_move_that_keeps_the_exact_result_loses_nothing(monkeypatch, player, before, after):
    session, asked = _review(monkeypatch, [(before, after)] * 3, player=player)
    assert asked == [move.fen_before for move in session.all_moves], "one request for each own move"
    assert session.mistakes == []
    assert {node["classification"] for node in session.timeline if node.get("is_my_move")} == {"best"}
    for move in session.all_moves:
        assert (move.classification, move.win_swing, move.accuracy, move.comment) == ("best", 0, 100, "")
        assert (move.win_after, move.eval_after) == (move.win_before, move.eval_before) == (60, 55)
    assert getattr(session, f"accuracy_{player}") == 100
    assert {node["win_white"] for node in session.timeline} == {60, 40}, "the graph shows what the engine saw"


@pytest.mark.parametrize("before, after", [
    ("win", "draw"), ("win", "win"), ("draw", "win"), ("win", "blessed-loss"), ("cursed-win", "win"),
    # No exact result.
    ("unknown", "unknown"), ("maybe-win", "maybe-loss"), ("win", "maybe-loss"), ("win", "never heard of"), ("win", None),
])
def test_any_other_move_keeps_its_mark(monkeypatch, before, after):
    session, asked = _review(monkeypatch, [(before, after)] * 3)
    assert len(asked) == 3
    assert [move.classification for move in session.mistakes] == ["blunder"] * 3
    assert all(move.win_swing == 20 and move.comment for move in session.mistakes)


# The tables know nothing of a position that comes back for the third time, and the end of a game is exact by itself.
@pytest.mark.parametrize("verdict, last", [(("win", "loss"), "mistake"), (("draw", "draw"), "best")], ids=["win", "draw"])
def test_a_win_that_ends_in_a_repetition_is_thrown_away_and_a_draw_is_not(monkeypatch, verdict, last):
    session, _ = _review(monkeypatch, [verdict] * 5, pgn=_REPETITION)
    assert [move.classification for move in session.all_moves] == ["best"] * 4 + [last]
    assert session.all_moves[-1].win_after == (50 if last == "mistake" else 60)


def test_without_an_answer_the_engine_has_the_last_word(monkeypatch):
    session, asked = _review(monkeypatch, [None, ("draw", "draw"), None])
    assert len(asked) == 3
    assert [move.classification for move in session.all_moves] == ["blunder", "best", "blunder"]


def test_slow_tables_hold_a_review_up_only_for_a_while(monkeypatch):
    session, asked = _review(monkeypatch, [("draw", "draw")] * 3, seconds=6.0)
    assert len(asked) == 2
    assert [move.classification for move in session.all_moves] == ["best", "best", "blunder"]


def test_the_smallest_mark_is_checked_too(monkeypatch):
    monkeypatch.setattr(tablebase.config, "TABLEBASE_ENABLED", False)
    assert [move.classification for move in _review(monkeypatch, [], win=52.5)[0].mistakes] == ["inaccuracy"] * 3
    monkeypatch.setattr(tablebase.config, "TABLEBASE_ENABLED", True)
    session, asked = _review(monkeypatch, [("draw", "draw")] * 3, win=52.5)
    assert session.mistakes == [] and len(asked) == 3


@pytest.mark.parametrize("change", [
    {"win": 52},  # the engine sees a loss of 4 points: no mark
    {"pgn": _ENDING.replace("4k3", "ppp1k3").replace("4P3", "P3P2P")},  # eight men
], ids=["no mark", "eight men"])
def test_the_tables_are_asked_only_about_a_marked_move_in_a_small_ending(monkeypatch, change):
    assert _review(monkeypatch, [], **change)[1] == []


def test_a_review_without_the_tables_asks_nobody(monkeypatch):
    monkeypatch.setattr(tablebase.config, "TABLEBASE_ENABLED", False)
    session, asked = _review(monkeypatch, [])
    assert asked == [] and len(session.mistakes) == 3


def _opponent_grades(monkeypatch, verdicts, **options):
    sess, asked = _review(monkeypatch, verdicts, **options)
    asked.clear()
    monkeypatch.setattr(session, "get_session", lambda: sess)
    nodes = routes_board.get_timeline()["nodes"]
    theirs = [node for node in nodes if node.get("is_my_move") is False]
    return [node["classification"] for node in theirs], asked


def test_opponent_at_the_first_limit_keeps_changes_or_has_no_result(monkeypatch):
    grades, asked = _opponent_grades(monkeypatch, [None] * 3 + [("win", "loss"), ("win", "draw"), None], win=52.5)
    assert grades == ["best", "inaccuracy", "inaccuracy"]
    assert len(asked) == 3


@pytest.fixture
def submitted(monkeypatch):
    futures = []
    submit = ThreadPoolExecutor.submit

    def record(*args, **kwargs):
        future = submit(*args, **kwargs)
        futures.append(future)
        return future

    monkeypatch.setattr(ThreadPoolExecutor, "submit", record)
    return futures


def test_eight_men_and_a_small_drop_never_reach_the_worker(monkeypatch, submitted):
    # Kxd6 reduces eight men to seven. Ke6 loses only four points. Only Ke7 needs the tables.
    pgn = '[SetUp "1"]\n[FEN "8/pp6/3Pk3/8/8/4K3/PP2P3/8 w - - 0 1"]\n\n1. Kd4 Kxd6 2. e4 Ke6 3. e5 Ke7 *'
    sess, asked = _review(monkeypatch, [("draw", "draw")] * 6, pgn=pgn)
    sess.timeline[3]["win_white"] = 56
    asked.clear()
    monkeypatch.setattr(session, "get_session", lambda: sess)
    nodes = routes_board.get_timeline()["nodes"]
    assert [n["classification"] for n in nodes[1::2]] == ["blunder", "good", "best"]
    assert asked == [nodes[5]["fen"]]
    assert len(submitted) == 1


def test_opponent_lookups_share_three_seconds(monkeypatch):
    sess, _ = _review(monkeypatch, [None] * 3)
    clock, asked, waits = [0.0], [], []

    def result(timeout):
        waits.append(timeout)
        clock[0] += 2
        if timeout < 2:
            raise TimeoutError
        return False

    def submit(fn, fen, uci, **kwargs):
        asked.append(fen)
        return SimpleNamespace(result=result)

    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(routes_board, "_TABLEBASE_POOL", SimpleNamespace(submit=submit))
    monkeypatch.setattr(session, "get_session", lambda: sess)
    nodes = routes_board.get_timeline()["nodes"]
    assert waits == [3, 1]
    assert asked == [nodes[1]["fen"], nodes[3]["fen"]]
    assert [n["classification"] for n in nodes[1::2]] == ["blunder"] * 3


def test_timeline_returns_while_the_first_lookup_hangs_and_uses_its_late_answer(monkeypatch, submitted):
    with monkeypatch.context() as patch:
        sess, asked = _review(patch, [None] * 3 + [("draw", "draw")] * 6)
        get = tablebase._client().get
    asked.clear()
    release, returned = threading.Event(), threading.Event()

    def slow_get(*args, **kwargs):
        answer = get(*args, **kwargs)
        if len(asked) == 1:
            release.wait(6)
            returned.set()
        return answer

    _ask(monkeypatch, slow_get)
    monkeypatch.setattr(session, "get_session", lambda: sess)
    try:
        nodes = routes_board.get_timeline()["nodes"]
        assert not returned.is_set()
        assert asked == [nodes[1]["fen"]] and len(submitted) == 1
        assert [n["classification"] for n in nodes[1::2]] == ["blunder"] * 3
    finally:
        release.set()
        for future in submitted:
            future.result(timeout=5)

    reopened = routes_board.get_timeline()["nodes"]
    assert [n["classification"] for n in reopened[1::2]] == ["best"] * 3
    assert asked == [n["fen"] for n in nodes[1::2]]


def test_a_cached_game_does_not_wait_for_another_games_hung_lookup(monkeypatch, submitted):
    with monkeypatch.context() as patch:
        _opponent_grades(patch, [("draw", "draw")] * 9, player="black", pgn=_REPETITION)
        cached = session.get_session()
    with monkeypatch.context() as patch:
        first, _ = _review(patch, [None] * 3)
    release = threading.Event()

    def hang(*args, **kwargs):
        release.wait(8)
        raise httpx.ConnectError("offline")

    _ask(monkeypatch, hang)
    monkeypatch.setattr(session, "get_session", lambda: first)
    routes_board.get_timeline()
    blocked = submitted[-1]
    try:
        monkeypatch.setattr(session, "get_session", lambda: cached)
        nodes = routes_board.get_timeline()["nodes"]
        assert not blocked.done()
        assert [n["classification"] for n in nodes[:-1:2]] == ["best"] * 5
    finally:
        release.set()
        blocked.result(timeout=5)


def test_opponent_repeats_away_a_win_on_the_last_move(monkeypatch):
    grades, asked = _opponent_grades(monkeypatch, [("win", "loss")] * 9, player="black", pgn=_REPETITION)
    assert grades == ["best"] * 4 + ["mistake"]
    assert len(asked) == 5


def test_chess960_castling_by_both_sides_opens_with_grades(monkeypatch):
    pgn = '[Variant "Chess960"]\n[SetUp "1"]\n[FEN "1k5r/5p2/8/8/8/8/5P2/1K5R w Kk - 0 1"]\n\n1. O-O O-O *'
    sess, asked = _review(monkeypatch, [("win", "draw"), ("draw", "draw")], pgn=pgn)
    monkeypatch.setattr(session, "get_session", lambda: sess)
    nodes = routes_board.get_timeline()["nodes"]
    assert [(n["move_uci"], n["classification"]) for n in nodes[:-1]] == [("b1h1", "blunder"), ("b8h8", "best")]
    assert asked == [node["fen"] for node in nodes[:-1]]


# --- formatting (claude_bridge) ---------------------------------------------------------------


def test_current_fact_mentions_exact_and_outcome():
    fact = claude_bridge._tablebase_current_fact({"category": "draw", "men": 5})
    assert "EXACT" in fact and "DRAW" in fact


def test_move_fact_flags_thrown_away_result():
    before = {"category": "win", "men": 5, "dtm": 12, "dtz": 12}
    after = {"category": "draw", "men": 5}
    fact = claude_bridge._tablebase_move_fact(before, after, "Kf6")
    assert "threw away" in fact and "Kf6" in fact


def test_move_fact_holds_result():
    before = {"category": "win", "men": 5, "dtm": 12, "dtz": 12}
    after = {"category": "win", "men": 5, "dtm": 11, "dtz": 11}
    fact = claude_bridge._tablebase_move_fact(before, after, "Qd5")
    assert "holds the result" in fact


def test_criticality_only_move():
    info = {
        "win_percent": 95.0,
        "lines": [
            {"win_percent": 95.0, "line_san": ["Qd5"]},
            {"win_percent": 60.0, "line_san": ["Qa1"]},
        ],
    }
    out = claude_bridge._criticality(info)
    assert out and "ONLY good move" in out


def test_criticality_silent_when_alternatives_close():
    info = {
        "win_percent": 70.0,
        "lines": [
            {"win_percent": 70.0, "line_san": ["Nf3"]},
            {"win_percent": 68.0, "line_san": ["Nc3"]},
        ],
    }
    assert claude_bridge._criticality(info) is None


# --- positive coaching: strengths + sound sacrifices ------------------------------------------

from server.core.session import MoveReview, ReviewSession  # noqa: E402


def _move(**kw) -> MoveReview:
    base = dict(
        ply=1,
        move_number=10,
        color="white",
        move_san="Ng5",
        move_uci="f3g5",
        fen_before="",
        fen_after="",
        eval_before=0.0,
        eval_after=0.0,
        win_before=55.0,
        win_after=50.0,
        win_swing=5.0,
        classification="good",
        best_move_san="Ng5",
        accuracy=90.0,
    )
    base.update(kw)
    return MoveReview(**base)


def test_sacrifice_fires_on_quiet_piece_offer():
    # White's knight steps to g5 where the h6 pawn wins it for nothing, yet the move is sound.
    m = _move(
        fen_before="7k/8/7p/8/8/5N2/8/4K3 w - - 0 1",
        fen_after="7k/8/7p/6N1/8/8/8/4K3 b - - 1 1",
        move_san="Ng5",
        move_uci="f3g5",
    )
    d = claude_bridge._sac_detail(m)
    assert d is not None
    assert d["invested"] == 3 and d["is_capture"] is False and d["quiet"] == 1


def test_sacrifice_fires_on_capturing_sac_with_check():
    # Bxh7+ gives a bishop (3) for a pawn (1): a net 2-point sacrifice, with check.
    m = _move(
        fen_before="6k1/5ppp/8/8/8/8/8/2B1K3 w - - 0 1",
        fen_after="6k1/5ppB/8/8/8/8/8/4K3 b - - 0 1",
        move_san="Bxh7+",
        move_uci="c1h7",
    )
    d = claude_bridge._sac_detail(m)
    assert d is not None
    assert d["invested"] == 2 and d["captured"] == 1 and d["gives_check"] is True


def test_sacrifice_ignores_even_recapture_trap():
    # Nxd5 captures a knight and is recaptured by the e6 pawn — an even trade, not a sacrifice.
    m = _move(
        fen_before="7k/8/4p3/3n4/5N2/8/8/4K3 w - - 0 1",
        fen_after="7k/8/4p3/3N4/8/8/8/4K3 b - - 0 1",
        move_san="Nxd5",
        move_uci="f4d5",
    )
    assert claude_bridge._sac_detail(m) is None


def test_sacrifices_skips_already_winning_and_unsound():
    sac = dict(
        fen_before="7k/8/7p/8/8/5N2/8/4K3 w - - 0 1",
        fen_after="7k/8/7p/6N1/8/8/8/4K3 b - - 1 1",
        move_san="Ng5",
        move_uci="f3g5",
    )
    winning = _move(win_before=92.0, win_after=90.0, **sac)  # already crushing — not a feat
    unsound = _move(win_before=55.0, win_after=20.0, **sac)  # engine says it loses — not sound
    blunder = _move(classification="blunder", **sac)  # not a "good"/"best" move
    sess = ReviewSession(pgn="", player="white", all_moves=[winning, unsound, blunder])
    assert claude_bridge._sacrifices(sess) == []


def test_strengths_clean_conversion():
    moves = [
        _move(ply=1, move_number=20, win_before=85.0, classification="best"),
        _move(ply=3, move_number=21, win_before=88.0, classification="good"),
        _move(ply=5, move_number=22, win_before=90.0, classification="best"),
        _move(ply=7, move_number=23, win_before=95.0, classification="good"),
    ]
    sess = ReviewSession(pgn="", player="white", result="1-0", all_moves=moves)
    out = claude_bridge._strengths(sess)
    assert any("Clean conversion" in s for s in out)


def test_strengths_silent_when_winning_then_blundered():
    moves = [
        _move(ply=1, move_number=20, win_before=85.0, classification="best"),
        _move(ply=3, move_number=21, win_before=88.0, classification="blunder"),
        _move(ply=5, move_number=22, win_before=40.0, classification="good"),
    ]
    # Winning but threw it away (and lost) — no clean-conversion praise, low accuracy.
    sess = ReviewSession(
        pgn="", player="white", result="0-1", accuracy_white=60.0, accuracy_black=85.0, all_moves=moves
    )
    out = claude_bridge._strengths(sess)
    assert not any("Clean conversion" in s for s in out)


def test_strengths_high_accuracy():
    sess = ReviewSession(
        pgn="",
        player="black",
        result="0-1",
        accuracy_white=70.0,
        accuracy_black=93.0,
        all_moves=[_move(color="black")],
    )
    out = claude_bridge._strengths(sess)
    assert any("High accuracy" in s and "93" in s for s in out)
