from __future__ import annotations

import datetime
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

import chess

from server import config
from server.core import engine, lines, puzzle_safety
from server.core.game_analysis import _signed_cp
from server.core.puzzle_safety import DECIDED_CP
from server.insights import critical, explainer
from server.insights.critical import THREAT_CP
from server.insights.dataset import Game
from server.insights.explainer import LINE_PLIES
from server.insights.tagger import NET_LOSS_MIN

SOURCE = "threats"
QUEUE = "threat_queue"
THREAT, NONE, FREE = "threat", "none", "free"
MULTIPV = 3
QUIET_CP = 100
MATE_MAX = 3
VERDICTS_FILE = "threat-verdicts.jsonl"


def _now() -> datetime.datetime:
    return datetime.datetime.now().astimezone()


def answer_squares(board: chess.Board, null_board: chess.Board, pv: list[str], mate: int | None) -> list[str]:
    me = board.turn
    play = null_board.copy(stack=False)
    origin = {sq: sq for sq in chess.SquareSet(board.occupied_co[me])}
    squares = set()
    for ply, uci in enumerate(pv[:LINE_PLIES]):
        move = chess.Move.from_uci(uci)
        if move not in play.legal_moves:
            break
        if ply == 0:
            squares.add(move.to_square)
        if ply % 2 == 1:
            puzzle_safety.follow_move(origin, play, move)
        elif play.is_capture(move):
            victim = explainer.captured_square(play, move)
            if victim in origin:
                squares.add(origin.pop(victim))
        play.push(move)
    if mate and (king := board.king(me)) is not None:
        squares.add(king)
    return sorted(chess.square_name(sq) for sq in squares)


def material_won(null_board: chess.Board, pv: list[str], depth: int) -> int:
    mover = null_board.turn
    leaf = lines._settle_leaf(null_board, pv, depth, persist=True)
    return lines.material_balance(leaf, mover) - lines.material_balance(null_board, mover)


def threat_line(
    board: chess.Board, null_board: chess.Board, line: engine.EngineLine, gain: float, won: int | None
) -> dict:
    pv = line.pv_uci[:LINE_PLIES]
    mate = line.mate if line.mate is not None and line.mate > 0 else None
    return {
        "pv": pv,
        "mate": mate,
        "gain": None if mate else round(gain),
        "won": None if mate else won,
        "squares": answer_squares(board, null_board, pv, mate),
    }


def verdict(fen: str) -> dict:
    null_fen = critical.null_move_fen(fen)
    board = chess.Board(fen)
    if null_fen is None or board.is_game_over():
        return {"expected": None, "reason": "in_check"}
    depth = config.PREPARE_DEPTH
    real = engine.analyse(fen, depth=depth, multipv=1, persist=True).best
    real_cp = _signed_cp(real.cp, real.mate)
    if abs(real_cp) > DECIDED_CP:
        return {"expected": None, "reason": "decided", "real_cp": round(real_cp)}

    null_board = chess.Board(null_fen)
    result = engine.analyse(null_fen, depth=depth, multipv=MULTIPV, persist=True)
    scored = [
        (line, _signed_cp(line.cp, line.mate) + real_cp)
        for line in result.lines
        if line.pv_uci
    ]
    if not scored:
        return {"expected": None, "reason": "no_line", "real_cp": round(real_cp)}

    top, top_gain = scored[0]
    has_mate = any(line.mate is not None and line.mate > 0 for line, _ in scored)
    base = {"real_cp": round(real_cp), "gain": round(top_gain), "null_fen": null_fen}
    if top_gain < QUIET_CP and not has_mate:
        return {**base, "expected": NONE, "lines": [], "squares": [], "pv": top.pv_uci[:LINE_PLIES]}
    if top_gain < THREAT_CP and not has_mate:
        return {**base, "expected": None, "reason": "ambiguous"}

    concrete = []
    for line, gain in scored:
        if line.mate is not None and 0 < line.mate <= MATE_MAX:
            concrete.append(threat_line(board, null_board, line, gain, None))
        elif gain >= THREAT_CP:
            won = material_won(null_board, line.pv_uci[:LINE_PLIES], depth)
            if won >= NET_LOSS_MIN:
                concrete.append(threat_line(board, null_board, line, gain, won))
    if not concrete:
        return {**base, "expected": None, "reason": "unclear"}
    squares = sorted({sq for line in concrete for sq in line["squares"]})
    return {**base, "expected": THREAT, "lines": concrete, "squares": squares}


def candidates(game: Game) -> list[dict]:
    sess = game.session
    found = []
    for review in sess.all_moves:
        node = review.ply - 1
        if review.move_number <= puzzle_safety.SKIP_FIRST_MOVES or not 0 <= node < len(sess.timeline):
            continue
        fen = sess.timeline[node].get("fen")
        if fen and fen == review.fen_before and not chess.Board(fen).is_check():
            found.append({"ply": review.ply, "fen": fen})
    return sorted(found, key=lambda cand: cand["ply"])


def missed_in_game(board: chess.Board, pick: dict, continuation: list[str]) -> bool:
    me = board.turn
    play = board.copy(stack=False)
    before = lines.material_balance(play, me)
    threat_moves = {pick["pv"][0], *pick.get("others", [])}
    squares = {chess.parse_square(sq) for sq in pick["squares"]}
    hit = False
    for ply, uci in enumerate(continuation[:4]):
        move = chess.Move.from_uci(uci)
        if move not in play.legal_moves:
            return False
        if ply == 1:
            hit = uci in threat_moves or (play.is_capture(move) and explainer.captured_square(play, move) in squares)
        play.push(move)
        if play.is_checkmate():
            return hit and play.turn == me
    return hit and lines.material_balance(play, me) - before <= -NET_LOSS_MIN


def judge_game(game: Game) -> dict:
    started = time.monotonic()
    positions = candidates(game)
    timeline = game.session.timeline
    picks = []
    with ThreadPoolExecutor(max_workers=config.ENGINE_POOL_SIZE) as pool:
        for cand, found in zip(positions, pool.map(verdict, (cand["fen"] for cand in positions))):
            ply = cand["ply"]
            if found["expected"] == THREAT:
                first, *others = found["lines"]
                pick = {
                    **first,
                    "ply": ply,
                    "expected": THREAT,
                    "squares": found["squares"],
                    "others": [line["pv"][0] for line in others],
                }
                continuation = [node["move_uci"] for node in timeline[ply - 1 : ply + 3] if node.get("move_uci")]
                pick["missed"] = missed_in_game(chess.Board(cand["fen"]), pick, continuation)
                picks.append(pick)
            elif found["expected"] == NONE:
                picks.append({
                    "ply": ply,
                    "expected": NONE,
                    **{key: found[key] for key in ("gain", "pv") if key in found},
                    "missed": False,
                })

    threats = sorted(
        (pick for pick in picks if pick["expected"] == THREAT), key=lambda pick: (not pick["missed"], pick["ply"])
    )[:2]
    quiet = [pick for pick in picks if pick["expected"] == NONE][:2]
    return {
        "game_id": game.game_id,
        "side": game.session.player,
        "judged_at": _now().isoformat(),
        "depth": config.PREPARE_DEPTH,
        "candidates": len(positions),
        "seconds": round(time.monotonic() - started, 1),
        "picks": sorted(threats + quiet, key=lambda pick: pick["ply"]),
    }


def verdicts_path() -> str:
    return os.path.join(config._puzzle_dir(), VERDICTS_FILE)


def append_verdicts(line: dict) -> None:
    path = verdicts_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    encoded = json.dumps(line, ensure_ascii=False) + "\n"
    with open(path, "a", encoding="utf-8") as fh:
        if fh.tell():
            with open(path, "rb") as existing:
                existing.seek(-1, os.SEEK_END)
                if existing.read(1) != b"\n":
                    encoded = "\n" + encoded
        fh.write(encoded)


def read_verdicts() -> dict[tuple[str, str], dict]:
    latest = {}
    try:
        with open(verdicts_path(), "rb") as fh:
            for line in fh:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if (
                    isinstance(record, dict)
                    and isinstance(record.get("game_id"), str)
                    and isinstance(record.get("side"), str)
                ):
                    latest[record["game_id"], record["side"]] = record
    except FileNotFoundError:
        return {}
    return latest


def pending_games(games: list[Game], verdicts: dict[tuple[str, str], dict]) -> list[Game]:
    pending = [game for game in games if (game.game_id, game.session.player) not in verdicts]
    return sorted(pending, key=lambda game: game.played, reverse=True)
