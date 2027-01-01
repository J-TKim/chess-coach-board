"""Shared solve orchestration for the puzzle trainer.

The web routes (`routes_puzzles.py`) and the MCP tools (`mcp_server.py`) both drive puzzles through
this one module, so "everything the board does, a tool can do" — they mutate the *same*
`puzzle_session` singleton and apply Glicko exactly the same way. The routes wrap the returned dicts
in `JSONResponse`; the MCP tools return them straight to Claude Code. Keep the logic here HTTP-free
(plain dicts, no FastAPI) so both callers stay thin.

`score_attempt` is the single source of truth for the "does this attempt move the rating?" rule (the
RD-gate + no-hints rule); `apply_solver_moves` runs the per-ply validation loop for a curated
(Lichess) puzzle; `apply_mistake_move` does the engine-threshold check for a "from your games"
position. All best-effort — a puzzle bug must never break the board. Only records that can't be read or
saved raise (`puzzle_rating.StateError`).
"""
from __future__ import annotations

import sys
import threading
import time
from datetime import date
from typing import Callable, Optional

import chess
import chess.engine

from .. import config
from ..insights import explainer, principles, tactic_cards
from ..insights.tagger import NET_LOSS_MIN, legal_prefix, play
from . import engine
from . import lines
from . import puzzle_ahead
from . import puzzle_mistakes
from . import puzzle_rating
from . import puzzle_session
from . import puzzles as puzzles_mod
from .evaluation import MISTAKE_DROP

TACTICS = "tactics"
_GOALS = {"mate": "win", "crushing": "win", "win": "win", "advantage": "advantage"}
_EVEN = 55.0
_AHEAD_LOCK = threading.Lock()


def returning_puzzle(state: dict) -> Optional[dict]:
    today = puzzle_rating._training_day()
    histories: dict[str, list[dict]] = {}
    for entry in state["history"]:
        if not entry.get("theme"):
            histories.setdefault(entry["id"], []).append({"at": entry["date"], "ok": entry["result"] == 1})
    before = puzzle_mistakes.histories_before(histories, today)
    answered = [puzzle_id for puzzle_id, attempts in histories.items() if attempts != before[puzzle_id]]
    dealt = state["tactics_returned"].get(today, [])
    missed_on = {
        puzzle_id: puzzle_mistakes._day(attempts[-1]["at"])
        for puzzle_id, attempts in before.items()
        if attempts and not attempts[-1]["ok"] and (puzzle_id in answered or puzzle_id not in dealt)
    }
    known = {
        puzzle["id"]: puzzle for puzzle in puzzles_mod._merged_pool()
        if puzzle.get("id") in missed_on and puzzle["rating"] <= state["rating"]
    }
    due = sorted(
        (puzzle_id for puzzle_id in known
         if puzzle_mistakes._add_days(missed_on[puzzle_id], puzzle_mistakes._REVIEW_GAP) <= today),
        key=lambda puzzle_id: before[puzzle_id][-1]["at"],
    )
    missed = puzzle_mistakes.missed_today(due, dict.fromkeys(due, TACTICS))
    _, chosen = puzzle_mistakes.next_place(TACTICS, (TACTICS,), missed, histories, today)
    if not chosen:
        return None
    return {**puzzles_mod._with_side(known[chosen]), "returning": missed_on[chosen]}


def next_tactic(
    state: dict, theme: Optional[str], themes: Optional[list[str]], weakness: bool, difficulty: Optional[str],
) -> Optional[dict]:
    plain = not (themes or weakness or difficulty)
    puzzle = (returning_puzzle(state) if plain else None) or puzzles_mod.next_puzzle(
        state["rating"] - 2 * puzzles_mod._BAND,
        themes=themes,
        exclude=state.get("seen_ids", []),
        seed=state.get("user_seed"),
        difficulty=difficulty,
    )
    if not puzzle:
        return None

    def deal(fresh: dict) -> None:
        puzzle_rating.mark_seen(fresh, puzzle["id"])
        if puzzle.get("returning"):
            today = puzzle_rating._training_day()
            fresh["tactics_returned"] = {today: [*fresh["tactics_returned"].get(today, []), puzzle["id"]]}

    puzzle_rating.update_state(deal)
    if themes and not weakness:
        puzzle["theme"] = theme
    puzzle_session.set_current(puzzle)
    return puzzle


def returning_note(puzzle: dict) -> dict:
    if not puzzle.get("returning"):
        return {}
    day = date.fromisoformat(puzzle["returning"])
    return {"repeat": f"You missed this one on {day:%b} {day.day}."}


def store_served(state: dict, puzzle: Optional[dict]) -> dict:
    def deal(fresh: dict) -> dict:
        fresh["aliases"].update(state["aliases"])
        fresh[puzzle_mistakes.QUEUE] = {**state[puzzle_mistakes.QUEUE], **fresh[puzzle_mistakes.QUEUE]}
        if puzzle:
            puzzle_mistakes.mark_mistake_served(fresh, puzzle["key"])
        return fresh

    return puzzle_rating.update_state(deal)


def score_attempt(prog, *, score: float, hinted_or_given: bool, tries: Optional[int] = None) -> dict:
    """Apply one terminal outcome to the Glicko state at most once. Returns a rating summary.

    The single rule for whether an attempt is *rated*: the puzzle's RD is established
    (`< PUZZLE_MAX_RD`), it didn't come back after a miss, no hints were used, and it wasn't a
    hint/give-up reveal. Marks `prog.scored` so a puzzle can move the rating only once.
    """
    puzzle = prog.puzzle
    returning = bool(puzzle.get("returning"))
    rd_ok = float(puzzle.get("rd", 999)) < config.PUZZLE_MAX_RD
    rated = rd_ok and not returning and prog.hints_used == 0 and not hinted_or_given

    def record(state: dict) -> dict:
        summary = puzzle_rating.record_result(
            state,
            puzzle_id=puzzle.get("id", ""),
            puzzle_rating=float(puzzle.get("rating", 1500)),
            puzzle_rd=float(puzzle.get("rd", 60)),
            themes=[] if returning else puzzle.get("themes", []),
            theme=puzzle.get("theme"),
            returning=returning,
            score=score,
            rated=rated,
            tried=prog.tried,
        )
        if tries is not None:
            puzzle_rating.record_tries(state, prog.id, tries, prog.tried)
        return summary

    summary = puzzle_rating.update_state(record)
    prog.scored = True
    return summary


def store_tries(prog, solved: Optional[bool] = None) -> None:
    if prog.scored and not prog.finished:
        puzzle_rating.update_state(
            lambda state: puzzle_rating.record_tries(state, prog.id, prog.attempts, prog.tried, solved)
        )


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
        prog.record_try(uci, fen, result["correct"])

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
        **(returning_note(prog.puzzle) if is_complete or prog.failed else {}),
    }


def clue(puzzle: dict, ply_index: int) -> str:
    moves = puzzle["moves"]
    board = chess.Board(puzzles_mod.position_fen(puzzle, ply_index))
    end = chess.Board(puzzles_mod.position_fen(puzzle, len(moves)))
    move = chess.Move.from_uci(moves[ply_index])
    kind = "a promotion" if move.promotion else f"a {puzzles_mod.move_kind(board, move)}"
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


def _loss(puzzle: dict, board: chess.Board, line: list[chess.Move], win: float, mate: Optional[int]) -> Optional[str]:
    if mate:
        return f"{explainer.side_name(not board.turn, None)} mates in {mate - 1}." if mate > 1 else None
    if play(board, line[:1]).is_capture(line[1]) and principles.line_gain(board, line) <= -NET_LOSS_MIN:
        return None
    if win <= tactic_cards.BALANCED[0]:
        return "Now you are losing."
    goal = next((_GOALS[named] for named in [puzzle.get("goal"), *puzzle["themes"]] if named in _GOALS), None)
    return f"The {goal} is gone." if goal and win <= _EVEN else None


def refutation(prog, uci: str) -> dict:
    tried = prog.tried[-1] if prog.tried else None
    if prog.finished or not tried or tried["correct"] or tried["uci"] != uci:
        return {}
    board = chess.Board(tried["fen_before"])
    played = legal_prefix(board, [uci])
    if not played:
        return {}
    after = play(board, played)
    if after.is_stalemate():
        return {"text": explainer.reply_text(board, played[0], [], None)}
    if after.is_game_over() or not engine.any_free():
        return {}
    try:
        found = engine.analyse(after.fen(), depth=config.SWEEP_DEPTH, persist=True, seconds=1)
    except (OSError, RuntimeError, chess.engine.EngineError):
        return {}
    line = played + legal_prefix(after, found.best.pv_uci)
    win = 100 - found.best.win_percent
    if found.depth < config.SWEEP_DEPTH or len(line) < 2 or win >= tactic_cards.BALANCED[1]:
        return {}
    player = chess.COLOR_NAMES[board.turn]
    text = explainer.sentence(after, line[1], player, explainer.take_back_square(board, line[0]))
    if f"{explainer.STOPS} the mate" in text:
        text = f"{explainer.moved_text(after, line[1], player)}."
    loss = _loss(prog.puzzle, board, line, win, found.best.mate)
    return {"uci": line[1].uci(), "text": f"{text} {loss}" if loss else text}


def _record_attempt(prog, *, solved: bool, played: Optional[str]) -> None:
    if prog.scored:
        return
    secs = round(time.time() - prog.started_at, 1)
    prog.puzzle["attempt"] = puzzle_rating.update_state(lambda state: puzzle_mistakes.record_practice_result(
        state, prog.puzzle["key"], solved=solved, played=played, secs=secs,
    ))
    prog.scored = True


def search_ahead(prog, places: Callable[..., list[puzzle_ahead.Place]], *, free: Callable[[], bool]) -> None:
    with _AHEAD_LOCK:
        if prog.search is not None:
            prog.search.leave()
            prog.search = None
        if prog.stop.is_set():
            return
        search = puzzle_ahead.SearchAhead(lambda: places(prog), prog.stop, free)
        try:
            search.start()
        except RuntimeError as exc:
            print(f"[chess-engine] could not search ahead: {exc!r}", file=sys.stderr, flush=True)
        else:
            prog.search = search


def judged_place(card: dict, best_uci: Optional[str]) -> puzzle_ahead.Place:
    board, state = chess.Board(card["fen"]), puzzle_rating.load_state(read_only=True)
    asked = [
        move for move in board.legal_moves
        if move.uci() != best_uci and puzzle_mistakes.cached_verdict(state, card, move.uci()) is None
    ]
    moves = [move.uci() for move in asked if not play(board, [move]).is_game_over(claim_draw=True)]
    return puzzle_ahead.Place(card["fen"], moves, itself=bool(asked))


def _mistake_answers(puzzle: dict) -> dict[str, dict]:
    best = puzzle.get("best_uci")
    return {best: puzzles_mod.RIGHT} if best else {}


def mistake_ahead(puzzle: dict) -> list[dict]:
    return [{"moves": _mistake_answers(puzzle), "others": None}]


def mistake_places(prog) -> list[puzzle_ahead.Place]:
    puzzle, step = prog.puzzle, prog.puzzle.get("reply")
    reply = [judged_place(step, step["moves"][0])] if step else []
    return [*reply, judged_place(puzzle, puzzle.get("best_uci"))]


def _mistake_verdict(puzzle: dict, uci: str, *, engine_ok: bool) -> Optional[dict]:
    if uci in _mistake_answers(puzzle):
        return puzzle_mistakes._verdict({
            "win_swing": 0.0, "better_move_san": puzzle.get("best_san"), "is_engine_best": True,
        })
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


def reply_verdict(card: dict, uci: str, *, engine_ok: bool) -> Optional[dict]:
    if puzzles_mod.validate_step(card, 0, uci)["correct"]:
        return {"win_swing": 0.0}
    if not engine_ok:
        return None
    try:
        return _mistake_verdict(card, uci, engine_ok=engine_ok)
    except (OSError, RuntimeError, chess.engine.EngineError):
        return None


def judge_reply(card: dict, uci: str, *, engine_ok: bool) -> bool:
    verdict = reply_verdict(card, uci, engine_ok=engine_ok)
    return bool(verdict) and puzzle_mistakes.is_solved(card, verdict)


def store_reply(history: list[dict], attempt: dict, proof: dict) -> None:
    for saved in reversed(history):
        if saved.get("id") == attempt["id"]:
            saved.update(proof)
            return


def store_proof(puzzle: dict, proof: dict) -> None:
    attempt = puzzle["attempt"]
    puzzle_rating.update_state(
        lambda state: store_reply(state["quizzes"][puzzle["source"]][puzzle["id"]]["history"], attempt, proof)
    )
    attempt.update(proof)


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


def _story(puzzle: dict, token: Optional[str]) -> list[str]:
    uci = puzzles_mod.to_uci(puzzle["fen"], token or "")
    if uci is None:
        return []
    board, again = chess.Board(puzzle["fen"]), None
    if puzzle.get("setup_uci"):
        again = explainer.take_back_square(chess.Board(puzzle["prev_fen"]), chess.Move.from_uci(puzzle["setup_uci"]))
    return [explainer.sentence(board, chess.Move.from_uci(uci), chess.COLOR_NAMES[board.turn], again)]


def apply_mistake_move(prog, token: str, *, engine_ok: bool = True) -> dict:
    """Validate one move for a 'from your games' deck card.

    The better move that the card shows always passes. Any other move is checked by lookup, with no
    engine, if the position has a stored verdict on it; otherwise the live check runs (any move whose
    win% drop is under the game's inaccuracy threshold passes) and its verdict is stored. UNRATED,
    never touches Glicko. A first-try solve with no hint is filed as a correct attempt; a retry, a
    hint or a reveal files a miss.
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
        prog.stop.set()
        return {
            "correct": True, "is_complete": True, "source": "your_games",
            "win_swing": round(verdict["win_swing"], 1), "better_move_san": verdict["better_move_san"],
            "is_engine_best": verdict["is_engine_best"], "turned": puzzle.get("turned"),
            "story": _story(puzzle, uci),
        }

    prog.attempts += 1
    prog.failed = True
    _record_attempt(prog, solved=False, played=uci)
    return {
        "correct": False, "is_complete": False, "can_retry": True, "source": "your_games",
        "win_swing": round(verdict["win_swing"], 1),
        "refutation_san": verdict["refutation_san"],
        "refutation_uci": verdict["refutation_uci"],
        "repeat": puzzle_mistakes.repeat_note(puzzle_rating.load_state(read_only=True), puzzle, uci),
    }


def reveal_mistake(prog) -> dict:
    prog.puzzle.pop("reply", None)
    _record_attempt(prog, solved=False, played=None)
    prog.failed = True
    prog.finished = True
    prog.stop.set()
    best_uci = prog.puzzle.get("best_uci")
    best_san = prog.puzzle.get("best_san")
    return {
        "solution_uci": [best_uci] if best_uci else [], "solution_san": [best_san] if best_san else [],
        "turned": prog.puzzle.get("turned"),
        "story": _story(prog.puzzle, best_uci),
    }


def _reply_san(puzzle: dict, ply_index: int, reply_uci: Optional[str]) -> Optional[str]:
    """SAN of the forced opponent reply at `ply_index`, for narration. Best-effort -> None."""
    if not reply_uci:
        return None
    try:
        board = chess.Board(puzzle["fen"])
        for m in puzzle.get("moves", [])[:ply_index]:
            board.push_uci(m)
        return board.san(board.parse_uci(reply_uci))
    except (ValueError, KeyError):
        return None
