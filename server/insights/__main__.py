import argparse
import datetime
import glob
import json
import os
import shutil
import sys
from collections import Counter

from pydantic import ValidationError

from server import config
from server.core import analysis_cache
from server.core import history
from server.core import settings
from server.core.chesscom import _epoch_from_pgn_headers
from server.core.session import ReviewSession
from server.insights import dataset, explainer, filters
from server.insights.openings import ALL
from server.insights.tagger import PRIMARY_TAGS

FORK = "allowed_fork"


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


def build_parser():
    parser = argparse.ArgumentParser(
        prog="python -m server.insights",
        description="Engine-free tools over the board's game history and analysis cache.",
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
        help='read a JSON list of {"fen": ..., "moves": [...] or "...", "recapture_square": optional, "id": optional} '
        'from stdin and print a JSON list in the same order: {"id", "fen", "moves"} per item, or {"id", "fen", "error"} '
        "when that item is invalid",
    )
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


def retag_lines(lines):
    counts = Counter()
    players = set()
    out = []
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            counts["unreadable"] += 1
            out.append(line)
            continue
        sess = analysis_cache.read(record.get("game_id"), record.get("reviewed_side"))
        if sess is None:
            counts["no_cached_review"] += 1
            out.append(line)
            continue
        fresh = history.build_game_record(sess)
        plies = [m.get("ply") for m in record.get("mistakes", [])]
        if fresh["schema_version"] < history.SCHEMA_VERSION or plies != [m["ply"] for m in fresh["mistakes"]]:
            counts["mismatched"] += 1
            out.append(line)
            continue
        updated = retagged(record, fresh)
        if updated == record:
            counts["unchanged"] += 1
            out.append(line)
            continue
        counts["changed"] += 1
        players.add(record.get("player_id"))
        out.append(json.dumps(updated, ensure_ascii=False))
    return out, counts, players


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
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    target, n = f"{path}.{stamp}.bak", 1
    while os.path.exists(target):
        n += 1
        target = f"{path}.{stamp}-{n}.bak"
    shutil.copy2(path, target)
    return target


def write_lines(path, lines, size):
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write("".join(f"{line}\n" for line in lines))
        fh.flush()
        os.fsync(fh.fileno())
    if os.path.getsize(path) != size:
        os.remove(tmp)
        raise RuntimeError(f"{path} changed while retagging; run retag again")
    saved = backup(path)
    os.replace(tmp, path)
    return saved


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
    size = os.path.getsize(path)
    with open(path, encoding="utf-8") as fh:
        lines = [line.rstrip("\n") for line in fh if line.strip()]
    out, counts, players = retag_lines(lines)
    saved = None
    if counts["changed"] and not args.dry_run:
        try:
            saved = write_lines(path, out, size)
        except RuntimeError as exc:
            log(f"error: {exc}")
            return 1
        for player_id in sorted(player for player in players if player):
            history.write_profile(player_id)
    block = selection(args)
    written = bool(counts["changed"]) and not args.dry_run
    if args.json:
        result = {"history": path, "records": len(lines), "counts": dict(counts), "written": written}
        print(json.dumps({**result, "selection": block}, ensure_ascii=False, indent=1))
        return 0
    if args.dry_run:
        done = "dry run, wrote nothing"
    else:
        done = f"wrote {path} (backup {saved})" if written else "wrote nothing"
    print(
        f"Records: {len(lines)} lines; {counts['changed']} retagged, {counts['unchanged']} already up to date, "
        f"{counts['no_cached_review']} without a cached review, {counts['mismatched']} not matching their cached "
        f"review, {counts['unreadable']} unreadable; {done}."
    )
    print("\n".join(selection_lines(block)))
    return 0


def end_time_iso(entry, sess):
    epoch = (entry.get("game") or {}).get("end_time") or _epoch_from_pgn_headers(sess.headers)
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
    cache_dir = analysis_cache._cache_dir()
    cached = len(glob.glob(os.path.join(cache_dir, "*.json")))
    new_entries = sum(1 for _, _, store in todo if store)
    cap = config.ANALYSIS_CACHE_MAX
    if cap > 0 and cached + new_entries > cap:
        log(
            f"error: {cached} cached reviews + {new_entries} new would pass CHESS_ANALYSIS_CACHE_MAX={cap}, and the "
            "least recently used would be dropped; raise it (0 = no limit) and run again"
        )
        return 2
    players = set()
    saved = None
    path = history._history_path()
    if todo and not args.dry_run and os.path.exists(path):
        saved = backup(path)
    for entry, sess, store in todo:
        record = history.build_game_record(sess)
        record["analyzed_at"] = end_time_iso(entry, sess)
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
    held = len(glob.glob(os.path.join(cache_dir, "*.json")))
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


def batch_item(item):
    if not isinstance(item, dict):
        return {"error": f"expected an object, got {type(item).__name__}"}
    result = {"id": item["id"]} if "id" in item else {}
    result["fen"] = item.get("fen")
    try:
        result["moves"] = explainer.explain_line(
            item.get("fen") or "", item.get("moves") or [], item.get("recapture_square")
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


COMMANDS = {"retag": retag, "import-review-cache": import_review_cache, "explain": explain}


def write_refusal(args):
    if args.dry_run:
        return None
    if not args.data_dir:
        return f"pass --data-dir with the folder to write (without it this run would write {config.DATA_DIR})"
    if os.path.realpath(config.DATA_DIR) == os.path.realpath(config._default_data_dir()) and not args.yes:
        return f"{config.DATA_DIR} is the board's own data folder; add --yes to write it"
    return None


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.command == "explain":
        return explain(args)
    if args.data_dir:
        config.DATA_DIR = os.path.abspath(os.path.expanduser(args.data_dir))
    refusal = write_refusal(args)
    if refusal:
        log(f"error: {refusal}")
        return 2
    log(f"data folder: {config.DATA_DIR}")
    settings.apply_saved()
    return COMMANDS[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
