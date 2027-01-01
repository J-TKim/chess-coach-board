"""Move notes (#21): why the player played a move, kept per move in <DATA_DIR>/notes.jsonl (append-only,
the latest version per key wins), "Check my reasoning" (Coach checks the note against the line facts
with no tools; the feedback is saved only when every move, square and tag in it is grounded), and the
read-only MCP `get_move_notes`. The coach's own notes on a move lie next to them in coach-notes.jsonl:
steps with a line, marks and a text, checked before they are saved, written only by a script or the MCP
`save_coach_note`. No Stockfish (the engine is a fake), no network, no real `claude`."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time

import chess
import pytest
from fastapi.testclient import TestClient

from server import claude_bridge as cb
from server import config
from server import mcp_server
from server.core import analysis_cache
from server.core import engine
from server.core import evaluation
from server.core import history
from server.core import lines
from server.core import note_store
from server.core import session as session_mod
from server.core import supabase
from server.core.puzzle_mistakes import practice_key
from server.core.session import MoveReview, ReviewSession
from server.web import app as app_module

# Game 2, before 12.Kf1: the player (White) castled by hand with Kf1 and Black's ...Qb6 hit f2.
GAME2 = "rn2kb1Q/p7/2p1bpp1/qp1p4/4n3/1B6/PPPP1PPP/RNB1K2R w KQq - 1 12"
PLIES = ["e1f1", "a5b6", "d2d4"]  # 12.Kf1 Qb6 13.d4
CATALOG = {
    "principles": [
        {"id": ident, "name": name, "rule": rule, "sources": [], "studied_on": "2026-11-30", "detector": detector, "status": "auto"}
        for ident, name, rule, detector in (
            ("safe-move", "Safe move", "Check that no piece of yours can be taken for free", "safe_move"),
            ("threat-response", "Answer threats", "Capture, block, move away, defend or counterattack", "threat_piece"),
            ("mate-threat", "Stop mate threats", "If the opponent could mate next move, stop that first", "mate_threat"),
        )
    ]
}
NOTE = "I played Kf1 to keep the f2 pawn defended."
GROUNDED = "**Kf1** keeps f2 guarded for now, but after Qb6 the threat Qxf2# comes at once; Nc3 kept everything.\nCovered: safe-move | Skipped: mate-threat"


def _after(fen: str, *ucis: str) -> str:
    board = chess.Board(fen)
    for uci in ucis:
        board.push_uci(uci)
    return board.fen()


ENGINE = {
    GAME2: (170, ["b1c3", "a5b6", "e1g1"]),
    _after(GAME2, "e1f1"): (-70, ["a5b6", "d2d4"]),
    _after(GAME2, "e1g1"): (-160, ["a5b6", "b1c3"]),
    _after(GAME2, "e1f1", "a5b6"): (60, ["d2d4", "e4d6"]),
    _after(GAME2, "e1f1", "a5b6", "d2d4"): (-60, ["e4d6"]),
}


def _session() -> ReviewSession:
    board = chess.Board(GAME2)
    timeline, reviews = [], []
    for k, uci in enumerate(PLIES):
        move = chess.Move.from_uci(uci)
        mine = board.turn == chess.WHITE
        timeline.append({
            "node": k, "fen": board.fen(), "color": "white" if mine else "black", "move_number": board.fullmove_number,
            "ply": k + 1, "move_san": board.san(move), "move_uci": uci, "best_uci": ENGINE[board.fen()][1][0],
            "is_my_move": mine, "classification": None, "mistake_index": 0 if k == 0 else None,
            "win_white": 60.0, "mate_white": None,
        })
        if mine:
            flagged = k == 0
            after = _after(board.fen(), uci)
            reviews.append(MoveReview(
                ply=k + 1, move_number=board.fullmove_number, color="white", move_san=board.san(move), move_uci=uci,
                fen_before=board.fen(), fen_after=after, eval_before=170.0, eval_after=70.0 if flagged else 60.0,
                win_before=84.6, win_after=66.1 if flagged else 83.0, win_swing=18.5 if flagged else 1.6,
                classification="mistake" if flagged else "good", best_move_san="Nc3" if flagged else "d4",
                best_line_uci=ENGINE[board.fen()][1], accuracy=40.0 if flagged else 95.0,
                comment="Win chance 84.6% → 66.1%. Better was Nc3. Played line: Qb6 d4." if flagged else "",
            ))
        board.push(move)
    timeline.append({"node": len(PLIES), "fen": board.fen(), "color": "black", "move_number": board.fullmove_number, "win_white": 60.0, "mate_white": None})
    return ReviewSession(
        pgn="", player="white", headers={"White": "alice", "Black": "bob", "TimeControl": "600"},
        all_moves=reviews, mistakes=reviews[:1], thresholds=[5.0, 10.0, 15.0], timeline=timeline,
    )


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "HISTORY_ENABLED", False)
    session_mod.set_session(_session())
    yield
    session_mod.clear_session()


@pytest.fixture
def engine_calls(monkeypatch):
    calls = []

    def analyse(fen, *, depth=config.DEFAULT_DEPTH, multipv=1, persist=False):
        calls.append(fen)
        cp, pv = ENGINE.get(fen, (0, []))
        return engine.AnalysisResult(fen=fen, depth=depth, lines=[engine.EngineLine(cp=cp, mate=None, pv_uci=pv)])

    monkeypatch.setattr(engine, "analyse", analyse)
    return calls


@pytest.fixture
def claude(monkeypatch):
    """A fake `claude -p`: answers from `box["answers"]` in order and records each argv."""
    box = {"answers": [], "cmds": []}

    def run(cmd, **kwargs):
        box["cmds"].append(cmd)
        answer = box["answers"][len(box["cmds"]) - 1]
        out = json.dumps({"result": answer, "session_id": f"s{len(box['cmds'])}"})
        return subprocess.CompletedProcess(cmd, 0, out, "")

    monkeypatch.setattr(cb, "_byo_backend", lambda: None)
    monkeypatch.setattr(cb.shutil, "which", lambda name: "/usr/bin/claude")
    monkeypatch.setattr(cb.subprocess, "run", run)
    return box


@pytest.fixture
def catalog(tmp_path):
    (tmp_path / "principles.json").write_text(json.dumps(CATALOG), encoding="utf-8")


def _client() -> TestClient:
    return TestClient(app_module.create_app())


def _lines_on_disk(name: str = "notes.jsonl") -> list[dict]:
    with open(os.path.join(config.DATA_DIR, name), encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


# --- the note store ------------------------------------------------------------------------------


def test_the_latest_version_wins_and_keys_match_the_practice_key():
    sess = session_mod.get_session()
    note_store.record(sess, 1, "first thought")
    note_store.record(sess, 1, NOTE)
    (note,) = note_store.get(sess)
    assert note["note"] == NOTE
    assert note["key"] == practice_key(history._game_id(sess), "white", 1)
    assert (note["move_san"], note["fen_before"], note["ply"], note["side"]) == ("Kf1", GAME2, 1, "white")
    assert len(_lines_on_disk()) == 2


def test_saving_the_same_text_again_writes_nothing_and_an_empty_note_clears_it():
    sess = session_mod.get_session()
    note_store.record(sess, 1, NOTE)
    note_store.record(sess, 1, NOTE)
    assert len(_lines_on_disk()) == 1
    note_store.record(sess, 1, "")
    assert note_store.get(sess) == [] and note_store.load() == []


def test_notes_belong_to_one_game_and_side():
    sess = session_mod.get_session()
    note_store.record(sess, 1, NOTE)
    other_side = sess.model_copy(update={"player": "black"})
    assert note_store.get(other_side) == []


# --- the routes ----------------------------------------------------------------------------------


def test_a_note_saves_and_comes_back_after_a_restart():
    client = _client()
    saved = client.post("/api/note", json={"ply": 1, "note": f"  {NOTE}  "}).json()["note"]
    assert saved["note"] == NOTE and saved["move_san"] == "Kf1"
    # A new app reads the same file: nothing lives only in memory.
    notes = TestClient(app_module.create_app()).get("/api/notes").json()["notes"]
    assert [(n["ply"], n["note"]) for n in notes] == [(1, NOTE)]


def test_a_note_goes_to_the_game_of_its_page_when_another_one_was_opened_since():
    first = _opening_game("white").model_copy(update={"pgn": "1. e4 a6 2. e5 d5 *"})
    other_side, second = first.model_copy(update={"player": "black"}), _session()
    for sess in (first, other_side, second):
        analysis_cache.store(sess)
    client = _client()
    page = {"ply": 1, "pgn": first.pgn, "player": "white"}
    # The phone has opened the second game, then the first one from the other side; then the board is started again.
    for number, opened in enumerate((second, other_side, None)):
        session_mod.set_session(opened) if opened else session_mod.clear_session()
        assert client.post("/api/note", json={**page, "note": f"{NOTE} {number}"}).status_code == 200
        assert note_store.get(second) == note_store.get(other_side) == []
        assert [note["note"] for note in note_store.get(first)] == [f"{NOTE} {number}"]


def test_a_note_for_a_game_without_a_saved_review_goes_nowhere():
    answer = _client().post("/api/note", json={"ply": 1, "pgn": "1. d4 d5 *", "player": "white", "note": NOTE})
    assert answer.status_code == 400 and answer.json()["error"]
    assert note_store.load() == []


def test_a_page_that_names_no_game_writes_to_the_open_one():
    for page in ({}, {"pgn": None}, {"pgn": ""}):
        assert _client().post("/api/note", json={**page, "ply": 1, "note": f"{NOTE} {page}"}).status_code == 200
        assert [note["note"] for note in note_store.get(session_mod.get_session())] == [f"{NOTE} {page}"]


@pytest.mark.parametrize("ply", [0, 2, 4, 99])
def test_only_the_reviewed_players_own_moves_take_a_note(ply):
    r = _client().post("/api/note", json={"ply": ply, "note": NOTE})
    assert r.status_code == 400


def test_a_very_long_note_is_refused():
    r = _client().post("/api/note", json={"ply": 1, "note": "x" * 2001})
    assert r.status_code == 400 and "2000" in r.json()["error"]


def test_no_game_means_no_notes():
    session_mod.clear_session()
    client = _client()
    assert client.get("/api/notes").json() == {"notes": [], "coach": []}
    assert client.post("/api/note", json={"ply": 1, "note": NOTE}).status_code == 400


# --- Check my reasoning --------------------------------------------------------------------------


def _check(client, ply=1, tried=()):
    return client.post("/api/note/check", json={"ply": ply, "tried": [list(t) for t in tried]})


def test_the_check_grounds_the_prompt_in_the_facts_and_saves_tagged_feedback(claude, catalog, engine_calls):
    claude["answers"] = [GROUNDED]
    client = _client()
    client.post("/api/note", json={"ply": 1, "note": NOTE})
    res = _check(client, tried=[["e1g1", "a5b6"]]).json()
    prompt = claude["cmds"][0][2]
    assert "…Qb6 threatens Qxf2#" in prompt
    assert '<untrusted_data label="note">\n' + NOTE in prompt
    assert "Tried: O-O Qb6" in prompt and "- O-O: " in prompt
    # Numbers from different searches say which depth they come from.
    assert f"at depth {config.DEFAULT_DEPTH}" in prompt
    assert "- f2 (white pawn): defended by king e1; attacked by knight e4." in prompt
    assert "- mate-threat: Stop mate threats" in prompt and "Write in the language the note is written in." in prompt
    note = res["note"]
    assert note["feedback"] == GROUNDED.splitlines()[0]
    assert (note["covered"], note["skipped"]) == (["safe-move"], ["mate-threat"])
    assert note["checked_at"] and "…Qb6 threatens Qxf2#" in note["facts"]
    assert res["session_id"] == "s1" and res["catalog_error"] is None
    # The checked version is the latest on disk and survives a restart.
    assert _lines_on_disk()[-1]["feedback"] == note["feedback"]
    (served,) = TestClient(app_module.create_app()).get("/api/notes").json()["notes"]
    assert served["covered"] == ["safe-move"]


def test_the_check_reads_the_game_of_its_page_too(claude, catalog, engine_calls):
    claude["answers"] = [GROUNDED]
    sess = _session().model_copy(update={"pgn": f'[SetUp "1"]\n[FEN "{GAME2}"]\n\n12. Kf1 Qb6 13. d4 *\n'})
    analysis_cache.store(sess)
    other = _opening_game("white")
    session_mod.set_session(other)
    client, page = _client(), {"ply": 1, "pgn": sess.pgn, "player": "white"}
    assert client.post("/api/note", json={**page, "note": NOTE}).status_code == 200
    assert client.post("/api/note/check", json=page).json()["note"]["covered"] == ["safe-move"]
    assert [note["covered"] for note in note_store.get(sess)] == [["safe-move"]]
    assert note_store.get(other) == []


def test_the_check_asks_for_a_few_phone_sized_lines_in_a_fixed_order(claude, catalog, engine_calls):
    # The user reads the feedback on a phone, and output tokens are most of a check's cost.
    claude["answers"] = [GROUNDED]
    client = _client()
    client.post("/api/note", json={"ply": 1, "note": NOTE})
    _check(client)
    prompt = claude["cmds"][0][2]
    (rule,) = [line for line in prompt.splitlines() if "at most about 6 short lines" in line]
    order = ["what the reason got right", "what it missed", "the move to remember", "one habit line"]
    assert [rule.index(step) for step in order] == sorted(rule.index(step) for step in order)
    assert "with its piece name and purpose" in rule and "on a phone" in rule
    assert "paragraphs" not in prompt
    # The reply still follows the note's language, and the tag line comes after those lines.
    assert "- Write in the language the note is written in." in prompt
    assert prompt.index("at most about 6 short lines") < prompt.index("After those lines, end with one final line")


def test_the_check_runs_claude_without_tools_or_mcp_and_in_safe_mode(claude, catalog, engine_calls):
    claude["answers"] = [GROUNDED]
    client = _client()
    client.post("/api/note", json={"ply": 1, "note": NOTE})
    _check(client)
    cmd = claude["cmds"][0]
    assert cmd[cmd.index("--tools") + 1] == ""
    assert "--strict-mcp-config" in cmd and "--safe-mode" in cmd
    assert "--mcp-config" not in cmd and "--allowedTools" not in cmd


def test_a_stored_mistake_is_checked_with_no_engine_call(claude, catalog, engine_calls):
    claude["answers"] = [GROUNDED]
    client = _client()
    client.post("/api/note", json={"ply": 1, "note": NOTE})
    assert _check(client).status_code == 200
    assert engine_calls == []


@pytest.mark.parametrize("square", ["h5", "H5"])
def test_a_move_or_square_outside_the_facts_gets_one_retry_naming_it(claude, catalog, engine_calls, square):
    claude["answers"] = [f"Bxf7 was the move, hitting {square}.\nCovered: none | Skipped: none", GROUNDED]
    client = _client()
    client.post("/api/note", json={"ply": 1, "note": NOTE})
    note = _check(client).json()["note"]
    assert note["feedback"] == GROUNDED.splitlines()[0]
    retry = claude["cmds"][1][2]
    assert "moves or squares that are not in the facts: Bxf7, h5" in retry


@pytest.mark.parametrize("facts", ["- c4 (white bishop): attacked by none.", "- C4 (white bishop): attacked by none."])
@pytest.mark.parametrize("answer", ["The bishop on c4 is safe.", "The bishop on C4 is safe."])
def test_feedback_may_name_a_square_of_the_facts_in_either_case(answer, facts):
    assert cb._grounding(answer, facts, []) == (answer, [], [], [])


def test_moves_are_still_read_by_their_case():
    # "B" is a bishop and "b" a file, so "BC4" is no move, and the square inside it is not read either.
    misses = cb._grounding("Bc4, bxc4 or BC4.", "", [])[3]
    assert misses == ["moves or squares that are not in the facts: Bc4, bxc4"]


def test_a_second_miss_is_not_saved_but_the_note_stays(claude, catalog, engine_calls):
    claude["answers"] = ["Bxf7 wins.\nCovered: none | Skipped: none", "Still Bxf7.\nCovered: none | Skipped: none"]
    client = _client()
    client.post("/api/note", json={"ply": 1, "note": NOTE})
    r = _check(client)
    assert r.status_code == 503 and "wasn't saved" in r.json()["error"]
    (note,) = client.get("/api/notes").json()["notes"]
    assert note["note"] == NOTE and "feedback" not in note
    assert len(claude["cmds"]) == 2


def test_the_check_speaks_as_coach(claude, catalog, engine_calls):
    claude["answers"] = ["Bxf7 wins.\nCovered: none | Skipped: none"] * 2
    client = _client()
    client.post("/api/note", json={"ply": 1, "note": NOTE})
    r = _check(client)
    assert claude["cmds"][0][2].startswith("You are Coach, the chess coach in Chess Coach Board.")
    assert r.json()["error"].startswith("Coach's feedback didn't pass the check")


def test_an_unknown_catalog_id_or_a_missing_tag_line_is_a_miss(claude, catalog, engine_calls):
    claude["answers"] = ["Kf1 let Qb6 in.\nCovered: made-up | Skipped: none", "Kf1 let Qb6 in."]
    client = _client()
    client.post("/api/note", json={"ply": 1, "note": NOTE})
    assert _check(client).status_code == 503
    assert "tag ids that are not in the checklist: made-up" in claude["cmds"][1][2]


def test_without_a_catalog_the_feedback_carries_no_tags(claude, engine_calls):
    claude["answers"] = ["Kf1 let Qb6 hit f2."]
    client = _client()
    client.post("/api/note", json={"ply": 1, "note": NOTE})
    res = _check(client).json()
    assert (res["note"]["covered"], res["note"]["skipped"]) == ([], [])
    assert "Covered:" not in claude["cmds"][0][2]


def test_a_broken_catalog_is_reported_and_the_check_runs_without_tags(claude, engine_calls, tmp_path):
    (tmp_path / "principles.json").write_text('{"principles": [{"id": "x"}]}', encoding="utf-8")
    claude["answers"] = ["Kf1 let Qb6 hit f2."]
    client = _client()
    client.post("/api/note", json={"ply": 1, "note": NOTE})
    res = _check(client).json()
    assert "missing name" in res["catalog_error"] and res["note"]["feedback"] == "Kf1 let Qb6 hit f2."


def test_the_note_names_at_most_two_extra_moves_for_the_engine(claude, engine_calls):
    claude["answers"] = ["Kf1 let Qb6 hit f2."]
    client = _client()
    client.post("/api/note", json={"ply": 1, "note": "O-O was the plan, not Bc4 or Qh7 or a4; Qxf7 was impossible."})
    _check(client)
    prompt = claude["cmds"][0][2]
    # O-O is already in the facts (the best line); Bc4 and Qh7 take the two engine lines; a4 is left out.
    assert "- Bc4: " in prompt and "- Qh7: " in prompt and "- a4: " not in prompt
    assert "- Qxf7: not a legal move here, after Kf1, after Kf1 Qb6 or after Kf1 with Black's move left out." in prompt
    assert set(engine_calls) == {GAME2, _after(GAME2, "b3c4"), _after(GAME2, "h8h7")}


def _facts_of(monkeypatch, moves: str, reply: str | None, note: str) -> str:
    """The facts for White's note on the last of `moves`, a made-up opening, when the engine's answer to it is `reply`."""
    sess = _opening_game("white", moves)
    after = chess.Board(sess.timeline[-1]["fen"])
    if reply:
        monkeypatch.setitem(ENGINE, after.fen(), (0, [after.parse_san(reply).uci()]))
    return cb._note_facts(sess, len(sess.timeline) - 1, note, [])


def test_a_plan_for_the_next_move_is_judged_after_the_best_reply(engine_calls, monkeypatch):
    # The knight reaches d5 only from c3, so the plan is a move for the position after Black's answer.
    answered = _after(chess.STARTING_FEN, "b1c3", "a7a6")
    monkeypatch.setitem(ENGINE, answered, (40, ["e2e4", "e7e5"]))
    monkeypatch.setitem(ENGINE, _after(answered, "c3d5"), (90, ["e7e6"]))
    facts = _facts_of(monkeypatch, "Nc3", "a6", "Nc3, and then Nd5 was the plan.")
    (verdict,) = [line for line in facts.splitlines() if line.startswith("- Nd5")]
    assert verdict.startswith("- Nd5 (after Nc3 a6): ") and "the engine prefers e4" in verdict
    assert "- The line after Nd5 (after Nc3 a6), with the mover's material after each move: Nd5 (+0) e6 (+0)." in facts
    assert "not a legal move" not in facts


def test_a_plan_after_a_stored_mistake_uses_the_reply_of_the_review(engine_calls):
    # The review knows Qb6 already: only the plan itself takes the engine, before and after it.
    facts = cb._note_facts(session_mod.get_session(), 1, "Then Kg1 and the king is safe.", [])
    assert "- Kg1 (after Kf1 Qb6): " in facts
    answered = _after(GAME2, "e1f1", "a5b6")
    assert set(engine_calls) == {answered, _after(answered, "f1g1")}


@pytest.mark.parametrize("moves, reply, plan", [
    ("Nf3 e6 Ng5", "Qxg5", "Nxf7"),  # the reply takes the piece
    ("d4 e6 Bf4", "Bb4+", "Bxc7"),  # the reply gives check
    ("f3 e5 g4", "Qh4#", "Bg2"),  # the reply ends the game
])
def test_a_plan_the_best_reply_stops_is_possible_but_stopped(engine_calls, monkeypatch, moves, reply, plan):
    _facts_of(monkeypatch, moves, reply, "No plan.")
    without_plan = set(engine_calls)
    facts = _facts_of(monkeypatch, moves, reply, f"I wanted {plan} next.")
    played = moves.split()[-1]
    assert f"- {plan}: a possible next move after {played}, but the best reply {reply} stops it." in facts
    # There is no position to judge it in, so it takes no engine line.
    assert set(engine_calls) == without_plan


def test_a_plan_is_only_called_possible_when_no_reply_is_known(engine_calls, monkeypatch):
    assert "- Nd5: a possible next move after Nc3.\n" in _facts_of(monkeypatch, "Nc3", None, "Then Nd5.") + "\n"


def test_a_check_is_not_passed_over_to_try_a_plan(engine_calls, monkeypatch):
    # With Black's answer to the check left out, the queen could take the king.
    facts = _facts_of(monkeypatch, "e4 f6 Qh5+", "g6", "Qxe8 was the idea.")
    assert "- Qxe8: not a legal move here, after Qh5+ or after Qh5+ g6." in facts


@pytest.mark.parametrize("fen, played, plan", [
    ("7k/8/5K2/8/8/8/8/6Q1 w - - 0 1", "Qg6", "Qh7#"),  # stalemate
    ("6k1/5ppp/8/8/8/8/8/R5K1 w - - 0 1", "Ra8#", "Rb8"),  # mate
])
def test_no_plan_follows_a_move_that_ends_the_game(engine_calls, fen, played, plan):
    board = chess.Board(fen)
    line = [{"san": played, "uci": board.parse_san(played).uci()}]
    assert cb._named_move_facts(session_mod.get_session(), board, line, f"Then {plan}.", (set(), set())) == [
        f"- {plan}: not a legal move here or after {played}."
    ]


def test_a_move_two_pieces_can_make_is_judged_for_both(engine_calls, monkeypatch):
    # Both knights reach d2, so "Nd2" alone is no move for the board, but it is not impossible either.
    facts = _facts_of(monkeypatch, "d4 a6 Nf3 h6 e3", "h5", "Nd2 was the other plan.")
    assert "- Nbd2: " in facts and "- Nfd2: " in facts
    assert "not a legal move" not in facts


def test_a_plan_two_pieces_can_make_is_judged_for_both(engine_calls, monkeypatch):
    facts = _facts_of(monkeypatch, "Nf3 a6 d3", "h6", "Then Nd2+.")
    assert "- Nbd2 (after d3 h6): " in facts and "- Nfd2 (after d3 h6): " in facts


def test_two_readings_of_one_move_take_both_engine_lines(engine_calls, monkeypatch):
    facts = _facts_of(monkeypatch, "d4 a6 Nf3 h6 e3", "h5", "Nd2, or Bd2, or Qd2.")
    assert "- Nbd2: " in facts and "- Nfd2: " in facts and "- Bd2: " not in facts and "- Qd2: " not in facts


def test_the_check_tells_coach_that_a_named_move_can_be_a_plan(claude, engine_calls):
    claude["answers"] = ["Kf1 let Qb6 hit f2."]
    client = _client()
    client.post("/api/note", json={"ply": 1, "note": NOTE})
    _check(client)
    (rule,) = [line for line in claude["cmds"][0][2].splitlines() if "a plan for the player's next move" in line]
    assert rule.startswith("- ") and "never say more than that" in rule


def test_squares_whose_guards_change_get_their_facts_after_the_move_too(engine_calls, monkeypatch):
    # The note plans in squares: the bishop looks at b5 only once the pawn has left e2.
    facts = _facts_of(monkeypatch, "e4", "e5", "The bishop wants b5, and a3 stays quiet.").splitlines()
    before = facts.index("Squares the note names, in the position before the move:")
    after = facts.index("The same squares after e4, where that changes something:")
    assert facts[before + 1] == "- b5 (empty): White pieces that reach it: none; Black pieces that reach it: none."
    assert facts[after + 1:] == ["- b5 (empty): White pieces that reach it: bishop f1; Black pieces that reach it: none."]


def test_a_square_no_pawn_can_go_to_is_not_called_an_illegal_move(engine_calls, monkeypatch):
    facts = _facts_of(monkeypatch, "e4 e5 Nf3", "Nc6", "No piece of mine looks at e6.")
    assert "- e6 (empty): " in facts and "not a legal move" not in facts


def test_squares_the_move_does_not_change_are_named_once(engine_calls, monkeypatch):
    facts = _facts_of(monkeypatch, "e4", "e5", "a3 stays quiet.")
    assert "The same squares after" not in facts


@pytest.mark.parametrize("moves, note, fact", [
    ("e4 e5 Nf3", "I expected Nc6.", "- Nc6 (after Nf3): "),
    # White could play a5 next as well, but the note's a5 is read as Black's answer, as before.
    ("a4", "It stops a5.", "- a5 (after a4): "),
])
def test_a_move_of_the_opponent_keeps_its_own_answer(engine_calls, monkeypatch, moves, note, fact):
    assert fact in _facts_of(monkeypatch, moves, "d5", note)


@pytest.mark.parametrize("text, squares", [
    ("c4 and e6", ["c4", "e6"]),
    ("C4 and E6", ["c4", "e6"]),
    ("E6, then c4, then C4 and e6 again", ["e6", "c4"]),
    ("Bc4, bxc4, BC4 and C44", []),
])
def test_squares_are_read_in_either_case_once_each_in_order(text, squares):
    assert cb._square_tokens(text) == squares


@pytest.mark.parametrize("note", [
    "c4 bishop is blocked by e6.",
    "C4 bishop is blocked by E6.",
    # The same in Korean, where a particle follows the square without a space.
    "C4\uc5d0 \uc788\ub294 \ube44\uc20d\uc774 E6\uc5d0 \ub9c9\ud614\ub2e4.",
])
def test_the_squares_a_note_names_get_their_facts_in_either_case(note):
    board = chess.Board(_after(chess.STARTING_FEN, "e2e4", "e7e6", "f1c4"))
    assert cb._square_facts(board, note) == [
        "- c4 (white bishop): defended by none; attacked by none.",
        "- e6 (black pawn): defended by pawn d7, pawn f7; attacked by bishop c4.",
    ]


def test_only_the_first_eight_squares_of_a_note_get_facts():
    facts = cb._square_facts(chess.Board(), "a1 b1 c1 d1 e1 f1 g1 h1 a2 b2")
    assert [fact[2:4] for fact in facts] == ["a1", "b1", "c1", "d1", "e1", "f1", "g1", "h1"]


def test_a_square_the_facts_hold_already_takes_no_engine_line(engine_calls):
    sess, board = session_mod.get_session(), chess.Board(GAME2)
    line = [{"san": "Kf1", "uci": "e1f1"}]
    note = "a4 was the other plan."
    named = cb._named_move_facts(sess, board, line, note, (set(), set()))
    assert named and engine_calls
    engine_calls.clear()
    assert cb._named_move_facts(sess, board, line, note, (set(), {"a4"})) == []
    assert engine_calls == []


def test_a_note_in_capital_letters_gets_the_same_facts_and_engine_lines(engine_calls):
    sess = session_mod.get_session()
    small = cb._note_facts(sess, 1, "The b3 bishop looks at d5; a4 was the other plan.", [])
    # b3 and d5 are in the facts already; a4 is a pawn move that takes an engine line.
    assert "- a4: " in small and "- b3 (white bishop): " in small and "- d5 (black pawn): " in small
    assert set(engine_calls) == {GAME2, _after(GAME2, "a2a4")}
    engine_calls.clear()
    assert cb._note_facts(sess, 1, "The B3 bishop looks at D5; A4 was the other plan.", []) == small
    assert set(engine_calls) == {GAME2, _after(GAME2, "a2a4")}


def test_an_unflagged_own_move_takes_one_engine_line(claude, engine_calls):
    claude["answers"] = ["d4 blocked the b6 queen from f2."]
    client = _client()
    client.post("/api/note", json={"ply": 3, "note": "d4 shuts the diagonal."})
    res = _check(client, ply=3).json()
    assert res["note"]["feedback"] == "d4 blocked the b6 queen from f2."
    assert set(engine_calls) == {_after(GAME2, "e1f1", "a5b6"), _after(GAME2, "e1f1", "a5b6", "d2d4")}


@pytest.fixture
def deeper_search(engine_calls, monkeypatch):
    """A later search than the review's: a3 loses 8.8 points, the review's own Nc3 13.4 and its good d4 11.0."""
    monkeypatch.setitem(ENGINE, _after(GAME2, "a2a3"), (-70, ["a5b6"]))
    monkeypatch.setitem(ENGINE, _after(GAME2, "b1c3"), (-20, ["a5b6"]))
    monkeypatch.setitem(ENGINE, _after(GAME2, "e1f1", "a5b6", "d2d4"), (60, ["e4d6"]))


def _with_limits(*limits: float) -> ReviewSession:
    sess = session_mod.get_session()
    assert sess is not None
    return sess.model_copy(update={"thresholds": list(limits)})


@pytest.mark.parametrize("limits", [(2.5, 5.0, 7.5), (4.0, 8.0, 12.0), (5.0, 10.0, 15.0), (9.0, 18.0, 27.0)])
def test_a_try_and_the_game_move_with_the_same_loss_carry_the_same_word(deeper_search, limits):
    word = evaluation.classify(65.2, 56.4, thresholds=limits)
    sess = _with_limits(*limits)
    kf1 = sess.all_moves[0].model_copy(update={"win_before": 65.2, "win_after": 56.4, "classification": word})
    sess = sess.model_copy(update={"all_moves": [kf1], "mistakes": [] if word == "good" else [kf1]})
    for facts in (cb._note_facts(sess, 1, "", [["a2a3"]]), cb._note_facts(sess, 1, "I also thought of a3.", [])):
        assert f"- 12.Kf1: {word}, win 65.2% -> 56.4%" in facts
        assert f"- a3: {word}, win 65.2% -> 56.4%" in facts


@pytest.mark.parametrize(("limits", "reason"), [
    ((5.0, 8.0, 15.0), "missing tactics (a forcing best move): missed capture simple"),
    ((5.0, 10.0, 15.0), "endgame technique"),
])
def test_a_missed_tactic_starts_at_the_mistake_limit_of_the_game(engine_calls, monkeypatch, limits, reason):
    # White can take the knight for nothing. Kh1 costs 8.8 points, in the game and when it is tried.
    fen = "6k1/8/8/1n6/8/N7/8/6K1 w - - 0 1"
    monkeypatch.setitem(ENGINE, fen, (170, ["a3b5"]))
    monkeypatch.setitem(ENGINE, _after(fen, "g1h1"), (-70, ["g8h8", "h1g1"]))
    sess = _with_limits(*limits)
    kh1 = sess.mistakes[0].model_copy(update={
        "fen_before": fen, "fen_after": _after(fen, "g1h1"), "move_uci": "g1h1", "win_before": 65.2, "win_after": 56.4,
        "best_line_uci": ["a3b5"], "classification": "mistake"})
    sess = sess.model_copy(update={"mistakes": [kh1]})
    tried = cb._engine_move_facts(sess, fen, "g1h1", "Kh1", with_best=False)[0]
    for facts in (tried, cb._played_move_facts(sess, sess.timeline[kh1.ply - 1])[0]):
        assert f"- Why it matters (computed): {reason}." in facts


def test_the_check_never_calls_the_better_move_worse(deeper_search):
    assert "- Nc3: best, win 65.2% -> 51.8%" in cb._note_facts(_session(), 1, "", [["b1c3"]])


def test_an_unflagged_own_move_keeps_the_grade_of_the_review(deeper_search):
    assert "- 13.d4: good, win 55.5% -> 44.5%" in cb._note_facts(_with_limits(5.0, 10.0, 15.0), 3, "", [])


@pytest.mark.parametrize("place", [
    {"fen": GAME2}, {"fen": GAME2, "move_fen": GAME2}, {"fen": _after(GAME2, "a2a3"), "move_fen": GAME2},
], ids=["here", "same position", "after the move"])
def test_the_chat_reads_the_grades_that_the_page_shows(claude, deeper_search, place):
    claude["answers"] = ["ok"] * 4
    session_mod.clear_session()
    cb.ask("Why?", last_move="a3", **place)
    session_mod.set_session(_session())
    for limits in ((9.0, 18.0, 27.0), (4.0, 8.0, 12.0)):
        session_mod.set_session(_with_limits(*limits))
        cb.ask("Why?", last_move="a3", **place)
    cb.ask("Why?", last_move="Nc3", **{**place, "fen": GAME2})
    without, wide, narrow, better = [cmd[2] for cmd in claude["cmds"]]
    assert "The move a3 is classified a inaccuracy (win 65.2% → 56.4%" in without
    assert "The move a3 is classified a good (win 65.2% → 56.4%" in wide
    assert "The move a3 is classified a mistake (win 65.2% → 56.4%" in narrow
    assert "The move Nc3 is classified a best (win 65.2% → 51.8%" in better


def test_the_check_needs_a_saved_note(claude):
    r = _check(_client())
    assert r.status_code == 400 and claude["cmds"] == []


def test_the_engine_failing_on_an_unflagged_move_fails_the_check(claude, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("Stockfish not found")

    monkeypatch.setattr(lines, "engine_line", broken)
    client = _client()
    client.post("/api/note", json={"ply": 3, "note": "d4 shuts the diagonal."})
    r = _check(client, ply=3)
    assert r.status_code == 503 and "Couldn't get the engine's facts for 13.d4" in r.json()["error"]
    assert claude["cmds"] == []


# --- MCP -----------------------------------------------------------------------------------------


def test_get_move_notes_returns_the_note_and_its_tags(claude, catalog, engine_calls, monkeypatch):
    sess = session_mod.get_session()
    with monkeypatch.context() as past:
        past.setattr(history, "_now_iso", lambda: "2026-01-01T09:00:00Z")
        note_store.record(sess, 3, "An old note on d4.")
    claude["answers"] = [GROUNDED]
    client = _client()
    client.post("/api/note", json={"ply": 1, "note": NOTE})
    _check(client)

    everything = mcp_server.get_move_notes()
    assert everything["count"] == 2
    latest = everything["notes"][0]
    assert (latest["move"], latest["ply"], latest["side"], latest["note"]) == ("Kf1", 1, "white", NOTE)
    assert (latest["covered"], latest["skipped"]) == (["safe-move"], ["mate-threat"])
    assert latest["feedback"] and latest["checked_at"] and latest["fen_before"] == GAME2
    assert latest["game_id"] == history._game_id(sess)

    recent = mcp_server.get_move_notes(since_days=7)
    assert recent["count"] == 1 and recent["notes"][0]["move"] == "Kf1"
    old = everything["notes"][1]
    assert (old["feedback"], old["covered"], old["checked_at"]) == (None, [], None)


# --- the coach's notes ---------------------------------------------------------------------------

COACH_FILE = "coach-notes.jsonl"
GAME_ID = analysis_cache._game_id(PLIES)
HANGUL = "\ud55c"  # one Korean letter, three bytes on disk: a note may be in the user's own language
WORDS = {"text": "The king is safe."}
NOT_OWN = "Notes are for the reviewed player's own moves."
MARK_FORM = "a mark is green, red or yellow and one or two squares, like 'green e6d8' or 'yellow e6', not "


@pytest.fixture
def analysed():
    """The open game lies in the analysis cache, where a coach note looks its game up."""
    analysis_cache.store(session_mod.get_session())


def _opening_game(player: str, moves: str = "e4 a6 e5 d5") -> ReviewSession:
    """A made-up game from the first move on."""
    board, timeline = chess.Board(), []
    for ply, san in enumerate(moves.split(), start=1):
        move = board.parse_san(san)
        timeline.append({
            "node": ply - 1, "ply": ply, "fen": board.fen(), "color": "white" if board.turn == chess.WHITE else "black",
            "move_number": board.fullmove_number, "move_san": board.san(move), "move_uci": move.uci(),
        })
        board.push(move)
    timeline.append({"node": len(timeline), "fen": board.fen(), "color": "white"})
    return ReviewSession(pgn="", player=player, timeline=timeline)


def _save(**change) -> dict:
    note = {"game_id": GAME_ID, "side": "white", "ply": 1, "title": "Castle first", "steps": [WORDS]}
    return note_store.save_coach_note(**{**note, **change})


def _shown() -> list[dict]:
    """The coach's notes as the page gets them."""
    return _client().get("/api/notes").json()["coach"]


def _refused(change: dict, sentence: str) -> None:
    path = os.path.join(config.DATA_DIR, COACH_FILE)
    with pytest.raises(ValueError) as refusal:
        _save(**change)
    assert str(refusal.value) == sentence
    assert not os.path.exists(path)
    _save()
    with open(path, "rb") as fh:
        before = fh.read()
    with pytest.raises(ValueError):
        _save(**change)
    with open(path, "rb") as fh:
        assert fh.read() == before


def test_a_coach_note_keeps_the_moves_the_marks_and_the_position_of_every_step(analysed, monkeypatch):
    monkeypatch.setattr(history, "_now_iso", lambda: "2026-01-01T09:00:00Z")
    session_mod.clear_session()  # the coach's script has no game open
    saved = _save(title="  Castle first ", steps=[
        {"text": " White to move.\n"},
        {"line": "O-O Qb6", "marks": ["red b6f2", "yellow f2"], "text": "Black aims at f2."},
        {"line": " Nc3  Qb6 ", "marks": ["green b1c3"], "text": "Another way."},
    ])
    assert saved == {
        "key": practice_key(GAME_ID, "white", 1), "game_id": GAME_ID, "side": "white", "ply": 1,
        "move_san": "Kf1", "fen_before": GAME2, "title": "Castle first", "saved_at": "2026-01-01T09:00:00Z",
        "steps": [
            {"text": "White to move.", "moves": [], "marks": [], "fen": GAME2},
            {
                "text": "Black aims at f2.",
                "moves": [{"uci": "e1g1", "san": "O-O"}, {"uci": "a5b6", "san": "Qb6"}],
                "marks": [{"from": "b6", "to": "f2", "color": "red"}, {"from": "f2", "color": "yellow"}],
                "fen": _after(GAME2, "e1g1", "a5b6"),
            },
            {
                "text": "Another way.",
                "moves": [{"uci": "b1c3", "san": "Nc3"}, {"uci": "a5b6", "san": "Qb6"}],
                "marks": [{"from": "b1", "to": "c3", "color": "green"}],
                "fen": _after(GAME2, "b1c3", "a5b6"),
            },
        ],
    }
    # The page gets the same note with its one request, from an app that starts later.
    session_mod.set_session(_session())
    assert _client().get("/api/notes").json() == {"notes": [], "coach": [saved]}


@pytest.mark.parametrize("step", [WORDS, {**WORDS, "line": "", "marks": []}, {**WORDS, "line": None, "marks": None}])
def test_a_step_without_a_line_or_marks_shows_the_position_before_the_move(analysed, step):
    (stored,) = _save(steps=[step])["steps"]
    assert (stored["moves"], stored["marks"], stored["fen"]) == ([], [], GAME2)


def test_en_passant_promotion_and_castling_come_out_as_the_page_plays_them():
    sess = _opening_game("white")
    analysis_cache.store(sess)
    en_passant = ["e4e5", "d7d5", "e5d6"]
    promotion = [*en_passant, "a8a7", "d6c7", "a6a5", "c7d8n"]
    castling = [*promotion, "g8f6", "g1f3", "g7g6", "f1e2", "f8g7", "e1g1", "e8g8"]
    lines = ["e5 d5 exd6"]
    lines.append(lines[-1] + " Ra7 dxc7 a5 cxd8=N")
    lines.append(lines[-1] + " Nf6 Nf3 g6 Be2 Bg7 O-O O-O")
    steps = _save(game_id=history._game_id(sess), ply=3, steps=[{**WORDS, "line": line} for line in lines])["steps"]
    assert [[move["uci"] for move in step["moves"]] for step in steps] == [en_passant, promotion, castling]
    assert [" ".join(move["san"] for move in step["moves"]) for step in steps] == lines
    before = sess.timeline[2]["fen"]
    assert [step["fen"] for step in steps] == [_after(before, *ucis) for ucis in (en_passant, promotion, castling)]


def test_the_page_shows_a_move_with_its_check_or_mate_sign_also_when_it_was_typed_without(analysed):
    (step,) = _save(steps=[{**WORDS, "line": "Kf1 Qb6 Nc3 Qxf2"}])["steps"]
    assert [move["san"] for move in step["moves"]] == ["Kf1", "Qb6", "Nc3", "Qxf2#"]


def test_title_and_text_come_back_as_typed(analysed):
    title, text = f'<b>O-O</b> & "safe" {HANGUL}', f"<i>it's</i> 1 < 2 & \"2 > 1\" \\ \u2026 {HANGUL * 3}"
    _save(title=title, steps=[{"text": text}])
    (note,) = _shown()
    assert (note["title"], note["steps"][0]["text"]) == (title, text)
    with open(os.path.join(config.DATA_DIR, COACH_FILE), encoding="utf-8") as fh:
        assert HANGUL * 3 in fh.read()  # readable on disk too, not as escapes


def test_a_note_takes_six_steps_a_title_of_40_and_texts_of_130_characters(analysed):
    # Characters, not bytes, and without the blanks around them.
    saved = _save(title=f" {HANGUL * 40} ", steps=[{"text": f" {HANGUL * 130} "}] * 6)
    assert saved["title"] == HANGUL * 40
    assert [step["text"] for step in saved["steps"]] == [HANGUL * 130] * 6


@pytest.mark.parametrize("change, sentence", [
    ({"game_id": "0" * 16}, "Game 0000000000000000 has no saved analysis for white."),
    ({"game_id": 7}, "Game 7 has no saved analysis for white."),
    ({"side": "black"}, f"Game {GAME_ID} has no saved analysis for black."),
    *(({"ply": ply}, NOT_OWN) for ply in (-1, 0, 2, 4, 99)),
    ({"ply": "1"}, "The ply must be a whole number, not '1'."),
    ({"ply": 1.0}, "The ply must be a whole number, not 1.0."),
    ({"ply": True}, "The ply must be a whole number, not True."),
    ({"title": " \n"}, "The title must be a non-empty string."),
    ({"title": None}, "The title must be a non-empty string."),
    ({"title": "x" * 41}, "The title has 41 characters, at most 40 are allowed."),
    ({"title": "Castle \ud83d"}, "The title has a broken character (a lone surrogate)."),
    *(({"steps": steps}, "The steps must be a list.") for steps in (None, "", "O-O", {}, (WORDS,))),
    ({"steps": [WORDS] * 7}, "A note has at most 6 steps, not 7."),
])
def test_a_refused_coach_note_says_why_and_writes_nothing(analysed, change, sentence):
    _refused(change, sentence)


def test_the_last_position_of_a_game_has_no_move_to_write_about():
    sess = _opening_game("white")
    analysis_cache.store(sess)
    session_mod.set_session(sess)
    assert sess.timeline[4]["color"] == "white"  # White to move, but the game ended here
    with pytest.raises(ValueError, match=NOT_OWN):
        _save(game_id=history._game_id(sess), ply=5)
    refused = _client().post("/api/note", json={"ply": 5, "note": NOTE})
    assert (refused.status_code, refused.json()) == (400, {"error": NOT_OWN})


@pytest.mark.parametrize("step, sentence", [
    *((step, "a step must be an object with 'text' and, if needed, 'line' and 'marks'.") for step in (None, "O-O", [WORDS])),
    # A stored step sent back as it came would lose its moves without a word.
    ({**WORDS, "moves": [{"uci": "e1g1", "san": "O-O"}]}, "'moves' does not belong in a step, only 'line', 'marks' and 'text' do."),
    ({"line": "O-O"}, "the text must be a non-empty string."),
    ({"text": "  "}, "the text must be a non-empty string."),
    ({"text": 5}, "the text must be a non-empty string."),
    ({"text": "x" * 131}, "the text has 131 characters, at most 130 are allowed."),
    ({"text": "Half an emoji: \ud83d"}, "the text has a broken character (a lone surrogate)."),
    *(({**WORDS, "line": line}, "the line must be a string like 'Bxe6 fxe6 Nxe6'.") for line in (5, ["O-O"])),
    ({**WORDS, "line": "Nxe6"}, "Nxe6 is not a legal move in the position before Kf1."),
    ({**WORDS, "line": "castle"}, "castle is not a legal move in the position before Kf1."),
    ({**WORDS, "line": "O-O Qb6 Qxb6"}, "Qxb6 is not a legal move after O-O Qb6."),
    ({**WORDS, "line": "Kf1 Qb6 Nc3 Qxf2 a3"}, "a3 is not a legal move after Kf1 Qb6 Nc3 Qxf2."),
    # python-chess reads these as "no move" instead of refusing them.
    *(({**WORDS, "line": f"O-O {null}"}, f"{null} is not a legal move after O-O.") for null in ("--", "0000")),
    ({**WORDS, "line": "O-O Nd7 Nc3 Nc5"}, "Nc5 is ambiguous after O-O Nd7 Nc3."),
    *(({**WORDS, "marks": marks}, "the marks must be a list like ['green e6d8', 'yellow e6'].") for marks in ("green e6d8", {"e6": "green"})),
    *(({**WORDS, "marks": ["green e6d8", mark]}, f"{MARK_FORM}{mark!r}.") for mark in (
        5, None, ["green e6"], "", "green", "e6", "blue e6", "Green e6", "green e9", "green e6i8", "green e6d", "green e6d8c7", "green e6d8\n",
    )),
    ({**WORDS, "marks": ["green e6e6"]}, "the mark 'green e6e6' names the same square twice."),
])
def test_a_refused_step_is_named_and_nothing_is_written(analysed, step, sentence):
    _refused({"steps": [WORDS, step, WORDS]}, f"Step 2: {sentence}")


@pytest.mark.parametrize("title", [None, "", "x" * 41])
def test_a_coach_note_is_replaced_removed_and_written_again(analysed, title):
    _save(title="First")
    _save(title="Second")
    assert [note["title"] for note in _shown()] == ["Second"]
    # No steps remove the note, whatever the title says.
    removed = _save(title=title, steps=[])
    assert (removed["key"], removed["title"], removed["steps"]) == (practice_key(GAME_ID, "white", 1), "", [])
    assert _shown() == []
    _save(title="Third")
    assert [note["title"] for note in _shown()] == ["Third"]
    assert [note["steps"] == [] for note in _lines_on_disk(COACH_FILE)] == [False, False, True, False]


def test_coach_notes_belong_to_one_game_and_side_and_come_in_the_order_of_the_game():
    first, second = _session(), _opening_game("white")
    games = [(first, [3, 1]), (first.model_copy(update={"player": "black"}), [2]), (second, [1]), (_opening_game("black"), [4, 2])]
    for sess, plies in games:
        analysis_cache.store(sess)
        for ply in plies:
            _save(game_id=history._game_id(sess), side=sess.player, ply=ply)
    for sess, plies in games:
        session_mod.set_session(sess)
        shown = _shown()
        assert [note["ply"] for note in shown] == sorted(plies)
        assert {(note["game_id"], note["side"]) for note in shown} == {(history._game_id(sess), sess.player)}


def test_a_coach_note_is_found_on_the_same_game_opened_from_its_cloud_copy(analysed, monkeypatch):
    # The cloud keeps a game under the site's number and with its own headers. Both kinds of notes go by
    # the moves and the side, so they come back there too.
    mine, coach = note_store.record(session_mod.get_session(), 1, NOTE), _save()
    number, link = "100000000001", "https://www.chess.com/game/live/100000000001"
    copy = _session().model_copy(update={"pgn": "1. Kf1 *", "headers": {"White": "alice", "Link": link}})
    row = {"game_id": number, "session": {**json.loads(copy.model_dump_json()), "game_id": number}}
    monkeypatch.setattr(config, "SUPABASE_URL", "https://fake-project.supabase.co")
    monkeypatch.setattr(config, "SUPABASE_PUBLISHABLE_KEY", "sb_publishable_fake_key_for_tests")
    monkeypatch.setattr(supabase, "get_game", {number: row}.get)
    session_mod.clear_session()
    client = _client()
    assert client.post("/api/supabase/open", json={"game_id": number}).json()["analysed"] is True
    assert session_mod.get_session().headers["Link"] == link
    assert client.get("/api/notes").json() == {"notes": [mine], "coach": [coach]}


def test_a_broken_line_costs_no_other_note_in_either_file(analysed):
    # The computer went off in the middle of a write: half a Korean letter and no line end.
    broken = json.dumps({"key": "x", "title": HANGUL}, ensure_ascii=False).encode()[:-3]
    sess = session_mod.get_session()
    for name, write in (("notes.jsonl", lambda ply: note_store.record(sess, ply, NOTE)), (COACH_FILE, lambda ply: _save(ply=ply))):
        write(1)
        with open(os.path.join(config.DATA_DIR, name), "ab") as fh:
            fh.write(broken)
        write(3)
    notes = _client().get("/api/notes").json()
    assert [[note["ply"] for note in notes[who]] for who in ("notes", "coach")] == [[1, 3], [1, 3]]


def test_the_players_notes_and_the_coachs_notes_leave_each_other_alone(analysed):
    client, sess = _client(), session_mod.get_session()
    mine = note_store.record(sess, 1, NOTE)
    coach = _save()
    assert mine["key"] == coach["key"]
    assert client.get("/api/notes").json() == {"notes": [mine], "coach": [coach]}
    assert [note["note"] for note in mcp_server.get_move_notes()["notes"]] == [NOTE]
    _save(steps=[])
    assert client.get("/api/notes").json() == {"notes": [mine], "coach": []}
    coach = _save()
    note_store.record(sess, 1, "")
    assert client.get("/api/notes").json() == {"notes": [], "coach": [coach]}


def test_a_client_saves_replaces_and_removes_a_coach_note_with_the_tool(analysed, monkeypatch):
    monkeypatch.setattr(mcp_server.lifecycle, "_last_activity", time.monotonic() - 3600)

    def call(**change):
        note = {"game_id": GAME_ID, "side": "white", "ply": 1, "title": "Castle first", "steps": [{**WORDS, "line": "O-O"}]}
        (answer,) = asyncio.run(mcp_server.mcp.call_tool("save_coach_note", {**note, **change}))
        return json.loads(answer.text)

    saved = call()
    assert mcp_server.lifecycle._idle_seconds() < 60  # the server doesn't stop while the coach is writing
    assert saved["note"]["steps"][0]["fen"] == _after(GAME2, "e1g1")
    assert _shown() == [saved["note"]]
    assert call(steps=[{**WORDS, "line": "Nxe6"}]) == {"error": "Step 1: Nxe6 is not a legal move in the position before Kf1."}
    assert _shown() == [saved["note"]]
    replaced = call(title="Second thought")
    assert _shown() == [replaced["note"]]
    assert call(title="", steps=[])["note"]["steps"] == [] and _shown() == []
