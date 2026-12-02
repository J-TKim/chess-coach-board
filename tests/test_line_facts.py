"""Line facts (#21): the move against the best, the best and played lines with the material after each
ply, and one computed "why" (mate threat, material, trade, else the tagger's tag). Engine-free from a
stored session; one `engine_line` call for a tried move, served web-only as `facts` on /api/evaluate.
The engine is a fake: no test depends on an engine number, only on python-chess facts."""
from __future__ import annotations

import chess
import pytest
from fastapi.testclient import TestClient

from server import config
from server.core import engine
from server.core import lines
from server.core import session as session_mod
from server.core.session import MoveReview, ReviewSession
from server.insights import explainer
from server.web import app as app_module

# Game 2, before 12.Kf1 (the castling mis-click): O-O keeps the game, Kf1 walks into ...Qb6.
GAME2 = "rn2kb1Q/p7/2p1bpp1/qp1p4/4n3/1B6/PPPP1PPP/RNB1K2R w KQq - 1 12"
# Game 1, before 13.Bd4 (chasing the queen): ...Qe6 forces the queens off.
GAME1 = "1r2kbnr/5ppp/p1pp1q2/1p6/4P3/1QN1B3/PPP2PPP/2KR3R w k - 0 13"


def _after(fen: str, *ucis: str) -> str:
    board = chess.Board(fen)
    for uci in ucis:
        board.push_uci(uci)
    return board.fen()


# Faked engine: (centipawns for the side to move, principal variation) per position.
ENGINE = {
    GAME2: (170, ["b1c3", "a5b6", "e1g1"]),
    _after(GAME2, "e1f1"): (-70, ["a5b6", "d2d4"]),
    _after(GAME2, "e1g1"): (-160, ["a5b6", "b1c3"]),
    GAME1: (390, ["c3d5"]),
    _after(GAME1, "e3d4"): (-80, ["f6e6", "b3e6", "f7e6"]),
}


@pytest.fixture
def fake_engine(monkeypatch):
    def analyse(fen, *, depth=config.DEFAULT_DEPTH, multipv=1, persist=False):
        cp, pv = ENGINE.get(fen, (0, []))
        return engine.AnalysisResult(fen=fen, depth=depth, lines=[engine.EngineLine(cp=cp, mate=None, pv_uci=pv)])

    monkeypatch.setattr(engine, "analyse", analyse)


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "HISTORY_ENABLED", False)
    session_mod.clear_session()
    yield
    session_mod.clear_session()


def _evaluate(fen: str, move: str) -> dict:
    return TestClient(app_module.create_app()).post("/api/evaluate", json={"fen": fen, "move": move}).json()


def _material_after_each_ply(fen: str, ucis: list[str]) -> list[int]:
    board = chess.Board(fen)
    mover = board.turn
    out = []
    for uci in ucis:
        board.push_uci(uci)
        out.append(lines.material_balance(board, mover))
    return out


def test_game2_facts_python_chess_confirms_without_an_engine():
    board = chess.Board(GAME2)
    for san in ("O-O", "Kf1", "Nc3"):
        assert board.parse_san(san) in board.legal_moves
    for first, mates in (("Kf1", ["Qxf2#"]), ("O-O", [])):
        line = board.copy()
        line.push_san(first)
        line.push_san("Qb6")
        line.push(chess.Move.null())  # White passes: what does ...Qb6 threaten?
        found = []
        for move in list(line.legal_moves):
            san = line.san(move)
            line.push(move)
            if line.is_checkmate():
                found.append(san)
            line.pop()
        assert found == mates


def test_kf1_why_is_the_mate_threat_after_qb6(fake_engine):
    res = _evaluate(GAME2, "e1f1")
    facts = res["facts"]
    assert facts["why"] == "…Qb6 threatens Qxf2#"
    assert [step["san"] for step in facts["played_line"]] == ["Kf1", "Qb6", "d4"]
    assert [step["san"] for step in facts["best_line"]] == ["Nc3", "Qb6", "O-O"]
    # Material after each ply comes from python-chess boards, not from the engine.
    assert [step["material"] for step in facts["played_line"]] == _material_after_each_ply(GAME2, ["e1f1", "a5b6", "d2d4"])
    assert [step["material"] for step in facts["best_line"]] == _material_after_each_ply(GAME2, ["b1c3", "a5b6", "e1g1"])
    assert facts["material_delta"] == 0
    assert facts["best"][0].startswith("Knight c3 (Nc3)")
    assert facts["played"][0] == "King f1 (Kf1)"


# The facts texts /api/evaluate served at 7980d43, before the They/You labels, with no game open.
NO_GAME_TEXTS = {
    (GAME2, "e1f1"): {
        "best": ["Knight c3 (Nc3) · offers a knight trade", "Queen b6 (Qb6)", "King g1 (O-O) · castles"],
        "played": ["King f1 (Kf1)", "Queen b6 (Qb6)", "Pawn d4 (d4) · blocks the f2 diagonal (rules out Qxf2#)"],
        "why": "…Qb6 threatens Qxf2#",
    },
    (GAME2, "e1g1"): {
        "best": ["Knight c3 (Nc3) · offers a knight trade", "Queen b6 (Qb6)", "King g1 (O-O) · castles"],
        "played": ["King g1 (O-O) · castles", "Queen b6 (Qb6)", "Knight c3 (Nc3) · offers a knight trade"],
        "why": "Nc3 offers a knight trade",
    },
    (GAME1, "e3d4"): {
        "best": ["Knight d5 (Nd5) · attacks the queen"],
        "played": [
            "Bishop d4 (Bd4) · attacks the queen",
            "Queen e6 (Qe6) · offers a queen trade + escapes",
            "Queen e6 (Qxe6+) · captures the queen + check",
        ],
        "why": "…Qe6 offers a queen trade",
    },
}


@pytest.mark.parametrize(("fen", "move"), list(NO_GAME_TEXTS), ids=["Kf1", "O-O", "Bd4"])
def test_with_no_game_open_the_facts_texts_are_unchanged_and_unlabelled(fake_engine, fen, move):
    facts = _evaluate(fen, move)["facts"]
    assert {key: facts[key] for key in ("best", "played", "why")} == NO_GAME_TEXTS[(fen, move)]
    assert not any(text.startswith(("You:", "They:")) for text in facts["best"] + facts["played"])


def test_facts_name_the_reviewed_side_you_once_a_game_is_open(fake_engine):
    # With no game open the texts stay as they were; with one, the reviewed side's moves read "You:".
    assert _evaluate(GAME2, "e1f1")["facts"]["played"][0] == "King f1 (Kf1)"
    for side, who in (("white", "You"), ("black", "They")):
        session_mod.set_session(ReviewSession(pgn="", player=side))
        facts = _evaluate(GAME2, "e1f1")["facts"]
        assert facts["played"][0] == f"{who}: king to f1 (Kf1)"
        assert facts["best"][0].startswith(f"{who}: knight to c3 (Nc3)")


def test_trying_castling_compares_against_the_best_and_has_no_mate_threat(fake_engine):
    kf1, castle = _evaluate(GAME2, "e1f1"), _evaluate(GAME2, "O-O")
    assert castle["move"]["move_san"] == "O-O" and castle["move"]["better_move_san"] == "Nc3"
    assert castle["move"]["win_after"] > kf1["move"]["win_after"]
    assert castle["facts"]["why"] is None or "threatens" not in castle["facts"]["why"]


def test_a_tried_move_is_compared_with_the_game_move_at_the_same_depth(fake_engine, monkeypatch):
    # The sweep that flagged Kf1 ran at a lower depth than a tried move's verdict, so the game move is
    # evaluated again at the tried move's depth: one more engine_line call, for the played move only.
    searched = []
    fake = engine.analyse

    def spy(fen, *, depth=config.DEFAULT_DEPTH, multipv=1, persist=False):
        searched.append((fen, depth))
        return fake(fen, depth=depth, multipv=multipv, persist=persist)

    monkeypatch.setattr(engine, "analyse", spy)
    client = TestClient(app_module.create_app())
    res = client.post("/api/evaluate", json={"fen": GAME2, "move": "e1g1", "played": "e1f1"}).json()
    game = res["facts"]["game_move"]
    assert game["move_san"] == "Kf1" and game["depth"] == res["depth"]
    assert {depth for _, depth in searched} == {res["depth"]}
    assert _after(GAME2, "e1f1") in {fen for fen, _ in searched}
    assert game["win_after"] == _evaluate(GAME2, "e1f1")["move"]["win_after"]


def test_no_game_move_comparison_unless_asked_or_for_the_game_move_itself(fake_engine):
    client = TestClient(app_module.create_app())
    assert "game_move" not in _evaluate(GAME2, "e1g1")["facts"]
    same = client.post("/api/evaluate", json={"fen": GAME2, "move": "e1f1", "played": "e1f1"}).json()
    assert same["facts"]["game_move"] is None


def test_game1_facts_python_chess_confirms_without_an_engine():
    board = chess.Board(GAME1)
    assert board.parse_san("Bd4") in board.legal_moves
    board.push_san("Bd4")
    qe6 = board.parse_san("Qe6")
    assert qe6 in board.legal_moves
    assert board.gives_check(board.parse_san("Qg5+"))  # the game went ...Qg5+, then ...Qxg2
    board.push(qe6)
    e6, b3 = chess.parse_square("e6"), chess.parse_square("b3")
    assert e6 in board.attackers(chess.BLACK, b3)  # ...Qe6 attacks the queen on b3
    assert chess.parse_square("f7") in board.attackers(chess.BLACK, e6)  # ...Qe6 is defended by f7
    assert b3 in board.attackers(chess.WHITE, e6)  # and the b3 queen attacks it back: a trade offer
    assert lines.material_balance(chess.Board(GAME1), chess.WHITE) == 0  # the +3.9 is positional


def test_bd4_why_is_the_queen_trade_offer(fake_engine):
    facts = _evaluate(GAME1, "e3d4")["facts"]
    assert facts["why"] == "…Qe6 offers a queen trade"
    assert facts["material_delta"] == 0
    assert [step["san"] for step in facts["played_line"]] == ["Bd4", "Qe6", "Qxe6+", "fxe6"]


def test_evaluate_settles_material_for_the_facts(fake_engine, monkeypatch):
    seen = []
    real = lines.engine_line

    def spy(*args, **kwargs):
        seen.append(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(lines, "engine_line", spy)
    _evaluate(GAME2, "e1f1")
    assert seen == [{"move": "e1f1", "settle_material": True, "persist": True}]


# Two knights that hit each other; after 1.Kh1 the engine's line shuffles the kings for 12 plies and
# only takes the knight on the 13th, past the 12-ply line the board shows.
KNIGHTS = "6k1/8/8/1n6/8/N7/8/6K1 w - - 0 1"
SHUFFLE = ["g8h8", "h1g1", "h8g8", "g1h1"] * 3


def test_the_settled_material_counts_the_line_the_board_shows_not_the_engine_tail(fake_engine, monkeypatch):
    monkeypatch.setitem(ENGINE, KNIGHTS, (0, ["a3b5"]))
    monkeypatch.setitem(ENGINE, _after(KNIGHTS, "g1h1"), (0, SHUFFLE + ["b5a3"]))
    res = _evaluate(KNIGHTS, "g1h1")
    assert res["move"]["refutation_line_uci"] == SHUFFLE
    assert res["move"]["material_delta"] == 0
    facts = res["facts"]
    assert len(facts["played_line"]) == 13 and facts["played_line"][-1]["material"] == 0
    assert facts["why"] is None


def test_an_illegal_move_gets_no_facts(fake_engine):
    res = _evaluate(GAME2, "e1e3")
    assert "error" in res and "facts" not in res


def _kf1_session() -> ReviewSession:
    board = chess.Board(GAME2)
    after = _after(GAME2, "e1f1")
    review = MoveReview(
        ply=1, move_number=12, color="white", move_san="Kf1", move_uci="e1f1", fen_before=GAME2,
        fen_after=after, eval_before=170.0, eval_after=70.0, win_before=84.6, win_after=66.1,
        win_swing=18.5, classification="mistake", best_move_san="Nc3",
        best_line_uci=["b1c3", "a5b6", "e1g1"], accuracy=40.0,
        comment="Win chance 84.6% → 66.1%. Better was Nc3, then Qb6 O-O. Played line: Qb6 d4.",
    )
    return ReviewSession(
        pgn="", player="white", headers={"White": "alice", "Black": "bob", "TimeControl": "600"},
        all_moves=[review], mistakes=[review], thresholds=[5.0, 10.0, 15.0],
        timeline=[
            {"node": 0, "fen": board.fen(), "color": "white", "move_number": 12, "ply": 1, "move_san": "Kf1",
             "move_uci": "e1f1", "best_uci": "b1c3", "mate_white": None, "mistake_index": 0},
            {"node": 1, "fen": after, "color": "black", "move_number": 12, "mate_white": None, "best_uci": "a5b6"},
        ],
    )


def test_a_flagged_played_move_gets_its_facts_from_the_session_without_the_engine(monkeypatch):
    def no_engine(*args, **kwargs):
        raise AssertionError("the engine ran for a stored mistake")

    monkeypatch.setattr(engine, "analyse", no_engine)
    (facts,) = explainer.mistake_lines(_kf1_session())
    assert facts["why"] == "…Qb6 threatens Qxf2#"
    assert [step["san"] for step in facts["played_line"]] == ["Kf1", "Qb6", "d4"]
    assert facts["material_delta"] == 0
    session_mod.set_session(_kf1_session())
    served = TestClient(app_module.create_app()).get("/api/session").json()["explain"]
    assert served[0]["why"] == "…Qb6 threatens Qxf2#"


@pytest.mark.parametrize(
    "delta, text",
    [(0, None), (None, None), (-1, "loses a pawn"), (3, "wins a piece"), (-5, "loses a rook"), (-2, "loses 2 points of material")],
)
def test_material_is_named_from_a_pawn_up(delta, text):
    assert explainer.material_reason(delta) == text


def test_a_mate_threat_comes_before_material_and_a_lost_move_falls_back_to_its_tag():
    flagged = explainer.FlaggedMove(
        fen_before=GAME2, move_uci="e1f1", best_line=("b1c3",), reply_line=("a5b6", "d2d4"), reply_mate=None,
        best_mate=None, win_before=84.6, win_after=66.1, mistake_threshold=10.0, move_number=12, recapture_square=None,
    )
    assert explainer.move_facts(flagged, "mistake", -3)["why"] == "…Qb6 threatens Qxf2#"
    quiet = flagged.__class__(**{**flagged.__dict__, "reply_line": ("a7a6",)})
    assert explainer.move_facts(quiet, "mistake", 0)["why"] == explainer.tag_reason(quiet)
    assert explainer.move_facts(quiet, "good", 0)["why"] is None
