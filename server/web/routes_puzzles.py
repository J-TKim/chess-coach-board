"""Puzzle-trainer API routes (all under /api/puzzle).

Sync handlers, like the board routes: selection/validation is pure-Python (engine-free) and the
optional coach spawns `claude -p` in the threadpool. Everything is wrapped so a puzzle bug can
never break the analysis board — a failure returns `{error}` rather than raising. Only records that
can't be read or saved raise (`puzzle_rating.StateError`): the request gets a 500 then, and when it is
sent again it is judged as if it came for the first time. The request middleware already calls
`lifecycle.touch()`, so handlers don't.
"""
from __future__ import annotations

import datetime
import os
import random
import shutil

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from server import config
from server import claude_bridge
from server.core import anthropic_api
from server.core import local_llm
from server.core import note_store
from server.core import puzzle_books
from server.core import puzzle_endgame
from server.core import puzzle_flow
from server.core import puzzle_lines
from server.core import puzzle_mistakes
from server.core import puzzle_photos
from server.core import puzzle_rating
from server.core import puzzle_safety
from server.core import puzzle_scan
from server.core import puzzle_session
from server.core import puzzle_shards
from server.core import puzzle_storm
from server.core import puzzles as puzzles_mod
from server.insights import explainer
from server.web import jobs

router = APIRouter()
_ANALYSIS_BUSY = "A game is being analysed. Try again when it finishes."
_ENDGAME_ENGINE = "Endgames need the chess engine (Stockfish)."
_DRILLS = {drill.SOURCE: drill for drill in (puzzle_scan, puzzle_safety, puzzle_endgame, puzzle_lines)}
_PLACES = {
    "your_games": puzzle_flow.mistake_places,
    **{drill.SOURCE: drill.places for drill in (puzzle_scan, puzzle_safety, puzzle_endgame)},
}
_ELSEWHERE = "Your card went on elsewhere. Go on from here."


def _has_engine() -> bool:
    path = config.STOCKFISH_PATH
    if shutil.which(path):
        return True
    # A full/relative path that exists but which() didn't resolve (e.g. an extension PATHEXT missed,
    # or no exec bit) still counts — the engine pool launches it by path anyway. Detect a path-like
    # string with the OS separators, not a literal "/" (Windows uses "\\", which the old check missed
    # so a managed C:\...\stockfish.exe read as "no engine" and disabled From-your-games/interleave).
    looks_like_path = os.sep in path or bool(os.altsep and os.altsep in path)
    return bool(looks_like_path and os.path.exists(path))


def _engine_free() -> bool:
    return _has_engine() and jobs.status()["status"] != "pending"


def _search_ahead(prog) -> None:
    if _engine_free():
        puzzle_flow.search_ahead(prog, _PLACES[prog.puzzle["source"]], free=_engine_free)


def _has_llm() -> bool:
    return bool(local_llm.is_enabled() or anthropic_api.is_enabled() or shutil.which("claude"))


def _disabled() -> JSONResponse:
    return JSONResponse({"error": "Puzzle mode is disabled."}, status_code=404)


@router.get("/puzzle/config")
def puzzle_config() -> dict:
    """Gate the frontend: whether puzzles exist + the user's rating/streak + engine/LLM presence."""
    if not config.PUZZLES_ENABLED:
        return {"enabled": False}
    state = puzzle_rating.load_state()
    books = puzzle_books.overview(state)
    return {
        "enabled": bool(puzzles_mod._baseline()),
        "your_rating": int(round(state["rating"])),
        "rd": int(round(state["rd"])),
        "streak": state.get("streak", 0),
        "best_streak": state.get("best_streak", 0),
        "daily_streak": puzzle_rating.effective_daily_streak(state),
        "best_daily_streak": state.get("best_daily_streak", 0),
        "storm_high": state.get("storm_high", 0),
        "storm_best_combo": state.get("storm_best_combo", 0),
        "storm_duration": config.PUZZLE_STORM_DURATION,
        "themes_available": puzzles_mod.available_themes(),
        "has_engine": _has_engine(),
        "has_llm": _has_llm(),
        "deck": puzzle_mistakes.deck_status(state),
        **({"books": {"done": books["done"], "total": books["total"]}} if books["total"] else {}),
    }


def _nothing_to_serve(state: dict) -> JSONResponse:
    status = puzzle_mistakes.deck_status(state)
    if not status["cards"]:
        return JSONResponse(
            {"empty": "No mistake puzzles yet - analyse some of your games first.", "deck": status}
        )
    after = f" The next card comes back on {status['next_due']}." if status["next_due"] else ""
    return JSONResponse({"empty": f"Nothing is due today.{after}", "deck": status})


def _setup(puzzle: dict) -> dict:
    known = puzzle.get("setup_uci") and puzzle.get("prev_fen")
    return {
        "setup_move": puzzle["setup_uci"] if known else None,
        "setup_san": puzzle.get("setup_san") if known else None,
    }


def _mistake_puzzle_response(state: dict, branch: tuple[str | None, list[str]] | None = None) -> JSONResponse:
    """Serve the next card of the 'from your games' deck (P3): due cards, then new ones."""
    puzzle = puzzle_mistakes.next_mistake_puzzle(state, branch=branch)
    if not puzzle:
        state = puzzle_flow.store_served(state, None)
        if branch:
            return JSONResponse(
                {"empty": "No positions left in this branch today.", "deck": puzzle_mistakes.deck_status(state)}
            )
        return _nothing_to_serve(state)
    return _serve_mistake(state, puzzle)


def _serve_mistake(state: dict, puzzle: dict) -> JSONResponse:
    # Remember it so the next pick/skip serves a different position.
    state = puzzle_flow.store_served(state, puzzle)
    _search_ahead(puzzle_session.set_current(puzzle))
    # Play in the opponent's preceding move (when we could reconstruct it) so the solver sees the
    # move that created the position, exactly like a curated puzzle's setup move. `solve_fen` stays
    # the mistake position (the engine validates from `puzzle["fen"]`, which is unchanged).
    setup = _setup(puzzle)
    return JSONResponse({
        "id": puzzle["id"],
        "source": "your_games",
        "fen": puzzle["prev_fen"] if setup["setup_move"] else puzzle["fen"],
        "solve_fen": puzzle["fen"],  # the mistake position the solver actually answers from
        **setup,
        "side_to_move": puzzle.get("side_to_move", "white"),
        "themes": puzzle.get("motifs", []),
        "your_rating": int(round(state["rating"])),
        "game_url": puzzle.get("game_url"),
        # The move the player actually made in that game — shown as a grey "you played" arrow.
        "played_uci": puzzle.get("played_uci"),
        "played_san": puzzle.get("played_san"),
        # Replay-link + badge metadata.
        "game_id": puzzle.get("game_id"),
        "reviewed_side": puzzle.get("reviewed_side"),
        "ply": puzzle.get("ply"),
        # How much win% the original mistake cost — shown small in the badge for context.
        "win_drop": round(float(puzzle.get("win_drop", 0.0) or 0.0), 1),
        "games": puzzle.get("games", 1),
        "dates": puzzle.get("dates", []),
        "ahead": puzzle_flow.mistake_ahead(puzzle),
        "deck": puzzle.get("deck"),
        "badge": {
            "white": puzzle.get("white"),
            "black": puzzle.get("black"),
            "speed": puzzle.get("speed"),
            "date": puzzle.get("date"),
        },
    })


def _scan_puzzle_response(state: dict) -> JSONResponse:
    today = config.training_day(puzzle_scan._now())
    puzzle = puzzle_scan.next_card(state, today)
    if puzzle is None:
        day = puzzle_scan.day_status(state)
        if not day["total"]:
            return JSONResponse(
                {"empty": "No Tactic or not? cards yet - analyse some of your rapid games first.", "day": day}
            )
        return JSONResponse(
            {"empty": f"Today's {day['total']} cards are done. {day['text']}. New cards come tomorrow.", "day": day}
        )
    total = len(puzzle_scan.today_cards(state, today))
    puzzle_rating.update_state(lambda fresh: puzzle_scan._queue(fresh, puzzle_scan.QUEUE, today, total))
    _search_ahead(puzzle_session.set_current(puzzle))
    return JSONResponse(puzzle_scan.served(puzzle, state))


def _safety_puzzle_response(state: dict) -> JSONResponse:
    today = config.training_day(puzzle_safety._now())
    puzzle = puzzle_safety.next_card(state, today)
    if puzzle is None:
        return JSONResponse(
            {"empty": "No Safety cards yet - analyse some of your rapid games first.", "day": puzzle_safety.day_status(state)}
        )
    goal = puzzle_safety.daily_goal()
    puzzle_rating.update_state(lambda fresh: puzzle_scan._queue(fresh, puzzle_safety.QUEUE, today, goal))
    _search_ahead(puzzle_session.set_current(puzzle))
    return JSONResponse(puzzle_safety.served(puzzle, state))


def _endgame_error(prog=None) -> str | None:
    if prog is not None and prog is not puzzle_session.get_current():
        return "No active puzzle (load one first)."
    if jobs.status()["status"] == "pending":
        return _ANALYSIS_BUSY
    if not _has_engine():
        return _ENDGAME_ENGINE
    return None


@router.get("/puzzle/next")
def puzzle_next(
    theme: str | None = None,
    difficulty: str | None = None,
    weakness: bool = False,
    source: str = "lichess",
    side: str | None = None,
    moves: str | None = None,
    chapter: str | None = None,
) -> JSONResponse:
    """Select a puzzle a little below the user's rating; auto-play the setup move.

    The solution stands only in `ahead`: the answers to the right moves at every own place, so that the page can show
    one at once. The page shows nothing of it before the move.
    `weakness=1` biases selection toward the player's weak themes (game history + puzzle stats),
    overriding an explicit `theme`. `source=your_games` serves an engine-validated position from one
    of the player's own past games instead (unrated). With it, `side` and `moves` (uci, separated by
    commas) serve only the positions of that opening branch. `source=books` serves the next problem of
    the user's own problem sets, from `chapter` when it is given. The resolved themes are echoed as
    `trained_themes`. Without a theme, a weakness or a difficulty, missed puzzles come back among the
    first ten of the day.
    """
    if not config.PUZZLES_ENABLED:
        return _disabled()
    if source == puzzle_endgame.SOURCE:
        if error := _endgame_error():
            return JSONResponse({"error": error}, status_code=409)
        state = puzzle_rating.load_state(read_only=True)
        puzzle = puzzle_endgame.next_card(state)
        if puzzle is None:
            return JSONResponse({"empty": "No endgames due. Analyse more rapid games or try again later."})
        _search_ahead(puzzle_session.set_current(puzzle))
        return JSONResponse(puzzle_endgame.served(puzzle, state))
    state = puzzle_rating.load_state()
    if source == "your_games":
        return _mistake_puzzle_response(state, (side, moves.split(",")) if moves else None)
    if source == puzzle_scan.SOURCE:
        return _scan_puzzle_response(state)
    if source == puzzle_safety.SOURCE:
        return _safety_puzzle_response(state)
    if source == puzzle_books.SOURCE:
        return _books_puzzle_response(state, chapter)
    if source == puzzle_lines.SOURCE:
        puzzle_shards.ensure_all_bands()
        puzzle = puzzle_lines.next_card(state)
        loading = puzzle_lines.ensure_games()
        if puzzle is None:
            return JSONResponse({"error": puzzle_lines.LOADING if loading else puzzle_lines.UNREACHABLE})
        puzzle_session.set_current(puzzle)
        return JSONResponse(puzzle_lines.served(puzzle, state))
    # Occasionally swap a curated tactic for one the player missed in an own game (Settings-toggleable), so
    # the trainer surfaces real weaknesses without them switching source. Only when the engine is present
    # (mistake puzzles validate live) and such a card is waiting; a difficulty override means the user is
    # steering the curated stream, so leave it alone.
    if (
        config.PUZZLE_MISTAKE_INTERLEAVE
        and difficulty is None
        and theme is None
        and random.random() < config.PUZZLE_MISTAKE_INTERLEAVE_PROB
        and _has_engine()
        and (puzzle := puzzle_scan.next_missed_tactic(state))
    ):
        return _serve_mistake(state, puzzle)
    if weakness:
        themes = puzzles_mod.weakness_themes(state) or None
    else:
        themes = [t.strip() for t in theme.split(",") if t.strip()] if theme else None
    puzzle = puzzle_flow.next_tactic(state, theme, themes, weakness, difficulty)
    if not puzzle:
        return JSONResponse({"error": "No puzzles available."}, status_code=404)

    return JSONResponse({
        "id": puzzle["id"],
        "fen": puzzle["fen"],
        "setup_move": puzzle["moves"][0] if puzzle.get("moves") else None,
        "solve_fen": puzzle.get("solve_fen"),
        "side_to_move": puzzle.get("side_to_move", "white"),
        "themes": puzzle.get("themes", []),
        "rating": int(round(float(puzzle.get("rating", 1500)))),
        "your_rating": int(round(state["rating"])),
        "game_url": puzzle.get("game_url"),
        "trained_themes": themes or [],
        "ahead": puzzles_mod.answers_ahead(puzzle, 1),
    })


def _books_puzzle_response(state: dict, chapter: str | None) -> JSONResponse:
    if not puzzle_books.overview(state)["total"]:
        return JSONResponse({"error": puzzle_books.MISSING}, status_code=404)
    puzzle = puzzle_books.next_card(state, chapter, puzzle_session.get_current())
    if puzzle is None:
        return JSONResponse({"empty": puzzle_books.ALL_SOLVED})
    puzzle_rating.update_state(lambda state: state.update(books_open=puzzle["id"]))
    puzzle_session.set_current(puzzle)
    return JSONResponse({
        **puzzle_books.served(puzzle, state), "fen": puzzle["fen"], "solve_fen": puzzle["fen"],
        "ahead": puzzle_books.ahead(puzzle, 0),
    })


@router.get("/puzzle/books")
def puzzle_books_overview() -> JSONResponse:
    if not config.PUZZLES_ENABLED:
        return _disabled()
    overview = puzzle_books.overview(puzzle_rating.load_state(read_only=True))
    return JSONResponse({**overview, "photos": True} if puzzle_photos.enabled() else overview)


def _missing_photo() -> JSONResponse:
    return JSONResponse({"error": "Photo not found."}, status_code=404)


@router.post("/puzzle/books/photos")
async def puzzle_books_upload(request: Request) -> JSONResponse:
    if not config.PUZZLES_ENABLED:
        return _disabled()
    if not puzzle_photos.enabled():
        return _missing_photo()
    if not request.headers.get("content-type", "").lower().startswith("image/"):
        return JSONResponse({"error": "Choose an image file."}, status_code=415)
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > puzzle_photos.MAX_BYTES:
            return JSONResponse({"error": "Choose a photo of 25 MB or less."}, status_code=413)
        data.extend(chunk)
    if not data:
        return JSONResponse({"error": "Choose a photo that is not empty."}, status_code=400)
    return JSONResponse({"id": await run_in_threadpool(puzzle_photos.store, data)})


@router.get("/puzzle/books/photos/{id}")
def puzzle_books_photo(id: str) -> JSONResponse:
    if not config.PUZZLES_ENABLED:
        return _disabled()
    state = puzzle_photos.state(id)
    return JSONResponse(state) if state else _missing_photo()


class PhotoBoard(BaseModel):
    number: str
    fen: str


class PhotoAddBody(BaseModel):
    boards: list[PhotoBoard]


@router.post("/puzzle/books/photos/{id}/add")
def puzzle_books_add(id: str, body: PhotoAddBody) -> JSONResponse:
    if not config.PUZZLES_ENABLED:
        return _disabled()
    try:
        state = puzzle_photos.add(id, body.model_dump()["boards"])
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except RuntimeError as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    return JSONResponse(state) if state else _missing_photo()


def _open_or_next_mistake(state: dict) -> dict | None:
    prog = puzzle_session.get_current()
    if prog is not None and prog.puzzle.get("source") == "your_games" and not prog.finished:
        return prog.puzzle
    return puzzle_mistakes.next_mistake_puzzle(state)


def _preview_response(source: str, state: dict) -> dict:
    if source == "your_games":
        puzzle = _open_or_next_mistake(state)
        card = puzzle and {**puzzle, **_setup(puzzle)}
    elif drill := _DRILLS.get(source):
        puzzle = drill.next_card(state)
        card = puzzle and drill.served(puzzle, state)
    else:
        return {}
    if not card:
        return {} if source == puzzle_lines.SOURCE else {"empty": True}
    return {
        "fen": card.get("solve_fen") or card["fen"],
        "last_move": card.get("setup_move"),
        "side_to_move": card["side_to_move"],
    }


@router.get("/puzzle/preview")
def puzzle_preview(source: str = "lichess") -> dict:
    if not config.PUZZLES_ENABLED or not os.path.exists(puzzle_rating._state_path()):
        return {}
    try:
        return _preview_response(source, puzzle_rating.load_state(read_only=True))
    except Exception:
        return {}


class MoveBody(BaseModel):
    id: str
    uci: str
    secs: float | None = None
    reply: bool = False
    sent: float | None = None
    fen: str | None = None


class AnswerBody(BaseModel):
    id: str
    call: str
    square: str | None = None
    uci: str | None = None
    sent: float | None = None


def _already_sent(asked: dict) -> str:
    if uci := asked["uci"]:
        return f"Your move {uci[:2]}–{uci[2:]} was already sent. Play it again to see the answer."
    answer = ", ".join(filter(None, (asked["call"].replace("_", " ").capitalize(), asked["square"])))
    return f"Your answer “{answer}” was already sent. Give it again to see the result."


def _once(prog, body: MoveBody | AnswerBody | PuzzleIdBody, judge) -> Response:
    asked = body.model_dump(exclude={"secs"})
    with prog.all_or_nothing():
        if body.sent in prog.answers:
            earlier, answer = prog.answers[body.sent]
            if earlier != asked:
                return JSONResponse({"error": _already_sent(earlier)}, status_code=409)
            return Response(answer, media_type="application/json")
        response = judge(prog, body)
        if body.sent is not None and response.status_code == 200:
            prog.answers[body.sent] = asked, response.body
        return response


def _mistake_move(prog, uci: str, reply: bool = False) -> JSONResponse:
    """Validate a move for a 'from your games' deck card (multi-solution, unrated)."""
    if reply:
        result = puzzle_flow.apply_reply(prog, uci, engine_ok=_engine_free())
        if result.get("error"):
            return JSONResponse(result, status_code=400)
        _search_ahead(prog)
        return JSONResponse(result)
    result = puzzle_flow.apply_mistake_move(prog, uci, engine_ok=_has_engine())
    if result["is_complete"]:
        result["lesson"] = note_store.coach_title(prog.puzzle["key"])
    if _engine_free():
        result.update(puzzle_flow.offer_reply(prog, result))
    if result.get("phase") == "prove":
        _search_ahead(prog)
    return JSONResponse(result, status_code=409 if result.get("needs_engine") else 200)


@router.post("/puzzle/move")
def puzzle_move(body: MoveBody) -> Response:
    """Validate the solver's move at the current step; advance, fail, or complete the puzzle."""
    if not config.PUZZLES_ENABLED:
        return _disabled()
    prog = puzzle_session.get_current()
    if prog is None or prog.id != body.id:
        return JSONResponse({"error": "No active puzzle (load one first)."}, status_code=409)
    return _once(prog, body, _judge_move)


def _place_fen(prog, reply: bool) -> str:
    puzzle, source = prog.puzzle, prog.puzzle.get("source")
    if source == "your_games":
        return puzzle.get("reply", {"fen": ""})["fen"] if reply else puzzle["fen"]
    if source == puzzle_endgame.SOURCE:
        return puzzle["board"].fen()
    if source == puzzle_safety.SOURCE:
        return puzzle["proof_fen"] if puzzle["phase"] == puzzle_safety.PROVE else ""
    if source == puzzle_scan.SOURCE and puzzle["phase"] not in (puzzle_scan.LINE, puzzle_scan.PROVE):
        return ""
    return puzzles_mod.position_fen(puzzle, prog.ply_index)


def _played_elsewhere(prog, body: MoveBody) -> JSONResponse | None:
    if body.fen is None:
        return None
    puzzle, played_from = prog.puzzle, body.fen.split()[:2]
    if _place_fen(prog, body.reply).split()[:2] == played_from:
        return None
    for ply in range(puzzle.get("start", 1), prog.ply_index, 2):
        recorded = puzzles_mod.right_answers(puzzle, ply).get(body.uci)
        if recorded and puzzles_mod.position_fen(puzzle, ply).split()[:2] == played_from:
            return JSONResponse(recorded)
    return JSONResponse({"error": _ELSEWHERE, "elsewhere": True}, status_code=409)


def _judge_move(prog, body: MoveBody) -> JSONResponse:
    if answer := _played_elsewhere(prog, body):
        return answer
    if prog.puzzle.get("source") == "your_games":
        return _mistake_move(prog, body.uci, body.reply)
    if prog.puzzle.get("source") == puzzle_endgame.SOURCE:
        with prog.puzzle["lock"]:
            if error := _endgame_error(prog):
                return JSONResponse({"error": error}, status_code=409)
            try:
                result = puzzle_endgame.apply_move(prog, body.uci, body.secs, guard=_endgame_error)
            except (OSError, RuntimeError):
                return JSONResponse({"error": _ENDGAME_ENGINE}, status_code=409)
        if "move_index" in result:
            _search_ahead(prog)
        return JSONResponse(result, status_code=409 if result.get("conflict") else 200)
    if prog.puzzle.get("source") == puzzle_scan.SOURCE:
        result = puzzle_scan.apply_move(prog, body.uci, engine_ok=_has_engine())
        if "opponent_reply_uci" in result:
            _search_ahead(prog)
        return JSONResponse(result, status_code=409 if result.get("needs_engine") else 200)
    if prog.puzzle.get("source") == puzzle_lines.SOURCE:
        return JSONResponse({"error": "Answer by tapping squares."}, status_code=400)
    if prog.puzzle.get("source") == puzzle_books.SOURCE:
        return JSONResponse(puzzle_books.apply_move(prog, body.uci))
    if prog.puzzle.get("source") == puzzle_safety.SOURCE:
        result = puzzle_safety.apply_move(prog, body.uci, engine_ok=_engine_free())
        return JSONResponse(result, status_code=400 if result.get("error") else 200)

    result = puzzles_mod.validate_step(prog.puzzle, prog.ply_index, body.uci)
    moves = prog.puzzle.get("moves", [])
    # Remember what was tried (and from where) so the coach can analyse it, engine-grounded.
    prog.record_try(body.uci, puzzles_mod.position_fen(prog.puzzle, prog.ply_index), result["correct"])

    if not result["correct"]:
        prog.attempts += 1
        summary = None
        # The first wrong move costs the rating (Lichess-style), but we do NOT reveal the solution:
        # the user can keep trying, or press "Show solution". So no expected/solution in the response.
        if prog.scored:
            puzzle_flow.store_tries(prog)
        else:
            prog.failed = True
            summary = puzzle_flow.score_attempt(prog, score=0.0, hinted_or_given=False, tries=prog.attempts)
        return JSONResponse({
            "correct": False, "is_complete": False, "can_retry": True, "rating": summary,
            "clue": puzzle_flow.clue(prog.puzzle, prog.ply_index),
        })

    if result["is_complete"]:
        puzzle_flow.store_tries(prog, solved=True)
        prog.finished = True
        summary = None
        if not prog.scored:
            solved_clean = not prog.failed and prog.hints_used == 0
            summary = puzzle_flow.score_attempt(
                prog,
                score=1.0 if solved_clean else 0.0,
                hinted_or_given=prog.hints_used > 0,
            )
        return JSONResponse({
            "correct": True, "is_complete": True, "rating": summary, **puzzle_flow.returning_note(prog.puzzle),
        })

    puzzle_flow.store_tries(prog)
    # Correct but more to come: skip past the solver move + the forced opponent reply.
    prog.ply_index += 2
    return JSONResponse({
        "correct": True,
        "is_complete": False,
        "opponent_reply_uci": result.get("opponent_reply_uci"),
    })


class DroppedBody(BaseModel):
    id: str
    uci: str


@router.post("/puzzle/dropped")
def puzzle_dropped(body: DroppedBody) -> JSONResponse:
    if not config.PUZZLES_ENABLED:
        return _disabled()
    prog = puzzle_session.get_current()
    search = prog.search if prog is not None and prog.id == body.id and not prog.judging.locked() else None
    if search is not None:
        search.first(body.uci)
    return JSONResponse({})


class PuzzleIdBody(BaseModel):
    id: str
    sent: float | None = None


class WaitingBody(BaseModel):
    moves: list[MoveBody | PuzzleIdBody]


@router.post("/puzzle/moves")
def puzzle_moves(body: WaitingBody) -> Response:
    answer: Response = JSONResponse({})
    for asked in body.moves:
        if isinstance(asked, PuzzleIdBody):
            puzzle_hint(asked)
            continue
        answer = puzzle_move(asked)
        if answer.status_code != 200:
            break
    return answer


@router.get("/puzzle/refutation")
def puzzle_refutation(id: str, uci: str) -> JSONResponse:
    if not config.PUZZLES_ENABLED:
        return _disabled()
    prog = puzzle_session.get_current()
    if prog is None or prog.id != id or prog.puzzle.get("source") not in (None, puzzle_books.SOURCE) or not _engine_free():
        return JSONResponse({})
    return JSONResponse(puzzle_flow.refutation(prog, uci))


def _judge_call(prog, body: AnswerBody) -> JSONResponse:
    if prog.puzzle["source"] == puzzle_scan.SOURCE:
        result = puzzle_scan.answer(prog, body.call, engine_ok=_engine_free())
        if prog.puzzle["expected"] == puzzle_scan.NO_TACTIC and not result.get("error"):
            _search_ahead(prog)
    elif prog.puzzle["source"] == puzzle_safety.SOURCE:
        result = puzzle_safety.answer(prog, body.call, body.square, engine_ok=_engine_free())
    else:
        result = puzzle_lines.answer(prog, body.call, body.uci)
    return JSONResponse(result, status_code=400 if result.get("error") else 200)


@router.post("/puzzle/answer")
def puzzle_answer(body: AnswerBody) -> Response:
    if not config.PUZZLES_ENABLED:
        return _disabled()
    prog = puzzle_session.get_current()
    calls = (puzzle_scan.SOURCE, puzzle_safety.SOURCE, puzzle_lines.SOURCE)
    if prog is None or prog.id != body.id or prog.puzzle.get("source") not in calls:
        return JSONResponse(
            {"error": "No active Tactic or not?, Safety or Line vision card (load one first)."}, status_code=409,
        )
    return _once(prog, body, _judge_call)


@router.post("/puzzle/hint")
def puzzle_hint(body: PuzzleIdBody) -> Response:
    """Reveal the piece to move at the current step (and make the attempt unrated)."""
    if not config.PUZZLES_ENABLED:
        return _disabled()
    prog = puzzle_session.get_current()
    if prog is None or prog.id != body.id:
        return JSONResponse({"error": "No active puzzle."}, status_code=409)
    return _once(prog, body, _hint)


def _hint(prog, body: PuzzleIdBody) -> JSONResponse:
    # "From your games" mistake puzzles have no forced `moves` line — hint the engine's best move
    # (from the original analysis) instead. They're already unrated, so no rating consequence.
    if prog.puzzle.get("source") == puzzle_scan.SOURCE:
        return JSONResponse({"error": "Tactic or not? has no hints."}, status_code=400)
    if prog.puzzle.get("source") == puzzle_endgame.SOURCE:
        return JSONResponse({"error": "Endgames have no hints."}, status_code=400)
    if prog.puzzle.get("source") == puzzle_safety.SOURCE:
        return JSONResponse({"error": "Safety has no hints."}, status_code=400)
    if prog.puzzle.get("source") == puzzle_lines.SOURCE:
        return JSONResponse({"error": "Line vision has no hints."}, status_code=400)
    if prog.puzzle.get("source") == "your_games":
        best = prog.puzzle.get("best_uci")
        if not best:
            return JSONResponse({"error": "No hint available for this position."}, status_code=400)
        prog.hints_used += 1
        return JSONResponse({"from_square": best[:2], "rated": False})
    moves = prog.puzzle.get("moves", [])
    if prog.ply_index >= len(moves):
        return JSONResponse({"error": "Nothing to hint."}, status_code=400)
    prog.hints_used += 1
    expected = moves[prog.ply_index]
    return JSONResponse({"from_square": expected[:2], "rated": False})


@router.post("/puzzle/giveup")
def puzzle_giveup(body: PuzzleIdBody) -> Response:
    """Reveal the full remaining solution and score the puzzle 0 (unrated)."""
    if not config.PUZZLES_ENABLED:
        return _disabled()
    prog = puzzle_session.get_current()
    if prog is None or prog.id != body.id:
        return JSONResponse({"error": "No active puzzle."}, status_code=409)
    return _once(prog, body, _give_up)


def _give_up(prog, body: PuzzleIdBody) -> JSONResponse:
    if prog.puzzle.get("source") == "your_games":
        return JSONResponse({**puzzle_flow.reveal_mistake(prog), "lesson": note_store.coach_title(prog.puzzle["key"])})
    if prog.puzzle.get("source") == puzzle_endgame.SOURCE:
        return JSONResponse({"error": "Endgames have no fixed solution."}, status_code=400)
    if prog.puzzle.get("source") == puzzle_scan.SOURCE:
        shown = puzzle_scan.reveal(prog)
        return JSONResponse(shown, status_code=400 if shown.get("error") else 200)
    if prog.puzzle.get("source") == puzzle_safety.SOURCE:
        if prog.puzzle["phase"] == puzzle_safety.ASK:
            return JSONResponse({"error": "Answer with Safe or Unsafe."}, status_code=400)
        return JSONResponse(puzzle_safety.finish(prog))
    if prog.puzzle.get("source") == puzzle_lines.SOURCE:
        return JSONResponse({"error": prog.puzzle["question"]}, status_code=400)
    if prog.puzzle.get("source") == puzzle_books.SOURCE:
        return JSONResponse(puzzle_books.reveal(prog))

    if not prog.scored:
        prog.failed = True
        puzzle_flow.score_attempt(prog, score=0.0, hinted_or_given=True)
    else:
        puzzle_flow.store_tries(prog, solved=False)
    prog.finished = True
    moves = prog.puzzle.get("moves", [])
    return JSONResponse({
        "solution_uci": moves[prog.ply_index:],
        "solution_san": puzzles_mod.solution_san(prog.puzzle),
        **puzzle_flow.returning_note(prog.puzzle),
    })


@router.get("/puzzle/day")
def puzzle_day(day: str | None = None):
    if not config.PUZZLES_ENABLED:
        return _disabled()
    if day is None:
        training_day = config.training_day(datetime.datetime.now().astimezone())
    else:
        try:
            training_day = datetime.date.fromisoformat(day)
            if training_day.isoformat() != day:
                raise ValueError
        except ValueError:
            return JSONResponse({"error": "Expected day in YYYY-MM-DD format."}, status_code=400)
    state = puzzle_rating.load_state(read_only=True)
    result = {
        "day": training_day.isoformat(),
        "scan": puzzle_scan.day_status(state, training_day),
        "safety": puzzle_safety.day_status(state, training_day),
    }
    goals = {}
    for drill in (puzzle_endgame, puzzle_lines):
        status = drill.day_status(state, training_day)
        if status["done"]:
            result[drill.SOURCE] = status
        else:
            goals[drill.SOURCE] = status["goal"]

    entries = [entry for entry in state["history"] if puzzle_mistakes._day(entry["date"]) == result["day"]]
    firsts = {}
    for entry in sorted(entries, key=lambda e: puzzle_mistakes._moment(e["date"])):
        firsts.setdefault(entry["id"], entry)
    goal = puzzles_mod.daily_goal()
    answered = [first for first in firsts.values() if first.get("theme") is None]
    if answered:
        clean = sum(1 for first in answered if first["result"] == 1)
        result["tactics"] = puzzle_safety.format_goal(len(answered), goal, clean)
    else:
        goals["tactics"] = goal
    result["goals"] = goals
    result["your_games"] = puzzle_mistakes.day_status(state, today=result["day"])
    if day is None:
        result["daily_streak"] = puzzle_rating.effective_daily_streak(state, today=result["day"])
        result["best_daily_streak"] = state.get("best_daily_streak", 0)
    return result


@router.get("/puzzle/state")
def puzzle_state() -> dict:
    """Rating curve + per-theme stats for a stats card."""
    state = puzzle_rating.load_state()
    return {
        "rating": int(round(state["rating"])),
        "rd": int(round(state["rd"])),
        "streak": state.get("streak", 0),
        "best_streak": state.get("best_streak", 0),
        "daily_streak": puzzle_rating.effective_daily_streak(state),
        "best_daily_streak": state.get("best_daily_streak", 0),
        "by_theme": state.get("by_theme", {}),
        # The "Work on" list: only trainable motifs (metadata tags like master/oneMove filtered out).
        "weak_themes": puzzles_mod.weak_theme_stats(state.get("by_theme", {})),
        "history": state.get("history", [])[-50:],
        "deck": puzzle_mistakes.stats(state),
        "endgame": puzzle_endgame.stats(state),
        "scan": puzzle_scan.stats(state),
        "safety": puzzle_safety.stats(state),
        "lines": puzzle_lines.stats(state),
    }


@router.get("/puzzle/current")
def puzzle_current() -> JSONResponse:
    """The in-progress puzzle, so a browser reload can resume the same puzzle at the same spot.

    Returns the position the solver is currently facing (the forced line replayed up to the current
    ply), the opponent's move that led to it and the solving colour. `ahead` has the answers to the right
    moves from here on, as in `/puzzle/next`.
    `{active: false}` if nothing is in progress (e.g. the server restarted) -> the frontend just loads
    a fresh puzzle.
    """
    if not config.PUZZLES_ENABLED:
        return JSONResponse({"active": False})
    prog = puzzle_session.get_current()
    if prog is None:
        return JSONResponse({"active": False})
    p = prog.puzzle
    if p.get("source") in _DRILLS:
        return JSONResponse({"active": False})
    state = puzzle_rating.load_state()

    if p.get("source") == "your_games":
        return JSONResponse({
            "active": True,
            "finished": prog.finished,
            "source": "your_games",
            "id": p.get("id"),
            "fen": p.get("fen"),  # the mistake position is the solve position (no forced line)
            **_setup(p),
            "side_to_move": p.get("side_to_move", "white"),
            "themes": p.get("motifs", []),
            "your_rating": int(round(state["rating"])),
            "failed": prog.failed,
            "hinted": prog.hints_used > 0,
            "played_uci": p.get("played_uci"),
            "played_san": p.get("played_san"),
            "game_url": p.get("game_url"),
            "game_id": p.get("game_id"),
            "reviewed_side": p.get("reviewed_side"),
            "ply": p.get("ply"),
            "win_drop": round(float(p.get("win_drop", 0.0) or 0.0), 1),
            "games": p.get("games", 1),
            "dates": p.get("dates", []),
            "ahead": puzzle_flow.mistake_ahead(p),
            "badge": {
                "white": p.get("white"), "black": p.get("black"),
                "speed": p.get("speed"), "date": p.get("date"),
            },
        })

    if p.get("source") == puzzle_books.SOURCE:
        reply = p["moves"][prog.ply_index - 1] if prog.ply_index else None
        return JSONResponse({
            "active": True,
            "finished": prog.finished,
            **puzzle_books.served(p, state),
            "fen": puzzles_mod.position_fen(p, prog.ply_index),
            "setup_move": reply,
            "setup_san": puzzle_flow._reply_san(p, prog.ply_index - 1, reply),
            "failed": prog.failed,
            "hinted": prog.hints_used > 0,
            "ahead": puzzle_books.ahead(p, prog.ply_index),
        })

    enriched = puzzles_mod._with_side(p)  # gives the solver's colour
    setup_move = p["moves"][prog.ply_index - 1] if p.get("moves") else None
    return JSONResponse({
        "active": True,
        "finished": prog.finished,
        "id": p.get("id"),
        "fen": puzzles_mod.position_fen(p, prog.ply_index),  # the spot to resume at
        "setup_move": setup_move,
        "setup_san": puzzle_flow._reply_san(p, prog.ply_index - 1, setup_move),
        "side_to_move": enriched.get("side_to_move", "white"),
        "themes": p.get("themes", []),
        "rating": int(round(float(p.get("rating", 1500)))),
        "your_rating": int(round(state["rating"])),
        "failed": prog.failed,
        "hinted": prog.hints_used > 0,
        "game_url": p.get("game_url"),
        "ahead": puzzles_mod.answers_ahead(p, prog.ply_index),
    })


class ExplainBody(BaseModel):
    id: str
    outcome: str  # solved_first_try | solved_with_hints | failed
    your_move: str | None = None
    ply_index: int | None = None


@router.post("/puzzle/explain")
def puzzle_explain(body: ExplainBody) -> JSONResponse:
    """The puzzle coach: name the motif (solved) or refute the user's move then teach (failed)."""
    if not config.PUZZLES_ENABLED:
        return _disabled()
    prog = puzzle_session.get_current()
    current = prog if prog is not None and prog.id == body.id else None
    puzzle = current.puzzle if current is not None else puzzle_books.find(body.id) or puzzles_mod.get_puzzle(body.id)
    if not puzzle:
        return JSONResponse({"error": "Unknown puzzle."}, status_code=404)
    tried = current.tried if current is not None else None
    # The position the follow-up chat should ground on: the solve position (mistake puzzles have
    # no forced line, so `fen` is it). `session_id` lets the chat thread onto this explanation.
    chat_fen = puzzle.get("solve_fen") or puzzle.get("fen")
    if body.outcome == "failed" and body.your_move and body.ply_index:
        tried = puzzles_mod.tried_moves(puzzle, body.ply_index, body.your_move)
        chat_fen = puzzles_mod.position_fen(puzzle, body.ply_index)
    try:
        result = claude_bridge.explain_puzzle(
            puzzle, body.outcome, your_move=body.your_move, tried=tried
        )
    except claude_bridge.ChatError as exc:
        return JSONResponse({"error": str(exc)}, status_code=503)
    return JSONResponse({
        "answer": result.get("answer", ""),
        "session_id": result.get("session_id"),
        "chat_fen": chat_fen,
    })


# --- Puzzle storm (timed rush, P4) --------------------------------------------------------------
# Unrated: reuses the tactic selection + shared session but never touches Glicko.


@router.post("/puzzle/storm/start")
def storm_start() -> JSONResponse:
    """Begin a timed storm run and serve the first puzzle."""
    if not config.PUZZLES_ENABLED:
        return _disabled()
    if not puzzles_mod._baseline():
        return JSONResponse({"error": "No puzzles available."}, status_code=404)
    return JSONResponse(puzzle_storm.start())


class StormMoveBody(BaseModel):
    uci: str


@router.post("/puzzle/storm/move")
def storm_move(body: StormMoveBody) -> JSONResponse:
    """Submit one move in the current storm puzzle (storm scoring; never rated)."""
    if not config.PUZZLES_ENABLED:
        return _disabled()
    return JSONResponse(puzzle_storm.submit_move(body.uci))


@router.get("/puzzle/storm/next")
def storm_next() -> JSONResponse:
    """Serve the next storm puzzle once the current one has resolved."""
    if not config.PUZZLES_ENABLED:
        return _disabled()
    return JSONResponse(puzzle_storm.next_puzzle())


@router.get("/puzzle/storm/state")
def storm_state() -> JSONResponse:
    """The live storm scoreboard + personal bests (for the timer/scoreboard + a between-runs card)."""
    if not config.PUZZLES_ENABLED:
        return _disabled()
    state = puzzle_rating.load_state()
    view = puzzle_storm.state_view()
    view["high"] = state.get("storm_high", 0)
    view["best_combo_ever"] = state.get("storm_best_combo", 0)
    return JSONResponse(view)


@router.get("/puzzle/storm/review")
def storm_review() -> JSONResponse:
    """The finished run's per-puzzle log (id/fen/themes/result), for the post-run review list.

    Refresh-safe: the run object lingers (ended) until the user starts a new run, so the game-over
    review survives a page reload. Empty when there's no run to review.
    """
    if not config.PUZZLES_ENABLED:
        return _disabled()
    run = puzzle_storm.get_run()
    return JSONResponse({"log": list(run.log) if run is not None else []})


@router.get("/puzzle/solution")
def puzzle_solution(id: str) -> JSONResponse:
    """A curated puzzle's solver line, so a FINISHED puzzle can be stepped through on the board.

    Reveal-on-demand: only fetched once a puzzle is resolved (a solve/Show-solution in the Solve
    trainer, or a post-run Storm review). Until then the page has only `ahead` of `/puzzle/next`.
    `solution_uci`/`solution_san` start at the solver's first move (the setup move that reaches
    `solve_fen` is omitted). Unknown id (e.g. a "from your games" mistake puzzle) -> 404.
    """
    if not config.PUZZLES_ENABLED:
        return _disabled()
    if problem := puzzle_books.find(id):
        return JSONResponse(puzzle_books.solution(problem))
    puzzle = puzzles_mod.get_puzzle(id)
    if not puzzle:
        return JSONResponse({"error": "Unknown puzzle."}, status_code=404)
    moves = puzzle.get("moves", []) or []
    solve_fen = puzzle.get("solve_fen") or puzzles_mod.position_fen(puzzle, 1)
    return JSONResponse({
        "solve_fen": solve_fen,
        "solution_uci": moves[1:],
        "solution_san": puzzles_mod.solution_san(puzzle)[1:],
        "show": explainer.shown_line(solve_fen, moves[1:], puzzle["side_to_move"]),
    })


@router.post("/puzzle/storm/summary")
def storm_summary() -> JSONResponse:
    """One Claude-written recap of the just-finished run: the recurring weak themes across misses."""
    if not config.PUZZLES_ENABLED:
        return _disabled()
    if not _has_llm():
        return JSONResponse(
            {"error": "The AI coach is unavailable (no `claude` CLI, API key or local model)."},
            status_code=503,
        )
    run = puzzle_storm.get_run()
    if run is None or not run.log:
        return JSONResponse({"error": "No finished run to summarize."}, status_code=404)
    try:
        result = claude_bridge.summarize_storm_run(run.log)
    except claude_bridge.ChatError as exc:
        return JSONResponse({"error": str(exc)}, status_code=503)
    return JSONResponse({"answer": result.get("answer", ""), "session_id": result.get("session_id")})


@router.post("/puzzle/storm/end")
def storm_end() -> JSONResponse:
    """End the current run (also on leaving storm mode). Persists the highscore, returns the final scoreboard."""
    if not config.PUZZLES_ENABLED:
        return _disabled()
    return JSONResponse(puzzle_storm.end())
