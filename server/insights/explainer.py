from collections import Counter
from typing import get_args

import chess

from server.core import history, lines
from server.core.evaluation import Classification
from server.core.lines import material_balance, parse_move

from server.insights.dataset import FLAGGED, flagged_move, thresholds_of
from server.insights.filters import MOVE_NUMBER
from server.insights.openings import SIDES
from server.insights.tagger import (
    MINOR_PIECE,
    NET_LOSS_MIN,
    FlaggedMove,
    captured_value,
    first_piece_beyond,
    hanging_targets,
    legal_prefix,
    pin_victims,
    play,
    recaptured,
    tag_move,
)

GRADES = get_args(Classification)
MAX_PLIES = 6
LINE_PLIES = 3
STEP_PLIES = 12
MAX_SCENES = 3
NUMBER_WORDS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
STOPS = "stops"
RULES_OUT = "rules out"
HEAD_JOIN = " · "
TAG_JOIN = " + "
SQUARE_JOIN = "·"
CHECK_BLOCKED = "blocks the check"
CHECK_ESCAPED = "escapes check"
CHECK_TAKEN = "takes the checker"
CHECK_STEPPED = "king steps out"
YOU, THEY = "You", "They"
CAPTURE_TAGS = ("capture", "recapture")
ESCAPED = "escapes"
AIMS = "aims at"
OPENS = "opens an attack on"
CHECKMATE = "Checkmate"
STALEMATE = "Stalemate"
ORDINALS = ("1st", "2nd", "3rd", "4th", "5th", "6th", "7th", "8th")


def piece_name(piece_type):
    return chess.piece_name(piece_type)


def line_name(origin, target):
    if chess.square_file(origin) == chess.square_file(target):
        return f"{chess.FILE_NAMES[chess.square_file(target)]}-file"
    if chess.square_rank(origin) == chess.square_rank(target):
        return f"{ORDINALS[chess.square_rank(target)]} rank"
    return f"{chess.square_name(target)} diagonal"


def strictly_between(origin, target):
    return chess.SquareSet(chess.between(origin, target))


def by_value(board, squares):
    return sorted(squares, key=lambda square: (-history._val(board.piece_at(square)), square))


def piece_labels(board, squares):
    names = {square: piece_name(board.piece_type_at(square)) for square in squares}
    repeated = Counter(names.values())
    return {square: f"{chess.square_name(square)} {name}" if repeated[name] > 1 else name for square, name in names.items()}


def listed(words):
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


def new_attackers(board, after, move, color, square):
    before = board.attackers(color, square)
    found = after.attackers(color, square) - before
    if move.from_square in before:
        found.discard(move.to_square)
    return found


def new_attacks(board, after, move):
    us = board.turn
    winning, pressing = [], []
    for target in chess.SquareSet(after.occupied_co[not us]):
        victim = after.piece_at(target)
        if victim.piece_type == chess.KING or history._val(victim) < MINOR_PIECE:
            continue
        attackers = new_attackers(board, after, move, us, target)
        if not attackers:
            continue
        cheaper = any(history._val(after.piece_at(attacker)) < history._val(victim) for attacker in attackers)
        (winning if cheaper or not after.attackers(not us, target) else pressing).append(target)
    return winning, pressing


def fork_targets(board, move):
    if not history._is_fork(board, move):
        return []
    after = play(board, [move])
    forker = after.piece_at(move.to_square)
    return [
        target
        for target in after.attacks(move.to_square)
        if after.color_at(target) == (not forker.color)
        and (after.piece_type_at(target) == chess.KING or history._val(after.piece_at(target)) >= history._val(forker))
    ]


def trade_offers(after, move):
    square = move.to_square
    piece = after.piece_at(square)
    if history._val(piece) < MINOR_PIECE or not after.attackers(piece.color, square):
        return []
    offers = []
    for target in after.attacks(square):
        other = after.piece_at(target)
        if other and other.color != piece.color and other.piece_type == piece.piece_type and square in after.attacks(target):
            offers.append(target)
    return offers


def escaped(board, after, move):
    if board.is_check():
        return CHECK_ESCAPED if move.from_square == board.king(board.turn) else None
    if history._val(board.piece_at(move.from_square)) < MINOR_PIECE or board.is_castling(move):
        return None
    if history._is_hanging(board, move.from_square) and not history._is_hanging(after, move.to_square):
        return ESCAPED
    return None


def mate_reasons(board, after, move, null, threat):
    us = board.turn
    target = threat.to_square
    if move.to_square in strictly_between(threat.from_square, target):
        return [("block", f"blocks the {line_name(threat.from_square, target)}")]
    reasons = []
    if new_attackers(board, after, move, us, target):
        reasons.append(("guard", target))
    for supporter in null.attackers(not us, target):
        if supporter != threat.from_square and move.to_square in strictly_between(supporter, target):
            owner = f"{chess.square_name(supporter)} {piece_name(null.piece_type_at(supporter))}'s"
            reasons.append(("block", f"blocks the {owner} {line_name(supporter, target)}"))
    return reasons


def guards(board, after, move, null):
    us = board.turn
    covered, blocks = [], []
    for target in by_value(board, hanging_targets(board, not us) - hanging_targets(after, not us)):
        if target == move.from_square or after.color_at(target) != us:
            continue
        if after.attackers(not us, target) and new_attackers(board, after, move, us, target):
            covered.append(target)
        for attacker in board.attackers(not us, target):
            capture = chess.Move(attacker, target)
            if move.to_square in strictly_between(attacker, target) and capture in null.legal_moves:
                blocks.append(f"blocks the {line_name(attacker, target)} ({RULES_OUT} {null.san(capture)})")
    return covered, blocks


def check_blocked(board, move):
    king = board.king(board.turn)
    return any(move.to_square in strictly_between(checker, king) for checker in board.checkers())


def stopped_threat(after, null):
    threat = history._allowed_mate_in_1(null)
    if threat is None or after.is_check() or history._allowed_mate_in_1(after) is not None:
        return None, None
    return threat, f"{STOPS if threat in after.legal_moves else RULES_OUT} {null.san(threat)}"


def defence_tags(board, after, move, null, threat):
    reasons = mate_reasons(board, after, move, null, threat) if threat else []
    covered, blocks = guards(board, after, move, null)
    mate_squares = [square for kind, square in reasons if kind == "guard" and isinstance(square, int)]
    guarded = mate_squares + [square for square in covered if square not in mate_squares]
    tags = []
    if guarded:
        tags.append(["guard", f"guards {SQUARE_JOIN.join(chess.square_name(square) for square in guarded)}", bool(mate_squares)])
    tags += [["block", text, True] for kind, text in reasons if kind == "block"]
    tags += [["block", text, False] for text in blocks]
    return tags


def capture_tag(board, move, recapture_square, hosts_threat):
    captured = chess.PAWN if board.is_en_passant(move) else board.piece_type_at(move.to_square)
    again = recapture_square is not None and move.to_square == chess.parse_square(recapture_square)
    kind = "recapture" if again else "capture"
    return [kind, f"{kind}s the {piece_name(captured)}", hosts_threat]


def target_tags(board, after, move):
    forked = fork_targets(board, move)
    pinned = pin_victims(after, move.to_square)
    offers = [target for target in trade_offers(after, move) if target not in pinned and target not in forked]
    named = set(forked) | set(pinned) | set(offers)
    winning, pressing = new_attacks(board, after, move)
    groups = (
        ("fork", "forks the", forked),
        ("attack", "attacks the", [target for target in winning if target not in named]),
        ("pin", "pins the", pinned),
        ("aim", "aims at the", [target for target in pressing if target not in named]),
    )
    labels = piece_labels(after, {square for _, _, squares in groups for square in squares})
    tags = [
        [kind, f"{verb} {listed([labels[square] for square in by_value(after, squares)])}", False]
        for kind, verb, squares in groups
        if squares
    ]
    if offers:
        tags.insert(len([tag for tag in tags if tag[0] in ("fork", "attack", "pin")]), ["trade", f"offers a {piece_name(after.piece_type_at(move.to_square))} trade", False])
    return tags


def purpose_tags(board, move, recapture_square=None):
    after = play(board, [move])
    null = None if board.is_check() else play(board, [chess.Move.null()])
    threat, note = stopped_threat(after, null) if null else (None, None)
    takes_threat = threat is not None and move.to_square == threat.from_square
    tags = []
    if board.is_castling(move):
        tags.append(["castling", "castles", False])
    if board.is_capture(move):
        tags.append(capture_tag(board, move, recapture_square, takes_threat))
    if move.promotion:
        tags.append(["promotion", f"promotes to a {piece_name(move.promotion)}", False])
    if after.is_checkmate():
        return tags + [["mate", "mate", False]]
    if after.is_check():
        tags.append(["check", "check", False])
    tags += target_tags(board, after, move)
    escape = escaped(board, after, move)
    if escape:
        tags.append(["escape", escape, False])
    if null is None:
        return tags + ([["block", CHECK_BLOCKED, False]] if check_blocked(board, move) else [])
    tags += defence_tags(board, after, move, null, None if takes_threat else threat)
    if note:
        hosts = [tag for tag in tags if tag[2]]
        if hosts:
            hosts[-1][1] = f"{hosts[-1][1]} ({note})"
        else:
            tags.append(["block", note, True])
    return tags


def captured_square(board, move):
    if board.is_en_passant(move):
        return move.to_square + (-8 if board.turn == chess.WHITE else 8)
    return move.to_square


def check_answer(board, move):
    if board.is_capture(move) and captured_square(board, move) in board.checkers():
        return CHECK_TAKEN
    if move.from_square == board.king(board.turn):
        return CHECK_STEPPED
    return CHECK_BLOCKED


def sided_head(board, move, explained, who):
    if not board.is_capture(move):
        return f"{who}: {explained['piece']} to {explained['square']} ({explained['san']})"
    taken = captured_square(board, move)
    head = f"{who}: {explained['piece']} takes the {piece_name(board.piece_type_at(taken))} on {chess.square_name(taken)}"
    if board.is_en_passant(move):
        head += " en passant"
    if move.promotion:
        head += f" and promotes to a {piece_name(move.promotion)}"
    return f"{head} ({explained['san']})"


def sided_tags(board, move, tags):
    texts = []
    for tag in tags:
        if tag["tag"] in CAPTURE_TAGS:
            note = tag["text"].partition(" (")[2]
            if note:
                texts.append(note[:-1])
        elif tag["tag"] != "promotion" or not board.is_capture(move):
            texts.append(tag["text"])
    return [text.replace(RULES_OUT, STOPS) for text in texts]


def sided_text(board, move, explained, player):
    who = YOU if explained["color"] == player else THEY
    if board.is_check():
        texts = [check_answer(board, move)] + [tag["text"] for tag in explained["tags"] if tag["tag"] in ("mate", "check")]
    else:
        texts = sided_tags(board, move, explained["tags"])
    return sided_head(board, move, explained, who) + (HEAD_JOIN + TAG_JOIN.join(texts) if texts else "")


def explain_move(board, move, recapture_square=None, player=None):
    piece = piece_name(board.piece_type_at(move.from_square))
    square = chess.square_name(move.to_square)
    san = board.san(move)
    tags = [{"tag": kind, "text": text} for kind, text, _ in purpose_tags(board, move, recapture_square)]
    head = f"{piece.capitalize()} {square} ({san})"
    explained = {
        "san": san,
        "uci": move.uci(),
        "color": "white" if board.turn == chess.WHITE else "black",
        "piece": piece,
        "square": square,
        "tags": tags,
        "text": head + (HEAD_JOIN + TAG_JOIN.join(tag["text"] for tag in tags) if tags else ""),
    }
    if player is not None:
        explained["text"] = sided_text(board, move, explained, player)
    return explained


def move_tokens(moves):
    tokens = []
    for text in [moves] if isinstance(moves, str) else moves:
        tokens += [MOVE_NUMBER.sub("", token) for token in str(text).split()]
    return [token for token in tokens if token]


def explain_line(fen, moves, recapture_square=None, player=None):
    try:
        board = chess.Board(fen)
    except ValueError as exc:
        raise ValueError(f"bad FEN {fen!r}: {exc}") from None
    if not board.is_valid():
        raise ValueError(f"bad FEN {fen!r}: {board.status()!r}")
    if recapture_square is not None and recapture_square not in chess.SQUARE_NAMES:
        raise ValueError(f"bad recapture square {recapture_square!r}")
    if player is not None and player not in SIDES:
        raise ValueError(f"bad player {player!r}, expected {' or '.join(SIDES)}")
    tokens = move_tokens(moves)
    if not tokens:
        raise ValueError("no moves given")
    if len(tokens) > MAX_PLIES:
        raise ValueError(f"at most {MAX_PLIES} plies, got {len(tokens)}: {' '.join(tokens)}")
    explained = []
    for token in tokens:
        try:
            move = parse_move(board, token)
        except chess.AmbiguousMoveError:
            raise ValueError(f"{token!r} is ambiguous in {board.fen()}") from None
        except ValueError:
            raise ValueError(f"{token!r} is not a legal move in {board.fen()}") from None
        explained.append(explain_move(board, move, recapture_square, player))
        recapture_square = chess.square_name(move.to_square) if board.is_capture(move) else None
        board.push(move)
    return explained


def described(fen, moves, recapture_square, player=None):
    try:
        return [move["text"] for move in explain_line(fen, list(moves), recapture_square, player)]
    except ValueError:
        return []


def side_name(color, player):
    name = chess.COLOR_NAMES[color]
    return YOU if name == player else name.capitalize()


def whose(color, player):
    name = side_name(color, player)
    return "Your" if name == YOU else f"{name}'s"


def article(color, player):
    return "your" if chess.COLOR_NAMES[color] == player else "the"


def moved_text(board, move, player):
    piece = piece_name(board.piece_type_at(move.from_square))
    return f"{whose(board.turn, player)} {piece} goes to {chess.square_name(move.to_square)}"


def capture_text(board, move, player, recapture_square, mates):
    square = captured_square(board, move)
    taken = f"{article(not board.turn, player)} {piece_name(board.piece_type_at(square))} on {chess.square_name(square)}"
    if board.is_en_passant(move):
        taken += " en passant"
    if move.promotion or mates:
        text = f"{whose(board.turn, player)} {piece_name(board.piece_type_at(move.from_square))} takes {taken}"
        return f"{text} and becomes a {piece_name(move.promotion)}" if move.promotion else text
    if recapture_square == chess.square_name(move.to_square):
        taken = f"back on {recapture_square}"
    who = side_name(board.turn, player)
    return f"{who} {'take' if who == YOU else 'takes'} {taken}"


def in_danger(after, move, square):
    man = after.piece_at(square)
    return history._val(man) > history._val(after.piece_at(move.to_square)) or not after.attackers(man.color, square)


def pin_holds(after, move, front):
    behind = first_piece_beyond(after, move.to_square, front)
    if in_danger(after, move, behind):
        return True
    without = after.copy(stack=False)
    without.remove_piece_at(move.to_square)
    second = without.attackers(not after.turn, front) - after.attackers(not after.turn, front)
    return bool(second) and len(after.attackers(after.turn, behind)) == 1


def hit_text(after, move, verb, squares, player, others=()):
    theirs = chess.SquareSet(after.occupied_co[after.turn])
    seen = after.attacks(move.to_square) & theirs
    ranked = by_value(after, squares)
    direct = ranked[0] in seen
    if verb == AIMS and (not direct or after.piece_type_at(move.to_square) == chess.KING):
        return None
    told = [square for square in ranked if (square in seen) == direct]
    labels = piece_labels(after, seen | others if direct else theirs)
    return f"{verb if direct else OPENS} {article(after.turn, player)} {listed([labels[square] for square in told])}"


def taken_for_free(after, square):
    return any(
        captured_square(after, capture) == square
        and not any(play(after, [capture]).generate_legal_captures(to_mask=chess.BB_SQUARES[capture.to_square]))
        for capture in after.generate_legal_captures()
    )


def fork_text(board, after, move, winning, pressing, player):
    forked = [target for target in fork_targets(board, move) if in_danger(after, move, target)]
    if len(forked) > 1 and not taken_for_free(after, move.to_square):
        return hit_text(after, move, "forks", forked, player, winning + pressing)
    return hit_text(after, move, "attacks", {*winning, *forked}, player)


def pin_text(after, move, winning, pressing, player):
    fronts = pin_victims(after, move.to_square)
    pinned = [front for front in fronts if pin_holds(after, move, front)]
    endangered = [front for front in fronts if front not in pinned and in_danger(after, move, front)]
    if endangered:
        return hit_text(after, move, "attacks", {*winning, *endangered}, player)
    if pinned:
        return hit_text(after, move, "pins", pinned, player, pressing)
    return None if trade_offers(after, move) else hit_text(after, move, AIMS, fronts, player)


def guard_text(after, move, squares, player):
    guarded = [
        f"{article(not after.turn, player)} {piece_name(after.piece_type_at(square))} on {chess.square_name(square)}"
        for square in squares
        if square in after.attacks(move.to_square)
    ]
    return f"guards {listed(guarded)}" if guarded else None


def effect_text(board, after, move, player):
    null = None if board.is_check() else play(board, [chess.Move.null()])
    threat, _ = stopped_threat(after, null) if null else (None, None)
    if threat:
        return f"{STOPS} the mate on {chess.square_name(threat.to_square)}"
    if check_blocked(board, move):
        return CHECK_BLOCKED
    winning, pressing = new_attacks(board, after, move)
    for kind, text, _ in purpose_tags(board, move):
        if kind == "fork":
            effect = fork_text(board, after, move, winning, pressing, player)
        elif kind == "attack":
            effect = hit_text(after, move, "attacks", winning, player)
        elif kind == "pin":
            effect = pin_text(after, move, winning, pressing, player)
        elif kind == "aim":
            effect = hit_text(after, move, AIMS, pressing, player)
        elif kind == "guard":
            effect = guard_text(after, move, guards(board, after, move, null)[0], player)
        elif text == ESCAPED:
            effect = None if after.attackers(after.turn, move.to_square) else f"{ESCAPED} the attack"
        else:
            effect = None if kind == "block" else text
        if effect:
            return effect
    return None


def sentence(board, move, player, recapture_square=None):
    after = play(board, [move])
    effect = None
    if board.is_castling(move):
        who = side_name(board.turn, player)
        text = f"{who} {'castle' if who == YOU else 'castles'}"
    elif board.is_capture(move):
        text = capture_text(board, move, player, recapture_square, after.is_checkmate())
    elif move.promotion:
        text = f"{whose(board.turn, player)} pawn becomes a {piece_name(move.promotion)} on {chess.square_name(move.to_square)}"
    else:
        text = moved_text(board, move, player)
        effect = effect_text(board, after, move, player)
    if after.is_checkmate():
        return f"{text}. {CHECKMATE}."
    if after.is_stalemate():
        return f"{text}. {STALEMATE}."
    if after.is_check():
        direct = board.is_castling(move) or move.to_square in after.checkers()
        return f"{text} with {'check' if direct else 'a discovered check'}."
    if effect is None:
        return f"{text}."
    return f"{text}. It {effect}." if " and " in effect else f"{text} and {effect}."


def answer_text(board, move, player, recapture_square=None):
    text = sentence(board, move, player, recapture_square)
    if text != f"{moved_text(board, move, player)}.":
        return text
    number = f"{board.fullmove_number}{'.' if board.turn == chess.WHITE else ''}"
    return f"{whose(board.turn, player)} best answer is {number}{move_label(board, move)}."


def move_label(board, move):
    san = board.san(move)
    return san if board.turn == chess.WHITE else f"…{san}"


def if_text(board, move):
    if board.is_castling(move):
        return "If you castle"
    if board.is_en_passant(move):
        return "If you take en passant"
    if board.is_capture(move):
        return f"If you take on {chess.square_name(move.to_square)}"
    return f"If you play {board.san(move)}"


def scene_label(board, move, lost):
    piece = piece_name(board.piece_type_at(move.from_square)).capitalize()
    after = play(board, [move])
    if after.is_checkmate():
        return CHECKMATE
    if after.is_stalemate():
        return STALEMATE
    if lost and board.is_capture(move):
        return f"{piece_name(board.piece_type_at(captured_square(board, move))).capitalize()} lost"
    if board.is_castling(move):
        return "Castles"
    if move.promotion:
        return f"{piece} promotes"
    return f"{piece} takes" if board.is_capture(move) else f"{piece} to {chess.square_name(move.to_square)}"


def take_back_square(board, move):
    spent = history._val(board.piece_at(move.from_square)) - captured_value(board, move)
    return chess.square_name(move.to_square) if board.is_capture(move) and spent < NET_LOSS_MIN else None


def reply_text(board, move, reply_line, player):
    after = play(board, [move])
    if after.is_stalemate():
        return f"{STALEMATE}: {side_name(after.turn, None)} has no move left, so the game is a draw."
    reply = legal_prefix(after, reply_line[:1])
    return answer_text(after, reply[0], player, take_back_square(board, move)) if reply else None


def shield_text(board, move, reply):
    between = strictly_between(reply.from_square, reply.to_square) & board.occupied
    if between != chess.SquareSet([move.from_square]) or board.color_at(reply.to_square) != board.turn:
        return None
    shield = f"{piece_name(board.piece_type_at(move.from_square))} on {chess.square_name(move.from_square)}"
    return f"Your {shield} shields your {piece_labels(board, [move.from_square, reply.to_square])[reply.to_square]}."


def line_plies(boards, moves):
    last = len(moves) - 1
    return [
        ply for ply in range(len(moves))
        if ply % 2 == 0 or ply == last and play(boards[ply], moves[ply:]).is_game_over()
    ]


def told_plies(boards, moves, first):
    turns = range(1, len(moves), 2) if first else line_plies(boards, moves)
    if len(turns) > MAX_SCENES:
        return [turns[0], turns[-1]]
    if first:
        return [ply for ply in range(1, len(moves)) if ply in turns or recaptured(boards, moves, ply)]
    return list(turns if len(moves) > LINE_PLIES else range(len(moves)))


def led(lead, text):
    return f"{lead} {text[0].lower() + text[1:] if text.startswith(YOU) else text}"


def line_story(boards, moves, player, first):
    told = told_plies(boards, moves, first)
    shield = shield_text(boards[0], moves[0], moves[1]) if first and len(moves) > 1 else None
    story = [shield] if shield else []
    again = None
    for previous, ply in zip([0, *told], told):
        took_back = again == chess.square_name(moves[previous].to_square)
        again = take_back_square(boards[previous], moves[previous]) if ply - previous == 1 and not took_back else None
        text = sentence(boards[ply], moves[ply], player, again)
        if ply - previous > 2:
            text = led("At the end", text)
        elif first:
            text = led(f"{if_text(boards[0], moves[0])}," if ply == 1 else "Then", text)
        story.append(text)
    return story


def shown_plies(boards, moves, first, lost):
    if not first:
        return line_plies(boards, moves)
    last = len(moves) - 1
    return [
        ply for ply in range(len(moves))
        if ply == 0 or ply % 2 or ply == last and not lost and recaptured(boards, moves, ply)
    ]


def scene_labels(boards, moves, plies, first, lost):
    names = [first if first and ply == 0 else scene_label(boards[ply], moves[ply], lost and ply == plies[-1]) for ply in plies]
    labels = names[:1]
    for before, name, ply in zip(names, names[1:], plies[1:]):
        if name != before:
            labels.append(name)
        elif recaptured(boards, moves, ply):
            labels.append("Takes back")
        else:
            labels.append(f"{name} {chess.square_name(moves[ply].to_square)}")
    return labels


def shown_line(fen, ucis, player, *, first=None, lost=False):
    board = chess.Board(fen)
    moves = legal_prefix(board, ucis)
    boards = [play(board, moves[:ply]) for ply in range(len(moves))]
    plies = shown_plies(boards, moves, first, lost)
    labels = scene_labels(boards, moves, plies, first, lost)
    scenes = [{"label": label, "plies": ply + 1} for label, ply in zip(labels, plies)]
    return {
        "base": fen,
        "ucis": [move.uci() for move in moves],
        "sans": [before.san(move) for before, move in zip(boards, moves)],
        "scenes": scenes if len(scenes) - bool(first) <= MAX_SCENES else None,
        "story": line_story(boards, moves, player, first),
    }


def steps(board, moves, color):
    replay = board.copy(stack=False)
    taken = []
    for move in moves:
        san = replay.san(move)
        replay.push(move)
        taken.append({"san": san, "uci": move.uci(), "material": material_balance(replay, color)})
    return taken


def mate_reason(board, moves):
    replay = board.copy(stack=False)
    for move in moves:
        label = move_label(replay, move)
        replay.push(move)
        if replay.is_checkmate():
            return f"{label} is mate"
        if replay.is_stalemate():
            return f"{label} is stalemate"
        if replay.is_check():
            continue
        null = play(replay, [chess.Move.null()])
        threat = history._allowed_mate_in_1(null)
        if threat is not None:
            return f"{label} threatens {null.san(threat)}"
    return None


def lost_and_gained(before, after, color):
    lost, gained = Counter(), Counter()
    for piece_type in (chess.QUEEN, chess.ROOK, chess.BISHOP, chess.KNIGHT, chess.PAWN):
        mine = len(before.pieces(piece_type, color)) - len(after.pieces(piece_type, color))
        theirs = len(before.pieces(piece_type, not color)) - len(after.pieces(piece_type, not color))
        lost[piece_type] = max(0, mine)
        gained[piece_type] = max(0, theirs)
    short, extra = lost - gained, gained - lost
    for lost_minor, gained_minor in ((chess.KNIGHT, chess.BISHOP), (chess.BISHOP, chess.KNIGHT)):
        traded = min(short[lost_minor], extra[gained_minor])
        short[lost_minor] -= traded
        extra[gained_minor] -= traded
    return +short, +extra


def piece_counts(counts, owner=None):
    if not counts:
        return ""
    names = []
    for piece_type, n in counts.items():
        name = piece_name(piece_type)
        if n == 1:
            names.append(name if owner else f"a {name}")
        else:
            names.append(f"{NUMBER_WORDS[n]} {name}s")
    return f"{owner} {listed(names)}" if owner else listed(names)


def win_text(win_before, win_after):
    return f"{round(win_before)}% to {round(win_after)}%"


def material_amount(points):
    unit = "point" if points == 1 else "points"
    return f"{points} {unit} of material"


def material_reason(board, moves, delta, player=None, *, require_quiet=False, continuation=()):
    if require_quiet:
        after = play(board, moves[:-1])
        for move in (*moves[-1:], *continuation):
            capture = after.is_capture(move)
            after.push(move)
            can_recapture = capture and any(after.generate_legal_captures(to_mask=chess.BB_SQUARES[move.to_square]))
            if not after.is_check() and not can_recapture:
                break
        else:
            return None
        delta = material_balance(after, board.turn) - material_balance(board, board.turn)
    else:
        after = play(board, moves)
    if delta is None or abs(delta) < 1:
        return None
    verb = "wins" if delta > 0 else "loses"
    lost, gained = lost_and_gained(board, after, board.turn)
    lost_value = sum(n * history._PIECE_VALUE[piece] for piece, n in lost.items())
    gained_value = sum(n * history._PIECE_VALUE[piece] for piece, n in gained.items())
    if any(move.promotion for move in after.move_stack) or max(len(lost), len(gained)) > 2 or gained_value - lost_value != delta:
        return f"{verb} {material_amount(abs(delta))}"
    mine = theirs = None
    if player is not None:
        mine, theirs = ("your", "their") if player == chess.COLOR_NAMES[board.turn] else ("their", "your")
    loss, gain = piece_counts(lost, mine), piece_counts(gained, theirs)
    first, second = (gain, loss) if delta > 0 else (loss, gain)
    return f"{verb} {first} for {second}" if second else f"{verb} {first}"


def trade_reason(board, moves):
    replay = board.copy(stack=False)
    for move in moves:
        for tag in explain_move(replay, move)["tags"]:
            if tag["tag"] == "trade":
                return f"{move_label(replay, move)} {tag['text']}"
        replay.push(move)
    return None


def tag_label(primary, sub=None):
    label = history._MOTIF_LABELS.get(primary, primary.replace("_", " "))
    return f"{label}: {sub.replace('_', ' ')}" if sub else label


def tag_reason(flagged):
    tag = tag_move(flagged)
    return tag_label(tag.primary, tag.sub)


def move_facts(flagged, classification, material_delta, player=None):
    board = chess.Board(flagged.fen_before)
    move = chess.Move.from_uci(flagged.move_uci)
    after = play(board, [move])
    reply = legal_prefix(after, flagged.reply_line)
    played_line = [move] + reply[:STEP_PLIES]
    why = (
        mate_reason(board, [move] + reply)
        or material_reason(board, played_line, material_delta, player, require_quiet=True, continuation=reply[STEP_PLIES:])
        or trade_reason(after, reply)
    )
    if why is None and classification in FLAGGED:
        why = tag_reason(flagged)
    return {
        "best": described(flagged.fen_before, flagged.best_line[:LINE_PLIES], flagged.recapture_square, player),
        "played": described(
            flagged.fen_before,
            (flagged.move_uci,) + flagged.reply_line[: LINE_PLIES - 1],
            flagged.recapture_square,
            player,
        ),
        "best_line": steps(board, legal_prefix(board, flagged.best_line)[:STEP_PLIES], board.turn),
        "played_line": steps(board, played_line, board.turn),
        "material_delta": material_delta,
        "why": why,
    }


def review_facts(sess, review, mistake_threshold, player=None):
    flagged = flagged_move(sess, review, mistake_threshold)
    board = chess.Board(flagged.fen_before)
    move = chess.Move.from_uci(flagged.move_uci)
    line = [move] + legal_prefix(play(board, [move]), flagged.reply_line)
    delta = material_balance(play(board, line), board.turn) - material_balance(board, board.turn)
    return move_facts(flagged, review.classification, delta, player)


def compared(sess, review):
    flagged = flagged_move(sess, review, thresholds_of(sess)[1])
    previous = sess.timeline[review.ply - 2] if flagged.recapture_square else None
    return compare_moves(flagged.fen_before, flagged.move_uci, flagged.best_line, flagged.reply_line, sess.player, previous)


def compare_moves(fen, uci, best_line, reply_line, player, previous):
    board = chess.Board(fen)
    best = legal_prefix(board, best_line[:1])
    again = None
    if previous:
        again = take_back_square(chess.Board(previous["fen"]), chess.Move.from_uci(previous["move_uci"]))
    return {
        "played": reply_text(board, chess.Move.from_uci(uci), reply_line, player),
        "better": sentence(board, best[0], player, again) if best else None,
    }


def review_grade(sess, fen, uci):
    review = next((review for review in sess.all_moves if review.fen_before == fen), None)
    if review is None:
        return None
    if uci == review.move_uci:
        return review.classification
    return "best" if uci in review.best_line_uci[:1] else None


def grade_beside(tried, game, graded):
    grade = tried["classification"]
    if tried["win_after"] >= game["win_after"]:
        grade = min(grade, graded, key=GRADES.index)
    if tried["win_after"] <= game["win_after"]:
        grade = max(grade, graded, key=GRADES.index)
    return grade


def review_line(sess, fen, move, **options):
    info = lines.engine_line(fen, move=move, thresholds=thresholds_of(sess) if sess else None, **options)
    tried = info.get("move")
    if sess and tried:
        tried["classification"] = review_grade(sess, fen, tried["move_uci"]) or tried["classification"]
    return info


def mate_in(evaluation):
    return int(evaluation[1:]) if evaluation.startswith("#") and evaluation[1:] else None


def engine_facts(fen, info, mistake_threshold, player=None):
    move = info["move"]
    flagged = FlaggedMove(
        fen_before=fen,
        move_uci=move["move_uci"],
        best_line=tuple(info["line_uci"]),
        reply_line=tuple(move["refutation_line_uci"]),
        reply_mate=1 if move["eval_after"] == "#-" else None,
        best_mate=mate_in(info["eval"]),
        win_before=move["win_before"],
        win_after=move["win_after"],
        mistake_threshold=mistake_threshold,
        move_number=chess.Board(fen).fullmove_number,
        recapture_square=None,
    )
    return move_facts(flagged, move["classification"], move["material_delta"], player)


def mistake_lines(sess):
    mistake_threshold = thresholds_of(sess)[1]
    return [review_facts(sess, review, mistake_threshold, sess.player) for review in sess.mistakes]
