import datetime
import json
import os

from server import config

AUTO = "auto"
MANUAL = "manual"
STATUSES = (AUTO, MANUAL)
FIELDS = ("id", "name", "rule", "sources", "studied_on", "detector", "status")
TEXT_FIELDS = ("id", "name", "rule")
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
