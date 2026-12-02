from __future__ import annotations

import datetime
import threading

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from server.core import history
from server.insights import dataset, filters, openings, report, sessions, stats
from server.insights.openings import ALL, SIDES

router = APIRouter()

_REPORTS: dict[tuple, dict] = {}
_REPORTS_MAX = 8
_REPORTS_LOCK = threading.Lock()


def _refusal(time_class: str) -> JSONResponse | None:
    if time_class in filters.TIME_CLASSES:
        return None
    return JSONResponse(
        {"error": f"time_class must be one of {', '.join(filters.TIME_CLASSES)}, got {time_class!r}"},
        status_code=400,
    )


def _history_key() -> tuple:
    return tuple((r.get("game_id"), r.get("reviewed_side"), r.get("analyzed_at")) for r in history.my_records())


def _target(game_id: str, side: str, node: int) -> dict:
    return {"game_id": game_id, "side": side, "node": node}


def _branch_target(records: list[dict], side: str, node: dict) -> dict:
    latest = next(
        record
        for record in reversed(records)
        if openings.numbered(record["start"], record["ucis"][: node["plies"]]) == node["line"]
    )
    return _target(latest["game_id"], side, node["plies"])


def _factor(name: str, title: str, lines: list[str], unranked: str | None = None, note: str | None = None) -> dict:
    return {"factor": name, "title": title, "lines": lines, "unranked": unranked, "note": note}


def _importance(head: dict, games: list, rows: list[dict], cached: list) -> dict:
    window = stats.window(ALL, rows, min(row["date"] for row in rows), max(row["date"] for row in rows))
    factors = [
        _factor(
            name,
            report.COST_FACTOR_TITLES[name],
            [report.level_line(level) for level in report.ranked(levels)[: report.TOP]],
            report.unranked_line(levels),
        )
        for name, levels in window["factors"].items()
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
    return {**head, "summary": report.window_summary(window), "factors": factors}


def _openings(head: dict, games: list, rows: list[dict]) -> dict:
    records = openings.game_records(games, rows)
    leaks = openings.leaks(records)
    plies = {(row["game_id"], row["fen_before"]): row["ply"] for row in rows}
    repeated = []
    for leak in leaks["repeated"][: report.TOP]:
        latest = leak["mistakes"][-1]["game_id"]
        repeated.append(
            {"text": report.repeated_text(leak), **_target(latest, leak["side"], plies[(latest, leak["fen"])] - 1)}
        )
    costliest = [
        {
            "text": report.single_text(entry),
            **_target(entry["game_id"], entry["side"], plies[(entry["game_id"], entry["fen"])] - 1),
        }
        for entry in leaks["costliest"][: report.TOP]
    ]
    branches = []
    for side in SIDES:
        played = [record for record in records if record["side"] == side]
        branches += [
            {"text": report.branch_text(side, node), **_branch_target(played, side, node)}
            for node in openings.weakest(openings.branches(played))
        ]
    summary = report.leak_summary(leaks, len(records))
    return {**head, "summary": summary, "leaks": repeated, "costliest": costliest, "branches": branches}


def _build(wanted: dict, as_of: datetime.date) -> dict:
    cached, _ = dataset.load_games()
    games = filters.select(cached, wanted, as_of)
    time_class = None if wanted["time_class"] == ALL else wanted["time_class"]
    analysed = len(history.my_records_in(wanted["days"], time_class))
    head = {"filter": filters.describe(wanted, as_of), "games": len(games), "counted": report.counted_line(len(games), analysed)}
    if not games:
        return {
            "importance": {**head, "summary": None, "factors": []},
            "openings": {**head, "summary": None, "leaks": [], "costliest": [], "branches": []},
        }
    rows = dataset.build_rows(games)
    return {"importance": _importance(head, games, rows, cached), "openings": _openings(head, games, rows)}


def _report(time_class: str, days: int) -> dict:
    wanted = filters.conditions({"time_class": time_class, "days": days if days > 0 else None})
    as_of = datetime.date.today()
    key = (tuple(sorted(wanted.items())), as_of.isoformat(), _history_key())
    with _REPORTS_LOCK:
        found = _REPORTS.get(key)
        if found is None:
            found = _build(wanted, as_of)
            if len(_REPORTS) >= _REPORTS_MAX:
                _REPORTS.pop(next(iter(_REPORTS)))
            _REPORTS[key] = found
    return found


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
        return JSONResponse(_report(time_class, days)["openings"])
    except Exception as exc:
        return JSONResponse({"games": 0, "error": str(exc)})
