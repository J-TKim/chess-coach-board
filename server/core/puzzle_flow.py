"""Shared solve orchestration for the puzzle trainer.

The web routes (`routes_puzzles.py`) and the MCP tools (`mcp_server.py`) both drive puzzles through
this one module, so "everything the board does, a tool can do" — they mutate the *same*
`puzzle_session` singleton and apply Glicko exactly the same way. The routes wrap the returned dicts
in `JSONResponse`; the MCP tools return them straight to Claude Code. Keep the logic here HTTP-free
(plain dicts, no FastAPI) so both callers stay thin.

`score_attempt` is the single source of truth for the "does this attempt move the rating?" rule (the
RD-gate + no-hints rule); `apply_solver_moves` runs the per-ply validation loop for a curated
(Lichess) puzzle; `apply_mistake_move` does the engine-threshold check for a "from your games"
position. All best-effort — a puzzle bug must never break the board.
"""
from __future__ import annotations

import time
from typing import Optional

import chess
import chess.engine

from .. import config
from ..insights import explainer
from . import lines
from . import puzzle_mistakes
from . import puzzle_rating
from . import puzzles as puzzles_mod
from .evaluation import MISTAKE_DROP


def score_attempt(prog, *, score: float, hinted_or_given: bool) -> dict:
    """Apply one terminal outcome to the Glicko state at most once. Returns a rating summary.

    The single rule for whether an attempt is *rated*: the puzzle's RD is established
    (`< PUZZLE_MAX_RD`), no hints were used, and it wasn't a hint/give-up reveal. Marks `prog.scored`
    so a puzzle can move the rating only once.
    """
    puzzle = prog.puzzle
    state = puzzle_rating.load_state()
    rd_ok = float(puzzle.get("rd", 999)) < config.PUZZLE_MAX_RD
    rated = rd_ok and prog.hints_used == 0 and not hinted_or_given
    summary = puzzle_rating.record_result(
        state,
        puzzle_id=puzzle.get("id", ""),
        puzzle_rating=float(puzzle.get("rating", 1500)),
        puzzle_rd=float(puzzle.get("rd", 60)),
        themes=puzzle.get("themes", []),
        theme=puzzle.get("theme"),
        score=score,
        rated=rated,
    )
    puzzle_rating.save_state(state)
    prog.scored = True
    return summary


def apply_solver_moves(prog, tokens: list[str]) -> dict:
    """Run a sequence of the solver's moves against a curated (Lichess) puzzle, mutating `prog`.

    Auto-plays the forced opponent reply between the solver's moves, exactly like the board's per-ply
    `/api/puzzle/move` loop, so a caller can submit the whole line at once (the terminal use) or one
    move at a time. Stops at the first wrong move (which fails the puzzle) or on completion.

    Returns `{steps: [...], correct, is_complete, failed, rating, opponent_replies}` where `steps`
    is the per-move verdict list and `opponent_replies` is the SAN of the forced replies played, for
    narration.
    """
    steps: list[dict] = []
    opponent_replies: list[str] = []
    rating_summary: Optional[dict] = None
    is_complete = False
    all_correct = True

    for token in tokens:
        if prog.finished:
            break
        fen = puzzles_mod.position_fen(prog.puzzle, prog.ply_index)
        uci = puzzles_mod.to_uci(fen, token)
        if uci is None:
            steps.append({"move": token, "correct": False, "error": "Illegal or unparseable move."})
            all_correct = False
            prog.attempts += 1
            if not prog.scored:
                prog.failed = True
                rating_summary = score_attempt(prog, score=0.0, hinted_or_given=False)
            break

        result = puzzles_mod.validate_step(prog.puzzle, prog.ply_index, uci)
        prog.tried.append({
            "uci": uci,
            "fen_before": fen,
            "correct": result["correct"],
            "ply_index": prog.ply_index,
        })

        if not result["correct"]:
            steps.append({"move": uci, "correct": False})
            all_correct = False
            prog.attempts += 1
            if not prog.scored:
                prog.failed = True
                rating_summary = score_attempt(prog, score=0.0, hinted_or_given=False)
            break

        if result["is_complete"]:
            prog.finished = True
            is_complete = True
            steps.append({"move": uci, "correct": True, "is_complete": True})
            if not prog.scored:
                solved_clean = not prog.failed and prog.hints_used == 0
                rating_summary = score_attempt(
                    prog,
                    score=1.0 if solved_clean else 0.0,
                    hinted_or_given=prog.hints_used > 0,
                )
            break

        # Correct with more to come: record the forced reply (SAN) and skip past it.
        reply_uci = result.get("opponent_reply_uci")
        reply_san = _reply_san(prog.puzzle, prog.ply_index + 1, reply_uci)
        if reply_san:
            opponent_replies.append(reply_san)
        steps.append({
            "move": uci,
            "correct": True,
            "opponent_reply_uci": reply_uci,
            "opponent_reply_san": reply_san,
        })
        prog.ply_index += 2

    return {
        "steps": steps,
        "correct": all_correct,
        "is_complete": is_complete,
        "failed": prog.failed,
        "rating": rating_summary,
        "opponent_replies": opponent_replies,
    }


def clue(puzzle: dict, ply_index: int) -> str:
    moves = puzzle["moves"]
    board = chess.Board(puzzles_mod.position_fen(puzzle, ply_index))
    end = chess.Board(puzzles_mod.position_fen(puzzle, len(moves)))
    move = chess.Move.from_uci(moves[ply_index])
    if move.promotion:
        kind = "a promotion"
    elif board.gives_check(move):
        kind = "a check"
    elif board.is_capture(move):
        kind = "a capture"
    else:
        kind = "a quiet move"
    if end.is_checkmate():
        left = (len(moves) - ply_index + 1) // 2
        return f"{kind} that mates" if left == 1 else f"{kind} that mates in {left}"
    square = chess.Move.from_uci(moves[-1]).to_square
    kept = end.copy(stack=False)
    if any(end.generate_legal_captures(to_mask=chess.BB_SQUARES[square])):
        kept.remove_piece_at(square)
    if lines.material_balance(kept, board.turn) <= lines.material_balance(board, board.turn):
        return kind
    lost, gained = explainer.lost_and_gained(board, end, board.turn)
    if lost or not gained:
        return f"{kind} that wins material"
    return f"{kind} that wins a {explainer.piece_name(max(gained))}"


def _record_attempt(prog, *, solved: bool, played: Optional[str]) -> None:
    if prog.scored:
        return
    secs = round(time.time() - prog.started_at, 1)
    prog.puzzle["attempt"] = puzzle_rating.update_state(lambda state: puzzle_mistakes.record_practice_result(
        state, prog.puzzle["key"], solved=solved, played=played, secs=secs,
    ))
    prog.scored = True


def _external_verdict(puzzle: dict, uci: str) -> dict:
    first = 1 if puzzle.get("setup_uci") else 0
    step = puzzles_mod.validate_step({"fen": puzzle.get("prev_fen") or puzzle["fen"], "moves": puzzle["moves"]}, first, uci)
    return {
        "win_swing": 0.0 if step["correct"] else 99.0, "better_move_san": puzzle.get("best_san"),
        "is_engine_best": step["correct"], "refutation_san": [], "refutation_uci": [],
    }


def _external_solution(puzzle: dict) -> dict:
    first = 1 if puzzle.get("setup_uci") else 0
    ucis = puzzle["moves"][first:]
    board = chess.Board(puzzle["fen"])
    sans, steps = [], []
    recapture = None
    for index in range(0, len(ucis), explainer.MAX_PLIES):
        chunk = ucis[index:index + explainer.MAX_PLIES]
        steps.extend(explainer.described(board.fen(), chunk, recapture, puzzle["side_to_move"]))
        for uci in chunk:
            move = chess.Move.from_uci(uci)
            recapture = chess.square_name(move.to_square) if board.is_capture(move) else None
            sans.append(board.san_and_push(move))
    return {"solution_uci": ucis, "solution_san": sans, "solution_steps": steps}


def _mistake_verdict(puzzle: dict, uci: str, *, engine_ok: bool) -> Optional[dict]:
    if puzzle.get("external"):
        return _external_verdict(puzzle, uci)
    state = puzzle_rating.load_state()
    verdict = puzzle_mistakes.cached_verdict(state, puzzle, uci)
    if verdict is not None:
        return verdict
    if not engine_ok:
        return None
    move = lines.engine_line(puzzle["fen"], move=uci).get("move")
    if not move:
        return {}
    puzzle_rating.update_state(lambda fresh: puzzle_mistakes.remember_verdict(fresh, puzzle, uci, move))
    return puzzle_mistakes._verdict(move)


def judge_reply(card: dict, uci: str, *, engine_ok: bool) -> bool:
    if puzzles_mod.validate_step(card, 0, uci)["correct"]:
        return True
    if not engine_ok:
        return False
    try:
        verdict = _mistake_verdict(card, uci, engine_ok=engine_ok)
    except (OSError, RuntimeError, chess.engine.EngineError):
        return False
    return bool(verdict) and puzzle_mistakes.is_solved(card, verdict)


def store_reply(history: list[dict], attempt: dict, proof: dict) -> None:
    for saved in reversed(history):
        if saved.get("id") == attempt["id"]:
            saved.update(proof)
            return


def reply_result(found: bool, uci: str, san: str) -> dict:
    if found:
        return {"found": True, "headline": "Found it."}
    return {"found": False, "headline": f"Their reply was {san}.", "expected_uci": uci, "expected_san": san}


def offer_reply(prog, answer: dict) -> dict:
    puzzle = prog.puzzle
    first_miss = prog.attempts == 1 and not prog.finished
    if not first_miss or not answer.get("refutation_uci") or answer["win_swing"] < MISTAKE_DROP:
        return {}
    after = chess.Board(puzzle["fen"])
    after.push_uci(prog.tried[-1]["uci"])
    expected = chess.Move.from_uci(answer["refutation_uci"][0])
    if not (after.is_capture(expected) or after.gives_check(expected)):
        return {}
    step = {"fen": after.fen(), "legal_moves": [move.uci() for move in after.legal_moves]}
    puzzle["reply"] = {
        **step, "moves": answer["refutation_uci"][:1], "san": answer["refutation_san"][0],
        "accept_swing": puzzle["accept_swing"], "started_at": time.time(),
    }
    return {**step, "phase": "prove", "prompt": "You are the opponent now: punish it."}


def apply_reply(prog, uci: str, *, engine_ok: bool) -> dict:
    puzzle = prog.puzzle
    step = puzzle.get("reply")
    if not step:
        return {"error": "This card is not waiting for a reply."}
    if uci not in step["legal_moves"]:
        return {"error": "Illegal or unparseable move."}
    del puzzle["reply"]
    secs = round(time.time() - step["started_at"], 1)
    found = judge_reply(step, uci, engine_ok=engine_ok)
    proof = {"found": found, "proof_uci": uci, "proof_secs": secs}
    puzzle_rating.update_state(
        lambda state: store_reply(state["practiced"][puzzle["key"]]["history"], puzzle["attempt"], proof)
    )
    return reply_result(found, step["moves"][0], step["san"])


def apply_mistake_move(prog, token: str, *, engine_ok: bool = True) -> dict:
    """Validate one move for a 'from your games' deck card.

    A card whose position has a stored verdict on the move is checked by lookup, with no engine;
    otherwise the live check runs (any move whose win% drop is under the game's inaccuracy
    threshold passes) and its verdict is stored. UNRATED, never touches Glicko. A first-try solve
    with no hint is filed as a correct attempt; a retry, a hint or a reveal files a miss.
    """
    puzzle = prog.puzzle
    puzzle.pop("reply", None)
    uci = puzzles_mod.to_uci(puzzle["fen"], token)
    if uci is None:
        return {"correct": False, "is_complete": False, "can_retry": True,
                "source": "your_games", "error": "Illegal or unparseable move."}

    verdict = _mistake_verdict(puzzle, uci, engine_ok=engine_ok)
    if verdict is None:
        return {"correct": False, "is_complete": False, "can_retry": True, "source": "your_games",
                "needs_engine": True, "error": "This card needs the chess engine (Stockfish) to check your move."}
    if not verdict:
        return {"correct": False, "is_complete": False, "can_retry": True,
                "source": "your_games", "error": "Illegal move."}
    solved = puzzle_mistakes.is_solved(puzzle, verdict)
    prog.tried.append({"uci": uci, "fen_before": puzzle["fen"], "correct": solved, "ply_index": 1})

    if solved:
        prog.finished = True
        _record_attempt(prog, solved=prog.first_try, played=uci)
        return {
            "correct": True, "is_complete": True, "source": "your_games",
            "win_swing": round(verdict["win_swing"], 1), "better_move_san": verdict["better_move_san"],
            "is_engine_best": verdict["is_engine_best"],
            **(_external_solution(puzzle) if puzzle.get("external") else {"turned": puzzle.get("turned")}),
        }

    prog.attempts += 1
    prog.failed = True
    _record_attempt(prog, solved=False, played=uci)
    return {
        "correct": False, "is_complete": False, "can_retry": True, "source": "your_games",
        "win_swing": None if verdict["win_swing"] is None else round(verdict["win_swing"], 1),
        "refutation_san": verdict["refutation_san"],
        "refutation_uci": verdict["refutation_uci"],
        "repeat": puzzle_mistakes.repeat_note(puzzle_rating.load_state(), puzzle, uci),
    }


def reveal_mistake(prog) -> dict:
    prog.puzzle.pop("reply", None)
    _record_attempt(prog, solved=False, played=None)
    prog.failed = True
    prog.finished = True
    if prog.puzzle.get("external"):
        return _external_solution(prog.puzzle)
    best_uci = prog.puzzle.get("best_uci")
    best_san = prog.puzzle.get("best_san")
    return {
        "solution_uci": [best_uci] if best_uci else [], "solution_san": [best_san] if best_san else [],
        "turned": prog.puzzle.get("turned"),
    }


def _reply_san(puzzle: dict, ply_index: int, reply_uci: Optional[str]) -> Optional[str]:
    """SAN of the forced opponent reply at `ply_index`, for narration. Best-effort -> None."""
    if not reply_uci:
        return None
    try:
        board = chess.Board(puzzle["fen"])
        for m in puzzle.get("moves", [])[:ply_index]:
            board.push_uci(m)
        return board.san(chess.Move.from_uci(reply_uci))
    except (ValueError, KeyError):
        return None
