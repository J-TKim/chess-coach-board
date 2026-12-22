from __future__ import annotations

import datetime
import json
import os
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import chess

from server import config
from server.core import engine, history, lines, puzzle_mistakes, puzzle_rating, puzzle_safety, puzzle_scan
from server.core.game_analysis import _signed_cp
from server.core.puzzle_safety import DECIDED_CP
from server.insights import critical, dataset, explainer, filters, principles, tactic_cards
from server.insights.critical import THREAT_CP
from server.insights.dataset import Game
from server.insights.explainer import LINE_PLIES
from server.insights.tagger import NET_LOSS_MIN, legal_prefix, play

SOURCE = "threats"
QUEUE = "threat_queue"
THREAT, NONE, FREE = "threat", "none", "free"
DAILY_GOAL = 10
DAILY_FREE_LIMIT = 2
GAME_PHASE_SHARES = {"opening": 0.397, "middlegame": 0.334, "endgame": 0.269}
KIND_LABELS = {
    "mate": "mate threat", "fork": "fork", "hanging": "hanging piece", "capture": "wins material",
    "attack": "two-move threat", "promotion": "promotion", "other": "other threat", FREE: "free piece",
}
HEADLINES = {
    "found": "Correct. You found their threat",
    "wrong_square": "Not that square. See the marked squares",
    "missed": "There was a threat. See the marked squares",
    "clear": "Correct. There's no threat here",
    "false_alarm": "There's no threat here",
}
FREE_HEADLINES = {**HEADLINES, "found": "Correct. You found the free piece", "missed": "You missed the free piece"}
MULTIPV = 3
QUIET_CP = 100
MATE_MAX = 3
VERDICTS_FILE = "threat-verdicts.jsonl"

_POOL: dict = {}
_POOL_LOCK = threading.Condition()


def _now() -> datetime.datetime:
    return datetime.datetime.now().astimezone()


def _captured_origins(null_board: chess.Board, moves: list[chess.Move]) -> list[int]:
    play = null_board.copy(stack=False)
    origin = {sq: sq for sq in chess.SquareSet(play.occupied_co[not play.turn])}
    captured = []
    for move in moves:
        if play.turn != null_board.turn:
            puzzle_safety.follow_move(origin, play, move)
        elif play.is_capture(move):
            victim = explainer.captured_square(play, move)
            if victim in origin:
                captured.append(origin.pop(victim))
        play.push(move)
    return captured


def answer_squares(board: chess.Board, null_board: chess.Board, pv: list[str], mate: int | None) -> list[str]:
    moves = legal_prefix(null_board, pv[:LINE_PLIES])
    squares = set(_captured_origins(null_board, moves))
    if moves:
        squares.add(moves[0].to_square)
    if mate and (king := board.king(board.turn)) is not None:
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
            found.append({"ply": review.ply, "fen": fen, "move_number": review.move_number})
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
    groups = {}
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
                    "other_lines": [line["pv"][:LINE_PLIES] for line in others],
                }
                continuation = [node["move_uci"] for node in timeline[ply - 1 : ply + 3] if node.get("move_uci")]
                pick["missed"] = missed_in_game(chess.Board(cand["fen"]), pick, continuation)
            elif found["expected"] == NONE:
                pick = {
                    "ply": ply,
                    "expected": NONE,
                    **{key: found[key] for key in ("gain", "pv") if key in found},
                    "missed": False,
                }
            else:
                continue
            stage = history._phase(cand["fen"], cand["move_number"])
            groups.setdefault((stage, pick["expected"]), []).append(pick)

    picks = []
    for group in groups.values():
        picks.extend(sorted(group, key=lambda pick: (not pick["missed"], pick["ply"]))[:2])
    return {
        "game_id": game.game_id,
        "side": game.session.player,
        "judged_at": _now().isoformat(),
        "depth": config.PREPARE_DEPTH,
        "candidates": len(positions),
        "seconds": round(time.monotonic() - started, 1),
        "picks": sorted(picks, key=lambda pick: pick["ply"]),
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


def card_id(game: Game, ply: int) -> str:
    return f"thr-{tactic_cards.game_ref(game)}-{ply}"


def threat_kind(board: chess.Board, pv: list[str], mate: int | None) -> str:
    if mate:
        return "mate"
    null_board = chess.Board(critical.null_move_fen(board.fen()))
    first = chess.Move.from_uci(pv[0])
    if first.promotion:
        return "promotion"
    taken = explainer.captured_square(null_board, first) if null_board.is_capture(first) else None
    if not puzzle_safety.takes_piece(null_board, taken) and history._is_fork(null_board, first):
        return "fork"
    if taken is not None:
        return "hanging" if history._is_hanging(null_board, taken) else "capture"
    if len(pv) >= 3:
        after = play(null_board, [first, chess.Move.from_uci(pv[1])])
        second = chess.Move.from_uci(pv[2])
        if second.promotion:
            return "promotion"
        if after.is_capture(second):
            return "attack"
    return "other"


def opens_line(before: chess.Board, after: chess.Board, move: chess.Move, targets: int) -> bool:
    sliders = after.bishops | after.rooks | after.queens
    origin = move.from_square
    for slider in chess.scan_forward(after.attackers_mask(before.turn, origin) & sliders):
        previous = slider
        if slider == move.to_square:
            previous = origin
        elif before.is_castling(move) and not before.piece_at(slider):
            previous = chess.msb(before.rooks & before.occupied_co[before.turn] & ~after.rooks)
        gained = after.attacks_mask(slider) & ~before.attacks_mask(previous) & targets
        if any(chess.between(slider, target) & chess.BB_SQUARES[origin] for target in chess.scan_forward(gained)):
            return True
    return False


def setup_tempt(before: chess.Board, move: chess.Move, previous_capture: str | None) -> int:
    after = play(before, [move])
    targets = after.occupied_co[after.turn] & ~after.pawns & ~after.kings
    attacks_piece = cheaper = False
    for target in chess.scan_forward(targets):
        attackers = after.attackers_mask(before.turn, target)
        if attackers & ~before.attackers_mask(before.turn, target):
            attacks_piece = True
            value = history._val(after.piece_at(target))
            if any(history._val(after.piece_at(sq)) < value for sq in chess.scan_forward(attackers)):
                cheaper = True
                break
    fresh_capture = before.is_capture(move) and chess.square_name(move.to_square) != previous_capture
    king = after.king(after.turn)
    if king is not None:
        targets |= chess.BB_SQUARES[king] | chess.BB_KING_ATTACKS[king]
    return 2 * attacks_piece + cheaper + fresh_capture + opens_line(before, after, move, targets)


def candidate(game: Game, review) -> dict | None:
    ply = review.ply
    timeline = game.session.timeline
    if not 1 <= ply <= len(timeline) or timeline[ply - 1].get("fen") != review.fen_before:
        return None
    fields = tactic_cards.game_fields(game)
    setup = tactic_cards.setup_of(game, ply)
    recapture = dataset.recapture_square(game.session, review)
    tempt = 0
    if setup["setup"]:
        previous_capture = dataset.capture_square_before(game.session, ply - 1) if recapture else None
        tempt = setup_tempt(chess.Board(setup["prev_fen"]), chess.Move.from_uci(setup["setup"]), previous_capture)
    return {
        "id": card_id(game, ply),
        "ply": ply,
        "fen": review.fen_before,
        "date": game.played.date().isoformat(),
        "move_number": review.move_number,
        "color": review.color,
        "secs": review.seconds_spent,
        "played_san": review.move_san,
        "recapture": recapture,
        "tempt": tempt,
        "note": puzzle_safety.played_note(review.seconds_spent, review.move_san),
        **setup,
        **{key: fields[key] for key in ("game_id", "reviewed_side", "game_url", "white", "black", "speed")},
    }


def _material_threat(null_board: chess.Board, moves: list[chess.Move], won: int | None) -> str:
    captured = _captured_origins(null_board, moves)
    pieces = Counter(null_board.piece_type_at(sq) for sq in captured)
    if pieces:
        return f"They threaten to take {explainer.piece_counts(pieces, 'your')}."
    if won is None or won < 1:
        mover = null_board.turn
        won = lines.material_balance(play(null_board, moves), mover) - lines.material_balance(null_board, mover)
    if won < 1:
        return "They threaten to win material."
    return f"They threaten to win {explainer.material_amount(won)}."


def _other_threat_phrase(null_board: chess.Board, pv: list[str]) -> str:
    first, *rest = pv[:LINE_PLIES]
    board = null_board.copy(stack=False)
    phrase = board.san_and_push(board.parse_uci(first))
    for uci in rest:
        move = board.parse_uci(uci)
        if board.turn == null_board.turn and board.is_capture(move):
            phrase += f" then {board.san(move)}"
        board.push(move)
    return phrase


def threat_card(game: Game, review, pick: dict) -> dict | None:
    if review is None or pick.get("ply") != review.ply or pick.get("fen", review.fen_before) != review.fen_before:
        return None
    card = candidate(game, review)
    expected = pick.get("expected")
    if card is None or expected not in (THREAT, NONE):
        return None
    board = chess.Board(card["fen"])
    if expected == NONE and principles.en_prise(board, board.turn):
        return None
    null_fen = critical.null_move_fen(card["fen"])
    if null_fen is None:
        return None
    null_board = chess.Board(null_fen)
    pv = (pick.get("pv") or [])[:LINE_PLIES]
    moves = legal_prefix(null_board, pv)
    if len(moves) != len(pv) or (expected == THREAT and not moves):
        return None
    mate, won = pick.get("mate"), pick.get("won")
    others = pick.get("others", [])
    card.update(
        expected=expected, null_fen=null_fen, mate=mate, gain=pick.get("gain"), won=won,
        others=others, missed=pick.get("missed", False), squares=pick.get("squares", []),
    )
    steps = explainer.described(null_fen, pv, card["recapture"], card["color"]) if pv else []
    if expected == NONE:
        return {
            **card, "kind": None, "pv": [], "pv_san": [], "null_pv": pv or None, "title": "No threat",
            "explain": "Even with a free move they gain little: nothing hangs and there is no mate threat.",
            "steps_lead": None, "steps": [], "why": steps,
        }
    if mate:
        explain = f"They threaten mate in {mate}."
    else:
        explain = _material_threat(null_board, moves, won)
    other_lines = pick.get("other_lines")
    if other_lines is None and others:
        other_lines = [[uci] for uci in others]
    if other_lines:
        try:
            phrases = [_other_threat_phrase(null_board, line) for line in other_lines]
        except ValueError:
            return None
        if len(phrases) > 1 and any(" then " in phrase for phrase in phrases):
            joined = f"{', '.join(phrases[:-1])}, and {phrases[-1]}"
        else:
            joined = explainer.listed(phrases)
        explain += f" Other threats: {joined}."
    pv_san = lines.pv_to_san(null_board, pv)
    return {
        **card, "kind": threat_kind(board, pv, mate), "pv": pv, "pv_san": pv_san,
        "title": f"Their threat: {pv_san[0]}", "explain": explain,
        "steps_lead": "Their line", "steps": steps, "why": [],
    }


def free_card(game: Game, user_move: principles.UserMove) -> dict | None:
    status = principles.free_piece_no_recapture(user_move)
    board = user_move.board
    moves = user_move.best_line[:LINE_PLIES]
    if status is None or user_move.mine or not moves or not board.is_capture(moves[0]):
        return None
    review = tactic_cards.review_at(game, user_move.ply)
    if review is None or review.fen_before != board.fen():
        return None
    card = candidate(game, review)
    if card is None:
        return None
    square = explainer.captured_square(board, moves[0])
    name = chess.square_name(square)
    squares = sorted(principles.free_targets(user_move) - {user_move.recapture})
    if name not in squares:
        return None
    piece = explainer.piece_name(board.piece_type_at(square))
    pv = [move.uci() for move in moves]
    pv_san = lines.pv_to_san(board, pv)
    return {
        **card, "expected": FREE, "kind": FREE, "squares": squares, "null_fen": card["fen"],
        "pv": pv, "pv_san": pv_san, "mate": None, "gain": None, "won": None, "others": [],
        "missed": status == principles.MISSED, "title": f"Free piece: {pv_san[0]}",
        "explain": f"After {card['setup_san']}, their {piece} on {name} is left unguarded.",
        "steps_lead": "Answer line", "steps": explainer.described(card["fen"], pv, card["recapture"], card["color"]),
        "why": [],
    }


def threats_pool(games: list[Game], verdicts: dict[tuple[str, str], dict]) -> list[dict]:
    cards = {}
    free = []
    for game in games:
        if game.speed != dataset.RAPID:
            continue
        record = verdicts.get((game.game_id, game.session.player), {})
        for pick in record.get("picks", []):
            review = tactic_cards.review_at(game, pick.get("ply"))
            card = threat_card(game, review, pick)
            if card is not None:
                cards.setdefault(tactic_cards.position_key(card["fen"]), card)
        for move in principles.user_moves(game, dataset.move_rows(game)):
            card = free_card(game, move)
            if card is not None:
                free.append((move.loss, card))
    for _, card in sorted(free, key=lambda item: (-item[0], item[1]["game_id"], item[1]["ply"])):
        cards.setdefault(tactic_cards.position_key(card["fen"]), card)
    return list(cards.values())


def _largest_remainder_quotas(size: int, counts: dict[str, int]) -> dict[str, int]:
    total = sum(counts.values())
    parts = {key: divmod(size * count, total) for key, count in counts.items()}
    quotas = {key: whole for key, (whole, _) in parts.items()}
    order = sorted(parts, key=lambda key: -parts[key][1])
    for key in order[:size - sum(quotas.values())]:
        quotas[key] += 1
    return quotas


def stratified_pool(cards: list[dict]) -> list[dict]:
    ordered = sorted(cards, key=lambda card: (
        not (card["expected"] == THREAT and card["missed"]), puzzle_safety.shuffle_key(card),
    ))
    counts = Counter(card["expected"] for card in ordered)
    kinds = {expected: counts[expected] for expected in (THREAT, NONE, FREE) if counts[expected]}
    parts = {stage: round(share * 1000) for stage, share in GAME_PHASE_SHARES.items()}
    groups = {(expected, stage): [] for stage in parts for expected in kinds}
    for card in ordered:
        stage = history._phase(card["fen"], card["move_number"])
        groups[card["expected"], stage].append(card)

    size = len(cards) if len(cards) >= len(GAME_PHASE_SHARES) else 0
    for total in range(size, 0, -1):
        quotas = {
            (expected, stage): quota
            for expected, count in _largest_remainder_quotas(total, kinds).items()
            for stage, quota in _largest_remainder_quotas(count, parts).items()
        }
        if all((1 if group else 0) <= quotas[key] <= len(group) for key, group in groups.items()):
            return [card for key, group in groups.items() for card in group[:quotas[key]]]
    return [card for group in groups.values() for card in group]


def serving_order(cards: list[dict]) -> list[dict]:
    quiet_left = sum(card["missed"] for card in cards)
    lead, rest = [], []
    for card in sorted(cards, key=puzzle_safety.shuffle_key):
        if card["missed"]:
            lead.append(card)
        elif card["expected"] == NONE and quiet_left:
            lead.append(card)
            quiet_left -= 1
        else:
            rest.append(card)
    return lead + rest


def _build_pool() -> dict:
    games, _ = dataset.load_games()
    rapid = filters.select(games)
    cards = threats_pool(rapid, read_verdicts())
    return {"cards": serving_order(stratified_pool(cards)), "all_cards": serving_order(cards)}


def pool(*, refresh: bool = False) -> dict:
    return puzzle_scan.cached_pool(SOURCE, _POOL, _POOL_LOCK, verdicts_path(), _build_pool, refresh)


def daily_goal() -> int:
    return min(DAILY_GOAL, len(pool()["cards"]))


def pick_daily(
    cards: list[dict], attempts: dict[str, list], today: datetime.date, every: list[dict] | None = None,
) -> dict | None:
    by_id = {card["id"]: card for card in every or cards}
    due = puzzle_mistakes.missed_due(list(by_id), attempts, today.isoformat())
    capped = [cid for cid in due if by_id[cid]["expected"] == FREE][DAILY_FREE_LIMIT:]
    kinds = {cid: NONE if by_id[cid]["expected"] == NONE else THREAT for cid in due if cid not in capped}
    missed = puzzle_mistakes.missed_today(list(kinds), kinds)
    side, returning = puzzle_mistakes.next_place(SOURCE, (THREAT, NONE), missed, attempts, today.isoformat())
    if returning:
        return by_id[returning]
    firsts = {
        cid: first["expected"] for cid, tries in attempts.items()
        if (first := puzzle_scan._first_today(tries, today))
    }
    to_come = [by_id[cid] for cid in missed if cid not in firsts]
    counts = Counter([*firsts.values(), *(card["expected"] for card in to_come)])
    allow_free = counts[FREE] < DAILY_FREE_LIMIT
    eligible = [card for card in cards if allow_free or card["expected"] != FREE]
    waiting = [card for card in eligible if card["id"] not in firsts]
    choices = waiting or to_come or eligible
    threats = [card for card in choices if card["expected"] != NONE]
    quiet = [card for card in choices if card["expected"] == NONE]
    if not quiet or (threats and side == THREAT):
        return puzzle_safety.pick_next(threats, attempts)

    def none_key(indexed: tuple[int, dict]) -> tuple:
        index, card = indexed
        priority = puzzle_safety.serve_key(attempts.get(card["id"], []), index)
        gain = card.get("gain")
        distance = abs(QUIET_CP - gain) if gain is not None else float("inf")
        return (*priority[:-1], -card["tempt"], distance, index)

    return min(enumerate(quiet), key=none_key)[1]


def next_card(state: dict) -> dict | None:
    today = config.training_day(_now())
    found = pool()
    card = pick_daily(found["cards"], puzzle_scan.histories(state, SOURCE), today, found["all_cards"])
    if card is None:
        return None
    goal = daily_goal()
    puzzle_rating.update_state(lambda fresh: puzzle_scan._queue(fresh, QUEUE, today, goal))
    return {**card, "source": SOURCE, "phase": puzzle_safety.ASK, "answer": None}


def day_status(state: dict, today: datetime.date | None = None) -> dict:
    return puzzle_safety.goal_status(state, SOURCE, daily_goal(), today or config.training_day(_now()))


def question(puzzle: dict) -> str:
    return "Tap what their last move threatens, or the piece it left loose. Neither? Tap No threat."


def served(puzzle: dict, state: dict) -> dict:
    setup = puzzle["setup"] if puzzle["prev_fen"] else None
    return {
        "id": puzzle["id"], "source": SOURCE, "fen": puzzle["prev_fen"] if setup else puzzle["fen"],
        "setup_move": setup, "setup_san": puzzle["setup_san"] if setup else None,
        "solve_fen": puzzle["fen"], "side_to_move": puzzle["color"],
        "question": question(puzzle), "day": day_status(state),
        "game_id": puzzle["game_id"], "reviewed_side": puzzle["reviewed_side"],
        "ply": puzzle["ply"], "game_url": puzzle["game_url"],
        "badge": {key: puzzle[key] for key in ("white", "black", "speed", "date")},
    }


def answer(prog, call: str, square: str | None) -> dict:
    puzzle = prog.puzzle
    if puzzle["phase"] != puzzle_safety.ASK:
        return {"error": "This card is already answered."}
    if call not in (THREAT, NONE):
        return {"error": f"call must be threat or none, got {call!r}"}
    if call == THREAT and square not in chess.SQUARE_NAMES:
        return {"error": "Tap a square."}
    puzzle["answer"] = NONE if call == NONE else square
    return finish(prog)


def _attempt(prog, at: str) -> dict:
    puzzle = prog.puzzle
    choice = puzzle["answer"]
    ok = choice == NONE if puzzle["expected"] == NONE else choice in puzzle["squares"]
    return {
        "id": f"{puzzle['id']}@{at}", "at": at, "ok": ok, "answer": choice,
        **{key: puzzle[key] for key in ("expected", "kind", "missed", "pv", "pv_san", "tempt")},
        "secs": round(time.time() - prog.started_at, 1),
    }


def finish(prog) -> dict:
    puzzle = prog.puzzle
    puzzle["phase"] = puzzle_safety.DONE
    prog.finished = True
    if not prog.scored:
        attempt = _attempt(prog, _now().isoformat(timespec="seconds"))
        puzzle_rating.update_state(lambda state: puzzle_scan._file(state, SOURCE, puzzle["id"], attempt))
        puzzle["attempt"] = attempt
        prog.scored = True
    return result(prog)


def outcome_of(attempt: dict) -> str:
    if attempt["expected"] == NONE:
        return "clear" if attempt["ok"] else "false_alarm"
    if attempt["answer"] == NONE:
        return "missed"
    return "found" if attempt["ok"] else "wrong_square"


def result(prog) -> dict:
    puzzle = prog.puzzle
    attempt = puzzle["attempt"]
    outcome = outcome_of(attempt)
    expected = puzzle["expected"]
    tags = [KIND_LABELS[puzzle["kind"]]] if puzzle["kind"] else []
    if puzzle["missed"]:
        tags.append("missed in the game")
    return {
        "phase": puzzle_safety.DONE, "ok": attempt["ok"], "expected": expected, "answer": attempt["answer"],
        "outcome": outcome,
        "headline": (FREE_HEADLINES if expected == FREE else HEADLINES)[outcome],
        "tags": tags,
        **{key: puzzle[key] for key in ("title", "explain", "steps_lead", "steps", "why", "note")},
        "line": {
            "base": puzzle["fen"] if expected == FREE else puzzle["null_fen"],
            "ucis": puzzle["pv"], "sans": puzzle["pv_san"],
        },
        "marks": {
            "move": puzzle["pv"][0] if expected == FREE else None,
            "threat": puzzle["pv"][0] if expected == THREAT else None,
            "squares": puzzle["squares"], "pick": None if attempt["answer"] == NONE else attempt["answer"],
            "pick_ok": attempt["ok"],
        },
        "times": puzzle_scan._times(attempt),
        "day": day_status(puzzle_rating.load_state()),
    }


def stats(state: dict) -> dict:
    histories = puzzle_scan.histories(state, SOURCE)
    firsts = puzzle_scan.first_attempts(histories)
    lines_out = []
    for expected, label in ((THREAT, "Threat cards"), (NONE, "No-threat cards"), (FREE, "Free pieces")):
        group = [a for a in firsts if a.get("expected") == expected]
        if not group:
            continue
        right = sum(1 for a in group if a.get("ok"))
        line = f"{label}: right first try {puzzle_scan._share(right, len(group))}"
        if expected == THREAT:
            quiet = sum(1 for a in group if a.get("answer") == NONE)
            line += f" · said No threat {quiet}/{len(group)}"
        lines_out.append(line)
    threats = [a for a in firsts if a.get("expected") == THREAT and a.get("kind")]
    kinds = Counter(a["kind"] for a in threats)
    if kinds:
        correct = Counter(a["kind"] for a in threats if a.get("ok"))
        ranked = sorted(kinds, key=lambda kind: (-kinds[kind], KIND_LABELS.get(kind, kind)))
        lines_out.append("By kind (right/seen): " + " · ".join(
            f"{KIND_LABELS.get(kind, kind)} {correct[kind]}/{kinds[kind]}" for kind in ranked
        ))
    missed = [a for a in firsts if a.get("missed")]
    if missed:
        right = sum(1 for a in missed if a.get("ok"))
        lines_out.append(f"Missed in your games: right first try {right}/{len(missed)}")
    times = [a["secs"] for history in histories.values() for a in history if a.get("secs") is not None]
    median = puzzle_scan._median(times)
    if median is not None:
        lines_out.append(f"Time per card: median {median:.1f} s (n={len(times)})")
    lines_out.extend(puzzle_scan.band_stats(firsts, NONE, "No-threat cards U", 3))
    return {"n": len(firsts), "lines": lines_out}


def attempt_docs(state: dict) -> dict:
    docs = puzzle_scan.quiz_docs(state, SOURCE, "kind")
    cards = pool()["all_cards"] if state else []
    records = {
        card["id"]: {
            **{key: card[key] for key in ("id", "expected", "kind", "pv", "pv_san", "missed", "tempt")},
            "kind_label": KIND_LABELS.get(card["kind"]),
        }
        for card in cards
    }
    return {"mode": SOURCE, "docs": docs, "records": records, "queue": puzzle_mistakes.day_queue(state, QUEUE)}
