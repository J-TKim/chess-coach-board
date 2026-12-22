"""The parsed history file stays in memory (server/core/history.py, `load_records`). The copy is dropped as soon as
the file changes, whoever changes it. Every caller gets its own list and shares the records inside, so nobody may
change one. Engine-free and offline: every game, name and id is made up."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import date, datetime
from types import SimpleNamespace

import chess
import chess.pgn
import pytest
from fastapi.testclient import TestClient

from server import config
from server.core import engine, history, power, puzzle_mistakes, puzzle_rating, puzzle_safety, puzzle_scan
from server.core import puzzle_session, puzzle_threats, puzzles, tablebase
from server.core import session as session_mod
from server.insights import dataset
from server.web import jobs, routes_insights, routes_puzzles
from server.web.app import create_app
from test_endgame import _record as record_endgame
from test_insights_openings import synthetic_game
from test_safety_flow import italian_game, scholar_game
from test_tactic_cards import missed_knight

SAVED_NS = 1_700_000_000_000_000_000
NOW = datetime(2026, 12, 10, 10, 0).astimezone()


def _line(game_id, player_id="alice", at="2026-12-01T00:00:00Z"):
    return json.dumps({"game_id": game_id, "reviewed_side": "white", "player_id": player_id, "analyzed_at": at}) + "\n"


def _replace(*lines, saved_ns=SAVED_NS):
    # A new file is moved into place, as the insights commands do it, with a modification time we choose.
    path = history._history_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".new", "w", encoding="utf-8") as fh:
        fh.writelines(lines)
    os.utime(path + ".new", ns=(saved_ns, saved_ns))
    os.replace(path + ".new", path)


def _ids(records):
    return [record["game_id"] for record in records]


# --- when the file is read again -------------------------------------------------------------------

def test_a_line_appended_by_another_process_shows_at_the_next_read():
    _replace(_line("g1"))
    assert _ids(history.load_records()) == ["g1"]
    append = "import sys\nwith open(sys.argv[1], 'a', encoding='utf-8') as fh:\n    fh.write(sys.stdin.read())"
    subprocess.run([sys.executable, "-c", append, history._history_path()], input=_line("g2"), text=True, check=True)
    assert _ids(history.load_records()) == ["g1", "g2"]


@pytest.mark.parametrize("game_ids", [["g3"], ["g3", "g4", "g5"]], ids=["smaller", "larger"])
def test_a_file_replaced_by_one_of_another_size_is_read_again(game_ids):
    _replace(_line("g1"), _line("g2"))
    assert _ids(history.load_records()) == ["g1", "g2"]
    _replace(*map(_line, game_ids))  # with the same modification time
    assert _ids(history.load_records()) == game_ids


@pytest.mark.parametrize("shift_ns", [1_000_000, -1_000_000], ids=["newer", "older"])
def test_a_file_replaced_by_one_of_the_same_size_is_read_again(shift_ns):
    _replace(_line("g1"))
    assert _ids(history.load_records()) == ["g1"]
    _replace(_line("g2"), saved_ns=SAVED_NS + shift_ns)
    assert _ids(history.load_records()) == ["g2"]


def test_a_deleted_file_is_an_empty_history():
    _replace(_line("g1"))
    assert _ids(history.load_records()) == ["g1"]
    os.remove(history._history_path())
    assert history.load_records() == []


def test_a_file_created_after_a_first_read_is_read():
    assert history.load_records() == []
    _replace(_line("g1"))
    assert _ids(history.load_records()) == ["g1"]


# --- what a read gives -----------------------------------------------------------------------------

def test_two_reads_without_a_change_parse_the_file_once(monkeypatch):
    _replace(_line("g1"), _line("g2"))
    parsed, loads = [], json.loads
    monkeypatch.setattr(json, "loads", lambda text: parsed.append(text) or loads(text))
    assert _ids(history.load_records()) == ["g1", "g2"]
    assert _ids(history.load_records()) == ["g1", "g2"]
    assert parsed == [_line("g1").strip(), _line("g2").strip()]


def test_blank_and_broken_lines_are_skipped_and_the_latest_record_of_a_game_counts():
    _replace(
        _line("g1", at="2026-12-02T00:00:00Z"), "\n", "{not json\n", _line("g2"),
        _line("g1", "bob"), _line("g2", "bob"),
    )
    for _ in range(2):  # parsed, then from memory
        assert [(r["game_id"], r["player_id"]) for r in history.load_records()] == [("g1", "alice"), ("g2", "bob")]


@pytest.mark.parametrize("change", [
    lambda records: records.sort(key=lambda record: record["game_id"], reverse=True),
    lambda records: records.append({"game_id": "g3"}),
    list.clear,
], ids=["sort", "append", "clear"])
@pytest.mark.parametrize("read", [history.load_records, history.my_records], ids=["load_records", "my_records"])
def test_a_caller_may_change_the_list_it_gets(monkeypatch, read, change):
    monkeypatch.setattr(config, "USERNAME", "")
    monkeypatch.setattr(config, "USERNAME_ALIASES", [])
    _replace(_line("g1"), _line("g2"))
    change(read())
    assert _ids(read()) == ["g1", "g2"]


def test_the_player_filter_runs_on_every_call():
    _replace(_line("g1", "alice"), _line("g2", "bob"))
    assert _ids(history.load_records(player_id="Alice")) == ["g1"]
    assert _ids(history.load_records(player_id="bob")) == ["g2"]
    assert _ids(history.load_records()) == ["g1", "g2"]


def test_the_settings_and_the_identities_file_change_my_records_at_once(monkeypatch):
    monkeypatch.setattr(config, "USERNAME", "")
    monkeypatch.setattr(config, "USERNAME_ALIASES", [])
    _replace(_line("g1", "alice"), _line("g2", "bob"))
    assert _ids(history.my_records()) == ["g1", "g2"]  # no handle is known, so every game counts
    monkeypatch.setattr(config, "USERNAME", "alice")
    assert _ids(history.my_records()) == ["g1"]
    history.ensure_self_alias("bob")
    assert _ids(history.my_records()) == ["g1", "g2"]


# --- nobody changes a shared record ----------------------------------------------------------------

DRILLS = [
    "", "?weakness=true", "?theme=defensiveMove", "?source=your_games", "?source=your_games&side=white&moves=e2e4",
    *(f"?source={source}" for source in jobs._pool_modes),
]
# Every GET route gets one plain request, unless it is named here.
REQUESTS = {
    "/api/history": ["", "?time_class=rapid"],
    "/api/insights": ["", "?time_class=rapid&days=36500"],
    "/api/insights/importance": ["", "?time_class=rapid&days=36500"],
    "/api/insights/openings": ["", "?time_class=rapid&days=36500"],
    "/api/insights/progress": ["", "?time_class=rapid"],
    "/api/position/{index}": ["/0"],
    "/api/puzzle/day": ["", *(f"?day=2026-12-{day:02}" for day in range(4, 11))],
    "/api/puzzle/next": DRILLS,
    "/api/puzzle/solution": [f"?id={puzzles._baseline()[0]['id']}"],
}
NOT_CALLED = {
    "/api/chesscom/games": "asks Chess.com",
    "/api/connectivity": "asks the network",
    "/api/lichess/games": "asks Lichess",
    "/api/ollama/models": "asks a model server",
    "/api/supabase/games": "asks Supabase",
    "/api/update-check": "asks GitHub",
}
READERS = {
    "/api/history", "/api/insights", "/api/insights/importance", "/api/insights/openings", "/api/insights/progress",
    "/api/puzzle/config", "/api/puzzle/day", "/api/puzzle/next", "/api/puzzle/prepare", "/api/puzzle/state",
    "/api/session",
}


def _keep(game):
    # Store a synthetic game as a finished review does: its analysis in the cache, its record in the history file.
    sess = game.session
    board = chess.Board()
    for node in sess.timeline[:-1]:
        board.push_uci(node["move_uci"])
    pgn = chess.pgn.Game.from_board(board)
    white, black = ("alice", "bob") if sess.player == "white" else ("bob", "alice")
    pgn.headers.update({
        **sess.headers, "White": white, "Black": black, "Date": f"{game.played:%Y.%m.%d}", "Result": sess.result,
    })
    sess.pgn, sess.headers = str(pgn), dict(pgn.headers)
    sess.mistakes = [review for review in sess.all_moves if review.classification in dataset.FLAGGED]
    metadata = {"rated": True, "time_class": "rapid", "end_time": int(game.played.timestamp())}
    record = jobs.save(sess, metadata=metadata)
    assert record is not None
    return record


@pytest.fixture
def board(monkeypatch):
    """A client on a small history that gives every drill a card. The engine calls every position level."""
    def level(fen, **search):
        reply = min(move.uci() for move in chess.Board(fen).legal_moves)
        return engine.AnalysisResult(fen, 1, [engine.EngineLine(0, None, [reply])])

    monkeypatch.setattr(config, "USERNAME", "alice")
    monkeypatch.setattr(config, "USERNAME_ALIASES", [(None, "test-white")])  # the player of the endgame
    monkeypatch.setattr(config, "HISTORY_ENABLED", True)
    monkeypatch.setattr(config, "ANALYSIS_CACHE_ENABLED", True)
    monkeypatch.setattr(config, "PUZZLES_ENABLED", True)
    monkeypatch.setattr(config, "PUZZLE_MISTAKE_INTERLEAVE", False)
    monkeypatch.setattr(config, "STOCKFISH_PATH", "made-up-engine")
    monkeypatch.setattr(config, "lan_ip", lambda: None)
    monkeypatch.setattr(engine, "analyse", level)
    monkeypatch.setattr(tablebase, "_cache", {})
    monkeypatch.setattr(tablebase, "probe", lambda fen: pytest.fail("the tablebase is on the network"))
    monkeypatch.setattr(power, "on_battery", lambda: False)
    monkeypatch.setattr(jobs, "status", lambda: {"status": "idle"})
    monkeypatch.setattr(jobs, "prepare_status", lambda: {"status": "idle"})
    monkeypatch.setattr(routes_puzzles, "_has_engine", lambda: True)
    clock = SimpleNamespace(datetime=SimpleNamespace(now=lambda: NOW), date=date)
    monkeypatch.setattr(routes_puzzles, "datetime", clock)
    monkeypatch.setattr(routes_insights, "_REPORTS", {})
    monkeypatch.setattr(puzzle_scan, "pool_refresher", None)
    for module in (puzzle_mistakes, puzzle_rating, puzzle_safety, puzzle_scan, puzzle_threats):
        monkeypatch.setattr(module, "_now", lambda: NOW)
    for mode in jobs._pool_modes.values():
        monkeypatch.setattr(mode, "_POOL", {})

    italian = italian_game()
    italian.session.all_moves[8].best_line_uci = ["f1e1", "c5a7", "d2f1"]  # long enough for a Line vision card
    for game in (italian, scholar_game(), missed_knight()):
        _keep(game)
    judged = _keep(synthetic_game(4, "black", ["e4", "Nc6", "Nf3", "Nd4", "h3", "d6"]))
    puzzle_threats.append_verdicts({"game_id": judged["game_id"], "side": "black", "picks": [
        {"ply": 2, "expected": "none", "pv": ["g1f3", "g8f6", "b1c3"], "gain": 30, "missed": False},
        {"ply": 6, "expected": "threat", "pv": ["f3d4", "g8f6", "d4b5"], "squares": ["d4"], "mate": None, "won": 3,
         "gain": 270, "missed": True},
    ]})
    record_endgame(monkeypatch)
    monkeypatch.setattr(session_mod, "_SESSION", italian.session)
    monkeypatch.setattr(puzzle_session, "_CURRENT", None)
    return TestClient(create_app())


def _right_answer(prog):
    # The route and the body of the right answer to what the card asks now.
    puzzle, source = prog.puzzle, prog.puzzle.get("source")
    square = next(iter(puzzle.get("squares") or []), None)
    if source == "your_games":
        return "move", {"uci": puzzle["best_uci"]}
    if source == "endgame":
        return "move", {"uci": min(move.uci() for move in puzzle["board"].legal_moves), "secs": 1.0}
    if source == "lines":
        return "answer", {"call": puzzle["kind"], "square": square, "uci": puzzle["expected"]}
    if source == "threats":
        return "answer", {"call": "threat" if square else "none", "square": square}
    if source == "safety":
        if puzzle["phase"] == "ask":
            return "answer", {"call": puzzle["expected"], "square": square}
        return "move", {"uci": puzzle["line"][0]}
    if source == "scan" and puzzle["phase"] == "call":
        return "answer", {"call": puzzle["expected"]}
    assert source in (None, "scan"), f"how is a {source} card answered?"
    return "move", {"uci": puzzle["moves"][prog.ply_index]}


def test_no_get_route_and_no_answer_changes_a_shared_record(board, monkeypatch):
    routes = [path for path, methods in board.app.openapi()["paths"].items() if "get" in methods]
    assert {*REQUESTS, *NOT_CALLED, *READERS} <= set(routes), "a route listed above is gone"
    derived = [puzzle_mistakes._DECK_CARDS, puzzle_mistakes._RECURRING_TAGS, puzzle_mistakes._OPENING_MOVES,
               routes_insights._REPORTS, history._THEMES_CACHE, *(mode._POOL for mode in jobs._pool_modes.values())]
    read, shared = history.load_records, history.load_records()
    asked, readers = [], set()
    monkeypatch.setattr(history, "load_records", lambda *args, **kw: readers.add(asked[-1]) or read(*args, **kw))

    def ask(method, path, query="", **body):
        url = path.replace("/{index}", "") + query
        asked.append(path)
        for cache in derived:  # so that every request starts from the records
            cache.clear()
        response = board.request(method, url, json=body or None)
        assert response.status_code == 200 and not response.json().get("error"), f"{url}: {response.text}"
        records = read()
        assert list(map(id, records)) == list(map(id, shared)), f"{url}: the file was read again"
        with open(history._history_path(), encoding="utf-8") as fh:
            fresh = [json.loads(line) for line in fh]
        # repr compares deeply: the order of the keys counts, and a tuple is not a list.
        assert repr(records) == repr(fresh), f"{url} changed a shared record"
        return response.json()

    def ask_everything():
        for path in routes:
            if path not in NOT_CALLED:
                for query in REQUESTS.get(path, [""]):
                    ask("GET", path, query)

    ask_everything()
    for query in DRILLS:
        card = ask("GET", "/api/puzzle/next", query)
        assert "empty" not in card, f"{query} has no card"
        prog = puzzle_session.get_current()
        assert prog is not None and prog.id == card["id"]
        while not prog.finished:
            route, body = _right_answer(prog)
            answer = ask("POST", f"/api/puzzle/{route}", id=card["id"], **body)
            assert answer.get("correct", answer.get("ok", True)), f"{query}: {body} is not right: {answer}"
    ask_everything()
    assert READERS <= readers, "a route no longer reaches the records"
