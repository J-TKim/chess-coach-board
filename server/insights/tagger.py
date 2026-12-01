from dataclasses import dataclass
from typing import Optional

import chess

from server.core import history
from server.core.lines import material_balance

FORMER_OTHER = ("delayed_material", "king_safety", "endgame_technique", "opening_inaccuracy", "positional", "other")
PRIMARY_TAGS = ("allowed_mate", "allowed_fork", "hung_piece", "missed_tactic") + FORMER_OTHER
SIMPLE_CAPTURE = "missed_capture_simple"
SUB_TYPES = {
    "allowed_mate": ("back_rank",),
    "missed_tactic": ("mate", "fork", "pin", "discovery", SIMPLE_CAPTURE, "capture", "other"),
}
BELOW_THRESHOLD = "below_threshold"
MINOR_PIECE = history._PIECE_VALUE[chess.KNIGHT]
NET_LOSS_MIN = 2
HUNG_OPPONENT_MOVES = 2
DELAYED_OPPONENT_MOVES = 4
SETTLE_PLIES = 3
KING_SAFETY_PLIES = 3
KING_CHECKS = 2
KING_ZONE_GAIN = 2
OPENING_BALANCE = 20.0
THROWN_WIN_BEFORE = 70.0
THROWN_WIN_AFTER = 50.0
SLIDERS = (chess.BISHOP, chess.ROOK, chess.QUEEN)


@dataclass(frozen=True)
class FlaggedMove:
    fen_before: str
    move_uci: str
    best_line: tuple
    reply_line: tuple
    reply_mate: Optional[int]
    best_mate: Optional[int]
    win_before: float
    win_after: float
    mistake_threshold: float
    move_number: int
    recapture_square: Optional[str]


@dataclass(frozen=True)
class Tag:
    primary: str
    sub: Optional[str]
    thrown_win: bool


def thrown_win(win_before, win_after):
    return win_before >= THROWN_WIN_BEFORE and win_after <= THROWN_WIN_AFTER


def legal_prefix(board, ucis):
    replay = board.copy(stack=False)
    moves = []
    for uci in ucis:
        try:
            move = chess.Move.from_uci(uci)
        except ValueError:
            break
        if move not in replay.legal_moves:
            break
        moves.append(move)
        replay.push(move)
    return moves


def play(board, moves):
    replay = board.copy(stack=False)
    for move in moves:
        replay.push(move)
    return replay


def captured_value(board, move):
    if not board.is_capture(move):
        return 0
    if board.is_en_passant(move):
        return history._PIECE_VALUE[chess.PAWN]
    return history._val(board.piece_at(move.to_square))


def settled(board, moves, plies):
    replay = board.copy(stack=False)
    capture_square = None
    for index, move in enumerate(moves[: plies + SETTLE_PLIES]):
        is_capture = replay.is_capture(move)
        if index >= plies and not (is_capture and move.to_square == capture_square):
            break
        capture_square = move.to_square if is_capture else None
        replay.push(move)
    return replay


def mating_move(board, moves, victim):
    replay = board.copy(stack=False)
    for move in moves:
        before = replay.copy(stack=False)
        replay.push(move)
        if replay.is_checkmate():
            return (before, move) if replay.turn == victim else None
    return None


def opponent_gross_loss(after, reply, opponent_moves):
    replay = after.copy(stack=False)
    lost = 0
    for index, move in enumerate(reply[: 2 * opponent_moves - 1]):
        if index % 2 == 0:
            lost += captured_value(replay, move)
        replay.push(move)
    return lost


def keeps_more_material_than(board, best, played, plies, color):
    best_end = settled(board, best, plies)
    played_end = settled(board, played, plies)
    return material_balance(best_end, color) - material_balance(played_end, color) >= NET_LOSS_MIN


def allows_mate(after, reply, reply_mate, us):
    return (reply_mate is not None and reply_mate > 0) or mating_move(after, reply, us) is not None


def back_rank_sub(after, reply, us):
    found = mating_move(after, reply, us)
    if found is None:
        return None
    before, move = found
    home_rank = 0 if us == chess.WHITE else 7
    king_home = chess.square_rank(before.king(us)) == home_rank
    return "back_rank" if king_home and history._is_back_rank_mate(before, move, us) else None


def line_wins(start, line, victim):
    hit = play(start, line[:1])
    return material_balance(hit, victim) - material_balance(play(hit, line[1:]), victim) >= NET_LOSS_MIN


def allows_fork(after, reply, us):
    if not reply or not history._is_fork(after, reply[0]):
        return False
    return line_wins(after, reply, us)


def hangs_material(board, after, best, move, reply, us, opponent_moves):
    if opponent_gross_loss(after, reply, opponent_moves) < MINOR_PIECE:
        return False
    played = [move] + reply
    plies = min(2 * opponent_moves + 1, len(played))
    if material_balance(settled(board, played, plies), us) - material_balance(board, us) > -NET_LOSS_MIN:
        return False
    return keeps_more_material_than(board, best, played, plies, us)


def zone_attacks(board, color):
    zone = chess.SquareSet(chess.BB_KING_ATTACKS[board.king(color)])
    return sum(1 for square in zone if board.is_attacked_by(not color, square))


def king_pressure(start, moves, color):
    replay = start.copy(stack=False)
    baseline = zone_attacks(replay, color)
    checks, peak = 0, baseline
    for index, move in enumerate(moves[:KING_SAFETY_PLIES]):
        replay.push(move)
        if index % 2 == 0:
            checks += replay.is_check()
            peak = max(peak, zone_attacks(replay, color))
    return checks, peak - baseline


def pressured(pressure):
    checks, zone_gain = pressure
    return checks >= KING_CHECKS or zone_gain >= KING_ZONE_GAIN


def exposes_king(board, after, best, reply, us):
    if not pressured(king_pressure(after, reply, us)):
        return False
    return not best or not pressured(king_pressure(play(board, best[:1]), best[1:], us))


def simple_capture(board, move, recapture_square):
    if not board.is_capture(move):
        return False
    if recapture_square is not None and move.to_square == chess.parse_square(recapture_square):
        return True
    return not board.attackers(not board.turn, move.to_square)


def hanging_targets(board, color):
    return {
        square
        for square, piece in board.piece_map().items()
        if piece.color != color
        and piece.piece_type != chess.KING
        and history._val(piece) >= MINOR_PIECE
        and history._is_hanging(board, square)
    }


def creates_threat(board, move):
    us = board.turn
    after = play(board, [move])
    if after.is_check():
        return True
    threat = play(after, [chess.Move.null()])
    if history._allowed_mate_in_1(threat) is not None:
        return True
    return bool(hanging_targets(threat, us) - hanging_targets(board, us))


def is_forcing(board, move):
    return board.gives_check(move) or board.is_capture(move) or creates_threat(board, move)


def first_piece_beyond(board, origin, square):
    for candidate in chess.SquareSet(chess.ray(origin, square)):
        if candidate in (origin, square) or board.piece_at(candidate) is None:
            continue
        if square in chess.SquareSet(chess.between(origin, candidate)) and not (
            chess.between(square, candidate) & board.occupied
        ):
            return candidate
    return None


def pin_victims(board, square):
    pinner = board.piece_at(square)
    if pinner is None or pinner.piece_type not in SLIDERS:
        return []
    victims = []
    for target in board.attacks(square):
        victim = board.piece_at(target)
        if victim is None or victim.color == pinner.color or victim.piece_type == chess.KING:
            continue
        if history._val(victim) < MINOR_PIECE:
            continue
        behind = first_piece_beyond(board, square, target)
        if behind is None:
            continue
        hidden = board.piece_at(behind)
        if hidden.color != pinner.color and (
            hidden.piece_type == chess.KING or history._val(hidden) > history._val(victim)
        ):
            victims.append(target)
    return victims


def creates_pin(board, move):
    return bool(pin_victims(play(board, [move]), move.to_square))


def creates_discovery(board, move):
    us = board.turn
    after = play(board, [move])
    for square in chess.SquareSet(board.occupied_co[us]):
        piece = board.piece_at(square)
        if square == move.from_square or piece.piece_type not in SLIDERS:
            continue
        for target in after.attacks(square) - board.attacks(square):
            victim = after.piece_at(target)
            if victim is None or victim.color == us:
                continue
            if (
                victim.piece_type == chess.KING
                or history._val(victim) > history._val(piece)
                or (history._val(victim) >= MINOR_PIECE and history._is_hanging(after, target))
            ):
                return True
    return False


def tactic_kind(board, best, best_mate, recapture_square):
    move = best[0]
    if (best_mate is not None and best_mate > 0) or mating_move(board, best, not board.turn):
        return "mate"
    if history._is_fork(board, move):
        return "fork"
    if creates_pin(board, move):
        return "pin"
    if creates_discovery(board, move):
        return "discovery"
    if simple_capture(board, move, recapture_square):
        return SIMPLE_CAPTURE
    if board.is_capture(move):
        return "capture"
    return "other"


def misses_tactic(board, move, best, flagged):
    if not best or best[0] == move:
        return False
    if flagged.win_before - flagged.win_after < flagged.mistake_threshold:
        return False
    return is_forcing(board, best[0])


def tag_move(flagged):
    board = chess.Board(flagged.fen_before)
    us = board.turn
    move = chess.Move.from_uci(flagged.move_uci)
    after = play(board, [move])
    reply = legal_prefix(after, flagged.reply_line)
    best = legal_prefix(board, flagged.best_line)
    thrown = thrown_win(flagged.win_before, flagged.win_after)
    if allows_mate(after, reply, flagged.reply_mate, us):
        return Tag("allowed_mate", back_rank_sub(after, reply, us), thrown)
    if allows_fork(after, reply, us):
        return Tag("allowed_fork", None, thrown)
    if hangs_material(board, after, best, move, reply, us, HUNG_OPPONENT_MOVES):
        return Tag("hung_piece", None, thrown)
    if misses_tactic(board, move, best, flagged):
        return Tag("missed_tactic", tactic_kind(board, best, flagged.best_mate, flagged.recapture_square), thrown)
    if hangs_material(board, after, best, move, reply, us, DELAYED_OPPONENT_MOVES):
        return Tag("delayed_material", None, thrown)
    if exposes_king(board, after, best, reply, us):
        return Tag("king_safety", None, thrown)
    phase = history._phase(flagged.fen_before, flagged.move_number)
    if phase == "endgame":
        return Tag("endgame_technique", None, thrown)
    if phase == "opening" and abs(flagged.win_before - 50.0) <= OPENING_BALANCE:
        return Tag("opening_inaccuracy", None, thrown)
    if reply:
        return Tag("positional", None, thrown)
    return Tag("other", None, thrown)
