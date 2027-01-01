import copy
import datetime
import os
import re
import threading
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any

import chess

from server.core import analysis_cache
from server.core import history
from server.core import multipgn
from server.core import session as session_mod
from server.core.evaluation import (
    FAST_MOVE_SECONDS,
    RUSHED_SECONDS,
    thresholds_for_elo,
    thresholds_for_speed,
    time_control_clock,
)
from server.core.session import ReviewSession

from server.insights.tagger import (
    BELOW_THRESHOLD,
    FORMER_OTHER,
    PRIMARY_TAGS,
    FlaggedMove,
    legal_prefix,
    play,
    tag_move,
    thrown_win,
)

RAPID = "rapid"
FLAGGED = ("inaccuracy", "mistake", "blunder")
MISSES = ("mistake", "blunder")
LONG_THINK_SECONDS = 30.0
UNKNOWN = "unknown"
OTHER = "other"
PLAYED_LINE = re.compile(r"Played line: (.+?)\.?$")
RESIDUAL_TAGS = ("endgame_technique", "opening_inaccuracy", "positional", "other")
NO_TACTIC = "no_tactical_motif"
TIME_TROUBLE = "time_trouble"
PHASES = ("opening", "middlegame", "endgame")
TIME_BUCKETS = ("<5s", "5-10s", "10-30s", "30s+")
_DERIVED: dict[tuple, Any] = {}
_DERIVED_MAX = 20_000
_LOCK = threading.RLock()


@dataclass
class Game:
    game_id: str
    url: str
    played: datetime.datetime
    speed: str
    session: ReviewSession
    base: float
    increment: float
    thresholds: list
    opening_name: str
    opening_family: str
    stamp: tuple | None = None
    analyzed_at: str | None = None


def iso_week(day):
    year, week, _ = day.isocalendar()
    return f"{year}-W{week:02d}"


def week_bounds(week):
    year, number = week.split("-W")
    monday = datetime.date.fromisocalendar(int(year), int(number), 1)
    return monday.isoformat(), (monday + datetime.timedelta(days=6)).isoformat()


def day_span(as_of, days):
    return (as_of - datetime.timedelta(days=days - 1)).isoformat(), as_of.isoformat()


def time_bucket(seconds):
    if seconds is None:
        return UNKNOWN
    if seconds < FAST_MOVE_SECONDS:
        return "<5s"
    if seconds < RUSHED_SECONDS:
        return "5-10s"
    if seconds < LONG_THINK_SECONDS:
        return "10-30s"
    return "30s+"


def opening_family(name):
    family = (name or "").split(":", 1)[0].strip()
    return family or UNKNOWN


def mate_for(node, color):
    mate_white = node.get("mate_white")
    if mate_white is None:
        return None
    return mate_white if color == "white" else -mate_white


def opponent_line(comment, fen_after, first_uci):
    match = PLAYED_LINE.search(comment or "")
    if match:
        board = chess.Board(fen_after)
        ucis = []
        for san in match.group(1).split():
            try:
                move = board.parse_san(san)
            except ValueError:
                break
            ucis.append(move.uci())
            board.push(move)
        if ucis and (first_uci is None or ucis[0] == first_uci):
            return ucis
    return [first_uci] if first_uci else []


def thresholds_of(sess):
    return list(sess.thresholds or thresholds_for_speed(thresholds_for_elo(sess.review_elo), sess.speed))


def played_at(headers, analyzed_at):
    epoch = multipgn.epoch_from_pgn_headers(headers)
    if epoch:
        return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).astimezone()
    try:
        return datetime.datetime.fromisoformat(analyzed_at or "").astimezone()
    except ValueError:
        return None


def game_from(record, sess):
    clock = time_control_clock(sess.headers.get("TimeControl"))
    played = played_at(sess.headers, record.get("analyzed_at"))
    if clock is None or not sess.all_moves or played is None:
        return None
    name = session_mod.resolve_opening(sess)
    return Game(
        game_id=record["game_id"],
        url=record.get("game_url") or "",
        played=played,
        speed=record.get("speed") or sess.speed,
        session=sess,
        base=clock[0],
        increment=clock[1],
        thresholds=thresholds_of(sess),
        opening_name=name,
        opening_family=opening_family(name),
        analyzed_at=record.get("analyzed_at"),
    )


def _file_key(path: str) -> tuple[int, int] | None:
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


def _record_key(record):
    game_id, side = record.get("game_id"), record.get("reviewed_side")
    try:
        stat = os.stat(analysis_cache._path(game_id or "", side or ""))
        cache_key = (stat.st_ino, stat.st_size)
    except OSError:
        cache_key = None
    return game_id, side, record.get("analyzed_at"), cache_key


def history_key(records=None):
    if records is None:
        records = history.my_records()
    return tuple(map(_record_key, records))


def load_games(records=None):
    games = {}
    skipped = Counter()
    if records is None:
        records = history.my_records()
    for record in sorted(records, key=lambda r: r.get("analyzed_at") or ""):
        key = _record_key(record)
        sess = analysis_cache.read(record.get("game_id") or "", record.get("reviewed_side") or "")
        if sess is None:
            skipped["not_cached"] += 1
            continue
        game = game_from(record, sess)
        if game is None:
            skipped["no_clock_or_moves"] += 1
            continue
        if key[-1] is not None:
            game.stamp = key
        if game.game_id in games:
            skipped["other_side"] += 1
        games[game.game_id] = game
    return list(games.values()), dict(skipped)


def _cached(store, limit, key, build):
    try:
        return store[key]
    except KeyError:
        pass
    with _LOCK:
        if key not in store:
            found = build()
            if len(store) >= limit:
                store.pop(next(iter(store)))
            store[key] = found
        return store[key]


def derived(game, kind, build):
    if game.stamp is None:
        return build()
    key = (
        kind, game.stamp, game.played.isoformat(), game.opening_name, game.opening_family,
        game.base, game.increment, tuple(game.thresholds),
    )
    return copy.deepcopy(_cached(_DERIVED, _DERIVED_MAX, key, build))


def recapture_square(sess, review):
    if review.ply < 2:
        return None
    node = sess.timeline[review.ply - 2]
    if not node.get("move_uci"):
        return None
    move = chess.Move.from_uci(node["move_uci"])
    return chess.square_name(move.to_square) if chess.Board(node["fen"]).is_capture(move) else None


def flagged_move(sess, review, mistake_threshold):
    them = "black" if sess.player == "white" else "white"
    after_node = sess.timeline[review.ply] if review.ply < len(sess.timeline) else {}
    before_node = sess.timeline[review.ply - 1]
    return FlaggedMove(
        fen_before=review.fen_before,
        move_uci=review.move_uci,
        best_line=tuple(review.best_line_uci),
        reply_line=tuple(opponent_line(review.comment, review.fen_after, after_node.get("best_uci"))),
        reply_mate=mate_for(after_node, them),
        best_mate=mate_for(before_node, sess.player),
        win_before=review.win_before,
        win_after=review.win_after,
        mistake_threshold=mistake_threshold,
        move_number=review.move_number,
        recapture_square=recapture_square(sess, review),
    )


def session_tags(sess):
    mistake_threshold = thresholds_of(sess)[1]
    return {review.ply: tag_move(flagged_move(sess, review, mistake_threshold)) for review in sess.mistakes}


def reply_is_fork(flagged):
    board = chess.Board(flagged.fen_before)
    after = play(board, [chess.Move.from_uci(flagged.move_uci)])
    reply = legal_prefix(after, flagged.reply_line)
    return bool(reply) and history._is_fork(after, reply[0])


def old_tags(review, base):
    best_uci = review.best_line_uci[0] if review.best_line_uci else None
    tags = history.tag_motifs(review.fen_before, review.move_uci, best_uci, review.win_swing, review.eval_before)
    return tags + history.time_motifs(review.clock_after, review.opp_clock, base)


def percent_of(value, base):
    return round(100.0 * value / base, 1) if value is not None and base else None


def move_loss(win_before, win_after):
    return round(max(0.0, win_before - win_after), 1)


def review_row(game, review):
    day = game.played.date()
    clock_before = None
    if review.clock_after is not None and review.seconds_spent is not None:
        clock_before = round(review.clock_after + review.seconds_spent - game.increment, 1)
    return {
        "game_id": game.game_id,
        "date": day.isoformat(),
        "week": iso_week(day),
        "ply": review.ply,
        "move_number": review.move_number,
        "color": game.session.player,
        "san": review.move_san,
        "best_san": review.best_move_san,
        "fen_before": review.fen_before,
        "win_before": review.win_before,
        "win_after": review.win_after,
        "loss": move_loss(review.win_before, review.win_after),
        "classification": review.classification,
        "flagged": review.classification in FLAGGED,
        "miss": review.classification in MISSES,
        "seconds_spent": review.seconds_spent,
        "clock_after": review.clock_after,
        "clock_after_pct": percent_of(review.clock_after, game.base),
        "clock_before": clock_before,
        "clock_before_pct": percent_of(clock_before, game.base),
        "time_bucket": time_bucket(review.seconds_spent),
        "opening": game.opening_family,
        "opening_name": game.opening_name,
        "mistake_threshold": game.thresholds[1],
        "thrown_win": thrown_win(review.win_before, review.win_after),
    }


def move_row(game, review, with_old_tags=True):
    row = {
        **review_row(game, review),
        "phase": history._phase(review.fen_before, review.move_number),
        "tag": BELOW_THRESHOLD,
        "sub": None,
        "old_tags": None,
        "reply_is_fork": None,
    }
    if row["flagged"]:
        flagged = flagged_move(game.session, review, row["mistake_threshold"])
        tag = tag_move(flagged)
        row.update(
            tag=tag.primary,
            sub=tag.sub,
            old_tags=old_tags(review, game.base) if with_old_tags else None,
            reply_is_fork=reply_is_fork(flagged),
        )
    return row


def move_rows(game, with_old_tags=True):
    return derived(
        game, ("rows", with_old_tags),
        lambda: [move_row(game, review, with_old_tags) for review in game.session.all_moves],
    )


def deciding_row(game):
    if history._player_result(game.session.result, game.session.player) != "loss":
        return None
    review = max(game.session.all_moves, key=lambda review: move_loss(review.win_before, review.win_after), default=None)
    return None if review is None else move_row(game, review)


def build_rows(games, with_old_tags=True):
    return [row for game in games for row in move_rows(game, with_old_tags)]


def former_other_split(flagged):
    former = [row for row in flagged if row["tag"] in FORMER_OTHER]
    moves = len(former)
    loss = sum(row["loss"] for row in former)
    split = {}
    for tag in FORMER_OTHER:
        chosen = [row for row in former if row["tag"] == tag]
        tag_loss = sum(row["loss"] for row in chosen)
        split[tag] = {
            "moves": len(chosen),
            "pct_of_former_other_moves": round(100.0 * len(chosen) / moves, 1) if moves else None,
            "loss": round(tag_loss, 1),
            "pct_of_former_other_loss": round(100.0 * tag_loss / loss, 1) if loss else None,
        }
    return {"moves": moves, "loss": round(loss, 1), "buckets": split}


def tag_summary(rows):
    flagged = [row for row in rows if row["flagged"]]
    subs = defaultdict(Counter)
    old_to_new = defaultdict(Counter)
    for row in flagged:
        if row["sub"]:
            subs[row["tag"]][row["sub"]] += 1
        for old in row["old_tags"] or ["untagged"]:
            old_to_new[old][row["tag"]] += 1
    return {
        "flagged": len(flagged),
        "primary": {tag: sum(1 for row in flagged if row["tag"] == tag) for tag in PRIMARY_TAGS},
        "former_other_split": former_other_split(flagged),
        "by_classification": {
            classification: {tag: sum(1 for row in flagged if row["tag"] == tag and row["classification"] == classification) for tag in PRIMARY_TAGS}
            for classification in FLAGGED
        },
        "sub": {tag: dict(counts) for tag, counts in sorted(subs.items())},
        "thrown_win": sum(1 for row in rows if row["thrown_win"]),
        "engine_reply_is_fork": sum(1 for row in flagged if row["reply_is_fork"]),
        "fork_old_tags": {
            old: {"moves": sum(counts.values()), "new_primary": dict(counts.most_common())}
            for old, counts in sorted(old_to_new.items(), key=lambda kv: -sum(kv[1].values()))
        },
    }


def record_sums(records):
    game_ids = sorted({record["game_id"] for record in records})
    positions = {game_id: g for g, game_id in enumerate(game_ids)}
    game_loss = [0.0] * len(game_ids)
    loss = defaultdict(lambda: defaultdict(lambda: defaultdict(float)))
    moves = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
    subs = defaultdict(Counter)
    for record in records:
        g = positions[record["game_id"]]
        for phase, phase_moves in record["phase_moves"].items():
            if phase_moves:
                game_loss[g] += record["phase_loss_all"][phase]
                loss["phase"][phase][g] += record["phase_loss_all"][phase]
                moves["phase"][phase][g] += phase_moves
        for mistake in record["mistakes"]:
            cost = mistake["loss"]
            level = NO_TACTIC if mistake["tag"] in RESIDUAL_TAGS else mistake["tag"]
            loss["tag"][level][g] += cost
            moves["tag"][level][g] += 1
            if mistake.get("sub"):
                subs[mistake["tag"]][mistake["sub"]] += cost
            if TIME_TROUBLE in (mistake.get("motifs") or []):
                loss["clock"][TIME_TROUBLE][g] += cost
                moves["clock"][TIME_TROUBLE][g] += 1
    return game_loss, loss, moves, subs
