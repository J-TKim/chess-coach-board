import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from server import config
from server.core import engine, puzzle_safety as ps
from test_safety_flow import FORK, KNIGHT, MISSED, QUEEN, _mistake, italian_game, scholar_game


@pytest.fixture
def held_game():
    game = italian_game()
    # After the quiet Kh8, h4 makes hxg5 recapturable. The cached line ends before that recapture.
    game.session.timeline[17]["best_uci"] = "g8h8"
    game.session.all_moves[-1].comment = "Played line: Kh8 h4 hxg5."
    return game


def test_stored_capture_restores_the_knight_loss_and_its_safe_partner(held_game):
    assert ps.safety_pool([held_game], {}) == ([], {"engine": 1})

    cards, held = ps.safety_pool([held_game], {(held_game.game_id, "white", 17): ["h6g5"]})
    assert held == {}
    unsafe, = [card for card in cards if card["expected"] == "unsafe"]
    safe, = [card for card in cards if card["expected"] == "safe"]
    assert unsafe["ply"] == 17 and safe["pair"] == unsafe["id"]
    assert unsafe["line"] == ["h6g5"] and unsafe["squares"] == ["f3", "g5"]
    assert "you lose a knight" in unsafe["explain"]
    assert unsafe["origin"] == "created" and "your move created it" in unsafe["tags"]


@pytest.mark.parametrize("reply", [
    ["g8h8", "a2a3", "h8g8", "a3a4", "g8h8", "b2b3", "h6g5"],  # The knight falls on ply seven.
    ["h6g5", "a2a3", "f6g4", "h3g4", "g8h8"],  # Black gives a knight back after ply three.
    [],
])
def test_stored_reply_without_a_short_lasting_loss_is_dropped(held_game, reply):
    replies = {(held_game.game_id, "white", 17): reply}
    assert ps.safety_pool([held_game], replies) == ([], {"dropped": 1})
    assert ps.prepare_targets([held_game], replies) == []


@pytest.mark.parametrize(("review", "stored", "expected"), [
    ("Kh7 h4 Nc2+ Ke2 Nxa1", "b4c2 e1e2 c2a1", "Nc2+ Ke2 Nxa1"),
    ("Kh7 h4 Nc2+ Ke2 Nxa1", "g8f7 h3h4 b4c2 e1e2 c2a1", "Kh7 h4 Nc2+ Ke2 Nxa1"),
    ("Kh7", "g8f7 h3h4 b4c2 e1e2 c2a1", "Kf7 h4 Nc2+ Ke2 Nxa1"),
    ("Kh7", "g8f7 h3h4", None),
    ("Nc2+ Ke2 Nxa1", "b4c2 e1d2 c2a1", "Nc2+ Ke2 Nxa1"),
], ids=["stored-three", "review-five", "stored-five", "dropped", "review-three"])
def test_short_proofs_first_then_review_before_stored(review, stored, expected):
    game = _mistake(FORK, "h3", "Kd2", review)
    cards, held = ps.safety_pool([game], {(game.game_id, "white", 1): stored.split()})
    if expected:
        card, = cards
        assert not held and card["line_san"] == expected.split()
    else:
        assert not cards and held == {"dropped": 1}


@pytest.mark.parametrize(("fen", "played", "best", "line", "tag", "reason", "target"), [
    (FORK.replace("R3K3", "RR2K3"), "h3", "Kd2", "Nc2+ Ke2 Nxa1", "allowed_fork", "engine", True),
    (KNIGHT.replace("/8/2N5", "/4P3/2N5"), "Nd5", "h3", "h6 h3 a6 h4 cxd5", "delayed_material", "engine", True),
    (KNIGHT, "Nd5", "Ne4", "h6 h3 a6 h4 b6 h5 cxd5", "delayed_material", "long", True),
    (MISSED, "Nd5", "Nxe4", "h6 h3 a6 h4 b6 h5 cxd5", "missed_tactic", "long", True),
    (MISSED, "Nd5", "Nxe4", "h6 h3 a6", "missed_tactic", "engine", False),
    (QUEEN, "a3", "Be3", "h6 h3 a6", "positional", "engine", False),
    ("6k1/5ppp/8/2p5/3p4/8/P2B1PPP/6K1 w - - 0 25", "h3", "Kf1", "Kf8 h4 Ke7", "endgame_technique", "engine", False),
])
def test_prepare_targets_only_likely_losses_and_long_lines(fen, played, best, line, tag, reason, target):
    game = _mistake(fen, played, best, line)
    assert ps.dataset.session_tags(game.session)[1].primary == tag
    assert ps.game_cards(game) == ([], [], {reason: 1})
    request = {"game_id": game.game_id, "side": "white", "ply": 1, "after_fen": game.session.timeline[1]["fen"]}
    assert ps.prepare_targets([game], {}) == ([request] if target else [])
    assert ps.prepare_targets([game], {(game.game_id, "white", 1): []}) == []


def test_prepare_targets_lists_both_hold_reasons_newest_first_and_skips_stored_replies(held_game):
    newer = scholar_game()
    newer.session.timeline[6]["best_uci"] = "a2a3"
    newer.session.all_moves[-1].comment = "Played line: a3 a6 a4 a5 b3 b6 Qxf7#."
    assert ps.game_cards(newer, {})[2] == {"long": 1}
    ready = replace(italian_game(), game_id="g3")
    games = [held_game, ready, newer]
    older_target = {"game_id": held_game.game_id, "side": "white", "ply": 17,
                    "after_fen": held_game.session.timeline[17]["fen"]}
    newer_target = {"game_id": newer.game_id, "side": "black", "ply": 6, "after_fen": newer.session.timeline[6]["fen"]}

    assert ps.prepare_targets(games, {}) == [newer_target, older_target]
    assert ps.prepare_targets(games, {(newer.game_id, "black", 6): []}) == [older_target]
    unsafe, _, held = ps.game_cards(newer, {(newer.game_id, "black", 6): ["h5f7"]})
    assert held == {} and unsafe[0]["line_san"] == ["Qxf7#"]
    unsafe, _, held = ps.game_cards(ready, {(ready.game_id, "white", 17): []})
    assert held == {} and unsafe[0]["line"] == ["h6g5"]


def test_engine_reply_returns_the_full_line_from_the_position_after_the_move(held_game, monkeypatch):
    target, = ps.prepare_targets([held_game], {})
    after = held_game.session.timeline[17]["fen"]
    reply = ["g8h8", "a2a3", "h8g8", "a3a4", "h6g5"]
    monkeypatch.setattr(config, "PREPARE_DEPTH", 12)
    analyse = Mock(return_value=engine.AnalysisResult(after, 12, [engine.EngineLine(300, None, reply)]))
    monkeypatch.setattr(engine, "analyse", analyse)

    assert ps.engine_reply(target) == reply
    analyse.assert_called_once_with(after, depth=12, multipv=1, persist=True)


def test_replies_round_trip_across_a_torn_line_and_the_latest_record_wins(held_game, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    path = tmp_path / "puzzles" / "safety-replies.jsonl"
    target, = ps.prepare_targets([held_game], {})
    assert Path(ps.replies_path()) == path
    assert ps.read_replies() == {}
    ps.append_reply(target, ["g8h8"], 3.2)
    assert json.loads(path.read_bytes()) == {
        "game_id": held_game.game_id, "side": "white", "ply": 17,
        "depth": config.PREPARE_DEPTH, "reply": ["g8h8"], "seconds": 3.2,
    }
    ps.append_reply({**target, "ply": 15}, [], 1.0)
    with path.open("ab") as fh:
        fh.write(b'[]\n{"game_id":"g1","side":"white","ply":17,"reply":[null]}\n\xff\n{"game_id":"g1"')
    assert ps.read_replies() == {("g1", "white", 17): ["g8h8"], ("g1", "white", 15): []}

    ps.append_reply(target, ["h6g5"], 2.4)
    assert ps.read_replies() == {("g1", "white", 17): ["h6g5"], ("g1", "white", 15): []}


def test_pool_rebuilds_after_each_append_without_searching(held_game, tmp_path, monkeypatch):
    held_game.session.result = "0-1"
    deciding = {ps.card_id(held_game, 17): "2026-11-02"}
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(ps.dataset, "load_games", lambda: ([held_game], {}))
    monkeypatch.setattr(ps.dataset, "history_key", lambda: ("synthetic",))
    monkeypatch.setattr(ps, "_POOL", {})
    monkeypatch.setattr(engine, "analyse", Mock(side_effect=AssertionError("Safety searched while building the pool")))
    target, = ps.prepare_targets([held_game], {})

    assert ps.pool() == {"cards": [], "held": {"engine": 1}, "deciding": deciding}
    ps.append_reply(target, ["h6g5"], 2.4)
    filled = ps.pool()
    assert filled["deciding"] == deciding
    assert filled["held"] == {} and {c["expected"] for c in filled["cards"]} == {"safe", "unsafe"}
    assert ps.pool() is filled
    ps.append_reply(target, [], 1.0)
    assert ps.pool() == {"cards": [], "held": {"dropped": 1}, "deciding": deciding}
