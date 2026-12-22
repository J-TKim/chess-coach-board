"""Mistake puzzles from the user's own games (P3.5) — the "From your games" source.

Resurface positions where the player themselves went wrong in a past analysed game as engine-
validated practice. Unlike a curated tactic there's no single forced line: acceptance is eval-based
(any move whose win% drop is under the game's inaccuracy threshold passes), so a positional spot has
several right answers while a real missed tactic has one. These are **always unrated** (they never
touch the Glicko rating) and spaced-repetition gated.

Engine-free here: candidates come straight from the stored history records (each flagged mistake
already carries `fen_before`, the played + best move, the win% drop, and motif tags). Only the move
the user *submits* is evaluated live, by `routes_puzzles` via `lines.engine_line`. Best-effort: any
failure just yields no puzzle, never an exception into the board.
"""
from __future__ import annotations

import io
import json
import os
import random
import threading
from collections import Counter
from datetime import date, datetime, timedelta
from functools import cache
from itertools import chain, cycle, islice, zip_longest
from typing import Callable, Iterator, Optional

import chess
import chess.pgn

from server import config
from server.core.session import ReviewSession
from server.insights import dataset
from server.insights.openings import LINE_PLIES
from server.insights.tactic_cards import position_key

from . import analysis_cache
from . import engine
from . import history
from . import puzzle_rating
from . import puzzles as puzzles_mod

# A card retires after this many first-try solves in a row; a miss brings it back the next day.
_RETIRE_SUCCESSES = 2
_REVIEW_GAP = 3
_NEW_PER_DAY = 10
_CARDS_PER_DAY = 30
RECENT_DAYS = 7
BRANCH_CARDS = 20
_OPENING_PLIES = 24
MISSED_PER_DAY = 6
_MISSED_PER_KIND = 4
_DECK_CLASSES = ("mistake", "blunder")
_MATE, _CHANCE, _REST = "mate", "chance", "rest"
_TURN = (_MATE, _CHANCE, _REST)
_MATE_MAX = 3
_MATE_WIN_MIN = 45.0
_GAVE_MIN = 15.0
_COST_MIN = 20.0
EXTERNAL_FILE = "external.jsonl"
DECK = "deck"
QUEUE = "deck_queue"
_PREPARE_WIDTH = 8
_DECK_CARDS: dict = {}
_EXTERNAL_CARDS: dict = {}
_OPENING_MOVES: dict = {}
_DECK_LOCK = threading.Lock()
# How many recently-served mistake keys to remember and skip, so pressing "Skip" (or interleave)
# gives a genuinely different position instead of re-serving the single top-ranked one.
_RECENT_MAX = 15
# Default inaccuracy cutoff (win%-drop) when a record predates skill-scaled thresholds.
_DEFAULT_ACCEPT_SWING = 5.0


def practice_key(game_id: str, side: str, ply: int) -> str:
    return f"{game_id}:{side}:{ply}"


def merge_key(fen: str, played_uci: str) -> tuple[str, str]:
    return position_key(fen), played_uci


def _iso_date(value: Optional[str]) -> str:
    return (value or "").replace(".", "-")


def _moment(at: str) -> datetime:
    return datetime.fromisoformat(at.replace("Z", "+00:00"))


def _day(at: str) -> str:
    moment = _moment(at)
    return config.training_day(moment.astimezone() if moment.tzinfo else moment).isoformat()


def _add_days(day: str, days: int) -> str:
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


def merge_cards(cards: list[dict]) -> dict:
    ordered = sorted(cards, key=lambda c: (c.get("ply") or 0, str(c["id"])))
    ordered.sort(key=lambda c: str(c.get("game") or ""), reverse=True)
    ordered.sort(key=lambda c: _iso_date(c.get("date")), reverse=True)
    first: dict[tuple[str, str], str] = {}
    games: dict[str, set] = {}
    canonical: dict[str, str] = {}
    for card in ordered:
        head = first.setdefault(merge_key(card["fen"], card["played"]), card["id"])
        canonical[card["id"]] = head
        games.setdefault(head, set()).add(card.get("game"))
    return {"canonical": canonical, "games": {head: len(found) for head, found in games.items()}}


def merge_histories(histories: dict[str, list], canonical: dict[str, str]) -> dict[str, list]:
    merged: dict[str, list] = {}
    for card_id, attempts in histories.items():
        merged.setdefault(canonical.get(card_id, card_id), []).extend(attempts)
    return merged


def _ordered_history(history: list[dict]) -> list[dict]:
    seen: set = set()
    unique = []
    for attempt in history:
        identity = attempt.get("id") or (attempt["at"], bool(attempt["ok"]), attempt.get("played"))
        if identity not in seen:
            seen.add(identity)
            unique.append(attempt)
    return sorted(unique, key=lambda a: _moment(a["at"]).timestamp())


def deck_state(history: list[dict]) -> dict:
    return _ordered_state(_ordered_history(history), _day)


def _ordered_state(ordered: list[dict], day_of: Callable[[str], str]) -> dict:
    streak, due, retired = 0, None, False
    for attempt in ordered:
        day = day_of(attempt["at"])
        if retired or (due is not None and day < due):
            continue
        if not attempt["ok"]:
            streak, due = 0, _add_days(day, 1)
            continue
        streak += 1
        if streak >= _RETIRE_SUCCESSES:
            retired, due = True, None
        else:
            due = _add_days(day, _REVIEW_GAP)
    return {"streak": streak, "due": due, "retired": retired, "n": len(ordered)}


def is_due(state: dict, today: str) -> bool:
    return not state["retired"] and (state["due"] is None or state["due"] <= today)


def deck_plan(
    ids: list[str], histories: dict[str, list], today: str, cap: int = _NEW_PER_DAY,
    *, total: Optional[int] = None, ordered: bool = False, day_of: Callable[[str], str] = _day,
) -> dict:
    due: list[tuple[str, int, str]] = []
    introduced: list[str] = []
    unseen: list[str] = []
    retired = answered = 0
    for index, card_id in enumerate(ids):
        history = histories.get(card_id)
        if not history:
            unseen.append(card_id)
            continue
        if not ordered:
            history = _ordered_history(history)
        state = _ordered_state(history, day_of)
        retired += state["retired"]
        answered += day_of(history[-1]["at"]) == today
        if day_of(history[0]["at"]) == today:
            introduced.append(card_id)
        elif is_due(state, today):
            due.append((state["due"] or "", index, card_id))
    due.sort()
    fresh = unseen[: max(0, cap - len(introduced))]
    if total is not None:
        total = max(0, total - answered)
        due = due[:total]
        fresh = fresh[:total - len(due)]
    return {
        "due": [card_id for _, _, card_id in due],
        "introduced": introduced,
        "fresh": fresh,
        "unseen": len(unseen),
        "retired": retired,
    }


def missed_due(ids: list[str], histories: dict[str, list], today: str) -> list[str]:
    before = {
        card_id: [attempt for attempt in histories.get(card_id, []) if _day(attempt["at"]) < today]
        for card_id in ids
    }
    missed = [card_id for card_id in ids if any(not attempt["ok"] for attempt in before[card_id])]
    return deck_plan(missed, before, today)["due"]


def missed_today(due: list[str], kinds: dict[str, str], per_kind: int = _MISSED_PER_KIND) -> dict[str, str]:
    taken: dict[str, str] = {}
    for card_id in due:
        if len(taken) < MISSED_PER_DAY and list(taken.values()).count(kinds[card_id]) < per_kind:
            taken[card_id] = kinds[card_id]
    return taken


def in_turn(ids: list[str], kinds: dict, turn: tuple, histories: dict[str, list]) -> Iterator[str]:
    dealt = sorted(
        (card_id for card_id in ids if histories.get(card_id)),
        key=lambda card_id: _moment(_ordered_history(histories[card_id])[0]["at"]).timestamp(),
    )
    turns = cycle(turn)
    for card_id in dealt:
        next(kind for kind in turns if kind == kinds[card_id])
    waiting = {
        kind: [card_id for card_id in ids if kinds[card_id] == kind and not histories.get(card_id)] for kind in turn
    }
    while any(waiting.values()):
        if unseen := waiting[next(turns)]:
            yield unseen.pop(0)


def next_place(
    source: str, sides: tuple[str, ...], missed: dict[str, str], histories: dict[str, list], today: str,
) -> tuple[str, Optional[str]]:
    answered = {
        card_id for card_id, history in histories.items() if any(_day(attempt["at"]) == today for attempt in history)
    }
    block, place = divmod(len(answered), puzzles_mod.DAILY_GOAL)
    share = puzzles_mod.DAILY_GOAL // len(sides)
    returning = Counter(missed.values())
    places = [
        (kind, not block and index < returning[kind])
        for kind, times in Counter(sides).items() for index in range(times * share)
    ]
    random.Random(f"{source}:{today}:{block}").shuffle(places)
    kind, marked = places[place]
    waiting = (card_id for card_id in missed if missed[card_id] == kind and card_id not in answered)
    return kind, next(waiting, None) if marked else None


def _candidate_mistakes(data_dir: Optional[str] = None) -> list[dict]:
    """Every flagged mistake across the user's analysed games, as puzzle candidates.

    Pulled from `history.load_records` (records embed their `mistakes` list + skill-scaled
    `thresholds`), filtered to those with the data a puzzle needs (a position + a played move).
    """
    try:
        # By the CURRENT identity, not the frozen player_id (whole history if no handle is set).
        records = history.my_records(data_dir)
    except Exception:  # noqa: BLE001 - a bad history file must not break puzzle mode
        return []

    out: list[dict] = []
    for rec in records:
        game_id = rec.get("game_id")
        side = rec.get("reviewed_side")
        if not game_id or not side:
            continue
        thresholds = rec.get("thresholds") or []
        accept_swing = float(thresholds[0]) if thresholds else _DEFAULT_ACCEPT_SWING
        for m in rec.get("mistakes", []) or []:
            fen = m.get("fen_before")
            if not fen or not m.get("uci"):
                continue
            ply = m.get("ply")
            out.append({
                "key": practice_key(game_id, side, ply),
                "game_id": game_id,
                "reviewed_side": side,
                "ply": ply,
                "fen": fen,
                "side_to_move": m.get("color") or side,
                "win_drop": float(m.get("win_drop", 0.0) or 0.0),
                "accept_swing": accept_swing,
                "played_uci": m.get("uci"),
                "played_san": m.get("san"),
                # Raw PGN of the game — so the chosen puzzle can reconstruct the opponent's
                # preceding move (see `_prev_move`) without the engine. Dropped before serving.
                "pgn": rec.get("pgn"),
                "best_uci": m.get("best_uci"),
                "best_san": m.get("best_san"),
                "classification": m.get("classification"),
                "motifs": m.get("motifs", []) or [],
                "tag": m.get("tag"),
                # Badge metadata ("From your game · vs X · blitz · Mar 3").
                "white": rec.get("white"),
                "black": rec.get("black"),
                "speed": rec.get("speed") or "unknown",
                "date": rec.get("date"),
                "game_url": rec.get("game_url"),
            })
    return out


def _prev_move(pgn: Optional[str], ply: Optional[int]) -> Optional[dict]:
    """The opponent's move that led *into* the mistake position, reconstructed engine-free from the
    stored PGN so the puzzle can play it in as a setup animation (context: "they just did X").

    `ply` is 1-indexed at the player's mistake move; the opponent's preceding move is one ply
    earlier. Returns `{prev_fen, setup_uci, setup_san}` (the board before that move + the move
    itself), or None when there's no prior move (a mistake on ply 1) or the PGN can't be replayed.
    """
    if not pgn or not ply or ply < 2:
        return None
    try:
        game = chess.pgn.read_game(io.StringIO(pgn))
        if game is None:
            return None
        board = game.board()
        moves = list(game.mainline_moves())
        idx = ply - 2  # 0-indexed opponent move preceding the player's mistake (moves[ply-1])
        if idx < 0 or idx >= len(moves):
            return None
        for mv in moves[:idx]:
            board.push(mv)
        opp = moves[idx]
        return {"prev_fen": board.fen(), "setup_uci": opp.uci(), "setup_san": board.san(opp)}
    except Exception:  # noqa: BLE001 - a bad/foreign PGN just means no setup move, never a crash
        return None


def _dedup(candidates: list[dict]) -> list[dict]:
    """Collapse near-identical mistakes so the same tactic served over consecutive plies (the engine
    flags every ply the same shot was available) doesn't resurface as "essentially the same puzzle".

    Group by (game_id, best move), keeping the single most instructive position (biggest win% drop).
    """
    best_by_key: dict[tuple, dict] = {}
    for c in candidates:
        k = (c.get("game_id"), c.get("best_uci") or c.get("fen"))
        cur = best_by_key.get(k)
        if cur is None or c["win_drop"] > cur["win_drop"]:
            best_by_key[k] = c
    return list(best_by_key.values())


def mark_mistake_served(state: dict, key: str) -> None:
    """Record a mistake puzzle as just served (caller persists), so the next pick skips it."""
    recent = state.setdefault("mistake_recent", [])
    if key in recent:
        recent.remove(key)
    recent.append(key)
    del recent[:-_RECENT_MAX]


def _now() -> datetime:
    return datetime.now().astimezone()


def _legacy_history(key: str, entry: dict) -> list[dict]:
    last = entry.get("last")
    if not last:
        return []
    successes = int(entry.get("successes", 0) or 0)
    streak = min(successes, _RETIRE_SUCCESSES)
    day = _day(last)
    if streak == 0:
        return [{"id": f"legacy:{key}:0", "at": f"{day}T{config.DAY_START_HOUR:02d}:00:00", "ok": False, "played": None}]
    out = []
    for index in range(streak):
        back = _REVIEW_GAP * (streak - 1 - index)
        out.append({"id": f"legacy:{key}:{index}", "at": f"{_add_days(day, -back)}T{config.DAY_START_HOUR:02d}:00:00", "ok": True, "played": None})
    return out


def _entry_history(key: str, entry: Optional[dict]) -> list[dict]:
    if not entry:
        return []
    history = entry.get("history")
    return list(history) if history is not None else _legacy_history(key, entry)


def _card_view(candidate: dict) -> dict:
    return {
        "id": candidate["key"], "fen": candidate["fen"], "played": candidate["played_uci"],
        "date": candidate.get("date"), "game": candidate["game_id"], "ply": candidate.get("ply"),
    }


def _deck_candidates(data_dir: Optional[str]) -> list[dict]:
    return _dedup([
        c for c in _candidate_mistakes(data_dir)
        if c.get("classification") in _DECK_CLASSES and c.get("played_uci")
    ])


def _merged_cards(candidates: list[dict]) -> tuple[list[dict], dict[str, str]]:
    merged = merge_cards([_card_view(c) for c in candidates])
    canonical = merged["canonical"]
    by_key = {c["key"]: c for c in candidates}
    cards = []
    for key, head in canonical.items():
        if key == head:
            card = dict(by_key[key])
            card["games"] = merged["games"][key]
            card["alias_keys"] = sorted(k for k, h in canonical.items() if h == key and k != key)
            card["dates"] = sorted({_iso_date(by_key[k].get("date")) for k, h in canonical.items() if h == key})
            cards.append(card)
    return cards, canonical


def _deck_aliases(state: dict, canonical: dict[str, str]) -> dict[str, str]:
    stored = state.setdefault("aliases", {})
    stored.update({key: head for key, head in canonical.items() if key != head})
    return {**stored, **canonical}


def _canonical_cards(candidates: list[dict], state: dict) -> tuple[list[dict], dict[str, str]]:
    cards, canonical = _merged_cards(candidates)
    return cards, _deck_aliases(state, canonical)


def _cached(cache, key, build):
    with _DECK_LOCK:
        found = cache.get(key)
        if found is None:
            found = build()
            cache.clear()
            cache[key] = found
    return found


def _deck_key(data_dir: Optional[str]) -> tuple:
    games = history._history_path(data_dir)
    identities = history._identities_path(data_dir)
    return (
        games, identities, config.USERNAME, tuple(config.USERNAME_ALIASES),
        dataset._file_key(games), dataset._file_key(identities),
    )


def _turning_points(review: ReviewSession) -> dict[int, dict]:
    them = "black" if review.player == "white" else "white"
    moves = {move.ply: move for move in review.all_moves}
    points = {}
    for ply, now in moves.items():
        if ply >= len(review.timeline):
            continue
        last = moves.get(ply - 2)
        gave = round(now.win_before - last.win_after, 1) if last else 0.0
        cost = dataset.move_loss(last.win_before, last.win_after) if last else 0.0
        mate = dataset.mate_for(review.timeline[ply], them)
        if now.win_before >= _MATE_WIN_MIN and mate is not None and 0 < mate <= _MATE_MAX:
            kind = _MATE
        else:
            kind = _CHANCE if gave >= _GAVE_MIN else _REST
        turned = None
        if gave >= _GAVE_MIN:
            turned = f"The game just turned: their last move gave you +{round(gave)}."
        elif cost >= _COST_MIN:
            turned = f"The game just turned: your last move cost {round(cost)}."
        points[ply] = {"kind": kind, "turned": turned}
    return points


def _deck_cards(state: dict, data_dir: Optional[str]) -> tuple[list[dict], dict[str, str]]:
    def build():
        cards, canonical = _merged_cards(_deck_candidates(data_dir))
        points = {}
        for card in cards:
            game = card["game_id"], card["reviewed_side"]
            if game not in points:
                review = analysis_cache.read(*game)
                points[game] = _turning_points(review) if review else {}
            card.update(points[game].get(card["ply"], {"kind": _REST, "turned": None}))
        return cards, canonical

    cards, canonical = _cached(_DECK_CARDS, _deck_key(data_dir), build)
    return cards, _deck_aliases(state, canonical)


def _deck_histories(state: dict, canonical: dict[str, str]) -> dict[str, list]:
    return merge_histories(
        {key: _entry_history(key, entry) for key, entry in (state.get("practiced") or {}).items()}, canonical
    )


def _serving_order(cards: list[dict], today: str) -> list[dict]:
    week = _add_days(today, 1 - RECENT_DAYS)
    ordered = sorted(cards, key=lambda c: c["win_drop"], reverse=True)
    return sorted(ordered, key=lambda c: min(_iso_date(c["date"]), week), reverse=True)


def _external_path(data_dir: Optional[str]) -> str:
    base = os.path.join(data_dir, "puzzles") if data_dir else config._puzzle_dir()
    return os.path.join(base, EXTERNAL_FILE)


def _external_card(raw: object) -> Optional[dict]:
    if not isinstance(raw, dict) or not isinstance(raw.get("id"), str):
        return None
    moves, fen = raw.get("moves"), raw.get("fen")
    first = 1 if isinstance(fen, str) else 0
    start = fen if first else raw.get("solve_fen")
    if not isinstance(start, str) or not isinstance(moves, list) or len(moves) <= first:
        return None
    ucis = []
    try:
        replay = chess.Board(start)
        for token in moves:
            uci = puzzles_mod.to_uci(replay.fen(), str(token))
            if uci is None:
                return None
            replay.push_uci(uci)
            ucis.append(uci)
        puzzle = {"fen": start, "moves": ucis}
        if not all(puzzles_mod.validate_step(puzzle, ply, ucis[ply])["correct"]
                   for ply in range(first, len(moves), 2)):
            return None
        solver = puzzles_mod._with_side({"fen": start, "moves": ucis[:first]})
        setup_san = chess.Board(start).san(chess.Move.from_uci(ucis[0])) if first else None
        solve_board = chess.Board(solver["solve_fen"])
        best_san = solve_board.san(chess.Move.from_uci(ucis[first]))
    except ValueError:
        return None
    label = raw.get("label")
    return {
        "key": f"external:{raw['id']}", "external": True, "game_id": None, "reviewed_side": None, "ply": None,
        "fen": solver["solve_fen"], "side_to_move": solver["side_to_move"], "moves": ucis,
        "win_drop": float(raw.get("win_swing", 0.0) or 0.0), "accept_swing": _DEFAULT_ACCEPT_SWING,
        "played_uci": None, "played_san": None, "best_uci": ucis[first], "best_san": best_san,
        "classification": None, "motifs": list(raw.get("themes") or []), "tag": None,
        "white": None, "black": None, "speed": None, "date": raw.get("date"), "game_url": None,
        "prev_fen": fen if first else None, "setup_uci": ucis[0] if first else None, "setup_san": setup_san,
        "games": 1, "alias_keys": [], "dates": [],
        "label": label if isinstance(label, str) and label.strip() else None,
    }


def external_cards(data_dir: Optional[str] = None) -> list[dict]:
    path = _external_path(data_dir)
    return _cached(_EXTERNAL_CARDS, (path, dataset._file_key(path)), lambda: _external_cards(path))


def _external_cards(path: str) -> list[dict]:
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return []
    cards = []
    for line in lines:
        try:
            card = _external_card(json.loads(line))
        except ValueError:
            continue
        if card:
            cards.append(card)
    return cards


def _verdict(move: dict) -> dict:
    return {
        "win_swing": float(move.get("win_swing", 99.0)),
        "better_move_san": move.get("better_move_san"),
        "is_engine_best": move.get("is_engine_best"),
        "refutation_san": list(move.get("refutation_line_san") or []),
        "refutation_uci": list(move.get("refutation_line_uci") or []),
    }


def cached_verdict(state: dict, card: dict, uci: str) -> Optional[dict]:
    entry = (state.get("accepts") or {}).get(position_key(card["fen"]))
    if not entry or entry.get("swing") != card["accept_swing"]:
        return None
    found = entry["moves"].get(uci)
    if found is not None:
        return found
    if entry.get("complete"):
        return {"win_swing": None, "better_move_san": None, "is_engine_best": False,
                "refutation_san": [], "refutation_uci": []}
    return None


def _accept_entry(state: dict, card: dict) -> dict:
    key, swing = position_key(card["fen"]), card["accept_swing"]
    accepts = state.setdefault("accepts", {})
    entry = accepts.get(key)
    if not entry or entry.get("swing") != swing:
        entry = accepts[key] = {"swing": swing, "complete": False, "moves": {}}
    return entry


def remember_verdict(state: dict, card: dict, uci: str, move: dict) -> None:
    _accept_entry(state, card)["moves"][uci] = _verdict(move)


def needs_prepare(state: dict, card: dict) -> bool:
    entry = (state.get("accepts") or {}).get(position_key(card["fen"]))
    return not (entry and entry.get("swing") == card["accept_swing"] and entry.get("complete"))


def prepare_card(state: dict, card: dict, *, depth: int = config.DEFAULT_DEPTH) -> None:
    board = chess.Board(card["fen"])
    legal = board.legal_moves.count()
    for width in dict.fromkeys((min(_PREPARE_WIDTH, legal), legal)):
        result = engine.analyse(card["fen"], depth=depth, multipv=width, persist=True)
        if not result.lines:
            return
        best = result.lines[0]
        best_san = board.san(chess.Move.from_uci(best.pv_uci[0])) if best.pv_uci else None
        outside = False
        for index, line in enumerate(result.lines):
            drop = best.win_percent - line.win_percent
            if drop >= card["accept_swing"]:
                outside = True
            elif line.pv_uci:
                remember_verdict(state, card, line.pv_uci[0], {
                    "win_swing": drop, "better_move_san": best_san, "is_engine_best": index == 0,
                })
        if outside or width >= legal:
            _accept_entry(state, card)["complete"] = True
            return


def is_solved(card: dict, verdict: dict) -> bool:
    return verdict["win_swing"] is not None and verdict["win_swing"] < card["accept_swing"]


def build_deck(state: dict, data_dir: Optional[str] = None, today: Optional[str] = None) -> dict:
    today = today or config.training_day(_now()).isoformat()
    cards, canonical = _deck_cards(state, data_dir)
    external = external_cards(data_dir)
    games = _serving_order(cards, today)
    ordered = external + games
    histories = _deck_histories(state, canonical)
    plan = deck_plan([c["key"] for c in ordered], histories, today, total=_CARDS_PER_DAY)
    introduced = set(plan["introduced"])
    kinds = {c["key"]: c["kind"] for c in games}
    new_external = (c["key"] for c in external if c["key"] in introduced or not histories.get(c["key"]))
    new_own = chain((key for key in kinds if key in introduced), in_turn(list(kinds), kinds, _TURN, histories))
    pairs = zip_longest(new_external, new_own)
    unseen = (key for pair in pairs for key in pair if key is not None and key not in introduced)
    goal = sum((state.get(QUEUE) or {}).get(today, {}).values())
    answered = sum(any(_day(attempt["at"]) == today for attempt in history) for history in histories.values())
    plan["fresh"] = list(islice(unseen, max(len(plan["fresh"]), goal - answered - len(plan["due"]))))
    return {
        "cards": {c["key"]: c for c in ordered},
        "plan": plan,
        "states": {c["key"]: deck_state(histories.get(c["key"], [])) for c in ordered},
    }


def prepare_targets(state: dict, data_dir: Optional[str] = None, today: Optional[str] = None) -> list[dict]:
    deck = build_deck(state, data_dir, today)
    targets: dict[tuple[str, float], dict] = {}
    for key, card in deck["cards"].items():
        if not card.get("external") and not deck["states"][key]["retired"] and needs_prepare(state, card):
            targets.setdefault((position_key(card["fen"]), card["accept_swing"]), card)
    return list(targets.values())


def deck_status(state: dict, data_dir: Optional[str] = None, today: Optional[str] = None) -> dict:
    today = today or config.training_day(_now()).isoformat()
    deck = build_deck(state, data_dir, today)
    plan = deck["plan"]
    upcoming = sorted(
        s["due"] for k, s in deck["states"].items() if s["due"] and k not in plan["due"] and not s["retired"]
    )
    return {
        "due": len(plan["due"]), "new": len(plan["fresh"]), "cards": len(deck["cards"]),
        "retired": plan["retired"], "next_due": max(upcoming[0], _add_days(today, 1)) if upcoming else None,
    }


def attempt_docs(state: dict, data_dir: Optional[str] = None) -> dict:
    cards, canonical = _deck_cards(state, data_dir)
    docs = {}
    for key, attempts in sorted(_deck_histories(state, canonical).items()):
        ordered = _ordered_history(attempts)
        if ordered:
            docs[key] = {**deck_state(ordered), "lastOk": bool(ordered[-1]["ok"]), "history": ordered}
    records = {}
    for card in external_cards(data_dir) + cards:
        record = {"id": card["key"], "best": card["best_uci"], "best_san": card["best_san"]}
        if card["played_uci"]:
            record.update(played=card["played_uci"], played_san=card["played_san"])
        if card.get("label"):
            record["label"] = card["label"]
        records[card["key"]] = record
    return {"mode": DECK, "docs": docs, "records": records, "queue": day_queue(state, QUEUE)}


def day_queue(state: dict, key: str) -> dict:
    queue = state.get(key) or {}
    return {day: queue[day] for day in sorted(queue)}


def _planned_queue(deck: dict, today: str, *, day_of: Callable[[str], str] = _day) -> dict:
    before = {
        key: [attempt for attempt in doc["history"] if day_of(attempt["at"]) < today]
        for key, doc in deck["docs"].items()
    }
    plan = deck_plan(list(deck["records"]), before, today, total=_CARDS_PER_DAY, ordered=True, day_of=day_of)
    return {"due": len(plan["due"]), "new": len(plan["fresh"])}


def drill_queue(state: dict, docs: dict, pool: Callable[[], dict], daily_goal: Callable[[], int]) -> dict[str, int]:
    day_of = cache(_day)
    histories = chain(_deck_histories(state, {}).values(), (doc["history"] for doc in docs.values()))
    day = min((day_of(attempt["at"]) for history in histories for attempt in history), default=None)
    today = config.training_day(_now()).isoformat()
    if day is None or day > today:
        return {}

    deck = {"docs": docs, "records": {card["id"]: card for card in pool()["cards"]}}
    goal = daily_goal()
    queue = {}
    while day <= today:
        plan = _planned_queue(deck, day, day_of=day_of)
        queue[day] = goal if plan["due"] or plan["new"] else 0
        day = _add_days(day, 1)
    return queue


def deck_attempts(state: dict) -> dict:
    deck = attempt_docs(state)
    touched = {_day(attempt["at"]) for doc in deck["docs"].values() for attempt in doc["history"]}
    day = min(deck["queue"].keys() | touched, default=None)
    today = config.training_day(_now()).isoformat()
    queue = {}
    while day is not None and day <= today:
        if day in deck["queue"]:
            queue[day] = deck["queue"][day]
        elif day not in touched:
            queue[day] = _planned_queue(deck, day)
        day = _add_days(day, 1)
    queue.update((day, entry) for day, entry in deck["queue"].items() if day > today)
    deck["queue"] = queue
    return deck


def day_status(state: dict, data_dir: Optional[str] = None, today: Optional[str] = None) -> dict:
    from . import puzzle_safety

    today = today or config.training_day(_now()).isoformat()
    deck = attempt_docs({**state, "aliases": state.get("aliases", {}).copy()}, data_dir)
    queue = deck["queue"].get(today)
    if queue is None:
        queue = _planned_queue(deck, today)
    done = clean = 0
    for doc in deck["docs"].values():
        for attempt in doc["history"]:
            if _day(attempt["at"]) == today:
                done += 1
                clean += attempt["ok"]
                break
    return puzzle_safety.format_goal(done, queue["due"] + queue["new"], clean)


def stats(state: dict, data_dir: Optional[str] = None) -> dict:
    if not state.get("practiced"):
        return {"n": 0, "lines": []}
    deck = attempt_docs(state, data_dir)
    totals, right = Counter(), Counter()
    for key, doc in deck["docs"].items():
        source = None
        if key.startswith("external:"):
            label = deck["records"].get(key, {}).get("label", "")
            source = label.partition(" · ")[0].strip() or "study list"
        totals[source] += doc["n"]
        right[source] += sum(attempt["ok"] for attempt in doc["history"])
    n = totals.total()
    line = f"right first try {right.total()}/{n}"
    if None in totals and len(totals) > 1:
        sources = [None, *sorted(source for source in totals if source is not None)]
        split = " · ".join(f"{source or 'games'} {right[source]}/{totals[source]}" for source in sources)
        line += f" ({split})"
    return {"n": n, "lines": [line] if n else []}


def _opening_moves(deck: dict, data_dir: Optional[str]) -> dict[str, list[str]]:
    def build():
        cards = {
            key: card for key, card in deck["cards"].items()
            if card["speed"] == "rapid" and 0 < (card["ply"] or 0) <= _OPENING_PLIES
        }
        games = {}
        for pgn in {card["pgn"] for card in cards.values()}:
            game = chess.pgn.read_game(io.StringIO(pgn or ""))
            games[pgn] = [move.uci() for move in islice(game.mainline_moves(), LINE_PLIES)] if game else []
        return {key: games[card["pgn"]] for key, card in cards.items()}

    return _cached(_OPENING_MOVES, _deck_key(data_dir), build)


def _branch_cards(
    deck: dict, branch: tuple[Optional[str], list[str]], data_dir: Optional[str], today: str,
) -> list[str]:
    side, moves = branch
    opening = _opening_moves(deck, data_dir)
    keys = [
        key for key, card in deck["cards"].items()
        if card["reviewed_side"] == side and key in opening and opening[key][:len(moves)] == moves
        and is_due(deck["states"][key], today)
    ]
    return sorted(keys, key=lambda key: (deck["states"][key]["due"] is None, deck["states"][key]["due"] or ""))


def branch_counts(state: dict, data_dir: Optional[str] = None, today: Optional[str] = None) -> Counter:
    today = today or config.training_day(_now()).isoformat()
    deck = build_deck(state, data_dir, today)
    opening = _opening_moves(deck, data_dir)
    return Counter(
        (card["reviewed_side"], *opening[key][:plies])
        for key, card in deck["cards"].items()
        if key in opening and is_due(deck["states"][key], today)
        for plies in range(1, len(opening[key]) + 1)
    )


def next_mistake_puzzle(
    state: dict, data_dir: Optional[str] = None, today: Optional[str] = None,
    *, branch: Optional[tuple[Optional[str], list[str]]] = None,
) -> Optional[dict]:
    """Serve the next card of the mistake deck, or None when nothing is due or new today.

    Due cards come first (oldest due date first), then unseen cards, external and own ones in turn.
    The own ones take turns too: a mate the player allowed, a chance the opponent had just given, the
    rest. In each of these the games of the last week come first, biggest loss first, then the older
    games from the newest day back. Recently-served keys are passed over so Skip gives a different
    card. Only mistakes and blunders are cards, and copies of one mistake are served as their
    canonical card.
    """
    today = today or config.training_day(_now()).isoformat()
    deck = build_deck(state, data_dir, today)
    plan = deck["plan"]
    state.setdefault(QUEUE, {}).setdefault(today, {"due": len(plan["due"]), "new": len(plan["fresh"])})
    ordered = _branch_cards(deck, branch, data_dir, today) if branch else plan["due"] + plan["fresh"]
    if not ordered:
        return None
    recent = set(state.get("mistake_recent", []))
    pick = next((key for key in ordered if key not in recent), ordered[0])
    chosen = dict(deck["cards"][pick])
    chosen["source"] = "your_games"
    chosen["id"] = chosen["key"]
    chosen["deck"] = {"due": len(plan["due"]), "new": len(plan["fresh"])}
    prev = _prev_move(chosen.get("pgn"), chosen.get("ply"))
    if prev:
        chosen.update(prev)
    chosen.pop("pgn", None)
    return chosen


def repeat_note(state: dict, card: dict, uci: str) -> Optional[str]:
    if uci == card.get("played_uci"):
        return "You played this in the game too."
    today = config.training_day(_now()).isoformat()
    attempts = _deck_histories(state, state.get("aliases") or {}).get(card["key"], [])
    tried = [_day(attempt["at"]) for attempt in attempts if not attempt["ok"] and attempt.get("played") == uci]
    earlier = [day for day in tried if day < today]
    if not earlier:
        return None
    day = date.fromisoformat(max(earlier))
    return f"You tried this on {day.day} {day:%b} too."


def record_practice_result(
    state: dict, key: str, solved: bool, *, played: Optional[str] = None, secs: Optional[float] = None,
) -> dict:
    """File one finished attempt under the card's dated history (caller persists). `solved` means a
    first-try solve with no hint; anything else is a miss. The review state is derived from it."""
    practiced = state.setdefault("practiced", {})
    entry = practiced.setdefault(key, {})
    history = _entry_history(key, entry)
    at = _now().isoformat(timespec="seconds")
    attempt = {"id": f"{key}@{at}", "at": at, "ok": bool(solved), "played": played, "secs": secs}
    history.append(attempt)
    practiced[key] = {"history": history}
    puzzle_rating.touch_daily_streak(state)
    return attempt
