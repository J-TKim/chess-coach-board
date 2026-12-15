from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import chess
import pytest
from fastapi.testclient import TestClient

from server import config
from server.core import engine, lines, puzzle_threats as threats
from server.insights import __main__ as insights_cli
from server.web.app import create_app
from test_insights_sessions import synthetic_game

START = chess.STARTING_FEN
IN_CHECK = "4k3/8/8/8/8/8/4r3/4K3 w - - 0 7"
GAME_OVER = "4k3/8/8/8/8/8/8/4K3 w - - 0 7"
MATE = "8/8/8/8/3q4/5k2/7P/7K w - - 0 7"
QUIET_PV = ["a7a6", "b1c3", "b7b5", "g1f3"]


def null_fen(fen):
    board = chess.Board(fen)
    board.push(chess.Move.null())
    return board.fen()


@pytest.fixture
def fake_engine(monkeypatch):
    results = {}
    calls = []

    def analyse(fen, *, depth, multipv, persist=False):
        calls.append((fen, depth, multipv, persist))
        assert depth == config.PREPARE_DEPTH
        assert persist is True
        return engine.AnalysisResult(fen=fen, depth=depth, lines=results[fen, multipv])

    monkeypatch.setattr(config, "PREPARE_DEPTH", 12)
    monkeypatch.setattr(engine, "analyse", analyse)
    return results, calls


def test_decided_position_skips_the_null_search(fake_engine):
    results, calls = fake_engine
    results[START, 1] = [engine.EngineLine(cp=600, mate=None, pv_uci=["e2e4"])]

    assert threats.verdict(START) == {"expected": None, "reason": "decided", "real_cp": 600}
    assert calls == [(START, config.PREPARE_DEPTH, 1, True)]


def test_quiet_position_keeps_the_top_three_plies_and_uses_prepare_search_settings(fake_engine):
    results, calls = fake_engine
    passed = null_fen(START)
    results[START, 1] = [engine.EngineLine(cp=0, mate=None, pv_uci=["e2e4"])]
    results[passed, 3] = [engine.EngineLine(cp=60, mate=None, pv_uci=QUIET_PV)]

    assert threats.verdict(START) == {
        "expected": "none", "real_cp": 0, "gain": 60, "null_fen": passed,
        "lines": [], "squares": [], "pv": QUIET_PV[:3],
    }
    assert calls == [(START, config.PREPARE_DEPTH, 1, True), (passed, config.PREPARE_DEPTH, 3, True)]


def test_ambiguous_position_is_skipped(fake_engine):
    results, _ = fake_engine
    passed = null_fen(START)
    results[START, 1] = [engine.EngineLine(cp=0, mate=None, pv_uci=["e2e4"])]
    results[passed, 3] = [engine.EngineLine(cp=150, mate=None, pv_uci=QUIET_PV)]

    assert threats.verdict(START) == {
        "expected": None, "reason": "ambiguous", "real_cp": 0, "gain": 150, "null_fen": passed,
    }


def test_a_null_result_without_moves_is_skipped(fake_engine):
    results, _ = fake_engine
    results[START, 1] = [engine.EngineLine(cp=40, mate=None, pv_uci=["e2e4"])]
    results[null_fen(START), 3] = [engine.EngineLine(cp=300, mate=None, pv_uci=[])]

    assert threats.verdict(START) == {"expected": None, "reason": "no_line", "real_cp": 40}


def test_a_free_knight_marks_its_original_square_and_the_first_move_target(fake_engine):
    results, _ = fake_engine
    fen = "r3k3/8/8/8/8/2N5/8/4K3 w - - 0 7"
    passed = null_fen(fen)
    pv = ["a8a3", "c3a2", "a3a2", "e1f1"]
    results[fen, 1] = [engine.EngineLine(cp=-30, mate=None, pv_uci=["e1f1"])]
    results[passed, 3] = [engine.EngineLine(cp=230, mate=None, pv_uci=pv)]

    assert threats.verdict(fen) == {
        "expected": "threat", "real_cp": -30, "gain": 200, "null_fen": passed, "squares": ["a3", "c3"],
        "lines": [{"pv": pv[:3], "mate": None, "gain": 200, "won": 3, "squares": ["a3", "c3"]}],
    }


def test_a_null_mate_in_two_marks_the_king_even_with_a_quiet_top_line(fake_engine):
    results, _ = fake_engine
    pv = ["d4d2", "h2h3", "d2g2"]
    results[MATE, 1] = [engine.EngineLine(cp=0, mate=None, pv_uci=["h2h3"])]
    results[null_fen(MATE), 3] = [
        engine.EngineLine(cp=60, mate=None, pv_uci=["d4b2"]),
        engine.EngineLine(cp=None, mate=2, pv_uci=pv),
    ]

    found = threats.verdict(MATE)
    assert found["expected"] == "threat"
    assert found["squares"] == ["d2", "h1"]
    assert found["lines"] == [{"pv": pv, "mate": 2, "gain": None, "won": None, "squares": ["d2", "h1"]}]


def test_a_gain_of_one_pawn_is_unclear(fake_engine):
    results, _ = fake_engine
    fen = "r3k3/8/8/8/8/8/P7/4K3 w - - 0 7"
    results[fen, 1] = [engine.EngineLine(cp=0, mate=None, pv_uci=["e1f1"])]
    results[null_fen(fen), 3] = [engine.EngineLine(cp=250, mate=None, pv_uci=["a8a2"])]

    assert threats.verdict(fen)["reason"] == "unclear"


def test_a_mate_in_five_without_a_material_win_is_unclear(fake_engine):
    results, _ = fake_engine
    fen = "6k1/4q3/8/8/8/8/8/K7 w - - 0 7"
    results[fen, 1] = [engine.EngineLine(cp=0, mate=None, pv_uci=["a1a2"])]
    results[null_fen(fen), 3] = [engine.EngineLine(cp=None, mate=5, pv_uci=["e7b4", "a1a2", "g8f7"])]

    assert threats.verdict(fen)["reason"] == "unclear"


def test_a_pending_recapture_is_settled_with_a_persistent_prepare_search(fake_engine):
    results, calls = fake_engine
    fen = "r3k3/8/8/8/8/2N5/1P6/4K3 w - - 0 7"
    passed = null_fen(fen)
    pv = ["a8a3", "e1f1", "a3c3"]
    leaf = chess.Board(passed)
    for uci in pv:
        leaf.push_uci(uci)
    results[fen, 1] = [engine.EngineLine(cp=0, mate=None, pv_uci=["e1f1"])]
    results[passed, 3] = [engine.EngineLine(cp=250, mate=None, pv_uci=pv)]
    results[leaf.fen(), 1] = [engine.EngineLine(cp=200, mate=None, pv_uci=["b2c3"])]

    assert threats.verdict(fen)["reason"] == "unclear"
    assert calls[-1] == (leaf.fen(), config.PREPARE_DEPTH, 1, True)


@pytest.mark.parametrize("fen", [IN_CHECK, GAME_OVER])
def test_check_and_game_over_skip_all_searches(fen, fake_engine):
    _, calls = fake_engine
    assert threats.verdict(fen) == {"expected": None, "reason": "in_check"}
    assert calls == []


def test_threats_route_preserves_search_and_response(monkeypatch):
    calls = []

    def engine_line(fen, *, depth, multipv):
        calls.append((fen, depth, multipv))
        return {"side_to_move": "black", "lines": [
            {"line_uci": ["a7a6", "b1c3"], "line_san": ["a6", "Nc3"], "win_percent": 55.0, "eval": "+0.60"},
            {"line_uci": []},
            {"line_uci": ["g8f6"], "line_san": ["Nf6"], "win_percent": 50.0, "eval": "+0.00"},
            {"line_uci": ["d7d5"], "win_percent": 48.5, "eval": "-0.15"},
        ]}

    monkeypatch.setattr(lines, "engine_line", engine_line)
    client = TestClient(create_app())
    for fen in (IN_CHECK, GAME_OVER):
        response = client.post("/api/threats", json={"fen": fen})
        assert response.status_code == 200
        assert response.json() == {"moves": []}
    assert calls == []

    for path, expected_fen in (
        ("/api/best-moves", START),
        ("/api/threats", "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR b KQkq - 1 1"),
    ):
        calls.clear()
        response = client.post(path, json={"fen": "bad"})
        assert response.status_code == 400
        assert response.json() == {"error": "Invalid FEN: expected 8 rows in position part of fen: 'bad'"}
        assert calls == []

        response = client.post(path, json={"fen": START, "depth": 12, "multipv": 4})
        assert response.status_code == 200
        assert calls == [(expected_fen, 12, 4)]
        assert response.text == (
            '{"side_to_move":"black","depth":12,"moves":['
            '{"uci":"a7a6","san":"a6","win_percent":55.0,"eval":"+0.60"},'
            '{"uci":"g8f6","san":"Nf6","win_percent":50.0,"eval":"+0.00"},'
            '{"uci":"d7d5","san":null,"win_percent":48.5,"eval":"-0.15"}]}'
        )


@pytest.fixture
def game():
    return synthetic_game(1, "white", [
        "e4", "e5", "Nf3", "Nc6", "Bc4", "Bc5", "c3", "Nf6", "d3", "d6", "O-O", "O-O",
        "h3", "a6", "b3", "b6", "Na3", "Bxa3", "h4", "h6", "b4", "Kh8", "g3", "Kg8", "Bb2", "Bb7",
    ])


def test_judge_game_prefers_a_later_missed_threat_and_keeps_the_first_two_quiet_picks(game, monkeypatch):
    when = datetime(2026, 12, 4, 3, 21, 7, tzinfo=timezone.utc)
    monkeypatch.setattr(threats, "_now", lambda: when)
    found = {
        "expected": "threat", "squares": ["a3", "e4"],
        "lines": [
            {"pv": ["c5a3"], "mate": None, "gain": 412, "won": 3, "squares": ["a3"]},
            {"pv": ["f6e4"], "mate": None, "gain": 200, "won": 2, "squares": ["e4"]},
        ],
    }
    quiet = {"expected": "none", "gain": 35, "pv": ["h7h6"]}
    answers = {
        game.session.timeline[ply - 1]["fen"]: answer
        for ply, answer in [(13, found), (15, found), (17, found), (19, quiet), (21, quiet), (23, quiet),
                            (25, {"expected": None})]
    }
    calls = []

    def verdict(fen):
        calls.append(fen)
        return answers[fen]

    monkeypatch.setattr(threats, "verdict", verdict)
    line = threats.judge_game(game)
    assert sorted(calls) == sorted(answers)
    assert line["game_id"] == game.game_id
    assert line["side"] == "white"
    assert line["judged_at"] == when.isoformat()
    assert line["depth"] == config.PREPARE_DEPTH
    assert line["candidates"] == 7
    threat = {"expected": "threat", "pv": ["c5a3"], "mate": None, "gain": 412, "won": 3,
              "squares": ["a3", "e4"], "others": ["f6e4"], "other_lines": [["f6e4"]]}
    assert line["picks"] == [
        {**threat, "ply": 13, "missed": False},
        {**threat, "ply": 17, "missed": True},
        {**quiet, "ply": 19, "missed": False},
        {**quiet, "ply": 21, "missed": False},
    ]


def test_judge_game_keeps_two_threats_and_two_quiet_picks_per_game_phase(monkeypatch):
    played = synthetic_game(2, "white", ["Nf3", "Nf6", "Ng1", "Ng8"] * 12)
    for review in played.session.all_moves:
        if review.move_number >= 19:
            review.fen_before = f"4k3/p7/8/8/8/8/P7/4K3 w - - 0 {review.move_number}"
            played.session.timeline[review.ply - 1]["fen"] = review.fen_before

    def verdict(fen):
        if (chess.Board(fen).fullmove_number - 7) % 6 < 3:
            return {"expected": "threat", "lines": [{"pv": ["a7a6"]}], "squares": ["a6"]}
        return {"expected": "none"}

    monkeypatch.setattr(threats, "verdict", verdict)
    monkeypatch.setattr(threats, "missed_in_game", lambda board, pick, moves: board.fullmove_number in (9, 15, 21))
    record = threats.judge_game(played)
    assert record["candidates"] == 18
    assert [(p["ply"], p["expected"], p["missed"]) for p in record["picks"]] == [
        (13, "threat", False), (17, "threat", True), (19, "none", False), (21, "none", False),
        (25, "threat", False), (29, "threat", True), (31, "none", False), (33, "none", False),
        (37, "threat", False), (41, "threat", True), (43, "none", False), (45, "none", False),
    ]


def test_prepare_leaves_an_old_verdict_intact_and_judges_only_the_new_game(game, monkeypatch):
    old = {"game_id": game.game_id, "side": "white", "picks": [{"ply": 13, "expected": "none"}]}
    threats.append_verdicts(old)
    path = Path(threats.verdicts_path())
    before = path.read_bytes()
    new = synthetic_game(2, "white", ["Nf3", "Nf6", "Ng1", "Ng8"] * 4)
    monkeypatch.setattr(threats.dataset, "load_games", lambda: ([game, new], {}))
    monkeypatch.setattr(insights_cli.power, "on_battery", lambda: False)
    monkeypatch.setattr(threats, "verdict", lambda fen: {"expected": "none"})
    assert insights_cli.prepare(SimpleNamespace(mode="threats", max=None, dry_run=False)) == 0
    assert path.read_bytes().startswith(before)
    assert len(path.read_bytes().splitlines()) == 2
    records = threats.read_verdicts()
    assert records[game.game_id, "white"] == old
    assert [p["ply"] for p in records[new.game_id, "white"]["picks"]] == [13, 15]


def test_judge_game_stores_other_lines_in_others_order(game, monkeypatch):
    fen = game.session.timeline[12]["fen"]
    found = {"expected": threats.THREAT, "squares": ["a3", "e4", "f2"], "lines": [
        {"pv": ["c5a3"], "mate": None, "gain": 412, "won": 3, "squares": ["a3"]},
        {"pv": ["f6e4", "d3e4", "c8g4", "h2h3"], "mate": None, "gain": 220, "won": 2, "squares": ["e4"]},
        {"pv": ["c5f2", "f1f2", "f6e4"], "mate": None, "gain": 200, "won": 2, "squares": ["e4", "f2"]},
    ]}
    monkeypatch.setattr(threats, "verdict", lambda position: found if position == fen else {"expected": None})
    pick, = threats.judge_game(game)["picks"]
    assert pick["others"] == ["f6e4", "c5f2"]
    assert pick["other_lines"] == [["f6e4", "d3e4", "c8g4"], ["c5f2", "f1f2", "f6e4"]]


@pytest.mark.parametrize(("squares", "others", "missed"), [
    (["a2"], [], True),
    (["b8"], ["a8a2"], True),
    (["b8"], [], False),
])
def test_missed_requires_a_threat_move_or_a_capture_on_a_threat_square(squares, others, missed):
    board = chess.Board("r3k3/8/8/8/8/8/N7/4K3 w - - 0 7")
    pick = {"pv": ["a8b8"], "squares": squares, "others": others}

    assert threats.missed_in_game(board, pick, ["e1f1", "a8a2", "f1g1", "a2a3"]) is missed


def test_a_threat_hit_without_two_points_of_material_loss_is_not_missed():
    board = chess.Board("r3k3/8/8/8/8/8/P7/4K3 w - - 0 7")
    pick = {"pv": ["a8a2"], "squares": ["a2"]}

    assert threats.missed_in_game(board, pick, ["e1f1", "a8a2"]) is False


def test_a_threat_move_that_mates_is_missed_without_material_loss():
    board = chess.Board("8/8/8/8/8/5k2/3q3P/7K w - - 0 7")
    pick = {"pv": ["d2g2"], "squares": ["g2", "h1"]}

    assert threats.missed_in_game(board, pick, ["h2h3", "d2g2"]) is True


def test_judge_game_returns_a_line_even_when_all_verdicts_are_skipped(game, monkeypatch):
    monkeypatch.setattr(threats, "verdict", lambda fen: {"expected": None, "reason": "decided"})

    line = threats.judge_game(game)
    assert (line["game_id"], line["side"], line["picks"]) == (game.game_id, "white", [])
    assert line["candidates"] == 7


def test_only_positions_after_the_opening_with_a_matching_fen_and_no_check_are_searched(fake_engine):
    game = synthetic_game(2, "white", [
        "e4", "d5", "exd5", "Qxd5", "Nf3", "Qd8", "Be2", "Nf6", "d3", "e6", "h3", "Bb4+",
        "c3", "Be7", "O-O", "O-O", "a3",
    ])
    timeline = game.session.timeline
    assert chess.Board(timeline[12]["fen"]).is_check()
    timeline[16].pop("fen")
    fen = timeline[14]["fen"]
    results, calls = fake_engine
    results[fen, 1] = [engine.EngineLine(cp=0, mate=None, pv_uci=["e1g1"])]
    results[null_fen(fen), 3] = [engine.EngineLine(cp=30, mate=None, pv_uci=["e8g8"])]

    assert threats.candidates(game) == [{"ply": 15, "fen": fen, "move_number": 8}]
    assert [pick["ply"] for pick in threats.judge_game(game)["picks"]] == [15]
    assert calls == [(fen, config.PREPARE_DEPTH, 1, True), (null_fen(fen), config.PREPARE_DEPTH, 3, True)]


def test_verdicts_round_trip_skip_torn_lines_and_keep_the_last_record_per_side(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    path = tmp_path / "puzzles" / "threat-verdicts.jsonl"
    assert Path(threats.verdicts_path()) == path
    assert threats.read_verdicts() == {}
    white = {"game_id": "g1", "side": "white", "judged_at": "2026-12-05T03:00:00+00:00", "picks": []}
    black = {**white, "side": "black"}
    threats.append_verdicts(white)
    threats.append_verdicts(black)
    assert threats.read_verdicts() == {("g1", "white"): white, ("g1", "black"): black}

    with path.open("ab") as file:
        file.write(b'[]\n{"game_id": []}\n{"game_id": "\xff')
    assert threats.read_verdicts() == {("g1", "white"): white, ("g1", "black"): black}

    updated = {**white, "judged_at": "2026-12-04T03:00:00+00:00", "picks": [{"ply": 15, "expected": "none"}]}
    threats.append_verdicts(updated)
    assert threats.read_verdicts() == {("g1", "white"): updated, ("g1", "black"): black}


def test_pending_games_skip_judged_sides_and_put_newest_first():
    older = synthetic_game(1, "white", [])
    other_side = synthetic_game(2, "black", [])
    judged = synthetic_game(2, "white", [])
    newest = synthetic_game(3, "white", [])
    verdicts = {(judged.game_id, "white"): {"game_id": judged.game_id, "side": "white", "picks": []}}

    assert threats.pending_games([older, other_side, newest, judged], verdicts) == [newest, other_side, older]
