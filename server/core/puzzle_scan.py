from __future__ import annotations

import datetime
import math
import random
import statistics
import threading
import time
from collections import Counter
from typing import Callable, Optional

import chess

from server import config
from server.insights import dataset, explainer, filters, principles, tactic_cards
from server.insights.tactic_cards import NO_TACTIC, TACTIC
from server.insights.tagger import CONDITION_LABELS, NET_LOSS_MIN, TACTIC_CONDITIONS, captured_value, legal_prefix, play

from . import engine
from . import lines
from . import puzzle_flow
from . import puzzle_mistakes
from . import puzzle_rating
from . import puzzles as puzzles_mod
from .evaluation import INACCURACY_DROP

SOURCE = "scan"
QUEUE = "scan_queue"
CALLS = (TACTIC, NO_TACTIC)
CALL, LINE, PROVE, DONE = "call", "line", "prove", "done"
LINE_MOVE, MATE, KEEPS, SLOWER, SAFE, WRONG, REVEALED, FALSE_ALARM = (
    "line", "mate", "keeps", "slower", "safe", "wrong", "revealed", "false_alarm",
)
RIGHT = (LINE_MOVE, MATE, KEEPS)
RETRIES = 1
CHECK_SECONDS = 3.0
TRIES_SHOWN = 3
MISS_HEADLINES = {SAFE: "Safe, but it misses the tactic.", WRONG: "Not the tactic."}
HIT, MISS, CORRECT_NO = "hit", "miss", "correct_no"
OUTCOME_HEADLINES = {
    HIT: "Tactic found",
    MISS: "Missed: there was a tactic",
    FALSE_ALARM: "False alarm: no tactic here",
    CORRECT_NO: "Right: no tactic here",
}
MOTIF_LABELS = {
    "mate": "mate", "fork": "fork", "pin": "pin", "discovery": "discovery",
    "missed_capture_simple": "free piece", "capture": "wins material", "other": "other",
}

_POOL: dict = {}
_POOL_LOCK = threading.Condition()
pool_refresher: Callable[[str], None] | None = None


def _now() -> datetime.datetime:
    return datetime.datetime.now().astimezone()


def _build_pool() -> dict:
    games, _ = dataset.load_games()
    rapid = filters.select(games, filters.conditions({}), _now().date())
    cards, odds = tactic_cards.tactic_pool(rapid)
    decoys = tactic_cards.decoy_pool(tactic_cards.read_refutations(), rapid)
    return {"cards": cards + decoys, "odds": odds}


def cached_pool(
    source: str, cache: dict, lock: threading.Condition, path: str, build: Callable[[], dict], refresh: bool,
) -> dict:
    while True:
        stat = dataset._file_key(path)
        key = (dataset.history_key(), (path, *stat) if stat else None)
        with lock:
            if cache.get("key") == key:
                return cache["value"]
            if "value" in cache and not refresh and pool_refresher is not None:
                pool_refresher(source)
                return cache["value"]
            if not cache.get("building"):
                cache["building"] = True
                break
            lock.wait()
    try:
        value = build()
        with lock:
            cache.update(key=key, value=value)
        return value
    finally:
        with lock:
            del cache["building"]
            lock.notify_all()


def pool(*, refresh: bool = False) -> dict:
    return cached_pool(SOURCE, _POOL, _POOL_LOCK, config.TACTIC_REFUTATIONS, _build_pool, refresh)


def histories(state: dict, mode: str) -> dict[str, list]:
    docs = (state.get("quizzes") or {}).get(mode) or {}
    return {card_id: list(doc.get("history") or []) for card_id, doc in docs.items()}


def _first_today(history: list, today: datetime.date) -> Optional[dict]:
    return next((a for a in puzzle_mistakes._ordered_history(history) if tactic_cards.attempt_day(a, None) == today), None)


def today_cards(state: dict, today: Optional[datetime.date] = None) -> list[dict]:
    today = today or config.training_day(_now())
    cards = pool()["cards"]
    attempts = histories(state, SOURCE)
    kinds = {card["id"]: card["expected"] for card in cards}
    due = puzzle_mistakes.missed_due(list(kinds), attempts, today.isoformat())
    return tactic_cards.daily_mix(cards, attempts, today, missed=puzzle_mistakes.missed_today(due, kinds))


def day_status(state: dict, today: Optional[datetime.date] = None) -> dict:
    today = today or config.training_day(_now())
    attempts = histories(state, SOURCE)
    mix = today_cards(state, today)
    firsts = [_first_today(attempts.get(card["id"], []), today) for card in mix]
    answered = [first for first in firsts if first]
    clean = sum(1 for first in answered if first.get("ok"))
    text = f"Today {len(answered)}/{len(mix)}" + (f" · right first try {clean}/{len(answered)}" if answered else "")
    return {"done": len(answered), "total": len(mix), "clean": clean, "text": text}


def _puzzle(card: dict, odds: list) -> dict:
    return {
        **card,
        "source": SOURCE,
        "fen": card["prev_fen"],
        "solve_fen": card["fen"],
        "side_to_move": card["color"],
        "moves": [card["setup"]] + card["line"][: card["plies"]],
        "themes": [MOTIF_LABELS[card["motif"]]] if card["motif"] else [],
        "odds": odds,
        "phase": CALL,
        "call": None,
        "call_secs": None,
        "steps": [],
        "your_move": None,
        "proof_note": None,
    }


def serving_order(state: dict, cards: list[dict], today: datetime.date) -> list[dict]:
    order = list(cards)
    random.Random(f"{state.get('user_seed', 0)}:{today.isoformat()}").shuffle(order)
    return order


def next_card(state: dict, today: Optional[datetime.date] = None) -> Optional[dict]:
    today = today or config.training_day(_now())
    attempts = histories(state, SOURCE)
    mix = today_cards(state, today)
    for card in serving_order(state, mix, today):
        if card["setup"] and not tactic_cards.answered_on(card, attempts, today, None):
            puzzle_rating.update_state(lambda fresh: _queue(fresh, QUEUE, today, len(mix)))
            return _puzzle(card, pool()["odds"])
    return None


def served(puzzle: dict, state: dict) -> dict:
    return {
        "id": puzzle["id"],
        "source": SOURCE,
        "fen": puzzle["fen"],
        "setup_move": puzzle["moves"][0],
        "setup_san": puzzle["setup_san"],
        "solve_fen": puzzle["solve_fen"],
        "side_to_move": puzzle["side_to_move"],
        "day": day_status(state),
        "game_id": puzzle["game_id"],
        "reviewed_side": puzzle["reviewed_side"],
        "ply": puzzle["ply"],
        "game_url": puzzle["game_url"],
        "badge": {"white": puzzle["white"], "black": puzzle["black"], "speed": puzzle["speed"], "date": puzzle["date"]},
    }


def answer(prog, call: str, *, engine_ok: bool = True) -> dict:
    puzzle = prog.puzzle
    if puzzle["phase"] != CALL:
        return {"error": "This card is already called."}
    if call not in CALLS:
        return {"error": f"call must be {' or '.join(CALLS)}, got {call!r}"}
    puzzle["call"] = call
    puzzle["call_secs"] = round(time.time() - prog.started_at, 1)
    if call == NO_TACTIC:
        return finish(prog, prove=engine_ok)
    puzzle["phase"] = LINE
    return {"phase": LINE, "count": puzzle["count"], "odds": tactic_cards.odds_line(puzzle["odds"], puzzle["count"])}


def _last_capture(puzzle: dict, ply_index: int) -> Optional[str]:
    board = chess.Board(puzzles_mod.position_fen(puzzle, ply_index - 1))
    move = chess.Move.from_uci(puzzle["moves"][ply_index - 1])
    return chess.square_name(move.to_square) if board.is_capture(move) else None


def why_text(
    board: chess.Board, move: chess.Move, answer_moves: list[chess.Move], player: str, *, require_quiet: bool = False
) -> Optional[str]:
    after = play(board, [move])
    mated = tactic_cards.mate_ply(after, answer_moves)
    if mated is not None:
        shown = lines.pv_to_san(after, [m.uci() for m in answer_moves[:mated]])
        return f"allows mate in {(mated + 1) // 2} ({' '.join(shown)})"
    line = [move] + answer_moves
    delta = None if require_quiet else principles.line_gain(board, line)
    why = explainer.material_reason(
        board, line[:principles.FOUND_PLIES], delta, player,
        require_quiet=require_quiet, continuation=line[principles.FOUND_PLIES:],
    )
    return why if require_quiet else why or "wins nothing"


def refutation_words(
    fen: str, uci: str, reply: list[str], recapture: Optional[str], *, require_quiet: bool = False
) -> dict:
    board = chess.Board(fen)
    move = chess.Move.from_uci(uci)
    answer_moves = legal_prefix(play(board, [move]), reply)
    shown = [uci] + [m.uci() for m in answer_moves[: principles.FOUND_PLIES - 1]]
    player = "white" if board.turn == chess.WHITE else "black"
    return {
        "san": board.san(move),
        "words": explainer.described(fen, shown[:explainer.LINE_PLIES], recapture, player),
        "why": why_text(board, move, answer_moves, player, require_quiet=require_quiet),
        "ucis": shown,
        "sans": lines.pv_to_san(board, shown),
    }


def line_after(fen: str, uci: str, engine_ok: bool) -> Optional[list[str]]:
    after = play(chess.Board(fen), [chess.Move.from_uci(uci)])
    if after.is_game_over():
        return []
    if not engine_ok:
        return None
    return engine.analyse(after.fen(), depth=config.SWEEP_DEPTH, persist=True, seconds=CHECK_SECONDS).best.pv_uci


def loses(board: chess.Board, move: chess.Move, answer_moves: list[chess.Move]) -> bool:
    mated = tactic_cards.mate_ply(play(board, [move]), answer_moves)
    return mated is not None or principles.line_gain(board, [move] + answer_moves) < 0


def judge(puzzle: dict, ply_index: int, uci: str, reply: list[str]) -> tuple[str, list[chess.Move]]:
    start = chess.Board(puzzle["solve_fen"])
    line = legal_prefix(start, puzzle["moves"][1:ply_index] + [uci] + reply)
    mated = tactic_cards.mate_ply(start, line)
    deadline = max(principles.FOUND_PLIES, puzzle["plies"])
    if (mated is not None and mated <= deadline) or principles.line_gain(start, line) >= NET_LOSS_MIN:
        return KEEPS, line
    if mated is not None or tactic_cards.gain_after(start, line, len(line)) >= NET_LOSS_MIN:
        return SLOWER, line
    board = chess.Board(puzzles_mod.position_fen(puzzle, ply_index))
    move = chess.Move.from_uci(uci)
    return (WRONG if loses(board, move, legal_prefix(play(board, [move]), reply)) else SAFE), line


def _record(prog, uci: str, correct: bool, verdict: str) -> None:
    prog.tried.append({
        "uci": uci, "fen_before": puzzles_mod.position_fen(prog.puzzle, prog.ply_index),
        "correct": correct, "ply_index": prog.ply_index, "verdict": verdict,
    })


def _wrong_tries(prog) -> int:
    return sum(1 for t in prog.tried if t["ply_index"] == prog.ply_index and not t["correct"])


def _settle_step(prog, uci: str, verdict: str) -> None:
    first = [t for t in prog.tried if t["ply_index"] == prog.ply_index]
    prog.puzzle["steps"].append({
        "uci": first[0]["uci"] if first else uci,
        "ok": verdict in RIGHT and len(first) <= 1,
        "verdict": verdict,
    })


def _advance(prog, uci: str, verdict: str) -> dict:
    puzzle = prog.puzzle
    _record(prog, uci, True, verdict)
    _settle_step(prog, uci, verdict)
    if prog.ply_index + 1 >= len(puzzle["moves"]):
        return {"correct": True, "is_complete": True, "verdict": verdict, "result": finish(prog)}
    reply = puzzle["moves"][prog.ply_index + 1]
    prog.ply_index += 2
    return {"correct": True, "is_complete": False, "verdict": verdict, "opponent_reply_uci": reply}


def _keep_line(prog, uci: str, line: list[chess.Move]) -> dict:
    puzzle = prog.puzzle
    start = chess.Board(puzzle["solve_fen"])
    plies = max(tactic_cards.tactic_plies(start, line), prog.ply_index)
    puzzle["moves"] = [puzzle["moves"][0]] + [m.uci() for m in line[:plies]]
    puzzle["plies"] = plies
    return _advance(prog, uci, KEEPS)


def _solution(prog) -> dict:
    puzzle = prog.puzzle
    board = chess.Board(puzzles_mod.position_fen(puzzle, prog.ply_index))
    rest = puzzle["moves"][prog.ply_index:]
    return {"solution_uci": rest, "solution_san": lines.pv_to_san(board, rest)}


def _reveal_after(prog, uci: str, verdict: str, words: Optional[dict] = None) -> dict:
    _record(prog, uci, False, verdict)
    _settle_step(prog, uci, verdict)
    shown = _solution(prog)
    return {
        "correct": False, "is_complete": True, "revealed": True, "verdict": verdict,
        "headline": _reveal_headline(prog.puzzle, verdict), "refutation": words,
        **shown, "result": finish(prog),
    }


def _reveal_headline(puzzle: dict, verdict: str) -> str:
    tactic = " ".join(lines.pv_to_san(chess.Board(puzzle["solve_fen"]), puzzle["moves"][1:]))
    if verdict == SLOWER:
        return f"Good, but the tactic was {tactic}."
    return f"The tactic was {tactic}."


def _false_alarm(prog, uci: str, engine_ok: bool) -> dict:
    puzzle = prog.puzzle
    fen = puzzle["solve_fen"]
    tried = next((t for t in puzzle["tries"] if t.get("uci") == uci), None)
    reply = list(tried["refutation_uci"]) if tried else []
    if not tried and uci != puzzle["best"]:
        reply = line_after(fen, uci, engine_ok) or []
    words = refutation_words(fen, uci, reply, puzzle["recapture"])
    if tried:
        words["why"] = try_reason(tried, words["why"])
    puzzle["your_move"] = {**words, "best": uci == puzzle["best"]}
    _record(prog, uci, False, FALSE_ALARM)
    puzzle["steps"].append({"uci": uci, "ok": False, "verdict": FALSE_ALARM})
    return {"correct": False, "is_complete": True, "false_alarm": True, "verdict": FALSE_ALARM, "result": finish(prog)}


def _proof_note(puzzle: dict, uci: str, verdict: dict, found: bool) -> str:
    san = chess.Board(puzzle["solve_fen"]).san(chess.Move.from_uci(uci))
    swing = verdict["win_swing"]
    if uci == puzzle["best"]:
        return f"{san} is the engine's move."
    if found:
        text = f"{san} keeps {max(0, round(puzzle['win_before'] - max(0.0, swing)))}%"
    elif swing is None:
        text = f"{san} loses too much"
    else:
        reply = f": {verdict['refutation_san'][0]}" if verdict["refutation_san"] else ""
        text = f"{san} loses {round(swing)}%{reply}"
    return f"{text}. {puzzle['proof_note']}"


def _quiet_move(prog, uci: str, engine_ok: bool) -> dict:
    puzzle = prog.puzzle
    puzzle["phase"] = DONE
    secs = round(time.time() - puzzle["proof_started_at"], 1)
    card = {"fen": puzzle["solve_fen"], "moves": [puzzle["best"]], "accept_swing": puzzle["accept_swing"]}
    verdict = puzzle_flow.reply_verdict(card, uci, engine_ok=engine_ok)
    if verdict:
        found = puzzle_mistakes.is_solved(card, verdict)
        puzzle_flow.store_proof(puzzle, {"found": found, "proof_uci": uci, "proof_secs": secs})
        puzzle["proof_note"] = _proof_note(puzzle, uci, verdict, found)
    else:
        puzzle["proof_note"] = None
    return finish(prog)


def apply_move(prog, token: str, *, engine_ok: bool = True) -> dict:
    puzzle = prog.puzzle
    if puzzle["phase"] not in (LINE, PROVE):
        return {"correct": False, "is_complete": False, "error": "Call it first: Tactic or No tactic."}
    fen = puzzles_mod.position_fen(puzzle, prog.ply_index)
    uci = puzzles_mod.to_uci(fen, token)
    if uci is None:
        return {"correct": False, "is_complete": False, "error": "Illegal or unparseable move."}
    if puzzle["phase"] == PROVE:
        return _quiet_move(prog, uci, engine_ok)
    if puzzle["expected"] == NO_TACTIC:
        return _false_alarm(prog, uci, engine_ok)
    after = play(chess.Board(fen), [chess.Move.from_uci(uci)])
    if after.is_checkmate():
        puzzle["moves"] = puzzle["moves"][: prog.ply_index] + [uci]
        return _advance(prog, uci, MATE)
    if puzzles_mod.validate_step(puzzle, prog.ply_index, uci)["correct"]:
        return _advance(prog, uci, LINE_MOVE)
    reply = line_after(fen, uci, engine_ok)
    if reply is None:
        return {"correct": False, "is_complete": False, "needs_engine": True,
                "error": "Checking this move needs the chess engine (Stockfish)."}
    kind, line = judge(puzzle, prog.ply_index, uci, reply)
    if kind == KEEPS:
        return _keep_line(prog, uci, line)
    if kind == SLOWER:
        return _reveal_after(prog, uci, kind)
    words = None
    if kind == WRONG:
        words = refutation_words(fen, uci, reply, _last_capture(puzzle, prog.ply_index), require_quiet=True)
    if _wrong_tries(prog) >= RETRIES:
        return _reveal_after(prog, uci, kind, words)
    _record(prog, uci, False, kind)
    return {"correct": False, "is_complete": False, "can_retry": True, "verdict": kind,
            "headline": MISS_HEADLINES[kind], "refutation_uci": reply if kind == WRONG else [], "refutation": words}


def reveal(prog) -> dict:
    puzzle = prog.puzzle
    if puzzle["phase"] == DONE:
        return {"solution_uci": [], "solution_san": [], "result": result(prog)}
    if puzzle["phase"] == CALL:
        return {"error": "Call it first: Tactic or No tactic."}
    if puzzle["expected"] == TACTIC:
        shown = _solution(prog)
        tried = [t for t in prog.tried if t["ply_index"] == prog.ply_index]
        puzzle["steps"].append({"uci": tried[0]["uci"] if tried else None, "ok": False, "verdict": REVEALED})
        return {**shown, "headline": _reveal_headline(puzzle, REVEALED), "result": finish(prog)}
    return {"solution_uci": [], "solution_san": [], "result": finish(prog)}


def _user_moves(puzzle: dict) -> int:
    return len(puzzle["moves"]) // 2 if puzzle["expected"] == TACTIC else 0


def _attempt(prog, at: str) -> dict:
    puzzle = prog.puzzle
    steps = puzzle["steps"]
    called = puzzle["call"] == TACTIC
    line_moves = _user_moves(puzzle)
    if puzzle["expected"] == TACTIC:
        ok = called and len(steps) == line_moves and all(step["ok"] for step in steps)
    else:
        ok = puzzle["call"] == NO_TACTIC
    return {
        "id": f"{puzzle['id']}@{at}",
        "at": at,
        "ok": ok,
        "expected": puzzle["expected"],
        "tempt": puzzle["tempt"],
        "call": puzzle["call"],
        "detected": [name for name in TACTIC_CONDITIONS if puzzle["conditions"].get(name)],
        "moves": steps,
        "line_moves": line_moves if puzzle["expected"] == TACTIC else None,
        "motif": puzzle["motif"],
        "best": puzzle["best"],
        "best_san": puzzle["best_san"],
        "call_secs": puzzle["call_secs"],
        "secs": round(time.time() - prog.started_at, 1),
    }


def _file(state: dict, mode: str, card_id: str, attempt: dict) -> None:
    docs = state.setdefault("quizzes", {}).setdefault(mode, {})
    docs.setdefault(card_id, {"history": []})["history"].append(attempt)
    puzzle_rating.touch_daily_streak(state)


def _queue(state: dict, key: str, day: datetime.date, size: int) -> None:
    state.setdefault(key, {})[day.isoformat()] = size


def finish(prog, *, prove: bool = False) -> dict:
    puzzle = prog.puzzle
    puzzle["phase"] = DONE
    if not prog.scored:
        attempt = _attempt(prog, _now().isoformat(timespec="seconds"))
        puzzle["attempt"] = attempt
        puzzle_rating.update_state(lambda state: _file(state, SOURCE, puzzle["id"], attempt))
        prog.scored = True
        if prove and attempt["ok"] and (puzzle["loss"] or 0.0) >= INACCURACY_DROP:
            puzzle["proof_note"] = f"The engine plays {puzzle['best_san']}."
            puzzle["proof_started_at"] = time.time()
            puzzle["phase"] = PROVE
            return {
                "phase": PROVE, "fen": puzzle["solve_fen"],
                "legal_moves": [move.uci() for move in chess.Board(puzzle["solve_fen"]).legal_moves],
                "prompt": "Right, no tactic. So what do you play?",
            }
    prog.finished = True
    return result(prog)


def outcome_of(attempt: dict) -> str:
    called = attempt.get("call") == TACTIC
    if attempt.get("expected") == TACTIC:
        return HIT if called else MISS
    return FALSE_ALARM if called else CORRECT_NO


def _square_label(board: chess.Board, square_name: str) -> str:
    square = chess.parse_square(square_name)
    piece = board.piece_at(square)
    return f"{explainer.piece_name(piece.piece_type)} {square_name}" if piece else square_name


def chip_text(board: chess.Board, name: str, finds: list) -> str:
    if not finds:
        return ""
    if name == "open_king":
        files = sorted({square[0] for square in finds[0][1:]})
        if not files:
            return f"king {finds[0][0]} has left its home ranks"
        return f"king {finds[0][0]}, open {'file' if len(files) == 1 else 'files'} {explainer.listed(files)}"
    if name == "loose":
        return explainer.listed([_square_label(board, find[0]) for find in finds])
    if name == "overloaded":
        return "; ".join(
            f"{_square_label(board, find[0])} guards {explainer.listed([_square_label(board, s) for s in find[1:]])}"
            for find in finds
        )
    return "; ".join(
        f"{_square_label(board, find[0])} → {_square_label(board, find[1])}"
        + (f" through {explainer.listed(find[2:])}" if find[2:] else "")
        for find in finds
    )


def _chips(puzzle: dict) -> list[dict]:
    board = chess.Board(puzzle["solve_fen"])
    return [
        {
            "name": name,
            "label": CONDITION_LABELS[name].capitalize(),
            "detector": bool(puzzle["conditions"].get(name)),
            "finds": puzzle["conditions"].get(name) or [],
            "text": chip_text(board, name, puzzle["conditions"].get(name) or []),
        }
        for name in TACTIC_CONDITIONS
    ]


def _free_text(puzzle: dict) -> Optional[str]:
    if not puzzle["free"]:
        return None
    board = chess.Board(puzzle["solve_fen"])
    pieces = [_square_label(board, square) for square in puzzle["free"]]
    noun = "A free piece" if len(pieces) == 1 else "Free pieces"
    return f"{noun}: {explainer.listed(pieces)}"


def _line_block(puzzle: dict) -> dict:
    start = chess.Board(puzzle["solve_fen"])
    ucis = puzzle["moves"][1:]
    return {
        "base": puzzle["solve_fen"],
        "ucis": ucis,
        "sans": lines.pv_to_san(start, ucis),
        "words": explainer.described(puzzle["solve_fen"], ucis[: explainer.MAX_PLIES], puzzle["recapture"], puzzle["color"]),
    }


def try_reason(try_: dict, why: str) -> str:
    return "only wins back the piece" if try_.get("recapture") else why


def try_rank(board: chess.Board, try_: dict) -> tuple:
    group = 0 if try_.get("check") else 1 if try_.get("capture") else 2
    return (group, -captured_value(board, chess.Move.from_uci(try_["uci"])))


def _tries(puzzle: dict) -> dict:
    board = chess.Board(puzzle["solve_fen"])
    yours = (puzzle["your_move"] or {}).get("ucis", [None])[0]
    others = sorted((t for t in puzzle["tries"] if t["uci"] != yours), key=lambda t: try_rank(board, t))
    found = []
    for try_ in others:
        words = refutation_words(puzzle["solve_fen"], try_["uci"], list(try_["refutation_uci"]), puzzle["recapture"])
        found.append({
            "san": words["san"],
            "text": f"{words['san']}: {try_reason(try_, words['why'])}",
            "words": words["words"],
            "ucis": list(try_["line_uci"]),
            "sans": list(try_["line_san"]),
        })
    alone = not found and len(puzzle["tries"]) == 1 and yours is not None
    return {
        "tries": found,
        "tries_shown": TRIES_SHOWN,
        "tries_more": f"Show all ({len(found)})" if len(found) > TRIES_SHOWN else None,
        "tries_note": f"{puzzle['your_move']['san']} was the only check or capture." if alone else None,
    }


def _credit(attempt: dict) -> Optional[dict]:
    if attempt["expected"] != TACTIC:
        return None
    right = sum(1 for step in attempt["moves"] if step["ok"])
    total = attempt["line_moves"] or 0
    noun = "move" if total == 1 else "moves"
    return {"right": right, "of": total, "text": f"Line: {right} of {total} {noun} right first time"}


def _headline(attempt: dict, credit: Optional[dict]) -> str:
    outcome = outcome_of(attempt)
    head = OUTCOME_HEADLINES[outcome]
    if outcome == HIT and credit is not None:
        return head + (" · line right first time" if attempt["ok"] else f" · {credit['right']}/{credit['of']} moves first time")
    return head


def _times(attempt: dict) -> dict:
    call, card = attempt.get("call_secs"), attempt.get("secs")
    bits = ([f"call {call:.1f} s"] if call is not None else []) + ([f"card {card:.1f} s"] if card is not None else [])
    return {"call": call, "card": card, "text": "Time: " + " · ".join(bits) if bits else ""}


def result(prog) -> dict:
    puzzle = prog.puzzle
    attempt = puzzle.get("attempt") or _attempt(prog, _now().isoformat(timespec="seconds"))
    credit = _credit(attempt)
    tactic = puzzle["expected"] == TACTIC
    return {
        "phase": DONE,
        "outcome": outcome_of(attempt),
        "ok": attempt["ok"],
        "expected": puzzle["expected"],
        "headline": _headline(attempt, credit),
        "credit": credit,
        "chips": _chips(puzzle),
        "odds": tactic_cards.odds_line(puzzle["odds"], puzzle["count"]),
        "motif": MOTIF_LABELS[puzzle["motif"]] if puzzle["motif"] else None,
        "free": _free_text(puzzle) if tactic else None,
        "line": _line_block(puzzle) if tactic else None,
        **({"tries": [], "tries_shown": TRIES_SHOWN, "tries_more": None, "tries_note": None} if tactic else _tries(puzzle)),
        "your_move": puzzle["your_move"],
        "proof_note": puzzle["proof_note"],
        "best": {"ucis": [puzzle["best"]], "sans": [puzzle["best_san"]]} if puzzle["proof_note"] else None,
        "times": _times(attempt),
        "day": day_status(puzzle_rating.load_state()),
    }


def _share(part: int, whole: int) -> str:
    return f"{part}/{whole} ({round(100.0 * part / whole)}%)" if whole else "0/0"


def _median(values: list) -> Optional[float]:
    found = [value for value in values if isinstance(value, (int, float))]
    return round(statistics.median(found), 1) if found else None


def first_attempts(histories: dict[str, list]) -> list[dict]:
    return [ordered[0] for ordered in map(puzzle_mistakes._ordered_history, histories.values()) if ordered]


def band_stats(firsts: list[dict]) -> list[str]:
    top = 4
    totals, right = Counter(), Counter()
    for attempt in firsts:
        score = attempt.get("tempt")
        if attempt.get("expected") == NO_TACTIC and isinstance(score, int):
            band = min(top, max(1, score))
            totals[band] += 1
            right[band] += bool(attempt.get("ok"))
    lines_out = []
    z = 1.96
    for band, n in sorted(totals.items()):
        hits = right[band]
        center = hits + z**2 / 2
        radius = z * math.sqrt(hits * (n - hits) / n + z**2 / 4)
        low = max(0, (center - radius) / (n + z**2))
        high = min(1, (center + radius) / (n + z**2))
        name = "0–1" if band == 1 else f"{top}+" if band == top else str(band)
        lines_out.append(f"Scan decoys T {name}: right first try {_share(hits, n)} · 95% Wilson {low:.1%}–{high:.1%}")
    return lines_out


def stats(state: dict) -> dict:
    attempts = first_attempts(histories(state, SOURCE))
    if not attempts:
        return {"n": 0, "lines": [], "motifs": None}
    tactic = [a for a in attempts if a.get("expected") == TACTIC]
    decoys = [a for a in attempts if a.get("expected") == NO_TACTIC]
    hits = sum(1 for a in tactic if a.get("call") == TACTIC)
    alarms = sum(1 for a in decoys if a.get("call") == TACTIC)
    right = sum(1 for a in tactic for step in a.get("moves") or [] if step.get("ok"))
    total = sum(a.get("line_moves") or 0 for a in tactic)
    lines_out = [
        f"Hit rate: {_share(hits, len(tactic))} tactic cards called a tactic",
        f"False alarms: {_share(alarms, len(decoys))} no-tactic cards called a tactic",
        f"Line credit: {_share(right, total)} moves right first time",
    ]
    proved = [a["found"] for a in decoys if isinstance(a.get("found"), bool)]
    if proved:
        lines_out.append(f"No tactic, then a good move: {_share(sum(proved), len(proved))}")
    secs, calls = _median([a.get("secs") for a in attempts]), _median([a.get("call_secs") for a in attempts])
    if secs is not None:
        lines_out.append(f"Time per card: median {secs:.1f} s" + (f", call {calls:.1f} s" if calls is not None else "") + f" (n={len(attempts)})")
    lines_out.extend(band_stats(attempts))
    kinds = Counter(a["motif"] for a in tactic if a.get("motif"))
    called = Counter(a.get("motif") for a in tactic if a.get("motif") and a.get("call") == TACTIC)
    ranked = sorted(kinds.items(), key=lambda item: (-item[1], MOTIF_LABELS.get(item[0], item[0])))
    motifs = " · ".join(f"{MOTIF_LABELS.get(kind, kind)} {called[kind]}/{n}" for kind, n in ranked) or None
    return {
        "n": len(attempts),
        "lines": lines_out,
        "motifs": f"Motifs (called/seen): {motifs}" if motifs else None,
    }


def quiz_docs(state: dict, mode: str, kind: str) -> dict:
    docs = {}
    for card_id, history in sorted(histories(state, mode).items()):
        ordered = puzzle_mistakes._ordered_history(history)
        if not ordered:
            continue
        last = ordered[-1]
        docs[card_id] = {
            "pid": card_id, "set": mode, "kind": last.get(kind), "first": ordered[0], "last": last,
            "n": len(ordered), "updatedAt": last["at"], "history": ordered,
        }
    return docs


def quiz_attempts(
    state: dict, mode: str, pool: Callable[[], dict], daily_goal: Callable[[], int],
    *, kind: str = "kind", expected: str = "expected",
) -> dict:
    docs = quiz_docs(state, mode, kind)
    records = {
        card_id: {"id": card_id, "expected": doc["last"].get(expected), "kind": doc["kind"]}
        for card_id, doc in docs.items()
    }
    queue = puzzle_mistakes.drill_queue(state, docs, pool, daily_goal)
    return {"mode": mode, "docs": docs, "records": records, "queue": queue}


def attempt_docs(state: dict) -> dict:
    docs = quiz_docs(state, SOURCE, "motif")
    records = {}
    for card_id, doc in docs.items():
        last = doc["last"]
        records[card_id] = {
            "id": card_id, "expected": last.get("expected"), "tempt": last.get("tempt"), "best": last.get("best"),
            "best_san": last.get("best_san"), "motif": last.get("motif"),
            "motif_label": MOTIF_LABELS.get(last["motif"], last["motif"]) if last.get("motif") else None,
        }
    return {"mode": SOURCE, "docs": docs, "records": records, "queue": puzzle_mistakes.day_queue(state, QUEUE)}
