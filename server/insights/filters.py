import datetime
import os
import re
from collections import Counter
from dataclasses import replace

import chess

from server.core.evaluation import _SPEED_KEYWORDS
from server.core.lines import parse_move

from server.insights.dataset import OTHER, RAPID, day_span
from server.insights.openings import ALL, SIDES, numbered
from server.insights.stats import MIN_GAMES

DEFAULTS = {
    "last_games": None,
    "days": None,
    "since": None,
    "until": None,
    "time_class": RAPID,
    "time_control": None,
    "color": None,
    "opening": None,
    "line": None,
}
COUNTS = ("last_games", "days")
DATES = ("since", "until")
TEXTS = ("time_control", "opening")
TIME_CLASSES = _SPEED_KEYWORDS + (ALL,)
MOVE_NUMBER = re.compile(r"^\d+\.+")
SLUG_TEXT = re.compile(r"[^0-9A-Za-z+=]+")


def flag(key):
    return "--" + key.replace("_", "-")


def line_moves(text):
    board = chess.Board()
    moves = []
    for token in text.split():
        san = MOVE_NUMBER.sub("", token)
        if san:
            moves.append(parse_move(board, san))
            board.push(moves[-1])
    return moves


def canonical_line(text):
    try:
        moves = line_moves(text)
    except ValueError as exc:
        raise ValueError(f"--line {text!r}: {exc}") from None
    if not moves:
        raise ValueError(f"--line {text!r} has no moves")
    return numbered(chess.STARTING_FEN, [move.uci() for move in moves])


def conditions(values):
    wanted = {key: default if values.get(key) is None else values[key] for key, default in DEFAULTS.items()}
    for key in COUNTS:
        if wanted[key] is not None and wanted[key] < 1:
            raise ValueError(f"{flag(key)} must be 1 or more, got {wanted[key]}")
    for key in DATES:
        if wanted[key] is not None:
            try:
                wanted[key] = datetime.date.fromisoformat(wanted[key]).isoformat()
            except ValueError:
                raise ValueError(f"{flag(key)} expects YYYY-MM-DD, got {wanted[key]!r}") from None
    if wanted["since"] and wanted["until"] and wanted["since"] > wanted["until"]:
        raise ValueError(f"--since {wanted['since']} is after --until {wanted['until']}")
    if wanted["time_class"] not in TIME_CLASSES:
        raise ValueError(f"--time-class expects one of {', '.join(TIME_CLASSES)}, got {wanted['time_class']!r}")
    if wanted["color"] is not None and wanted["color"] not in SIDES:
        raise ValueError(f"--color expects {' or '.join(SIDES)}, got {wanted['color']!r}")
    for key in TEXTS:
        if wanted[key] is not None:
            wanted[key] = wanted[key].strip()
            if not wanted[key]:
                raise ValueError(f"{flag(key)} is empty")
    if wanted["line"] is not None:
        wanted["line"] = canonical_line(wanted["line"])
    return wanted


def date_bounds(wanted, as_of):
    starts, ends = [wanted["since"]], [wanted["until"]]
    if wanted["days"]:
        start, end = day_span(as_of, wanted["days"])
        starts.append(start)
        ends.append(end)
    return max((day for day in starts if day), default=None), min((day for day in ends if day), default=None)


def played_line(game):
    timeline = game.session.timeline
    if timeline[0]["fen"] != chess.STARTING_FEN:
        return []
    return [node["move_uci"] for node in timeline if node.get("move_uci")]


def matches(game, wanted, line, first, last):
    day = game.played.date().isoformat()
    return (
        wanted["time_class"] in (ALL, game.speed)
        and wanted["time_control"] in (None, game.session.headers.get("TimeControl"))
        and wanted["color"] in (None, game.session.player)
        and (wanted["opening"] is None or wanted["opening"].casefold() in (game.opening_name or "").casefold())
        and (not line or played_line(game)[: len(line)] == line)
        and (first is None or first <= day)
        and (last is None or day <= last)
    )


def select(games, wanted=None, as_of=None):
    if wanted is None:
        wanted = conditions({})
    line = [move.uci() for move in line_moves(wanted["line"] or "")]
    first, last = date_bounds(wanted, as_of or datetime.date.today())
    chosen = sorted((game for game in games if matches(game, wanted, line, first, last)), key=lambda game: game.played)
    if wanted["last_games"]:
        chosen = chosen[-wanted["last_games"] :]
    families = Counter(game.opening_family for game in chosen)
    return [game if families[game.opening_family] >= MIN_GAMES else replace(game, opening_family=OTHER) for game in chosen]


def slug_value(key, value):
    if key == "line":
        value = "-".join(token.rstrip("+#") for token in value.split() if not MOVE_NUMBER.match(token))
    elif key == "opening":
        value = value.casefold()
    return SLUG_TEXT.sub("-", str(value)).strip("-")


def slug(wanted):
    return "_".join(
        f"{key.replace('_', '-')}-{slug_value(key, wanted[key])}" for key in DEFAULTS if wanted[key] != DEFAULTS[key]
    )


def out_dir(root, wanted):
    name = slug(wanted)
    return os.path.join(root, name) if name else root


def describe(wanted, as_of):
    parts = ["every time class" if wanted["time_class"] == ALL else f"{wanted['time_class']} only"]
    if wanted["days"]:
        parts.append("last {} days ({} … {})".format(wanted["days"], *day_span(as_of, wanted["days"])))
    if wanted["since"]:
        parts.append(f"since {wanted['since']}")
    if wanted["until"]:
        parts.append(f"until {wanted['until']}")
    if wanted["time_control"]:
        parts.append(f"time control {wanted['time_control']}")
    if wanted["color"]:
        parts.append(f"as {wanted['color'].capitalize()}")
    if wanted["opening"]:
        parts.append(f"opening name contains '{wanted['opening']}'")
    if wanted["line"]:
        parts.append(f"line {wanted['line']}")
    if wanted["last_games"]:
        parts.append(f"then the last {wanted['last_games']} games")
    return ", ".join(parts)


def colors_text(colors):
    return ", ".join(f"{colors[side]} as {side.capitalize()}" for side in SIDES)
