import argparse
import datetime
import glob
import io
import json
import os
import re
import shutil
import statistics
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Literal

import chess.pgn
from pydantic import ValidationError

from server import config
from server.core import analysis_cache
from server.core import chesscom
from server.core import engine
from server.core import history
from server.core import multipgn
from server.core import power
from server.core import puzzle_mistakes
from server.core import puzzle_rating
from server.core import puzzle_safety
from server.core import puzzle_scan
from server.core import puzzle_threats
from server.core import settings
from server.core.evaluation import FAST_MOVE_SECONDS, RUSHED_SECONDS, time_control_clock
from server.core.game_analysis import move_clocks
from server.core.session import ReviewSession
from server.insights import critical, dataset, explainer, filters, openings, report, sessions, stats, tagger
from server.insights.openings import ALL
from server.insights.tagger import PRIMARY_TAGS
from server.web import jobs

FORK = "allowed_fork"
ATTEMPT_MODES = {
    puzzle_scan.SOURCE: puzzle_scan.attempt_docs,
    puzzle_safety.SOURCE: puzzle_safety.attempt_docs,
    puzzle_threats.SOURCE: puzzle_threats.attempt_docs,
    puzzle_mistakes.DECK: puzzle_mistakes.attempt_docs,
}
INSIGHTS_DIR = "insights"
LAST_DAYS = 14
DERIVED_FIELD_HEADERS = ("TimeControl", "WhiteElo", "BlackElo", "Result", "Variant", "White", "Black", "SetUp", "FEN")
UNKNOWN_HEADER_VALUES = (None, "", "?", "*", "????.??.??")


def log(message):
    print(message, file=sys.stderr, flush=True)


def add_filters(parser):
    parser.add_argument(
        "--as-of", default=datetime.date.today().isoformat(), help="YYYY-MM-DD, the last day --days counts (local time)"
    )
    parser.add_argument("--last-games", type=int, metavar="N", help="the N most recent games that pass every other condition")
    parser.add_argument("--days", type=int, metavar="N", help="games from the N local days ending on --as-of")
    parser.add_argument("--since", metavar="YYYY-MM-DD", help="games played on or after this local date")
    parser.add_argument("--until", metavar="YYYY-MM-DD", help="games played on or before this local date")
    parser.add_argument("--time-class", metavar="CLASS", help="rapid (default), blitz, bullet, classical, or all")
    parser.add_argument("--time-control", metavar="TC", help="exact PGN TimeControl, such as 600 or 600+5")
    parser.add_argument("--color", metavar="white|black", help="games where you played this colour")
    parser.add_argument("--opening", metavar="TEXT", help="opening family or any part of the resolved opening name, case-insensitive")
    parser.add_argument(
        "--line",
        metavar="MOVES",
        help='games whose first moves are exactly these, such as "1.e4 d5" (SAN or UCI, move numbers optional)',
    )


def add_data_dir(parser):
    parser.add_argument(
        "--data-dir",
        metavar="PATH",
        help="the data folder to read and write; required for any run that writes (all but --dry-run)",
    )
    parser.add_argument("--yes", action="store_true", help="allow writing the board's default data folder")


def window_sizes(text):
    sizes = sorted({int(part) for part in text.split(",") if part.strip()})
    if not sizes or sizes[0] < 1:
        raise argparse.ArgumentTypeError(f"expected positive game counts such as 20,50, got {text!r}")
    return sizes


def build_parser():
    parser = argparse.ArgumentParser(
        prog="python -m server.insights",
        description="Tools for the board's game history, analysis cache and puzzles.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    retag = commands.add_parser(
        "retag",
        help="store engine-confirmed tags on every history record that has a cached review",
        description=(
            "Recompute the engine-confirmed tag, sub-type and thrown-win flag of every flagged move, and the "
            "all-move loss per phase of every game, from the cached reviews (no engine), and rewrite the history "
            "file atomically after copying it to a timestamped .bak. The filter flags choose the games the "
            "printed tag counts cover; the rewrite always covers every record."
        ),
    )
    retag.add_argument("--dry-run", action="store_true", help="count only; write nothing")
    retag.add_argument("--json", action="store_true", help="print the counts as JSON")
    add_data_dir(retag)
    add_filters(retag)
    review_cache = commands.add_parser(
        "import-review-cache",
        help="import a folder of cached review JSON files into the analysis cache and the history",
        description=(
            "Read every <id>.json ({game, session}) in REVIEWS_DIR, store each session in the analysis cache and "
            "append a history record whose analyzed_at is the game's end time, after copying the history to a "
            "timestamped .bak. Games already in the history are skipped and an existing cache entry is never "
            "replaced. No engine."
        ),
    )
    review_cache.add_argument("games_dir", metavar="REVIEWS_DIR")
    review_cache.add_argument("--dry-run", action="store_true", help="count only; write nothing")
    add_data_dir(review_cache)
    review_cache.add_argument(
        "--time-class", default=dataset.RAPID, metavar="CLASS", help="rapid (default), blitz, bullet, classical, or all"
    )
    sync = commands.add_parser("sync", help="fetch new Chess.com games and analyse them oldest first")
    sync.add_argument("--time-class", default=dataset.RAPID, choices=filters.TIME_CLASSES, help="default: %(default)s")
    sync.add_argument("--max", type=int, default=15, metavar="N", help="newest games to check (default: %(default)s)")
    sync.add_argument("--allow-battery", action="store_true", help="allow analysis on battery or unknown power with --max 1")
    sync.add_argument("--user", default="me", metavar="NAME", help="Chess.com username (default: configured user)")
    sync.add_argument("--dry-run", action="store_true", help="list the games that would be analysed")
    add_data_dir(sync)
    explain = commands.add_parser(
        "explain",
        help=f"explain up to {explainer.MAX_PLIES} plies from a position",
        description=(
            f"Explain up to {explainer.MAX_PLIES} plies from a position: piece, square and SAN, then purpose tags "
            "from python-chess (castling, capture, recapture, promotion, mate, check, fork, attack, pin, trade, aim, "
            f"escape, guard, block). A stopped mate threat is noted as '{explainer.STOPS} <move>' when that move is "
            f"still legal but no longer mates, and '{explainer.RULES_OUT} <move>' when it can no longer be played. "
            "No engine. Plain output is one line per move; --json adds the tags; --batch explains many positions "
            "in one run."
        ),
    )
    explain.add_argument(
        "moves", nargs="*", help="SAN or UCI moves, one per argument or space-separated; move numbers such as 16. or 16... are skipped"
    )
    explain.add_argument("--fen", help="the position before the first move")
    explain.add_argument(
        "--recapture-square",
        metavar="SQUARE",
        help="the square the move before --fen captured on, so a first move that takes back there is a recapture",
    )
    explain.add_argument("--json", action="store_true", help='print {"fen": ..., "moves": [...]} instead of plain lines')
    explain.add_argument(
        "--batch",
        action="store_true",
        help='read a JSON list of {"fen": ..., "moves": [...] or "...", "recapture_square": optional, "player": optional '
        '"white" or "black" to start each line with "You:" or "They:", name what each capture takes and write every '
        f'stopped threat as \'{explainer.STOPS} <move>\', "id": optional}} '
        'from stdin and print a JSON list in the same order: {"id", "fen", "moves"} per item, or {"id", "fen", "error"} '
        "when that item is invalid",
    )
    attempts = commands.add_parser(
        "attempts",
        help="print the board's puzzle attempt histories as JSON for the 03:00 auto-checks (read only)",
        description=(
            'Read puzzles/state.json in the data folder without changing it and print, as JSON, {"mode", "docs", '
            '"records", "queue"} for the chosen mode. For scan, safety and threats, "docs" maps each answered card id to {"pid", "set", '
            '"kind", "first", "last", "n", "updatedAt", "history"}; "records" maps it to {"id", "expected", "best", '
            '"best_san", "motif", "motif_label"} (scan) or {"id", "expected", "move", "move_san", "kind", "kind_label"} '
            '(safety). For threats, "records" maps each pool card id to {"id", "expected", "kind", "kind_label", '
            '"pv", "pv_san", "missed"}. For deck, "docs" maps each practiced card id, copies merged into their canonical card, to '
            '{"streak", "due", "retired", "n", "lastOk", "history"}; "records" maps every deck card id to {"id", '
            '"best", "best_san"}, plus "played" and "played_san" for a card from a game and "label" for an external '
            'card that has one. "queue" maps each training day the mode served on to that day\'s workload: the '
            'starting {"due", "new"} for deck, the "Today x/N" N of the latest serve for scan, safety and threats. Deck '
            'also reads the history file and '
            f"puzzles/{puzzle_mistakes.EXTERNAL_FILE}. No engine."
        ),
    )
    attempts.add_argument("--mode", choices=tuple(ATTEMPT_MODES), default=puzzle_scan.SOURCE, help="the puzzle mode to print")
    attempts.add_argument("--data-dir", metavar="PATH", help="the data folder to read (default: the board's own)")
    prepare = commands.add_parser("prepare", help="judge pending Threats games or check held Safety cards on AC power")
    prepare.add_argument("--mode", choices=(puzzle_threats.SOURCE, puzzle_safety.SOURCE), required=True)
    prepare.add_argument(
        "--max", type=int, metavar="N", help="maximum games (Threats, default 15) or cards (Safety, default 100)"
    )
    prepare.add_argument("--dry-run", action="store_true", help="list pending work and estimate its duration")
    add_data_dir(prepare)
    build = commands.add_parser(
        "build",
        help="write the importance table, game factors and opening leaks of the games a filter chooses",
        description=(
            "Build the cost-based importance table (every factor with its share of the lost win%, n and a 95% "
            "bootstrap interval), the session, hour and opponent factors and the opening block (repertoire leaks and "
            "weakest branches) from the cached reviews, with no engine. The filter flags combine with AND and choose "
            f"the games every section uses. The report goes to {INSIGHTS_DIR}/ in the data folder, or to "
            f"{INSIGHTS_DIR}/<filter>/ for a filtered run: insights.json, insights.md and moves.json. --engine adds "
            "the time test in critical positions, which searches every position with Stockfish (cached in "
            f"{engine.STORE_FILE})."
        ),
    )
    build.add_argument(
        "--data-dir",
        metavar="PATH",
        help=f"the data folder to read; the report goes to its {INSIGHTS_DIR}/ folder (default: the board's own)",
    )
    build.add_argument(
        "--opening-windows",
        type=window_sizes,
        default="20,50",
        help="comma-separated last-N-games windows for the openings block; 'all' is always added",
    )
    build.add_argument(
        "--engine",
        action="store_true",
        help="add the time test in critical positions: one multi-PV 2 search and one null-move search per position",
    )
    build.add_argument(
        "--depth", type=int, default=critical.CRITICAL_DEPTH, help="search depth for --engine (default %(default)s)"
    )
    add_filters(build)
    return parser


def retagged(record, fresh):
    mistakes = [
        dict(old, tag=new["tag"], sub=new["sub"], thrown_win=new["thrown_win"], loss=new["loss"])
        for old, new in zip(record["mistakes"], fresh["mistakes"])
    ]
    return dict(
        record,
        schema_version=fresh["schema_version"],
        phase_loss_all=fresh["phase_loss_all"],
        phase_moves=fresh["phase_moves"],
        mistakes=mistakes,
    )


def retag_record(record, players):
    sess = analysis_cache.read(record.get("game_id"), record.get("reviewed_side"))
    if sess is None:
        return "no_cached_review", record
    fresh = history.build_game_record(sess, coach_summary=record.get("coach_summary") or "")
    plies = [m.get("ply") for m in record.get("mistakes", [])]
    if fresh["schema_version"] < history.SCHEMA_VERSION or plies != [m["ply"] for m in fresh["mistakes"]]:
        return "mismatched", record
    updated = retagged(record, fresh)
    if updated == record:
        return "unchanged", record
    players.add(record.get("player_id"))
    return "changed", updated


def fork_counts(rows):
    static = [row for row in rows if FORK in (row["old_tags"] or [])]
    engine = [row for row in rows if row["tag"] == FORK]
    return {
        "static_moves": len(static),
        "static_games": len({row["game_id"] for row in static}),
        "static_reply_is_fork": sum(1 for row in static if row["reply_is_fork"]),
        "engine_moves": len(engine),
        "engine_games": len({row["game_id"] for row in engine}),
    }


def selection(args):
    as_of = datetime.date.fromisoformat(args.as_of)
    wanted = filters.conditions(vars(args))
    games, skipped = dataset.load_games()
    chosen = filters.select(games, wanted, as_of)
    rows = dataset.build_rows(chosen)
    return {
        "filter": filters.describe(wanted, as_of),
        "cached_games": len(games),
        "skipped_games": skipped,
        "games": len(chosen),
        "moves": len(rows),
        "tags": dataset.tag_summary(rows),
        "allowed_fork": fork_counts(rows),
    }


def selection_lines(block):
    tags = block["tags"]
    fork = block["allowed_fork"]
    ranked = sorted(PRIMARY_TAGS, key=lambda tag: -tags["primary"][tag])
    return [
        f"Selection: {block['filter']}: {block['games']} of {block['cached_games']} cached games, "
        f"{block['moves']} moves, {tags['flagged']} flagged.",
        "Engine tags: " + " · ".join(f"{tag} {tags['primary'][tag]}" for tag in ranked) + ".",
        f"Static allowed_fork: {fork['static_moves']} moves in {fork['static_games']} games; the engine's reply is a "
        f"fork on {fork['static_reply_is_fork']} of them ({tags['engine_reply_is_fork']} of all flagged moves). "
        f"Engine-confirmed allowed_fork: {fork['engine_moves']} moves in {fork['engine_games']} games.",
    ]


def backup(path):
    path = Path(path)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    pattern = re.compile(re.escape(path.name) + r"\.([0-9]{8}-[0-9]{6})(?:-([1-9][0-9]*))?\.bak")
    copies = []
    for entry in path.parent.iterdir():
        match = pattern.fullmatch(entry.name)
        if match and not entry.is_symlink() and entry.is_file():
            try:
                datetime.datetime.strptime(match[1], "%Y%m%d-%H%M%S")
            except ValueError:
                continue
            copies.append((match[1], int(match[2] or 1), entry))
    n = 1 + max((number for date, number, _ in copies if date == stamp), default=0)
    while True:
        suffix = "" if n == 1 else f"-{n}"
        target = f"{path}.{stamp}{suffix}.bak"
        if not os.path.lexists(target):
            break
        n += 1
    shutil.copy2(path, target)
    for _, _, expired in sorted(copies)[:-6]:
        expired.unlink()
    return target


def write_lines(path, lines, size, changed_error="history changed"):
    tmp = f"{path}.tmp"

    def check_size():
        if os.path.getsize(path) != size:
            raise RuntimeError(changed_error)

    try:
        with open(tmp, "w", encoding="utf-8", newline="") as fh:
            fh.writelines(lines)
            fh.flush()
            os.fsync(fh.fileno())
        check_size()
        saved = backup(path)
        check_size()
        os.replace(tmp, path)
        return saved
    finally:
        Path(tmp).unlink(missing_ok=True)


def rewrite_history(path, update_record, dry_run, changed_error="history changed"):
    counts = Counter()
    lines = []
    with open(path, encoding="utf-8", newline="") as fh:
        size = os.fstat(fh.fileno()).st_size
        for line in fh:
            if line.strip():
                try:
                    record = json.loads(line)
                except ValueError:
                    status = "unreadable"
                else:
                    status, updated = update_record(record)
                    if status == "changed":
                        ending = line[len(line.rstrip("\r\n")):]
                        line = json.dumps(updated, ensure_ascii=False) + ending
                counts[status] += 1
            lines.append(line)
    saved = write_lines(path, lines, size, changed_error) if counts["changed"] and not dry_run else None
    return counts, saved


def retag(args):
    try:
        filters.conditions(vars(args))
        datetime.date.fromisoformat(args.as_of)
    except ValueError as exc:
        log(f"error: {exc}")
        return 2
    path = history._history_path()
    if not os.path.exists(path):
        log(f"error: no history at {path}")
        return 2
    players = set()
    try:
        counts, saved = rewrite_history(
            path, lambda record: retag_record(record, players), args.dry_run,
            changed_error=f"{path} changed while retagging; run retag again",
        )
    except RuntimeError as exc:
        log(f"error: {exc}")
        return 1
    if saved:
        for player_id in sorted(player for player in players if player):
            history.write_profile(player_id)
    block = selection(args)
    written = saved is not None
    if args.json:
        result = {"history": path, "records": sum(counts.values()), "counts": dict(counts), "written": written}
        print(json.dumps({**result, "selection": block}, ensure_ascii=False, indent=1))
        return 0
    if args.dry_run:
        done = "dry run, wrote nothing"
    else:
        done = f"wrote {path} (backup {saved})" if written else "wrote nothing"
    print(
        f"Records: {sum(counts.values())} lines; {counts['changed']} retagged, {counts['unchanged']} already up to date, "
        f"{counts['no_cached_review']} without a cached review, {counts['mismatched']} not matching their cached "
        f"review, {counts['unreadable']} unreadable; {done}."
    )
    print("\n".join(selection_lines(block)))
    return 0


def end_time_iso(epoch):
    if not epoch:
        return history._now_iso()
    ended = datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc)
    return ended.isoformat(timespec="seconds").replace("+00:00", "Z")


def review_entries(games_dir):
    for path in sorted(glob.glob(os.path.join(games_dir, "*.json"))):
        try:
            with open(path, encoding="utf-8") as fh:
                entry = json.load(fh)
            sess = ReviewSession.model_validate(entry["session"])
        except (OSError, ValueError, KeyError, TypeError, ValidationError) as exc:
            yield path, None, None, str(exc)
            continue
        yield path, entry, sess, None


def cache_cap_refusal(new_entries):
    cached = len(glob.glob(os.path.join(analysis_cache._cache_dir(), "*.json")))
    cap = config.ANALYSIS_CACHE_MAX
    if cap > 0 and cached + new_entries > cap:
        return (
            f"{cached} cached reviews + {new_entries} new would pass CHESS_ANALYSIS_CACHE_MAX={cap}, and the "
            "least recently used would be dropped; raise it (0 = no limit) and run again"
        )
    return None


def import_review_cache(args):
    if not os.path.isdir(args.games_dir):
        log(f"error: {args.games_dir} is not a folder")
        return 2
    if not config.ANALYSIS_CACHE_ENABLED:
        log("error: the analysis cache is off (CHESS_ANALYSIS_CACHE=0); turn it on to import reviews")
        return 2
    if args.time_class not in filters.TIME_CLASSES:
        log(f"error: --time-class expects one of {', '.join(filters.TIME_CLASSES)}, got {args.time_class!r}")
        return 2
    known = {(r.get("game_id"), r.get("reviewed_side")) for r in history.load_records()}
    counts = Counter()
    todo = []
    for path, entry, sess, error in review_entries(args.games_dir):
        if sess is None:
            counts["unreadable"] += 1
            log(f"skipped {os.path.basename(path)}: {error}")
            continue
        if args.time_class not in (ALL, sess.speed):
            counts["other_time_class"] += 1
            continue
        key = (history._game_id(sess), sess.player)
        if not sess.all_moves or key in known:
            counts["already_in_history" if key in known else "no_moves"] += 1
            continue
        known.add(key)
        todo.append((entry, sess, analysis_cache.read(*key) is None))
    refusal = cache_cap_refusal(sum(1 for _, _, store in todo if store))
    if refusal:
        log(f"error: {refusal}")
        return 2
    players = set()
    saved = None
    path = history._history_path()
    if todo and not args.dry_run and os.path.exists(path):
        saved = backup(path)
    for entry, sess, store in todo:
        game = entry.get("game") or {}
        record = history.build_game_record(
            sess, metadata=history.chesscom_metadata(game),
            coach_summary=(entry.get("summary") or {}).get("coach_summary"),
        )
        record["analyzed_at"] = end_time_iso(game.get("end_time") or multipgn.epoch_from_pgn_headers(sess.headers))
        counts["imported"] += 1
        counts["cache_added" if store else "cache_kept"] += 1
        counts[f"schema_{record['schema_version']}"] += 1
        if args.dry_run:
            continue
        if store:
            analysis_cache.store(sess)
        history.append_record(record)
        players.add(record["player_id"])
    for player_id in sorted(players):
        history.write_profile(player_id)
    held = len(glob.glob(os.path.join(analysis_cache._cache_dir(), "*.json")))
    done = "dry run, wrote nothing" if args.dry_run else f"cache now holds {held} reviews"
    if saved:
        done += f"; history backed up to {saved}"
    tagged = counts[f"schema_{history.SCHEMA_VERSION}"]
    verb = "Would import" if args.dry_run else "Imported"
    print(
        f"{verb} {counts['imported']} games ({counts['cache_added']} new cache entries, {counts['cache_kept']} "
        f"kept, {tagged} with engine tags); skipped {counts['already_in_history']} already in history, "
        f"{counts['other_time_class']} of another time class, {counts['no_moves']} without moves, "
        f"{counts['unreadable']} unreadable; {done}."
    )
    return 0


def repair_mistake_clocks(mistakes, by_ply, base):
    for mistake in mistakes:
        clock_after, opp_clock, _ = by_ply[mistake["ply"]]
        old_time = history.time_motifs(mistake.get("clock_after"), mistake.get("opp_clock"), base)
        new_time = history.time_motifs(clock_after, opp_clock, base)
        if old_time != new_time:
            time_tags = set(old_time + new_time)
            mistake["motifs"] = [motif for motif in mistake.get("motifs", []) if motif not in time_tags] + new_time
        mistake.update(clock_after=clock_after, opp_clock=opp_clock)


class RepairGameBuilder(chess.pgn.GameBuilder[chess.pgn.Game]):
    def __init__(self, stream: io.StringIO):
        super().__init__()
        self.stream = stream
        self.tags: dict[str, str] = {}
        self.header_end = 0

    def visit_header(self, tagname: str, tagvalue: str) -> None:
        value = re.sub(r'\\(["\\])', r'\1', tagvalue)
        super().visit_header(tagname, value)
        self.tags[tagname] = value
        self.header_end = self.stream.tell()

    def text_with_headers(self, headers: dict[str, str]) -> str:
        pgn = self.stream.getvalue()
        if headers == self.tags:
            return pgn
        line_break = re.search(r"\r\n?|\n", pgn)
        newline = line_break[0] if line_break else "\n"
        lines = []
        for tag, value in headers.items():
            escaped = value.replace("\\", "\\\\").replace('"', '\\"')
            lines.append(f'[{tag} "{escaped}"]{newline}')
        if not self.header_end:
            lines.append(newline)
        return "".join(lines) + pgn[self.header_end:]


def parse_repair_pgn(pgn: str) -> RepairGameBuilder | None:
    try:
        stream = io.StringIO(pgn, newline="")
        builder = RepairGameBuilder(stream)
        game = chess.pgn.read_game(stream, Visitor=lambda: builder)
    except Exception:
        return None
    return builder if game is not None and not game.errors else None


def merge_repair_headers(archive: dict[str, str], stored: dict[str, str]) -> dict[str, str]:
    merged = {}
    for tag, value in archive.items():
        if value not in UNKNOWN_HEADER_VALUES:
            merged[tag] = value
        elif tag in stored:
            merged[tag] = stored[tag]
    for tag, value in stored.items():
        merged.setdefault(tag, value)
    return merged


def repair_pgn(record, session, archive_pgn) -> tuple[bool, bool] | Literal["archive_unparsable", "pgn_mismatch"]:
    if not archive_pgn:
        return False, False
    archive = parse_repair_pgn(archive_pgn)
    if archive is None:
        return "archive_unparsable"
    record_pgn = record.get("pgn")
    session_pgn = session.pgn if session is not None else None
    candidates = {record_pgn, session_pgn} - {None, archive_pgn}
    if not candidates:
        return False, False
    moves = list(archive.game.mainline_moves())
    clocks = [node.clock() for node in archive.game.mainline()]
    headers = archive.game.headers
    changed = {}
    for pgn in candidates:
        stored = parse_repair_pgn(pgn)
        if stored is None or list(stored.game.mainline_moves()) != moves:
            return "pgn_mismatch"
        missing_header = False
        for key in DERIVED_FIELD_HEADERS:
            archive_value = headers.get(key)
            if archive_value in UNKNOWN_HEADER_VALUES:
                continue
            stored_value = stored.game.headers.get(key)
            if stored_value in UNKNOWN_HEADER_VALUES:
                missing_header = True
            elif stored_value != archive_value:
                return "pgn_mismatch"
        if missing_header:
            continue
        merged = merge_repair_headers(archive.tags, stored.tags)
        if merged != stored.tags or [node.clock() for node in stored.game.mainline()] != clocks:
            changed[pgn] = archive.text_with_headers(merged), dict(stored.game.headers) | merged

    if not changed:
        return False, False
    base, increment = time_control_clock(headers.get("TimeControl")) or (None, 0.0)
    by_ply = {i + 1: move_clocks(i, clocks, base, increment) for i in range(len(clocks))}
    record_changed = record_pgn in changed
    session_changed = session_pgn in changed
    if record_changed:
        record["pgn"] = changed[record_pgn][0]
        repair_mistake_clocks(record.get("mistakes", []), by_ply, base)
    if session_changed and session is not None:
        session.pgn, session.headers = changed[session_pgn]
        for review in (*session.all_moves, *session.mistakes):
            review.clock_after, review.opp_clock, review.seconds_spent = by_ply[review.ply]
    return record_changed, session_changed


def fill_record(record, matches, repairs, issues):
    review_key = (record.get("game_id"), record.get("reviewed_side"))
    key = jobs.normalized_url(record.get("game_url")) or review_key
    game = matches.get(key)
    if game is None:
        return "unchanged", record
    session = analysis_cache.read(*review_key)
    try:
        changes = repair_pgn(record, session, game.pgn)
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError(f"PGN repair failed for {game.game_id}: {exc}") from exc
    if isinstance(changes, str):
        issues[changes].add(game.game_id)
        if changes == "pgn_mismatch":
            return "unchanged", record
        changes = False, False
    record_changed, session_changed = changes
    if record_changed or session_changed:
        repairs.append((game.game_id, review_key, session if session_changed else None))
    metadata = history.chesscom_metadata(vars(game))
    missing = {k: v for k, v in metadata.items() if record.get(k) is None and v is not None}
    if record.get("coach_summary") is None:
        try:
            text = history.coach_summary(session) if session is not None else None
        except Exception as exc:
            identifier = record.get("game_url") or record.get("game_id")
            raise RuntimeError(f"coach summary failed for {identifier}: {exc}") from exc
        if text is not None:
            missing["coach_summary"] = text
    if not missing and not record_changed:
        return "unchanged", record
    return "changed", dict(record, **missing)


def fill_matches(matched, dry_run, result):
    filled = "would_fill" if dry_run else "filled"
    result[filled] = 0
    if not matched:
        return
    repairs = []
    issues = {"pgn_mismatch": set(), "archive_unparsable": set()}
    matches = dict(matched)
    try:
        counts, _ = rewrite_history(
            history._history_path(), lambda record: fill_record(record, matches, repairs, issues), dry_run,
        )
    finally:
        for key, ids in issues.items():
            if ids:
                result[key] = sorted(ids)
        result["already"] -= sum(game.game_id in issues["pgn_mismatch"] for _, game in matched)
    result[filled] = counts["changed"]
    failed_checks = []
    for game_id, review_key, session in repairs:
        if session is not None and not dry_run:
            record_game_id, side = review_key
            analysis_cache.update(record_game_id, side, session)
            if analysis_cache.read(*review_key) != session:
                failed_checks.append(game_id)
                continue
        ids = result.setdefault("pgn_repaired", [])
        if game_id not in ids:
            ids.append(game_id)
    if failed_checks:
        result["fill_error"] = f"could not verify repaired session for {', '.join(failed_checks)}"


def analyse_pending(pending, *, allow_battery=False):
    analysed = 0
    from_cache = 0
    failed = []
    stopped = None
    for item in pending:
        if not allow_battery and power.on_battery() is not False:
            stopped = "power"
            break
        try:
            cached = jobs.review_game(item.game.pgn, item.side, metadata=history.chesscom_metadata(vars(item.game)))
            if not history.has_record_key(item.game_id, item.side):
                failed.append({"url": item.game.url, "error": "not recorded"})
            elif cached:
                from_cache += 1
            else:
                analysed += 1
        except Exception as exc:
            failed.append({"url": item.game.url, "error": str(exc)})
    return {"analysed": analysed, "from_cache": from_cache, "failed": failed, "stopped": stopped}


def sync(args):
    started = time.monotonic()
    perf = None if args.time_class == ALL else args.time_class
    try:
        fetched, matched, pending = jobs.select_new_games(args.user, args.max, perf=perf)
        pending.reverse()
        result = {"time_class": args.time_class, "fetched": fetched, "already": len(matched)}
        if args.allow_battery:
            result["allow_battery"] = True
        exit_code = 0
        if args.dry_run:
            result["would_analyse"] = [
                {"date": item.game.date, "url": item.game.url, "side": item.side} for item in pending
            ]
        else:
            if config.ANALYSIS_CACHE_ENABLED and pending:
                keys = {(item.game_id, item.side) for item in pending if item.game_id is not None}
                refusal = cache_cap_refusal(sum(analysis_cache.read(*key) is None for key in keys))
                if refusal:
                    return refuse(args, "cache_cap", refusal)
            result.update(analyse_pending(pending, allow_battery=args.allow_battery))
            exit_code = 2 if result["stopped"] else int(bool(result["failed"]))
        try:
            fill_matches(matched, args.dry_run, result)
            if "fill_error" in result:
                exit_code = max(exit_code, 1)
        except (RuntimeError, OSError) as exc:
            result["fill_error"] = str(exc)
            exit_code = max(exit_code, 1)
        if not args.dry_run:
            result["seconds"] = round(time.monotonic() - started, 1)
        print(json.dumps(result))
        return exit_code
    except chesscom.ChesscomError as exc:
        return refuse(args, "fetch_error", str(exc))
    finally:
        if not args.dry_run:
            engine.shutdown()


def batch_item(item):
    if not isinstance(item, dict):
        return {"error": f"expected an object, got {type(item).__name__}"}
    result = {"id": item["id"]} if "id" in item else {}
    result["fen"] = item.get("fen")
    try:
        result["moves"] = explainer.explain_line(
            item.get("fen") or "", item.get("moves") or [], item.get("recapture_square"), item.get("player")
        )
    except ValueError as exc:
        result["error"] = str(exc)
    return result


def explain(args):
    if args.batch:
        if args.moves or args.fen or args.recapture_square:
            log("error: --batch reads everything from stdin; drop --fen, --recapture-square and the moves")
            return 2
        try:
            items = json.load(sys.stdin)
        except ValueError as exc:
            log(f"error: stdin is not JSON: {exc}")
            return 2
        if not isinstance(items, list):
            log("error: stdin must be a JSON list")
            return 2
        print(json.dumps([batch_item(item) for item in items], ensure_ascii=False))
        return 0
    if not args.fen:
        log("error: --fen is required (or use --batch)")
        return 2
    try:
        explained = explainer.explain_line(args.fen, args.moves, args.recapture_square)
    except ValueError as exc:
        log(f"error: {exc}")
        return 2
    if args.json:
        print(json.dumps({"fen": args.fen, "moves": explained}, ensure_ascii=False))
    else:
        print("\n".join(move["text"] for move in explained))
    return 0


def write_atomic(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def windows(rows, as_of):
    start, end = dataset.day_span(as_of, LAST_DAYS)
    recent = [row for row in rows if start <= row["date"] <= end]
    weeks = {}
    for week in sorted({row["week"] for row in rows}):
        first, last = dataset.week_bounds(week)
        weeks[week] = stats.window(week, [row for row in rows if row["week"] == week], first, last)
    return {
        "all": stats.window("all", rows, min(row["date"] for row in rows), max(row["date"] for row in rows)),
        "last_14_days": stats.window("last_14_days", recent, start, end),
        "weeks": weeks,
    }


def run_engine(rows, depth):
    before = engine.stored_count()
    log(
        f"engine: {before} stored searches in {engine.store_path()}, depth {depth}, "
        f"{config.ENGINE_POOL_SIZE} engines x {config.ENGINE_THREADS} threads"
    )
    try:
        timing = critical.annotate(rows, depth, log)
    finally:
        engine.shutdown()
    name, threads, hash_mb = engine.identity() or ("unknown", config.ENGINE_THREADS, config.ENGINE_HASH_MB)
    computed = engine.stored_count() - before
    return {
        "name": name,
        "depth": depth,
        "multipv": 2,
        "engines": config.ENGINE_POOL_SIZE,
        "threads_per_engine": threads,
        "hash_mb": hash_mb,
        "positions": timing["positions"],
        "cache_file": engine.store_path(),
        "cache_hits": timing["searches"] - computed,
        "computed": computed,
        "seconds": timing["seconds"],
    }


def meta(games, rows, skipped, as_of, engine_meta, timings, wanted, cached, depth):
    thresholds = sorted({tuple(game.thresholds) for game in games})
    return {
        "built_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "as_of": as_of.isoformat(),
        "timezone": datetime.datetime.now().astimezone().tzname(),
        "data_dir": config.DATA_DIR,
        "filter": wanted,
        "cached_games": cached,
        "games": len(games),
        "moves": len(rows),
        "flagged": sum(1 for row in rows if row["flagged"]),
        "date_range": [games[0].played.date().isoformat(), games[-1].played.date().isoformat()],
        "colors": {side: sum(1 for game in games if game.session.player == side) for side in openings.SIDES},
        "skipped_games": skipped,
        "thresholds": {
            "source": "each game's ReviewSession.thresholds (inaccuracy, mistake, blunder in win%), scaled to Elo and speed",
            "distinct": [list(t) for t in thresholds],
            "mistake_threshold_range": [min(t[1] for t in thresholds), max(t[1] for t in thresholds)],
        },
        "constants": {
            "bootstrap_samples": stats.BOOTSTRAP_SAMPLES,
            "bootstrap_seed": stats.BOOTSTRAP_SEED,
            "min_games": stats.MIN_GAMES,
            "min_moves": stats.MIN_MOVES,
            "last_days": LAST_DAYS,
            "time_buckets_seconds": [FAST_MOVE_SECONDS, RUSHED_SECONDS, dataset.LONG_THINK_SECONDS],
            "fast_seconds": critical.FAST_SECONDS,
            "clock_split_pct": critical.CLOCK_SPLIT_PCT,
            "threat_cp": critical.THREAT_CP,
            "critical_depth": depth,
            "minor_piece": tagger.MINOR_PIECE,
            "net_loss_min": tagger.NET_LOSS_MIN,
            "hung_opponent_moves": tagger.HUNG_OPPONENT_MOVES,
            "delayed_opponent_moves": tagger.DELAYED_OPPONENT_MOVES,
            "settle_plies": tagger.SETTLE_PLIES,
            "king_safety_plies": tagger.KING_SAFETY_PLIES,
            "king_checks": tagger.KING_CHECKS,
            "king_zone_gain": tagger.KING_ZONE_GAIN,
            "opening_balance": tagger.OPENING_BALANCE,
            "thrown_win": [tagger.THROWN_WIN_BEFORE, tagger.THROWN_WIN_AFTER],
        },
        "definitions": {
            "filter": (
                "the games every section uses. Conditions combine with AND: time_class (the game's time class; "
                "rapid by default, 'all' for every class), time_control (the exact PGN TimeControl), color (the side you "
                "played), opening (a case-insensitive part of the resolved opening name; the family is the part before "
                "':'), line (the game's first moves exactly, from the start position), since/until (inclusive local "
                "dates), days (the N local days ending on as_of); last_games then keeps the N most recent games that "
                f"pass all of these. A filtered run writes {INSIGHTS_DIR}/<filter slug>/ in the data folder, an "
                f"unfiltered one {INSIGHTS_DIR}/"
            ),
            "loss": "max(0, win_before - win_after) on the user's move, in win% (cached depth-16 sweep)",
            "loss_per_game": "level total loss / games in the window (its contribution per game)",
            "loss_per_move": "level total loss / moves in the level",
            "share_pct": "level total loss / window total loss",
            "intervals": "95% percentile bootstrap, resampling games with replacement",
            "allowed_mate": "the cached score after our move is a forced mate for the opponent, or their cached line mates; sub-tag back_rank when the visible mating move is a rook/queen move onto our back rank with our king on it",
            "allowed_fork": "the opponent's engine reply is a fork (history._is_fork) and the rest of their cached line wins >= 2 points net after the fork move",
            "precedence": " > ".join(tagger.PRIMARY_TAGS),
            "hung_piece": "within the opponent's first 2 moves of their cached line they capture >= a minor piece of ours, our net material over our move + 4 plies (recaptures settled) drops by >= 2, and the engine's best line over the same plies keeps >= 2 more",
            "missed_tactic": "our engine best move gives check, captures, or creates a direct threat (mate in 1 or a newly hanging piece worth >= a minor), and the swing >= the game's mistake threshold; sub-type mate > fork > pin > discovery > missed_capture_simple > capture > other",
            "missed_capture_simple": "missed_tactic whose best move recaptures on the square the opponent's previous move captured on, or captures a piece with no defender, and is not a mate, fork, pin or discovery",
            "capture": "missed_tactic whose best move captures a defended piece and is not a recapture, mate, fork, pin or discovery",
            "delayed_material": "the hung_piece rule over the opponent's first 4 moves instead of 2; the cached reply line has 6 plies, so at most 3 opponent moves are visible",
            "king_safety": "in the first 3 plies of the opponent's cached line they give >= 2 checks or raise the number of attacked squares next to our king by >= 2, and the engine's best line over the same plies does neither",
            "endgame_technique": "none of the above, and history._phase is endgame",
            "opening_inaccuracy": "none of the above, history._phase is opening, and win_before is within 20 of 50",
            "positional": "none of the above, and the opponent has a cached reply line (the game goes on)",
            "other": "none of the above: the move ended the game outside the endgame (for example a repetition) or has no cached reply line",
            "below_threshold": "unflagged moves (best/good)",
            "thrown_win": "win_before >= 70 and win_after <= 50",
            "phase": "history._phase (material + move number)",
            "opening": "family = the session.resolve_opening name before ':' (Lichess ECO dataset, deepest position match); families with fewer than min_games selected games are 'other'",
            "threat": "not in check, and a null move gives the opponent a forced mate they did not already have, or (no mate on either side) raises their eval by >= threat_cp versus the real eval at the same depth",
            "only_move": "multi-PV 2: best line's win% minus second line's win% >= the game's mistake threshold (undefined with one legal move)",
            "miss": "the move was classified mistake or blunder",
            "clock": "time left before the move (clock_after + seconds_spent - increment) as % of base",
        },
        "engine": engine_meta,
        "timings_seconds": timings,
    }


def build(args):
    started = time.monotonic()
    timings = {}
    try:
        wanted = filters.conditions(vars(args))
        as_of = datetime.date.fromisoformat(args.as_of)
    except ValueError as exc:
        log(f"error: {exc}")
        return 2
    cached, skipped = dataset.load_games()
    games = filters.select(cached, wanted, as_of)
    if not games:
        log(f"error: no game matches the filter ({filters.describe(wanted, as_of)}); {len(cached)} cached games")
        return 2
    rows = dataset.build_rows(games)
    timings["load_and_tag"] = round(time.monotonic() - started, 1)
    log(
        f"{len(games)} of {len(cached)} cached games selected ({filters.describe(wanted, as_of)}), "
        f"{len(rows)} moves tagged ({timings['load_and_tag']}s), skipped {skipped}"
    )
    engine_meta = None
    time_test = None
    if args.engine:
        engine_meta = run_engine(rows, args.depth)
        timings["engine"] = engine_meta["seconds"]
        mark = time.monotonic()
        time_test = critical.time_test(rows)
        timings["time_test"] = round(time.monotonic() - mark, 1)
    mark = time.monotonic()
    result_windows = windows(rows, as_of)
    timings["cost_tables"] = round(time.monotonic() - mark, 1)
    mark = time.monotonic()
    repertoire = openings.repertoire(games, rows, args.opening_windows)
    timings["openings"] = round(time.monotonic() - mark, 1)
    mark = time.monotonic()
    records = sessions.game_records(games, rows, sessions.game_context(cached))
    game_factors = sessions.game_factors(records, len(games))
    timings["game_factors"] = round(time.monotonic() - mark, 1)
    result = {
        "meta": None,
        "planner_inputs": stats.planner_inputs(result_windows),
        "tags": dataset.tag_summary(rows),
        "windows": result_windows,
        "time_test": time_test,
        "openings": repertoire,
        "game_factors": game_factors,
    }
    timings["total"] = round(time.monotonic() - started, 1)
    result["meta"] = meta(games, rows, skipped, as_of, engine_meta, timings, wanted, len(cached), args.depth)
    folder = filters.out_dir(os.path.join(config.DATA_DIR, INSIGHTS_DIR), wanted)
    write_atomic(os.path.join(folder, "insights.json"), json.dumps(result, ensure_ascii=False, indent=1))
    write_atomic(os.path.join(folder, "insights.md"), report.render(result))
    write_atomic(os.path.join(folder, "moves.json"), json.dumps(rows, ensure_ascii=False, separators=(",", ":")))
    print(f"Wrote {folder}: insights.json, insights.md and moves.json ({len(games)} games, {timings['total']}s).")
    return 0


def attempts(args):
    try:
        with open(puzzle_rating._state_path(), encoding="utf-8") as fh:
            state = json.load(fh)
    except FileNotFoundError:
        state = {}
    print(json.dumps(ATTEMPT_MODES[args.mode](state), ensure_ascii=False, indent=1))
    return 0


def estimate_seconds(mode, count):
    threats = mode == puzzle_threats.SOURCE
    path = puzzle_threats.verdicts_path() if threats else puzzle_safety.replies_path()
    timings = []
    try:
        with open(path, "rb") as fh:
            for raw in fh:
                try:
                    line = json.loads(raw)
                    seconds = line["seconds"]
                    candidates = line["candidates"] if threats else 1
                except (ValueError, KeyError, TypeError):
                    continue
                if type(seconds) not in (int, float) or not 0 <= seconds < float("inf"):
                    continue
                if type(candidates) is int and candidates > 0:
                    timings.append(seconds / candidates)
    except FileNotFoundError:
        return None
    return statistics.median(timings) * count if timings else None


def prepare(args):
    started = time.monotonic()
    result = {"mode": args.mode}
    stopped = None
    try:
        cached, _ = dataset.load_games()
        games = filters.select(cached)
        if args.mode == puzzle_threats.SOURCE:
            pending = puzzle_threats.pending_games(games, puzzle_threats.read_verdicts())
            chosen = pending[:15 if args.max is None else args.max]
            if args.dry_run:
                result["units"] = [
                    f"{game.game_id}:{game.session.player} {game.played.date().isoformat()}" for game in chosen
                ]
                result["positions"] = sum(len(puzzle_threats.candidates(game)) for game in chosen)
            else:
                judged = positions = 0
                picks = Counter({puzzle_threats.THREAT: 0, puzzle_threats.NONE: 0})
                for game in chosen:
                    if power.on_battery() is not False:
                        stopped = "power"
                        break
                    line = puzzle_threats.judge_game(game)
                    puzzle_threats.append_verdicts(line)
                    judged += 1
                    positions += line["candidates"]
                    picks.update(pick["expected"] for pick in line["picks"])
                    log(f"judged {judged}/{len(chosen)}: {game.game_id}:{game.session.player}")
                result.update(judged=judged, positions=positions, picks=picks)
        else:
            replies = puzzle_safety.read_replies()
            pending = puzzle_safety.prepare_targets(games, replies)
            targets = pending[:100 if args.max is None else args.max]
            if args.dry_run:
                result["units"] = [f"{target['game_id']}:{target['side']}:{target['ply']}" for target in targets]
            else:
                by_game = {(game.game_id, game.session.player): game for game in games}
                checked = kept = 0
                for target in targets:
                    if power.on_battery() is not False:
                        stopped = "power"
                        break
                    mark = time.monotonic()
                    reply = puzzle_safety.engine_reply(target)
                    puzzle_safety.append_reply(target, reply, time.monotonic() - mark)
                    game = by_game[target["game_id"], target["side"]]
                    ply = target["ply"]
                    replies[game.game_id, game.session.player, ply] = reply
                    unsafe, _, _ = puzzle_safety.game_cards(game, replies)
                    kept += any(card["ply"] == ply for card in unsafe)
                    checked += 1
                result.update(checked=checked, kept=kept, dropped=checked - kept)
    finally:
        if not args.dry_run:
            engine.shutdown()
    if args.dry_run:
        this_run = len(result["units"])
        seconds = estimate_seconds(args.mode, result.get("positions", this_run))
        result.update(pending=len(pending), this_run=this_run, estimate_seconds=seconds)
    else:
        result.update(seconds=round(time.monotonic() - started, 1), stopped=stopped)
    print(json.dumps(result))
    return 2 if stopped else 0


COMMANDS = {
    "retag": retag,
    "import-review-cache": import_review_cache,
    "sync": sync,
    "explain": explain,
    "build": build,
    "attempts": attempts,
    "prepare": prepare,
}
READ_ONLY = ("build", "attempts")


def write_refusal(args):
    allow_battery = args.command == "sync" and args.allow_battery
    if allow_battery and args.max != 1:
        return "invalid_max", "--allow-battery needs --max 1"
    if not args.dry_run:
        if not args.data_dir:
            message = f"pass --data-dir with the folder to write (without it this run would write {config.DATA_DIR})"
            return "missing_data_dir", message
        if os.path.realpath(config.DATA_DIR) == os.path.realpath(config._default_data_dir()) and not args.yes:
            return "board_requires_yes", f"{config.DATA_DIR} is the board's own data folder; add --yes to write it"
    if args.command in ("prepare", "sync"):
        if args.command == "sync" and args.max < 1:
            return "invalid_max", "--max must be 1 or greater"
        if args.max is not None and args.max < 0:
            return "invalid_max", "--max must be zero or greater"
        if not args.dry_run:
            if not allow_battery:
                battery = power.on_battery()
                if battery is not False:
                    reason = "unknown_power" if battery is None else "battery"
                    return reason, f"{args.command} requires AC power"
            if config.ENGINE_THREADS > 1 or config.ENGINE_POOL_SIZE > 2:
                message = f"{args.command} requires CHESS_ENGINE_THREADS <= 1 and CHESS_ENGINE_POOL_SIZE <= 2"
                return "engine_budget", message
    return None


def refuse(args, reason, message):
    error = f"error: {message}"
    log(error)
    if args.command == "sync":
        result = {"time_class": args.time_class, "refused": reason, "message": error}
        if args.allow_battery:
            result["allow_battery"] = True
        print(json.dumps(result))
    return 2


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.command == "explain":
        return explain(args)
    if args.data_dir:
        config.DATA_DIR = os.path.abspath(os.path.expanduser(args.data_dir))
    refusal = None if args.command in READ_ONLY else write_refusal(args)
    if refusal:
        return refuse(args, *refusal)
    if args.command not in ("prepare", "sync"):
        config.move_legacy_data_dir()
    log(f"data folder: {config.DATA_DIR}")
    settings.apply_saved()
    return COMMANDS[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
