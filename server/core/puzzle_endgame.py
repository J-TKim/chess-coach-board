from __future__ import annotations

import datetime
import math
import threading

import chess

from server import config
from server.insights import dataset, explainer, filters, tactic_cards

from . import (
    engine, history, lines, puzzle_ahead, puzzle_mistakes, puzzle_rating, puzzle_safety, puzzle_scan, puzzles, tablebase,
)

SOURCE = "endgame"
MOVE_LIMIT = 5
PAWNS_EACH = 3
CLASSES = ("loss", "draw", "win")
SEARCH_LIMITS = {"multipv": 1, "seconds": 0.3, "threads": 1}
_POOL: dict = {}
_POOL_LOCK = threading.Condition()


def result_class(win: float) -> str:
    low, high = tactic_cards.BALANCED
    return "win" if win >= high else "loss" if win <= low else "draw"


def _game_card(game: dataset.Game) -> dict | None:
    color = game.session.player
    us = color == "white"
    cached = tablebase._cache if config.TABLEBASE_ENABLED else {}
    for review in game.session.all_moves:
        if review.move_number <= 30 or review.color != color:
            continue
        board = chess.Board(review.fen_before)
        if board.turn != us or board.pieces(chess.KNIGHT, us) or board.pieces(chess.BISHOP, us):
            continue
        if len(board.pieces(chess.ROOK, us)) + len(board.pieces(chess.QUEEN, us)) > 1:
            continue
        goal, after = (
            tablebase.exact_results(cached.get(review.fen_before), review.move_uci)
            or (result_class(review.win_before), result_class(review.win_after))
        )
        if goal == "loss":
            continue
        slipped = CLASSES.index(after) < CLASSES.index(goal)
        return {
            **tactic_cards.game_fields(game),
            "id": f"end-{tactic_cards.game_ref(game)}-{review.ply}",
            "date": game.played.date().isoformat(),
            "analyzed": puzzle_mistakes._day(game.analyzed_at or game.played.isoformat()),
            "ply": review.ply,
            "move_number": review.move_number,
            "fen": review.fen_before,
            "color": color,
            "goal": goal,
            **({"slip": {"san": review.move_san, "best_san": review.best_move_san}} if slipped else {}),
        }
    return None


def _build_pool() -> dict:
    games, _ = dataset.load_games()
    return {"cards": [card for game in filters.select(games) if (card := _game_card(game))]}


def pool(*, refresh: bool = False) -> dict:
    return puzzle_scan.cached_pool(SOURCE, _POOL, _POOL_LOCK, history._history_path(), _build_pool, refresh)


def daily_goal(state: dict, today: datetime.date) -> int:
    docs = puzzle_scan.quiz_docs(state, SOURCE, "goal")
    return puzzle_mistakes.drill_goal(docs, pool()["cards"], today.isoformat())


def _band_and_tip(card: dict) -> tuple[int, str | None]:
    board = chess.Board(card["fen"])
    us = card["color"] == "white"
    pieces = (chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN)
    ours, theirs = (
        [piece for piece in pieces for _ in board.pieces(piece, side)]
        for side in (us, not us)
    )
    if not ours and not theirs:
        return 1, "pawns"
    band = 4
    if not theirs and ours in ([chess.ROOK], [chess.QUEEN]):
        band = 2
    elif ours == theirs == [chess.ROOK]:
        band = 0 if min(len(board.pieces(chess.PAWN, side)) for side in chess.COLORS) >= PAWNS_EACH else 3
    if chess.QUEEN in ours:
        return band, "queen"
    if chess.ROOK in ours and chess.QUEEN not in theirs:
        return band, "rook_minor" if chess.KNIGHT in theirs or chess.BISHOP in theirs else "rook"
    return band, None


def next_card(state: dict, today: datetime.date | None = None) -> dict | None:
    today = today or config.training_day(puzzle_scan._now())
    cards = {card["id"]: card for card in pool()["cards"]}
    ids = sorted(cards, key=lambda key: (_band_and_tip(cards[key])[0], not cards[key].get("slip")))
    plan = puzzle_mistakes.deck_plan(ids, puzzle_scan.histories(state, SOURCE), today.isoformat())
    new_first = puzzle_mistakes.MISSED_PER_DAY <= day_status(state, today)["done"] < puzzles.DAILY_GOAL
    ready = plan["fresh"] + plan["due"] if new_first else plan["due"] + plan["fresh"]
    if not ready:
        return None
    card = cards[ready[0]]
    return {
        **card, "source": SOURCE, "phase": "play", "board": chess.Board(card["fen"]),
        "steps": [], "lock": threading.Lock(), "looked": {},
    }


def day_status(state: dict, today: datetime.date | None = None) -> dict:
    today = today or config.training_day(puzzle_scan._now())
    return puzzle_safety.goal_status(state, SOURCE, daily_goal(state, today), today)


def served(puzzle: dict, state: dict) -> dict:
    fields = ("id", "source", "fen", "goal", "move_number", "game_id", "reviewed_side", "ply", "game_url")
    return {
        **{key: puzzle[key] for key in fields},
        "badge": {key: puzzle[key] for key in ("white", "black", "speed", "date")},
        "side_to_move": puzzle["color"],
        "tip": _band_and_tip(puzzle)[1],
        "move_index": 1,
        "move_limit": MOVE_LIMIT,
        "day": day_status(state),
    }


def places(prog) -> list[puzzle_ahead.Place]:
    puzzle = prog.puzzle
    with puzzle["lock"]:
        board, known = puzzle["board"].copy(), puzzle.get("best_uci")
    threading.Thread(target=tablebase.probe, args=(board.fen(),), name=puzzle_ahead.THREAD_NAME, daemon=True).start()
    moves = []
    for move in list(board.legal_moves):
        board.push(move)
        if not board.is_game_over(claim_draw=True):
            moves.append(move.uci())
        board.pop()
    return [puzzle_ahead.Place(board.fen(), moves, SEARCH_LIMITS, itself=not known, found=puzzle["looked"])]


def _search(puzzle: dict, board: chess.Board) -> engine.EngineLine:
    result = puzzle["looked"].get(board.fen()) or engine.analyse(board.fen(), **SEARCH_LIMITS)
    if not result.lines:
        raise RuntimeError("Missing engine evaluation")
    return result.best


def _engine_move(board: chess.Board, line: engine.EngineLine) -> chess.Move:
    pv = line.pv_uci
    uci = puzzles.to_uci(board.fen(), pv[0]) if pv else None
    if not uci:
        raise RuntimeError("Missing engine move")
    return chess.Move.from_uci(uci)


def _best_move(puzzle: dict) -> str:
    before = puzzle["board"]
    best = puzzles.to_uci(before.fen(), puzzle["best_uci"] or "")
    if not best:
        best = puzzle["best_uci"] = _engine_move(before, _search(puzzle, before)).uci()
    return best


def apply_move(prog, token: str, secs: float | None, *, guard=None) -> dict:
    puzzle = prog.puzzle
    invalid = {"correct": False, "is_complete": False}
    if puzzle["phase"] != "play":
        return {**invalid, "error": "This endgame is already finished."}
    before = puzzle["board"]
    uci = puzzles.to_uci(before.fen(), token)
    if uci is None:
        return {**invalid, "error": "Illegal or unparseable move."}
    if secs is None or not math.isfinite(secs) or secs < 0:
        return {**invalid, "error": "Invalid move time."}

    if "baseline" not in puzzle:
        opening = _search(puzzle, before)
        if guard and (error := guard(prog)):
            return {"error": error, "conflict": True}
        puzzle.update(baseline=opening.win_percent, best_uci=opening.pv_uci[0] if opening.pv_uci else None)

    board = before.copy()
    san = board.san_and_push(chess.Move.from_uci(uci))
    moves = [*puzzle["steps"], {"uci": uci, "san": san, "secs": secs}]
    goal = puzzle["goal"]
    held = puzzle.get("held", goal)
    final = history._player_result(board.result(claim_draw=True), puzzle["color"])
    after = final
    if after is None and tablebase.count_men(board) <= tablebase.PIECE_LIMIT:
        if tablebase.count_men(before) <= tablebase.PIECE_LIMIT:
            after = tablebase.result_after(tablebase.probe(before.fen()), uci)
        else:
            after = tablebase.exact_result(tablebase.flip(tablebase.probe(board.fen())))
        if guard and (error := guard(prog)):
            return {"error": error, "conflict": True}

    line = None
    within_margin = False
    if after is None:
        line = _search(puzzle, board)
        win = 100 - line.win_percent
        after = result_class(win)
        within_margin = puzzle_mistakes.is_solved(puzzle, {"win_swing": puzzle["baseline"] - win})

    ok = CLASSES.index(after) >= CLASSES.index(held) or within_margin or uci == _best_move(puzzle)
    reply = {}
    continuation = None
    if ok and final is None and len(moves) < MOVE_LIMIT:
        line = line or _search(puzzle, board)
        move = _engine_move(board, line)
        reply = {"opponent_reply_uci": move.uci(), "opponent_reply_san": board.san_and_push(move)}
        final = history._player_result(board.result(claim_draw=True), puzzle["color"])
        if final is None:
            continuation = line
        else:
            ok = CLASSES.index(final) >= CLASSES.index(held) or uci == _best_move(puzzle)

    better = None
    shown = []
    if not ok:
        better = chess.Move.from_uci(_best_move(puzzle))
        if final is None:
            try:
                shown = (line or _search(puzzle, board)).pv_uci
            except (OSError, RuntimeError):
                pass
    if guard and (error := guard(prog)):
        return {"error": error, "conflict": True}
    response = {"correct": ok, "is_complete": continuation is None, "class_after": after, **reply}
    if continuation is not None:
        reached = min(goal, after, key=CLASSES.index)
        puzzle.update(
            board=board, steps=moves, baseline=100 - continuation.win_percent,
            best_uci=continuation.pv_uci[1] if len(continuation.pv_uci) > 1 else None,
            held=max(held, reached, key=CLASSES.index) if within_margin else reached,
        )
        return {**response, "move_index": len(moves) + 1}

    attempt = {
        "at": puzzle_scan._now().isoformat(timespec="seconds"),
        "ok": ok,
        "goal": goal,
        "moves": moves,
        "secs": math.fsum(move["secs"] for move in moves),
    }
    if better:
        attempt["slip"] = {
            "move_number": before.fullmove_number, "san": san,
            "better_san": before.san(better), "better_uci": better.uci(),
        }
    counted = not prog.scored
    if counted:
        puzzle_rating.update_state(lambda state: puzzle_scan._file(state, SOURCE, prog.id, attempt))
        puzzle["attempt"] = attempt
        prog.finished = prog.scored = True
        prog.failed = not ok
    if ok:
        puzzle["phase"] = "done"
        prog.stop.set()
    else:
        response["can_retry"] = True
    result = {
        **attempt, "phase": "done", "outcome": final or after, "counted": counted,
        "median_secs": puzzle_scan._median([move["secs"] for move in moves]),
        "day": day_status(puzzle_rating.load_state(read_only=True)),
    }
    if not ok:
        sans = lines.pv_to_san(board, shown, max_plies=explainer.LINE_PLIES)
        result["line"] = {"ucis": shown[:len(sans)], "sans": sans}
        answer = [reply["opponent_reply_uci"]] if reply else shown[:1]
        result["show"] = explainer.shown_line(before.fen(), [uci, *answer], puzzle["color"], first="Your move")
    if puzzle.get("slip"):
        result["game_slip"] = {"move_number": puzzle["move_number"], "san": puzzle["slip"]["san"]}
    return {**response, "result": result}


def stats(state: dict) -> dict:
    attempts = [a for entries in puzzle_scan.histories(state, SOURCE).values() for a in entries]
    if not attempts:
        return {"n": 0, "lines": []}
    kept = sum(a["ok"] for a in attempts)
    median = puzzle_scan._median([move["secs"] for a in attempts for move in a["moves"]])
    line = f"Endgames: kept {kept}/{len(attempts)} · median {median:g} s/move"
    return {"n": len(attempts), "lines": [line]}


def attempt_docs(state: dict) -> dict:
    return puzzle_scan.quiz_attempts(state, SOURCE, pool, kind="goal", expected="goal")
