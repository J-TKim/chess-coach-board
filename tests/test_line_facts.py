"""Line facts (#21): the move against the best, the best and played lines with the material after each
ply, and one computed "why" (mate threat, material, trade, else the tagger's tag). Engine-free from a
stored session; one `engine_line` call for a tried move, served web-only as `facts` on /api/evaluate.
The engine is a fake: no test depends on an engine number, only on python-chess facts."""
from __future__ import annotations

import io

import chess
import chess.pgn
import pytest
from fastapi.testclient import TestClient

from server import config
from server import mcp_server
from server.core import engine
from server.core import game_analysis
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


def _evaluate(fen: str, move: str, played: str | None = None) -> dict:
    asked = {"fen": fen, "move": move, "played": played}
    return TestClient(app_module.create_app()).post("/api/evaluate", json=asked).json()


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


@pytest.mark.parametrize("suffix", ["bad", "a5b6"])
def test_pv_to_san_keeps_castling_before_a_bad_move(suffix):
    board = chess.Board(GAME2)
    pv = ["b1c3", "a5b6", "e1g1", suffix, "b6f2"]
    assert lines.pv_to_san(board, pv) == ["Nc3", "Qb6", "O-O"]
    assert board.fen() == GAME2 and not board.move_stack


def test_analysis_limits_best_line_to_twelve_plies_and_reply_to_six(fake_engine, monkeypatch):
    best = "e2e4 e7e5 g1f3 b8c6 f1b5 a7a6 b5a4 g8f6 e1g1 f8e7 f1e1 b7b5 a4b3".split()
    reply = "d7d5 c2c4 e7e6 b1c3 g8f6 c1g5 f8e7".split()
    monkeypatch.setitem(ENGINE, chess.STARTING_FEN, (0, best))
    monkeypatch.setitem(ENGINE, _after(chess.STARTING_FEN, "d2d4"), (400, reply))
    move = game_analysis.analyze_game("1. d4 *", player="white").all_moves[0]
    assert move.best_line_san == ["e4", "e5", "Nf3", "Nc6", "Bb5", "a6", "Ba4", "Nf6", "O-O", "Be7", "Re1", "b5"]
    assert move.comment == (
        "Win chance 50.0% → 18.7%. Better was e4, then e5 Nf3 Nc6 Bb5. "
        "Played line: d5 c4 e6 Nc3 Nf6 Bg5."
    )


# The search after the move sees more than the one that chose it, so even the engine's own move loses win chance.
@pytest.mark.parametrize(("score", "grade"), [(60, "inaccuracy"), (120, "mistake"), (400, "blunder")])
def test_the_engines_own_move_is_best_whatever_the_next_search_sees(fake_engine, monkeypatch, score, grade):
    monkeypatch.setitem(ENGINE, chess.STARTING_FEN, (0, ["d2d4", "g8f6", "e2e4"]))
    graded = {}
    for uci in ("d2d4", "e2e4"):
        monkeypatch.setitem(ENGINE, _after(chess.STARTING_FEN, uci), (score, ["g8f6"]))
        session_mod.clear_session()
        tried = _evaluate(chess.STARTING_FEN, uci)
        sess = game_analysis.analyze_game(f"1. {uci[2:]} *", player="white")
        review, = sess.all_moves
        assert review.classification == tried["move"]["classification"]
        assert review.win_swing == tried["move"]["win_swing"] >= 5
        assert bool(sess.mistakes) == bool(review.comment) == bool(tried["facts"]["why"]) == (uci == "e2e4")
        graded[uci] = review
    assert (graded["d2d4"].classification, graded["e2e4"].classification) == ("best", grade)
    assert graded["d2d4"].accuracy == graded["e2e4"].accuracy < 90


# After the start position came back twice White could claim a draw, so the review does not ask the engine there.
@pytest.mark.parametrize("before", ["", "1. Nf3 Nf6 2. Ng1 Ng8 3. Nf3 Nf6 4. Ng1 Ng8 "], ids=["the engine names none", "a draw to claim"])
def test_a_move_is_not_the_best_because_no_better_one_is_known(fake_engine, monkeypatch, before):
    pgn = f"{before}5. f3 *"
    game = chess.pgn.read_game(io.StringIO(pgn))
    assert game is not None
    monkeypatch.setitem(ENGINE, game.end().board().fen(), (400, ["e7e5"]))
    sess = game_analysis.analyze_game(pgn, player="white")
    assert [(move.move_san, move.classification, move.best_line_uci) for move in sess.mistakes] == [("f3", "blunder", [])]
    assert _evaluate(sess.mistakes[0].fen_before, "f2f3")["move"]["classification"] == "blunder"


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


# a3 costs 8.8 points. `left` is Black's evaluation after Kf1: at 0 Kf1 costs more, at -70 the same and at -90 less.
@pytest.mark.parametrize(("limits", "in_the_game", "left", "grade"), [
    ((4.0, 8.0, 12.0), "good", 0, "good"),
    ((4.0, 8.0, 12.0), "inaccuracy", 0, "inaccuracy"),
    ((4.0, 8.0, 12.0), "inaccuracy", -70, "inaccuracy"),
    ((4.0, 8.0, 12.0), "inaccuracy", -90, "mistake"),
    ((4.0, 8.0, 12.0), "blunder", 0, "mistake"),
    ((9.0, 18.0, 27.0), "inaccuracy", 0, "good"),
    ((9.0, 18.0, 27.0), "inaccuracy", -70, "inaccuracy"),
    ((9.0, 18.0, 27.0), "inaccuracy", -90, "inaccuracy"),
    ((9.0, 18.0, 27.0), "best", -90, "good"),
])
def test_a_try_beside_the_game_move_is_called_better_only_when_it_keeps_more(
    quiet_a3, monkeypatch, limits, in_the_game, left, grade
):
    monkeypatch.setitem(ENGINE, _after(GAME2, "e1f1"), (left, ["a5b6", "d2d4"]))
    session_mod.set_session(_reviewed(GAME2, "e1f1", "b1c3", in_the_game, limits))
    compared = _evaluate(GAME2, "a2a3", "e1f1")
    assert compared["move"]["classification"] == grade
    assert (compared["facts"]["why"] is None) == (grade == "good")
    assert compared["facts"]["game_move"]["move_san"] == "Kf1"
    by_the_limits = "good" if limits[0] > 8.8 else "mistake"
    assert _evaluate(GAME2, "a2a3")["move"] == {**compared["move"], "classification": by_the_limits}


@pytest.mark.parametrize("better", ["b1c3", "a2a3"])
def test_the_best_moves_stay_best_beside_a_game_move_that_keeps_more(quiet_a3, monkeypatch, better):
    monkeypatch.setitem(ENGINE, _after(GAME2, "e1f1"), (-200, ["a5b6", "d2d4"]))
    session_mod.set_session(_reviewed(GAME2, "e1f1", better))
    for move in (better, "b1c3"):
        compared = _evaluate(GAME2, move, "e1f1")
        assert compared["move"]["win_after"] < compared["facts"]["game_move"]["win_after"]
        assert compared["move"]["classification"] == "best"


def test_a_comparison_without_a_grade_of_the_review_leaves_the_try_as_it_is(quiet_a3):
    assert _evaluate(GAME2, "a2a3", "e1f1")["move"]["classification"] == "inaccuracy"
    session_mod.set_session(_reviewed(KNIGHTS, "g1h1", "a3b5", "good", (4.0, 8.0, 12.0)))
    assert _evaluate(GAME2, "a2a3", "e1f1")["move"]["classification"] == "mistake"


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
    assert seen == [{"move": "e1f1", "thresholds": None, "settle_material": True, "persist": True}]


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
    assert "error" in res and "facts" not in res and "answer" not in res


@pytest.mark.parametrize(("side", "fen", "move", "answer"), [
    (None, GAME2, "e1f1", "Black's best answer is 12…Qb6."),
    ("white", GAME2, "e1f1", "Black's best answer is 12…Qb6."),
    ("black", GAME2, "e1f1", "Your best answer is 12…Qb6."),
    (None, GAME1, "e3d4", "Black's queen goes to e6 and offers a queen trade."),
    ("black", GAME1, "e3d4", "Your queen goes to e6 and offers a queen trade."),
])
def test_a_tried_move_comes_with_their_answer(fake_engine, side, fen, move, answer):
    if side:
        session_mod.set_session(ReviewSession(pgn="", player=side))
    assert _evaluate(fen, move)["answer"] == answer


# White's knight can take on d5, where Black's pawn or queen takes it.
TRADE = "3qk3/8/2p5/3n4/8/2N5/8/3QK3 w - - 0 20"


@pytest.mark.parametrize(("side", "reply", "answer"), [
    ("white", "c6d5", "Black takes back on d5."),
    ("black", "c6d5", "You take back on d5."),
    (None, "e8f8", "Black's best answer is 20…Kf8."),
])
def test_their_answer_can_take_back(fake_engine, monkeypatch, side, reply, answer):
    monkeypatch.setitem(ENGINE, TRADE, (0, ["c3d5"]))
    monkeypatch.setitem(ENGINE, _after(TRADE, "c3d5"), (0, [reply]))
    if side:
        session_mod.set_session(ReviewSession(pgn="", player=side))
    assert _evaluate(TRADE, "c3d5")["answer"] == answer


def test_a_move_that_ends_the_game_has_no_answer(fake_engine, monkeypatch):
    fen = "6k1/5ppp/8/8/8/8/8/R5K1 w - - 0 20"
    monkeypatch.setitem(ENGINE, fen, (900, ["a1a8"]))
    assert _evaluate(fen, "a1a8")["answer"] is None


# The engine speaks for the side that answers: 3 is a mate against the side that moved, -2 one that it gives.
@pytest.mark.parametrize(("theirs", "mate_after"), [(3, -3), (-2, 2), (None, None)])
@pytest.mark.parametrize(("fen", "move"), [(GAME2, "e1f1"), (_after(GAME2, "e1f1"), "a5b6")], ids=["white", "black"])
def test_a_tried_move_knows_in_how_many_moves_it_is_mate(monkeypatch, fen, move, theirs, mate_after):
    def analyse(position, *, depth=config.DEFAULT_DEPTH, multipv=1, persist=False):
        mate = theirs if position == _after(fen, move) else None
        return engine.AnalysisResult(fen=position, depth=depth, lines=[engine.EngineLine(cp=None if mate else 0, mate=mate, pv_uci=[])])

    monkeypatch.setattr(engine, "analyse", analyse)
    assert _evaluate(fen, move)["move"]["mate_after"] == mate_after


@pytest.mark.parametrize(("fen", "move"), [
    ("6k1/5ppp/8/8/8/8/8/R5K1 w - - 0 20", "a1a8"), ("7k/8/5K2/8/8/8/8/6Q1 w - - 0 60", "g1g6"),
], ids=["mate", "stalemate"])
def test_after_a_move_that_ends_the_game_no_mate_is_to_come(fake_engine, fen, move):
    assert chess.Board(_after(fen, move)).is_game_over()
    assert _evaluate(fen, move)["move"]["mate_after"] is None


# No check, and the side to move has no move: the queen comes too close, for White and for Black, and a king takes the last free pawn.
STALEMATES = [
    ("7k/8/5K2/8/8/8/8/6Q1 w - - 0 60", "g1g6", "Black", "Qg6 is stalemate"),
    ("6q1/8/8/8/8/5k2/8/7K b - - 0 60", "g8g3", "White", "…Qg3 is stalemate"),
    ("k7/P7/1pK5/8/8/8/8/8 w - - 0 60", "c6b6", "Black", "Kxb6 is stalemate"),
]


@pytest.mark.parametrize("player", ["white", "black", None])
@pytest.mark.parametrize(("fen", "move", "stuck", "why"), STALEMATES, ids=["queen", "black-queen", "king-takes"])
def test_a_move_that_leaves_no_move_says_that_the_game_is_a_draw(fake_engine, fen, move, stuck, why, player):
    assert chess.Board(fen).is_valid() and chess.Board(_after(fen, move)).is_stalemate()
    if player:
        session_mod.set_session(ReviewSession(pgn="", player=player))
    res = _evaluate(fen, move)
    assert res["answer"] == f"Stalemate: {stuck} has no move left, so the game is a draw."
    assert res["facts"]["why"] == why


@pytest.mark.parametrize(("broken", "lost", "kept"), [("engine_facts", "facts", "answer"), ("reply_text", "answer", "facts")])
def test_facts_and_answer_do_not_need_each_other(fake_engine, monkeypatch, broken, lost, kept):
    def fail(*args):
        raise ValueError("cannot be read")

    monkeypatch.setattr(explainer, broken, fail)
    res = _evaluate(GAME2, "e1f1")
    assert res[kept] and res[lost] is None


def test_their_answer_needs_no_search_of_its_own(fake_engine, monkeypatch):
    searched = []
    fake = engine.analyse
    monkeypatch.setattr(engine, "analyse", lambda fen, **options: searched.append(fen) or fake(fen, **options))
    assert _evaluate(GAME2, "e1f1")["answer"]
    assert searched == [GAME2, _after(GAME2, "e1f1")]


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


def _reviewed(fen: str, played: str, better: str, grade: str = "mistake", limits=(5.0, 10.0, 15.0)) -> ReviewSession:
    """A review whose one own move is `played`, where it names `better` as the better move and would play a3 after it."""
    sess = _kf1_session()
    review = sess.all_moves[0].model_copy(
        update={"fen_before": fen, "move_uci": played, "best_line_uci": [better, "a5b6", "a2a3"], "classification": grade})
    return sess.model_copy(update={"all_moves": [review], "mistakes": [], "thresholds": list(limits)})


# a3 takes White's win chance from 65.2% to 56.4%, the engine's own Nc3 keeps it.
@pytest.fixture
def quiet_a3(fake_engine, monkeypatch):
    monkeypatch.setitem(ENGINE, _after(GAME2, "a2a3"), (-70, ["a5b6"]))
    monkeypatch.setitem(ENGINE, _after(GAME2, "b1c3"), (-170, ["a5b6"]))


@pytest.mark.parametrize(("limits", "grade"), [
    ((2.5, 5.0, 7.5), "blunder"), ((4.0, 8.0, 12.0), "mistake"), ((8.0, 16.0, 24.0), "inaccuracy"), ((9.0, 18.0, 27.0), "good"),
])
def test_a_tried_move_is_graded_with_the_limits_of_the_open_game(quiet_a3, limits, grade):
    alone = _evaluate(GAME2, "a2a3")["move"]
    assert (alone["win_before"], alone["win_after"], alone["classification"]) == (65.2, 56.4, "inaccuracy")
    session_mod.set_session(_reviewed(GAME2, "e1f1", "b1c3", limits=limits))
    assert _evaluate(GAME2, "a2a3")["move"] == {**alone, "classification": grade}
    assert _evaluate(GAME2, "b1c3")["move"]["classification"] == "best"


def test_a_try_for_the_opponent_takes_the_same_limits(fake_engine, monkeypatch):
    # After Kf1 Black has 43.6%, and ...a6 leaves 34.8% of it. The review grades only White's moves.
    theirs = _after(GAME2, "e1f1")
    monkeypatch.setitem(ENGINE, _after(theirs, "a7a6"), (170, ["d2d4"]))
    for limits, grade in (((5.0, 10.0, 15.0), "inaccuracy"), ((9.0, 18.0, 27.0), "good"), ((4.0, 8.0, 12.0), "mistake")):
        session_mod.set_session(_reviewed(GAME2, "e1f1", "b1c3", limits=limits))
        move = _evaluate(theirs, "a7a6")["move"]
        assert (move["win_before"], move["win_after"], move["classification"]) == (43.6, 34.8, grade)


def test_a_game_without_stored_limits_takes_those_of_its_rating_and_speed(quiet_a3):
    sess = _reviewed(GAME2, "e1f1", "b1c3").model_copy(update={"thresholds": None, "review_elo": 600.0, "speed": "bullet"})
    session_mod.set_session(sess)
    assert _evaluate(GAME2, "a2a3")["move"]["classification"] == "inaccuracy"
    session_mod.set_session(sess.model_copy(update={"review_elo": 2500.0, "speed": "classical"}))
    assert _evaluate(GAME2, "a2a3")["move"]["classification"] == "blunder"


def test_the_better_move_of_the_review_is_never_called_worse(quiet_a3):
    # The review named a3, and this deeper search likes Nc3 more. The win chances stay what they are.
    alone = _evaluate(GAME2, "a2a3")["move"]
    session_mod.set_session(_reviewed(GAME2, "e1f1", "a2a3"))
    for move in ("a2a3", "a3"):
        assert _evaluate(GAME2, move)["move"] == {**alone, "classification": "best"}
    assert alone["is_engine_best"] is False


@pytest.mark.parametrize("grade", ["best", "good", "inaccuracy", "mistake", "blunder"])
def test_the_game_move_keeps_its_grade_when_it_is_tried(quiet_a3, grade):
    session_mod.set_session(_reviewed(GAME2, "a2a3", "b1c3", grade))
    assert _evaluate(GAME2, "a2a3")["move"]["classification"] == grade


@pytest.mark.parametrize(("played", "better"), [("a2a3", "b1c3"), ("b1c3", "a2a3")], ids=["game move", "better move"])
def test_the_grades_of_the_review_hold_only_in_their_own_position(quiet_a3, monkeypatch, played, better):
    # One move earlier the same a3 is another move, so the limits decide.
    before = "rn2kb1Q/p7/1qp1bpp1/3p4/4n3/1B6/PPPP1PPP/RNB1K2R w KQq - 1 12"
    monkeypatch.setitem(ENGINE, before, (170, ["b1c3"]))
    monkeypatch.setitem(ENGINE, _after(before, "a2a3"), (-70, []))
    session_mod.set_session(_reviewed(GAME2, played, better, "blunder"))
    assert _evaluate(before, "a2a3")["move"]["classification"] == "inaccuracy"


@pytest.mark.parametrize("move", ["a2a3", "a3", "b1c3", "e1f1"])
def test_the_terminal_gives_a_move_the_grade_of_the_board(quiet_a3, move):
    for sess in (_reviewed(GAME2, "e1f1", "b1c3", "blunder", (9.0, 18.0, 27.0)), _reviewed(GAME2, "e1f1", "a2a3")):
        session_mod.set_session(sess)
        on_the_board = _evaluate(GAME2, move)["move"]["classification"]
        assert mcp_server.get_engine_line(GAME2, move)["move"]["classification"] == on_the_board
    session_mod.clear_session()
    assert mcp_server.get_engine_line(GAME2, "a3")["move"]["classification"] == "inaccuracy"


@pytest.mark.parametrize("open_game", [False, True])
def test_the_terminal_still_asks_for_a_position_alone_at_its_own_depth(quiet_a3, open_game):
    if open_game:
        session_mod.set_session(_reviewed(GAME2, "e1f1", "b1c3"))
    line = mcp_server.get_engine_line(GAME2, depth=9, multipv=2)
    assert line["depth"] == 9 and len(line["lines"]) == 1 and "move" not in line


def test_the_reason_belongs_to_the_grade_that_is_shown(quiet_a3, monkeypatch):
    # The kings only shuffle: nothing but the lost win chance speaks against Kh1.
    monkeypatch.setitem(ENGINE, KNIGHTS, (170, ["a3b5"]))
    monkeypatch.setitem(ENGINE, _after(KNIGHTS, "g1h1"), (-70, SHUFFLE))
    assert _evaluate(KNIGHTS, "g1h1")["facts"]["why"]
    session_mod.set_session(_reviewed(KNIGHTS, "a3b1", "a3b5", limits=(9.0, 18.0, 27.0)))
    assert _evaluate(KNIGHTS, "g1h1")["facts"]["why"] is None
    session_mod.set_session(_reviewed(KNIGHTS, "a3b1", "g1h1"))
    assert _evaluate(KNIGHTS, "g1h1")["facts"]["why"] is None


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


@pytest.mark.parametrize(("fen", "ucis", "delta", "expected"), [
    ("4k3/8/8/3n4/8/8/3r4/3QK3 w - - 0 1", "d1d2 e8e7 d2d5", 8,
     {"white": "wins their rook and knight", "black": "wins your rook and knight", None: "wins a rook and a knight"}),
    ("4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 1", "e5d6", 1, {"white": "wins their pawn", None: "wins a pawn"}),
    ("4k3/8/8/3n4/8/8/8/3QK3 w - - 0 1", "d1d5", 3, {"white": "wins their knight", None: "wins a knight"}),
    ("4k3/8/8/2p5/3p4/8/8/3QK3 w - - 0 1", "d1d4 e8e7 d4c5", 2,
     {"white": "wins their two pawns", None: "wins two pawns"}),
    ("6k1/8/8/8/p1p1p3/8/8/Q3K3 w - - 0 1", "a1a4 g8h8 a4c4 h8h7 c4e4", 3, {"white": "wins their three pawns"}),
    ("4k3/2n5/8/3pP3/8/8/8/4K3 w - d6 0 1", "e5d6 e8f7 d6c7", 4,
     {"white": "wins their knight and pawn", None: "wins a knight and a pawn"}),
    ("4k3/1P6/8/8/8/8/8/4K3 w - - 0 1", "b7b8q", 8, {"white": "wins 8 points of material"}),
    ("7r/6P1/k7/8/8/8/1p2K3/8 w - - 0 1", "g7h8q b2b1q", 5, {None: "wins 5 points of material"}),
    ("4k3/8/8/2p5/3p4/8/4N3/4K3 w - - 0 1", "e2d4 c5d4", -2,
     {"white": "loses your knight for their pawn", None: "loses a knight for a pawn"}),
    ("4k3/8/8/p7/1p6/P7/3B4/4K3 w - - 0 1", "d2b4 a5b4 a3b4", -1,
     {"white": "loses your bishop for their two pawns", None: "loses a bishop for two pawns"}),
    ("4k3/1p6/2n5/1B2p3/8/8/4Q3/4K3 w - - 0 1", "b5c6 b7c6 e2e5", 1, {"white": "wins their pawn"}),
    ("4k3/3n4/8/2N3B1/8/8/8/4K3 w - - 0 1", "c5d7 e8d7 g5e7 d7e7", -3, {"white": "loses your bishop"}),
    ("3qk3/8/8/8/8/8/3R4/3NK3 w - - 0 1", "e1f2 d8d2 f2f3 d2d1", -8,
     {"white": "loses your rook and knight", "black": "loses their rook and knight", None: "loses a rook and a knight"}),
    ("3nk3/3r4/8/8/8/8/8/3QK3 b - - 0 1", "e8f7 d1d7", -5,
     {"white": "loses their rook", "black": "loses your rook", None: "loses a rook"}),
    ("4k3/8/8/3n4/8/8/3r4/3QK3 w - - 0 1", "d1d2", 8, {None: "wins 8 points of material"}),
    ("4k3/8/8/2p5/3r4/8/4N3/4K3 w - - 0 1", "e2d4 c5d4", 2,
     {"white": "wins their rook for your knight", None: "wins a rook for a knight"}),
    ("7k/8/8/8/r1n1p3/8/1P6/Q3K3 w - - 0 1", "a1a4 h8g8 a4c4 g8h8 c4e4", 9,
     {"white": "wins 9 points of material"}),
    (chess.STARTING_FEN, "e2e4", -1, {None: "loses 1 point of material"}),
    (chess.STARTING_FEN, "e2e4", 0, {None: None}),
    (chess.STARTING_FEN, "e2e4", None, {None: None}),
])
def test_material_reason_names_the_pieces_in_the_shown_line(fen, ucis, delta, expected):
    board = chess.Board(fen)
    assert board.is_valid()
    replay = board.copy()
    moves = [replay.push_uci(uci) for uci in ucis.split()]
    for player, text in expected.items():
        assert explainer.material_reason(board, moves, delta, player) == text


@pytest.mark.parametrize(("reply", "why"), [
    (["b5a3"], "loses your knight"),
    (SHUFFLE + ["b5a3"], "missing tactics (a forcing best move): missed capture simple"),
])
def test_move_facts_only_name_a_knight_taken_in_the_displayed_line(reply, why):
    flagged = explainer.FlaggedMove(
        fen_before=KNIGHTS, move_uci="g1h1", best_line=("a3b5",), reply_line=tuple(reply), reply_mate=None,
        best_mate=None, win_before=50, win_after=25, mistake_threshold=10, move_number=1, recapture_square=None,
    )
    assert explainer.move_facts(flagged, "mistake", -3, "white")["why"] == why


@pytest.mark.parametrize(("tail", "why"), [
    (("e6f8", "e7f8"), "exposing your king"),
    (("e6f8", "e7f8", "g8f8"), "loses your queen for their rook"),
])
def test_move_facts_settle_a_check_through_the_last_cached_recapture(tail, why):
    fen = "5rk1/4B3/4n3/8/8/8/8/5QK1 w - - 0 1"
    board = chess.Board(fen)
    assert board.is_valid()
    reply = (*SHUFFLE[:-1], "f1f8", *tail)
    for uci in ("g1h1", *reply):
        board.push_uci(uci)
    flagged = explainer.FlaggedMove(
        fen_before=fen, move_uci="g1h1", best_line=(), reply_line=reply, reply_mate=None,
        best_mate=None, win_before=50, win_after=25, mistake_threshold=10, move_number=1, recapture_square=None,
    )
    facts = explainer.move_facts(flagged, "mistake", 5, "white")
    assert len(facts["played_line"]) == 13 and facts["played_line"][-1]["san"] == "Qxf8+"
    assert facts["why"] == why


@pytest.mark.parametrize(("fen", "uci", "reply", "delta", "why"), [
    ("3r2k1/8/8/8/3p4/8/8/3R2K1 w - - 0 1", "d1d4", (), 1, "endgame technique"),
    ("3r2k1/8/8/4p3/3P4/8/8/3R2K1 w - - 0 1", "g1h1", ("d8d4", "d1g1"), -1, "…Rxd4 offers a rook trade"),
    ("2k5/8/8/2p5/3p4/8/4N3/2R1K3 w - - 0 1", "e2d4", (), 1, "wins their pawn"),
], ids=["immediate-recapture", "ends-in-check", "pinned-recapturer"])
def test_move_facts_require_a_quiet_position_for_material(fen, uci, reply, delta, why):
    assert chess.Board(fen).is_valid()
    flagged = explainer.FlaggedMove(
        fen_before=fen, move_uci=uci, best_line=(), reply_line=reply, reply_mate=None, best_mate=None,
        win_before=50, win_after=25, mistake_threshold=10, move_number=1, recapture_square=None,
    )
    facts = explainer.move_facts(flagged, "mistake", delta, "white")
    assert [step["uci"] for step in facts["played_line"]] == [uci, *reply]
    assert facts["why"] == why


@pytest.mark.parametrize(("fen", "line", "why"), [
    # The move itself ends the game. Its threat of mate, the pawn it wins or the kind of the mistake is no reason any more.
    ("7k/8/5K2/8/8/8/8/6Q1 w - - 0 60", "g1g6", "Qg6 is stalemate"),
    ("k7/P7/1pK5/8/8/8/8/8 w - - 0 60", "c6b6", "Kxb6 is stalemate"),
    ("8/8/8/8/8/2k5/p7/K7 b - - 0 60", "c3b3", "…Kb3 is stalemate"),
    # The other side gives its queen, and taking it is stalemate.
    ("k7/8/8/8/6q1/2Q5/7P/7K w - - 0 60", "c3c7 g4g1 h1g1", "Kxg1 is stalemate"),
], ids=["threat", "pawn", "kind", "their-queen"])
def test_a_flagged_move_that_leads_to_stalemate_has_that_as_its_reason(fen, line, why):
    board = chess.Board(fen)
    assert board.is_valid()
    move, *reply = line.split()
    flagged = explainer.FlaggedMove(
        fen_before=fen, move_uci=move, best_line=(), reply_line=tuple(reply), reply_mate=None, best_mate=None,
        win_before=99, win_after=50, mistake_threshold=10, move_number=60, recapture_square=None,
    )
    for uci in line.split():
        board.push_uci(uci)
    assert board.is_stalemate()
    delta = lines.material_balance(board, chess.WHITE) - lines.material_balance(chess.Board(fen), chess.WHITE)
    assert explainer.move_facts(flagged, "blunder", delta, "white")["why"] == why


def test_a_mate_threat_comes_before_material_and_a_lost_move_falls_back_to_its_tag():
    flagged = explainer.FlaggedMove(
        fen_before=GAME2, move_uci="e1f1", best_line=("b1c3",), reply_line=("a5b6", "d2d4"), reply_mate=None,
        best_mate=None, win_before=84.6, win_after=66.1, mistake_threshold=10.0, move_number=12, recapture_square=None,
    )
    assert explainer.move_facts(flagged, "mistake", -3)["why"] == "…Qb6 threatens Qxf2#"
    quiet = flagged.__class__(**{**flagged.__dict__, "reply_line": ("a7a6",)})
    assert explainer.move_facts(quiet, "mistake", 0)["why"] == explainer.tag_reason(quiet)
    assert explainer.move_facts(quiet, "good", 0)["why"] is None
