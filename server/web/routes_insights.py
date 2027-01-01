from __future__ import annotations

import copy
import datetime

import chess
from fastapi import APIRouter
from fastapi.responses import JSONResponse

from server import config
from server.core import history, puzzle_mistakes, puzzle_rating
from server.insights import dataset, explainer, filters, openings, principles, progress, report, sessions, stats
from server.insights.openings import ALL, SIDES
from server.insights.tagger import BELOW_THRESHOLD

router = APIRouter()

_REPORTS: dict[tuple, dict] = {}
_REPORTS_MAX = 8
_EXAMPLES_MAX = 8


def _refusal(time_class: str) -> JSONResponse | None:
    if time_class in filters.TIME_CLASSES:
        return None
    return JSONResponse(
        {"error": f"time_class must be one of {', '.join(filters.TIME_CLASSES)}, got {time_class!r}"},
        status_code=400,
    )


def _target(game_id: str, side: str, node: int) -> dict:
    return {"game_id": game_id, "side": side, "node": node}


def _tenths(value: float) -> int:
    return round(10 * value)


def _percent(part: float, whole: float) -> int:
    return stats.half_up(100 * _tenths(part) / _tenths(whole)) if whole else 0


def _results(group: dict) -> dict:
    return {
        "wins": group["wins"],
        "draws": group["draws"],
        "losses": group["losses"],
        "score": _percent(group["wins"] + group["draws"] / 2, group["games"]),
    }


def _tree_node(side: str, node: dict, weak: set[str]) -> dict:
    return {
        "label": node["label"],
        "line": node["line"],
        "name": node["name"],
        "fen": node["fen"],
        "uci": node["uci"],
        "move": node["label"].replace("...", "…").replace(". ", "."),
        "games": node["games"],
        **_results(node),
        "few": node["not_enough_data"],
        "text": report.branch_summary(node),
        "weak": node["line"] in weak,
        **_target(node["game_id"], side, node["plies"]),
        "children": [_tree_node(side, child, weak) for child in node["children"]],
    }


def _side(block: dict, side: str) -> dict | None:
    played = block["sides"][side]
    if played is None:
        return None
    weakest = block["weakest_branches"][side]
    weak = {node["line"] for node in weakest}
    return {
        "summary": report.opening_line(played) + report.scarce(played["not_enough_data"]),
        **_results(played),
        "few": played["not_enough_data"],
        "families": report.counted(played["families"][: report.TOP]),
        "weakest": ",".join(weakest[0]["ucis"]) if weakest else None,
        "tree": [_tree_node(side, node, weak) for node in block["tree"][side]],
    }


def _named(factor: str, levels: list[dict]) -> list[dict]:
    return [{**level, "level": report.cost_level_name(factor, level["level"])} for level in levels]


def _opening_tags(rows: list[dict]) -> dict:
    levels = _named("tag", openings.tag_levels(rows))
    return {
        "lines": [report.level_line(level, share_of="opening loss") for level in report.ranked(levels)],
        "unranked": report.unranked_line(levels),
    }


def _factor(name: str, title: str, lines: list[str], unranked: str | None = None, note: str | None = None) -> dict:
    return {"factor": name, "title": title, "lines": lines, "unranked": unranked, "note": note}


def _example(row: dict, headers: dict) -> dict:
    side = row["color"]
    board = chess.Board(row["fen_before"])
    move = board.push_san(row["san"])
    return {
        **_target(row["game_id"], side, row["ply"] - 1),
        "fen": board.fen(),
        "uci": move.uci(),
        "san": row["san"],
        "opponent": headers.get("Black" if side == "white" else "White", "?"),
        "day": row["date"],
        "loss": stats.half_up(row["loss"]),
    }


def _causes(window: dict, games: list, rows: list[dict]) -> list[dict]:
    headers = {(game.game_id, game.session.player): game.session.headers for game in games}
    costliest = sorted(rows, key=lambda row: -row["loss"])
    causes = []
    for level in sorted(window["factors"]["tag"], key=lambda level: -level["total_loss"]):
        small = level["level"] == BELOW_THRESHOLD
        shown = [] if small else [row for row in costliest if row["tag"] == level["level"]][:_EXAMPLES_MAX]
        causes.append({
            "key": "small_slips" if small else level["level"],
            "share": _percent(level["total_loss"], window["total_loss"]),
            "moves": None if small else level["n_moves"],
            "games": None if small else level["n_games"],
            "few": level["not_enough_data"] and not small,
            "examples": [_example(row, headers[row["game_id"], row["color"]]) for row in shown],
        })
    return causes


def _shares(window: dict, factor: str, order: tuple[str, ...]) -> list[dict]:
    losses = {level["level"]: level["total_loss"] for level in window["factors"][factor]}
    return [{"key": key, "share": _percent(losses[key], window["total_loss"])} for key in order if key in losses]


def _importance(head: dict, games: list, rows: list[dict], cached: list) -> dict:
    window = stats.window(ALL, rows, min(row["date"] for row in rows), max(row["date"] for row in rows))
    named = {name: _named(name, levels) for name, levels in window["factors"].items()}
    factors = [
        _factor(
            name,
            report.COST_FACTOR_TITLES[name],
            [report.level_line(level) for level in report.ranked(levels)[: report.TOP]],
            report.unranked_line(levels),
        )
        for name, levels in named.items()
    ]
    records = sessions.game_records(games, rows, sessions.game_context(cached))
    block = sessions.game_factors(records, len(games))
    factors += [
        _factor(
            name,
            report.GAME_FACTOR_TITLES[name],
            [report.game_level_line(name, level) for level in levels],
            note=report.HOUR_NOTE if name in sessions.EXPLORATORY else None,
        )
        for name, levels in block["factors"].items()
    ]
    return {
        **head,
        "summary": report.window_summary(window),
        "factors": factors,
        "causes": _causes(window, games, rows),
        "phases": _shares(window, "phase", dataset.PHASES),
        "times": _shares(window, "time_bucket", dataset.TIME_BUCKETS),
    }


def _before(plies: dict, game_id: str, side: str, fen: str) -> dict:
    return _target(game_id, side, plies[(game_id, fen)] - 1)


def _leak_why(session, fen: str) -> list[str]:
    review = next((r for r in session.all_moves if r.fen_before == fen), None)
    if review is None:
        return []
    after = session.timeline[review.ply] if review.ply < len(session.timeline) else {}
    reply = dataset.opponent_line(review.comment, review.fen_after, after.get("best_uci"))
    if not reply:
        return []
    return explainer.described(
        review.fen_before,
        [review.move_uci] + reply[: explainer.LINE_PLIES - 1],
        dataset.recapture_square(session, review),
        session.player,
    )


def _leak(leak: dict, plies: dict, sessions_by_game: dict) -> dict:
    side = leak["side"]
    number = leak["move_number"]
    san, count = max(leak["played"].items(), key=lambda item: item[1])
    board = chess.Board(leak["fen"])
    mistake = next(m for m in reversed(leak["mistakes"]) if m["played"] == san)
    latest = leak["mistakes"][-1]["game_id"]
    target = _before(plies, latest, side, leak["fen"])
    node = target["node"]
    return {
        "text": report.repeated_text(leak, with_best=False),
        "best": report.leak_best_text(leak),
        "fen": leak["fen"],
        "line": leak["line"],
        "last_uci": sessions_by_game[latest].timeline[node - 1].get("move_uci") if node else None,
        "played_uci": board.parse_san(san).uci(),
        "best_uci": board.parse_san(leak["best"]).uci(),
        "summary": (
            f"Leak: {report.move_text(side, number, san)} ×{count} "
            f"(wrong {leak['mistake_games']}/{leak['reached_games']}, {report.shown(leak['total_cost'])} win% lost) "
            f"· better {report.move_text(side, number, leak['best'])}"
        ),
        "why": _leak_why(sessions_by_game[mistake["game_id"]], mistake["fen"]),
        **target,
        "games": [
            {"text": report.leak_game_text(side, mistake), **_before(plies, mistake["game_id"], side, mistake["fen"])}
            for mistake in leak["mistakes"]
        ],
    }


def _openings(head: dict, games: list, rows: list[dict]) -> dict:
    records = openings.game_records(games, rows)
    block = openings.window_block(ALL, None, records)
    plies = {(row["game_id"], row["fen_before"]): row["ply"] for row in rows}
    sessions_by_game = {game.game_id: game.session for game in games}
    costliest = [
        {"text": report.single_text(entry), "fen": entry["fen"], **_before(plies, entry["game_id"], entry["side"], entry["fen"])}
        for entry in block["leaks"]["costliest"][: report.TOP]
    ]
    counted = {record["game_id"] for record in records}
    return {
        **head,
        "scope": report.scope_line(block),
        "summary": report.leak_summary(block["leaks"], block["games"]),
        "leaks": [_leak(leak, plies, sessions_by_game) for leak in block["leaks"]["repeated"][: report.TOP]],
        "costliest": costliest,
        "sides": {side: _side(block, side) for side in SIDES},
        "tags": _opening_tags([row for row in rows if row["game_id"] in counted]),
    }


def _build(wanted: dict, as_of: datetime.date) -> dict:
    cached, _ = dataset.load_games()
    games = filters.select(cached, wanted, as_of)
    time_class = None if wanted["time_class"] == ALL else wanted["time_class"]
    analysed = len(history.my_records_in(wanted["days"], time_class))
    head = {"filter": filters.describe(wanted, as_of), "games": len(games), "counted": report.counted_line(len(games), analysed)}
    if not games:
        return {
            "importance": {**head, "summary": None, "factors": [], "causes": [], "phases": [], "times": []},
            "openings": {
                **head,
                "scope": None,
                "summary": None,
                "leaks": [],
                "costliest": [],
                "sides": {side: None for side in SIDES},
                "tags": {"lines": [], "unranked": None},
            },
        }
    rows = dataset.build_rows(games, with_old_tags=False)
    return {"importance": _importance(head, games, rows, cached), "openings": _openings(head, games, rows)}


def _report(time_class: str, days: int) -> dict:
    wanted = filters.conditions({"time_class": time_class, "days": days if days > 0 else None})
    as_of = datetime.date.today()
    key = (tuple(sorted(wanted.items())), as_of.isoformat(), dataset.history_key())
    return dataset._cached(_REPORTS, _REPORTS_MAX, key, lambda: _build(wanted, as_of))


def _progress(time_class: str) -> dict:
    games = progress.rated_games(history.my_records(), time_class)
    if not games:
        return progress.game_progress(games)
    paths = (history._history_path(), principles.catalog_path(), principles.aliases_path())
    key = (
        "progress", config.DATA_DIR, config.DAY_START_HOUR, games[-1]["time_class"],
        dataset.history_key(games), tuple(map(dataset._file_key, paths)),
    )
    found = dataset._cached(_REPORTS, _REPORTS_MAX, key, lambda: progress.game_progress(games))
    return progress.with_drills(found)


def build_first_reports() -> None:
    history.insights(30)
    _report(ALL, 30)
    _progress(ALL)
    _report(dataset.RAPID, 0)


@router.get("/insights")
def get_insights(days: int = 0, time_class: str = ALL) -> JSONResponse:
    refused = _refusal(time_class)
    if refused is not None:
        return refused
    try:
        found = history.insights(days if days > 0 else None, time_class=None if time_class == ALL else time_class)
    except Exception as exc:
        return JSONResponse({"games": 0, "error": str(exc)})
    return JSONResponse(found)


@router.get("/insights/progress")
def get_progress(time_class: str = ALL) -> JSONResponse:
    refused = _refusal(time_class)
    if refused is not None:
        return refused
    try:
        return JSONResponse(_progress(time_class))
    except Exception as exc:
        return JSONResponse({"error": str(exc)})


@router.get("/insights/importance")
def get_importance(time_class: str = ALL, days: int = 0) -> JSONResponse:
    refused = _refusal(time_class)
    if refused is not None:
        return refused
    try:
        return JSONResponse(_report(time_class, days)["importance"])
    except Exception as exc:
        return JSONResponse({"games": 0, "error": str(exc)})


@router.get("/insights/openings")
def get_openings(time_class: str = ALL, days: int = 0) -> JSONResponse:
    refused = _refusal(time_class)
    if refused is not None:
        return refused
    try:
        found = copy.deepcopy(_report(time_class, days)["openings"])
        counts = puzzle_mistakes.branch_counts(puzzle_rating.load_state(read_only=True))
        nodes: list[tuple[tuple, dict]] = [
            ((side,), node) for side, block in found["sides"].items() if block for node in block["tree"]
        ]
        while nodes:
            path, node = nodes.pop()
            path = (*path, node["uci"])
            node["moves"] = ",".join(path[1:])
            node["positions"] = min(counts[path], puzzle_mistakes.BRANCH_CARDS)
            nodes += [(path, child) for child in node["children"]]
        return JSONResponse(found)
    except Exception as exc:
        return JSONResponse({"games": 0, "error": str(exc)})
