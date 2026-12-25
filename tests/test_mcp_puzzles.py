"""MCP-tool parity for the puzzle trainer (next_puzzle / solve_puzzle).

Drives the same shared `puzzle_session` the board uses, on the vendored baseline shard — no network,
no Stockfish, no `claude` CLI. State is redirected to a tmp DATA_DIR so the suite never touches the
user's store. Mirrors `test_web_puzzles.py` but through the terminal tool surface.
"""
from __future__ import annotations

import pytest

from server import config
from server import mcp_server
from server.core import lines
from server.core import puzzle_rating
from server.core import puzzle_session
from server.core import puzzles as puzzles_mod


@pytest.fixture(autouse=True)
def _tmp_state(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    # Every solved baseline puzzle should count so the Glicko path is exercised deterministically
    # (a small slice of the baseline has rd >= PUZZLE_MAX_RD and would otherwise play unrated).
    monkeypatch.setattr(config, "PUZZLE_MAX_RD", 9999)
    # Keep the suite Stockfish-free: the explain-facts builder degrades to themes + the ground-truth
    # solution line when the engine returns nothing, so stub it out (no real engine launch).
    monkeypatch.setattr(lines, "engine_line", lambda *a, **k: {})
    puzzle_session.clear_current()
    yield
    puzzle_session.clear_current()


def _solver_moves(puzzle_id: str) -> str:
    """The solver's moves (odd plies) for a curated puzzle, as one space-separated string."""
    puzzle = puzzles_mod.get_puzzle(puzzle_id)
    moves = puzzle["moves"]
    return " ".join(moves[i] for i in range(1, len(moves), 2))


def test_next_puzzle_serves_a_position_without_the_solution():
    nx = mcp_server.next_puzzle()
    assert nx["id"] and nx["fen"] and nx["side_to_move"] in ("white", "black")
    assert nx["source"] == "lichess"
    assert "moves" not in nx and "solution" not in nx  # never leak the answer
    # It set the shared session the board reads.
    prog = puzzle_session.get_current()
    assert prog is not None and prog.id == nx["id"]


def test_solve_puzzle_full_line_updates_rating():
    nx = mcp_server.next_puzzle()
    res = mcp_server.solve_puzzle(_solver_moves(nx["id"]))
    assert res["correct"] and res["is_complete"]
    assert res["outcome"] == "solved_first_try"
    assert res["rating"]["rating_after"] != res["rating"]["rating_before"]
    # Explain facts are grounded in the puzzle (themes lead) even with no engine/LLM.
    assert "coach_facts" in res and res["coach_facts"]


def test_solve_puzzle_accepts_san():
    nx = mcp_server.next_puzzle()
    puzzle = puzzles_mod.get_puzzle(nx["id"])
    solution_san = puzzles_mod.solution_san(puzzle)  # includes the setup move at index 0
    solver_san = " ".join(solution_san[i] for i in range(1, len(solution_san), 2))
    res = mcp_server.solve_puzzle(solver_san)
    assert res["correct"] and res["is_complete"]


def test_solve_puzzle_saves_the_requested_theme():
    nx = mcp_server.next_puzzle(theme="fork")
    assert mcp_server.solve_puzzle(_solver_moves(nx["id"]), explain=False)["is_complete"]
    (entry,) = puzzle_rating.load_state()["history"]
    assert entry["id"] == nx["id"] and entry["theme"] == "fork"


def test_wrong_move_fails_without_revealing_solution():
    nx = mcp_server.next_puzzle()
    res = mcp_server.solve_puzzle("a1a1")  # a deliberately illegal/wrong move
    assert res["correct"] is False
    assert res["outcome"] == "failed"
    assert "expected" not in res and "solution" not in res


def test_a_wrong_move_answers_without_the_clue_that_the_board_gives():
    puzzle_session.set_current({
        "id": "fork", "fen": "r4k2/8/8/3N4/8/8/8/6K1 b - - 0 1", "moves": ["f8e8", "d5c7", "e8d7", "c7a8"],
        "rating": 1500, "rd": 50, "themes": ["fork"],
    })
    answer = {
        "steps": [{"move": "g1h1", "correct": False}], "correct": False, "is_complete": False, "failed": True,
        "opponent_replies": [], "outcome": "failed",
        "rating": {"rating_before": 1500.0, "rating_after": 1324.9, "delta": -175.1, "rated": True, "streak": 0},
    }
    assert mcp_server.solve_puzzle("g1h1", explain=False) == answer
    explained = mcp_server.solve_puzzle("g1h1")
    facts = explained["coach_facts"]
    assert explained == {
        **answer, "rating": None, "coach_facts": facts,
        "note": "Explain the result to the user grounded in coach_facts: name the motif on a solve, "
                "or refute their move then teach the idea on a miss. Then offer next_puzzle.",
    }
    assert "clue" not in facts.lower() and "wins a rook" not in facts
    (entry,) = puzzle_rating.load_state()["history"]
    assert set(entry) == {"id", "puzzle_rating", "result", "rated", "rating_after", "date", "secs", "tried"}
    assert entry["tried"] == ["g1h1"]


def test_solve_without_active_puzzle_errors():
    puzzle_session.clear_current()
    res = mcp_server.solve_puzzle("e2e4")
    assert "error" in res


def test_multi_move_puzzle_can_be_solved_one_move_at_a_time():
    """A partial (correct but non-final) submission advances the shared session; the next call
    continues it — the terminal equivalent of the board's per-ply loop."""
    # Find a baseline puzzle whose solver has >1 move.
    nx = None
    for _ in range(30):
        cand = mcp_server.next_puzzle()
        if "id" not in cand:
            break
        puzzle = puzzles_mod.get_puzzle(cand["id"])
        if len(puzzle["moves"]) >= 4:  # setup + solver + reply + solver
            nx = cand
            break
    if nx is None:
        pytest.skip("no multi-move puzzle in the sampled baseline slice")
    moves = puzzles_mod.get_puzzle(nx["id"])["moves"]
    first = mcp_server.solve_puzzle(moves[1])
    assert first["correct"] and not first["is_complete"]
    # Remaining solver moves finish it.
    rest = " ".join(moves[i] for i in range(3, len(moves), 2))
    done = mcp_server.solve_puzzle(rest)
    assert done["correct"] and done["is_complete"]
