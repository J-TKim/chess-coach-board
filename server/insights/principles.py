import datetime
import json
import os
from dataclasses import dataclass
from functools import cached_property
from typing import Optional

import chess

from server import config
from server.core import history
from server.core.lines import material_balance
from server.insights.dataset import mate_for, opponent_line, recapture_square
from server.insights.tagger import NET_LOSS_MIN, legal_prefix, play, settled

AUTO = "auto"
MANUAL = "manual"
STATUSES = (AUTO, MANUAL)
FIELDS = ("id", "name", "rule", "sources", "studied_on", "detector", "status")
TEXT_FIELDS = ("id", "name", "rule")
KEPT = "kept"
MISSED = "missed"
FOUND_PLIES = 6
FORCING_MARKS = "+#x"
DETECTORS = (
    "safe_move",
    "threat_piece",
    "mate_threat",
    "free_piece",
    "forcing",
    "safe_move_no_trade",
    "threat_piece_no_trade",
    "free_piece_no_recapture",
    "forcing_with_mate",
    "safe_move_no_trade_confirmed",
    "threat_piece_no_trade_confirmed",
    "fork_found",
    "fork_allowed",
    "check_allowed_confirmed",
    "pin_found",
    "mate_found",
    "clock_checkpoints",
)


def catalog_path():
    return os.path.join(config.DATA_DIR, "principles.json")


def aliases_path():
    return os.path.join(config.DATA_DIR, "principle_aliases.json")


def is_day(value):
    try:
        return datetime.date.fromisoformat(value).isoformat() == value
    except (TypeError, ValueError):
        return False


def is_source(source):
    return (
        isinstance(source, dict)
        and isinstance(source.get("title"), str)
        and bool(source["title"].strip())
        and (source.get("url") is None or isinstance(source["url"], str))
    )


def source_date_problems(sources, studied_on):
    problems = []
    for source in sources:
        day = source.get("studied_on")
        if day is None:
            continue
        if not is_day(day):
            problems.append(f"source {source['title']!r}: studied_on expects YYYY-MM-DD, got {day!r}")
        elif is_day(studied_on) and day < studied_on:
            problems.append(f"source {source['title']!r}: studied_on {day} is earlier than the principle's {studied_on}")
    return problems


def status_names(path=None):
    path = path or aliases_path()
    try:
        with open(path, encoding="utf-8") as fh:
            aliases = json.load(fh).get("status", {})
    except FileNotFoundError:
        aliases = {}
    except AttributeError:
        aliases = None
    if not isinstance(aliases, dict) or not all(
        status in STATUSES and isinstance(names, list) and all(isinstance(name, str) for name in names)
        for status, names in aliases.items()
    ):
        raise ValueError(f'{path}: expected {{"status": {{"auto" or "manual": [other names accepted on read]}}}}')
    return dict({status: status for status in STATUSES}, **{name: status for status, names in aliases.items() for name in names})


def entry_problems(entry, seen, statuses):
    if not isinstance(entry, dict):
        return ["not an object"]
    missing = [field for field in FIELDS if field not in entry]
    if missing:
        return [f"missing {', '.join(missing)}"]
    problems = [f"{field} must be a non-empty string" for field in TEXT_FIELDS if not isinstance(entry[field], str) or not entry[field].strip()]
    if isinstance(entry["id"], str) and entry["id"] in seen:
        problems.append(f"id {entry['id']!r} is used twice")
    if not isinstance(entry["sources"], list) or not all(is_source(source) for source in entry["sources"]):
        problems.append('sources must be a list of {"title": text, "url": text or null, "studied_on": optional YYYY-MM-DD}')
    else:
        problems += source_date_problems(entry["sources"], entry["studied_on"])
    if not is_day(entry["studied_on"]):
        problems.append(f"studied_on expects YYYY-MM-DD, got {entry['studied_on']!r}")
    status = statuses.get(entry["status"]) if isinstance(entry["status"], str) else None
    if status is None:
        problems.append(f"status must be {' or '.join(STATUSES)}, got {entry['status']!r}")
    elif status == AUTO and entry["detector"] not in DETECTORS:
        problems.append(f"detector {entry['detector']!r} is not one of {', '.join(DETECTORS)}")
    elif status == MANUAL and not (entry["detector"] is None or isinstance(entry["detector"], str)):
        problems.append("detector must be text or null")
    return problems


def load_catalog(path=None, aliases=None):
    path = path or catalog_path()
    statuses = status_names(aliases)
    with open(path, encoding="utf-8") as fh:
        catalog = json.load(fh)
    entries = catalog.get("principles") if isinstance(catalog, dict) else None
    if not isinstance(entries, list):
        raise ValueError(f"{path}: expected an object with a 'principles' list")
    problems, seen = [], set()
    for number, entry in enumerate(entries, start=1):
        label = entry.get("id") if isinstance(entry, dict) else None
        named = f"principle {number} ({label})" if isinstance(label, str) and label else f"principle {number}"
        problems += [f"{named}: {problem}" for problem in entry_problems(entry, seen, statuses)]
        if isinstance(label, str):
            seen.add(label)
    if problems:
        raise ValueError(f"{path}: " + "; ".join(problems))
    return [dict(entry, status=statuses[entry["status"]]) for entry in entries]


@dataclass(frozen=True)
class UserMove:
    game_id: str
    date: str
    ply: int
    move_number: int
    san: str
    best_san: Optional[str]
    loss: float
    bad: bool
    board: chess.Board
    move: chess.Move
    after: chess.Board
    recapture: Optional[str]
    reply: tuple
    best_line: tuple
    mate_before: Optional[int]
    mate_after: Optional[int]
    clock_after: Optional[float]
    time_control: Optional[str]
    previous: Optional[chess.Board]

    @cached_property
    def mine(self) -> frozenset:
        return en_prise(self.board, self.board.turn)

    @cached_property
    def theirs(self) -> frozenset:
        return en_prise(self.board, not self.board.turn)

    @cached_property
    def mine_after(self) -> frozenset:
        return en_prise(self.after, self.board.turn)

    @cached_property
    def mine_previous(self) -> Optional[frozenset]:
        return None if self.previous is None else en_prise(self.previous, self.board.turn)

    @cached_property
    def theirs_previous(self) -> Optional[frozenset]:
        return None if self.previous is None else en_prise(self.previous, not self.board.turn)


def en_prise(board, color):
    return frozenset(
        square
        for square, piece in board.piece_map().items()
        if piece.color == color and piece.piece_type != chess.KING and history._is_hanging(board, square)
    )


def user_moves(game, rows):
    sess = game.session
    by_ply = {row["ply"]: row for row in rows}
    for review in sess.all_moves:
        row = by_ply.get(review.ply)
        if row is None:
            continue
        board = chess.Board(review.fen_before)
        move = chess.Move.from_uci(review.move_uci)
        after = play(board, [move])
        after_node = sess.timeline[review.ply] if review.ply < len(sess.timeline) else {}
        yield UserMove(
            game_id=row["game_id"],
            date=row["date"],
            ply=row["ply"],
            move_number=row["move_number"],
            san=row["san"],
            best_san=row["best_san"],
            loss=row["loss"],
            bad=row["loss"] >= row["mistake_threshold"],
            board=board,
            move=move,
            after=after,
            recapture=recapture_square(sess, review),
            reply=tuple(legal_prefix(after, opponent_line(review.comment, review.fen_after, after_node.get("best_uci")))),
            best_line=tuple(legal_prefix(board, review.best_line_uci)),
            mate_before=mate_for(sess.timeline[review.ply - 1], sess.player),
            mate_after=mate_for(after_node, sess.player) if after_node else None,
            clock_after=row["clock_after"],
            time_control=sess.headers.get("TimeControl"),
            previous=chess.Board(sess.timeline[review.ply - 2]["fen"]) if review.ply > 2 else None,
        )


def takes_back(square, san):
    return square is not None and "x" in san and square in san


def quiet(san):
    return not any(mark in san for mark in FORCING_MARKS)


def failed_try(user_move):
    return user_move.bad and not quiet(user_move.san)


def forcing_best(user_move, marks):
    best = user_move.best_san or ""
    if not any(mark in best for mark in marks):
        return None
    if takes_back(user_move.recapture, best):
        return None
    return best


def forcing_verdict(user_move, marks):
    best = forcing_best(user_move, marks)
    if best is None:
        return None
    if user_move.san == best:
        return KEPT
    return MISSED if user_move.bad else None


def forcing_with_mate(user_move):
    return forcing_verdict(user_move, FORCING_MARKS)


def free_targets(user_move):
    best = user_move.best_san or ""
    if user_move.theirs_previous is None or "x" not in best:
        return set()
    freed = user_move.theirs - user_move.theirs_previous
    return {chess.square_name(square) for square in freed if chess.square_name(square) in best}


def free_piece_no_recapture(user_move):
    if not free_targets(user_move) - {user_move.recapture}:
        return None
    return MISSED if user_move.bad else KEPT


def line_gain(board, line):
    return material_balance(settled(board, list(line), FOUND_PLIES), board.turn) - material_balance(board, board.turn)


def mating(user_move):
    return user_move.mate_before is not None and user_move.mate_before > 0


def forcing_win(user_move):
    best = forcing_best(user_move, FORCING_MARKS)
    if best is None:
        return False
    if mating(user_move) or "#" in best:
        return True
    return bool(user_move.best_line) and line_gain(user_move.board, user_move.best_line) >= NET_LOSS_MIN
