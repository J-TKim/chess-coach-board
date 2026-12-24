"""Move notes (#21): why the player played a move, kept per move in <DATA_DIR>/notes.jsonl (append-only,
the latest version per key wins), "Check my reasoning" (Coach checks the note against the line facts
with no tools; the feedback is saved only when every move, square and tag in it is grounded), and the
read-only MCP `get_move_notes`. No Stockfish (the engine is a fake), no network, no real `claude`."""
from __future__ import annotations

import json
import os
import subprocess

import chess
import pytest
from fastapi.testclient import TestClient

from server import claude_bridge as cb
from server import config
from server import mcp_server
from server.core import engine
from server.core import history
from server.core import lines
from server.core import note_store
from server.core import session as session_mod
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


def _lines_on_disk() -> list[dict]:
    with open(os.path.join(config.DATA_DIR, "notes.jsonl"), encoding="utf-8") as fh:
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
    assert client.get("/api/notes").json() == {"notes": []}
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
    assert "- Qxf7: not a legal move here or after Kf1." in prompt
    assert set(engine_calls) == {GAME2, _after(GAME2, "b3c4"), _after(GAME2, "h8h7")}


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
    board = chess.Board(GAME2)
    after = chess.Board(_after(GAME2, "e1f1"))
    note = "a4 was the other plan."
    named = cb._named_move_facts(board, after, note, (set(), set()), 5.0, "Kf1")
    assert named and engine_calls
    engine_calls.clear()
    assert cb._named_move_facts(board, after, note, (set(), {"a4"}), 5.0, "Kf1") == []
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
