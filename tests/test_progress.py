import math
import shutil
import subprocess
from datetime import datetime, timedelta
from itertools import accumulate
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import config
from server.core import analysis_cache, history, puzzle_rating, puzzle_scan
from server.insights import dataset, progress
from server.web import app, routes_insights
from test_insights_openings import SHUFFLE, synthetic_game
from test_insights_principles import _entry, _write
from test_safety_flow import italian_game, scholar_game
from test_tactic_cards import LOOSE_KNIGHT_TAKEN, game, missed_knight

WHEN = datetime(2026, 12, 9, 20)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(config, "USERNAME", "")
    monkeypatch.setattr(config, "USERNAME_ALIASES", [])
    monkeypatch.setattr(config, "ANALYSIS_CACHE_ENABLED", True)
    monkeypatch.setattr(config, "DAY_START_HOUR", 3)
    monkeypatch.setattr(routes_insights, "_REPORTS", {})
    monkeypatch.setattr(dataset, "_DERIVED", {})
    return TestClient(app.create_app())


def _record(when, elo, result="win", speed="rapid", **fields):
    return {
        "game_id": f"fixture-{when.isoformat()}", "reviewed_side": "white", "player_id": "test-rook",
        "end_time": int(when.timestamp()), "analyzed_at": when.isoformat(), "date": when.date().isoformat(),
        "player_elo": elo, "player_result": result, "speed": speed, "rated": True, **fields,
    }


def _series(deltas):
    return [
        _record(WHEN + timedelta(minutes=i), elo, "win" if delta >= 0 else "loss")
        for i, (elo, delta) in enumerate(zip(accumulate(deltas, initial=1000), [0, *deltas]))
    ]


def _store(played, when, elo):
    sess = played.session
    sess.headers.update(Opening="Fixture", **{sess.player.title() + "Elo": str(elo)})
    analysis_cache.store(sess)
    history.append_record(history.build_game_record(
        sess, metadata={"end_time": int(when.timestamp()), "rated": True, "time_class": played.speed},
        coach_summary="Fixture",
    ))


def test_noise_rms_skips_bad_signs_and_large_changes():
    games = _series([6, -8] * 5 + [-2, 3, 150, -150])
    games[-4]["player_result"] = "win"
    games[-3]["player_result"] = "loss"
    found = progress.noise_band(games, 17, -24)
    assert found["sigma"] == pytest.approx(math.sqrt(50))
    assert found["changes"] == 10
    assert found["band"] == round(2 * math.sqrt(50) * math.sqrt(17)) == 58
    assert found["verdict"] == "Inside normal swing"
    assert progress.noise_band(games[1:], 17, 20) == {"changes": 9, "sigma": None, "band": None, "verdict": None}


@pytest.mark.parametrize("change, verdict", [
    (32, "Inside normal swing"), (-32, "Inside normal swing"),
    (33, "Above normal swing"), (-33, "Below normal swing"),
])
def test_noise_last_hundred_includes_the_first_before_rating(change, verdict):
    assert progress.noise_band(_series([11] * 25 + [8] * 100), 4, change) == {
        "sigma": 8, "changes": 100, "band": 32, "verdict": verdict,
    }


def test_skip_threshold_is_strict_and_draws_can_move_either_way():
    games = _series([5] * 8 + [20, -20, 21])
    for record in games[-3:]:
        record["player_result"] = "draw"
    band = progress.noise_band(games, 1, None)
    assert band == {"sigma": 10, "changes": 10, "band": 20, "verdict": None}


def test_day_uses_the_previous_rated_game_of_the_same_class_and_training_boundary(monkeypatch):
    monkeypatch.setattr(config, "DAY_START_HOUR", 5)
    records = [
        _record(WHEN, 799, platform="lichess"),
        _record(WHEN + timedelta(hours=1), 1100, speed="blitz"),
        _record(WHEN + timedelta(hours=8, minutes=59), 807, platform="lichess"),
        _record(WHEN + timedelta(hours=9), 799, "loss", platform="lichess"),
        _record(WHEN + timedelta(hours=10), 798, "draw", platform="lichess"),
        _record(WHEN + timedelta(hours=11), 1600, rated=False),
        _record(WHEN + timedelta(hours=12), None),
    ]
    games = progress.rated_games(reversed(records), today=WHEN.date() + timedelta(days=1))
    assert progress.day_block(games) == {
        "time_class": "rapid", "date": "2026-12-10", "games": 2, "results": {"win": 0, "draw": 1, "loss": 1},
        "start": 807, "end": 798, "change": -9, "changes": 3, "sigma": None, "band": None, "verdict": None,
    }
    first = progress.day_block(progress.rated_games(records, "blitz"))
    assert first["end"] == 1100 and first["start"] is first["change"] is None


def test_class_uses_only_recent_games_then_latest_if_none_are_recent():
    records = [_record(WHEN - timedelta(days=i), 800, speed="bullet") for i in range(30, 45)]
    records.extend(_record(WHEN - timedelta(days=i), 850) for i in (1, 29))
    records.append(_record(WHEN, 930, speed="rapid", time_class="blitz"))
    assert [g["player_elo"] for g in progress.rated_games(records, today=WHEN.date())] == [850, 850]
    assert progress.rated_games(records, today=WHEN.date() + timedelta(days=45))[-1]["time_class"] == "blitz"
    assert len(progress.rated_games(records, "bullet")) == 15


def test_history_orders_rapid_games_by_end_time_after_a_backfill(client):
    history.append_record(_record(WHEN, 800, game_id="middle", pgn="1. e4 *"))
    history.append_record(_record(WHEN + timedelta(minutes=10), 808, game_id="latest", pgn="1. d4 *"))
    history.append_record(_record(WHEN - timedelta(minutes=10), 792, game_id="backfill", pgn="1. c4 *",
                                  analyzed_at=(WHEN + timedelta(hours=1)).isoformat()))

    games = client.get("/api/history").json()["games"]
    assert [g["game_id"] for g in games] == ["latest", "middle", "backfill"]


def test_history_uses_the_game_date_without_an_end_time_and_preserves_ties(client):
    history.append_record(_record(WHEN, 800, game_id="rook"))
    history.append_record(_record(WHEN - timedelta(days=3), 784, game_id="oldest"))
    history.append_record(_record(WHEN, 800, game_id="bishop"))
    history.append_record(_record(WHEN - timedelta(days=1), 792, game_id="dated", end_time=None,
                                  analyzed_at=(WHEN + timedelta(days=1)).isoformat()))

    games = client.get("/api/history").json()["games"]
    assert [g["game_id"] for g in games] == ["rook", "bishop", "dated", "oldest"]


def test_lichess_uses_rated_pgn_and_only_the_latest_review_of_a_game(client):
    pgn = '[Event "Rated blitz game"]\n[TimeControl "300"]\n'
    first = _record(WHEN, 901, speed="blitz", rated=None, platform="lichess", pgn=pgn, end_time=None)
    history.append_record(first)
    history.append_record(dict(first, player_elo=1200, reviewed_side="black", analyzed_at="2026-12-09T17:00:00"))
    history.append_record(_record(WHEN + timedelta(days=1), 908, speed="blitz", rated=None, platform="lichess",
                                  pgn=pgn, review_elo=1800, opponent_elo=1000))
    history.append_record(_record(WHEN + timedelta(days=2), 1300, speed="blitz", rated=None, platform="lichess",
                                  pgn=pgn.replace("Rated", "Casual")))
    history.append_record(_record(WHEN + timedelta(days=3), 999, speed="blitz", rated=False, platform="lichess", pgn=pgn))
    day = client.get("/api/history").json()["day"]
    assert (day["start"], day["end"], day["change"], day["changes"]) == (901, 908, 7, 1)


def test_insights_summary_does_not_build_progress(client, monkeypatch):
    _store(italian_game(), WHEN, 799)
    monkeypatch.setattr(progress, "game_progress", lambda games: pytest.fail("Summary built Progress"))
    summary = client.get("/api/insights?time_class=rapid").json()
    assert summary["games"] == 1
    assert "progress" not in summary


def test_progress_route_rejects_unknown_classes_and_reports_errors(client, monkeypatch):
    def broken(time_class):
        assert time_class == "blitz"
        raise ValueError("Unreadable review")

    monkeypatch.setattr(routes_insights, "_progress", broken)
    refused = client.get("/api/insights/progress?time_class=unknown")
    assert refused.status_code == 400 and "time_class" in refused.json()["error"]
    assert client.get("/api/insights/progress?time_class=blitz").json() == {"error": "Unreadable review"}


def test_day_payload_needs_only_own_history_and_matches_insights(client, monkeypatch):
    monkeypatch.setattr(config, "USERNAME", "test-rook")
    for i, record in enumerate(_series([8] * 8 + [-8, -8])):
        if i < 9:
            record["end_time"] -= 86400
        history.append_record(record)
    history.append_record(_record(WHEN + timedelta(minutes=20), 1470, player_id="other"))
    history.append_record(_record(WHEN + timedelta(minutes=30), 1200, speed="bullet"))
    with monkeypatch.context() as patch:
        for module, name in [(dataset, "load_games"), (dataset, "history_key"), (dataset, "move_rows"),
                             (analysis_cache, "read"), (puzzle_rating, "load_state")]:
            patch.setattr(module, name, lambda *a, **k: pytest.fail("Today must use history alone"))
        recent = client.get("/api/history?time_class=rapid").json()
        assert len(recent["games"]) == 13
        assert recent["day"] == {
            "date": "2026-12-09", "time_class": "rapid", "games": 2,
            "results": {"win": 0, "draw": 0, "loss": 2},
            "start": 1064, "end": 1048, "change": -16, "sigma": 8, "changes": 10,
            "band": 23, "verdict": "Inside normal swing",
        }
    found = client.get("/api/insights/progress?time_class=rapid").json()
    assert found["day"] == {**recent["day"], "habits": []}
    week, = found["weeks"]
    assert (week["rating"], week["games"], week["errors"]["ci"]) == (1048, 0, None)


def test_progress_never_works_out_the_old_tags(client, monkeypatch):
    monkeypatch.setattr(dataset, "old_tags", lambda review, base: pytest.fail("Progress shows no old tags"))
    _store(italian_game(), WHEN, 807)
    week, = client.get("/api/insights/progress").json()["weeks"]
    assert week["games"] == 1 and week["errors"]["count"]


def test_weeks_keep_last_twelve_played_weeks_and_end_ratings():
    records = [_record(WHEN - timedelta(weeks=i * 2), 900 - i) for i in range(14)]
    records.append(_record(WHEN + timedelta(minutes=10), 908))
    weeks = progress.game_progress(progress.rated_games(records))["weeks"]
    assert [w["rating"] for w in weeks] == [*range(889, 900), 908]
    assert weeks[-1]["week"] == dataset.iso_week(WHEN)


def test_monday_before_cutoff_closes_the_previous_training_week(client):
    _store(italian_game(), datetime(2026, 12, 13, 23, 30), 799)
    _store(scholar_game(), datetime(2026, 12, 14, 1, 30), 807)
    _store(missed_knight(), datetime(2026, 12, 14, 3), 815)
    report = client.get("/api/insights/progress").json()
    sunday, monday = report["weeks"]
    assert (sunday["week"], sunday["games"], sunday["moves"], sunday["rating"]) == ("2026-W50", 2, 12, 807)
    assert (monday["week"], monday["games"], monday["moves"], monday["rating"]) == ("2026-W51", 1, 4, 815)
    assert (report["day"]["date"], report["day"]["games"], report["day"]["start"]) == ("2026-12-14", 1, 807)


def test_empty_review_keeps_the_rating_without_move_statistics(client, monkeypatch):
    review = synthetic_game(7, "black", ["e4"])
    assert not review.session.all_moves
    history.append_record(_record(WHEN, 804, game_id=review.game_id, reviewed_side="black"))
    monkeypatch.setattr(dataset, "load_games", lambda records: ([review], {}))
    report = client.get("/api/insights/progress").json()
    assert report["day"]["games"] == 1 and report["day"]["end"] == 804
    week, = report["weeks"]
    assert (week["week"], week["rating"], week["moves"]) == ("2026-W50", 804, 0)
    for metric in ("errors", "hung_mate", "adherence"):
        assert week[metric] == {"n": 0, "count": 0, "rate": None, "ci": None}


def test_weekly_rates_and_habits_resample_whole_games(client, tmp_path):
    _store(italian_game(), WHEN, 799)
    _store(scholar_game(), WHEN + timedelta(minutes=30), 807)
    original = client.get("/api/insights/progress").json()
    assert original["day"]["habits"] == []
    assert original["weeks"][0]["adherence"] == {"count": 0, "n": 0, "rate": None, "ci": None}
    _write(tmp_path / "principles.json", {"principles": [
        _entry(id="manual", status="manual", detector="clock_checkpoints"),
        _entry(id="unchecked", detector="mate_threat"),
        _entry(id="safe", detector="safe_move_no_trade_confirmed"),
    ]})
    found = client.get("/api/insights/progress").json()
    assert found["day"]["habits"] == [{"label": "Moves without a hung piece", "kept": 11, "n": 12, "rate": 91.7}]
    assert found["weeks"] == [{
        "week": "2026-W50", "rating": 807, "games": 2, "moves": 12,
        "errors": {"count": 3, "rate": 25, "n": 12, "ci": [22.2, 33.3]},
        "hung_mate": {"count": 2, "rate": 16.7, "n": 12, "ci": [11.1, 33.3]},
        "drills": {"right": 0, "answered": 0},
        "adherence": {"count": 11, "rate": 91.7, "n": 12, "ci": [88.9, 100]},
    }]


def test_only_mapped_auto_habits_count_clock_and_existing_move_verdicts(client, tmp_path):
    clock = synthetic_game(5, "white", SHUFFLE * 4, time_control="900+10")
    for i, left in [(10, 840), (20, 700), (30, 250)]:
        clock.session.all_moves[i - 1].clock_after = left
    _store(clock, WHEN, 801)
    _store(missed_knight(), WHEN + timedelta(minutes=25), 809)
    _store(game(3, LOOSE_KNIGHT_TAKEN), WHEN + timedelta(minutes=50), 817)
    path = tmp_path / "principles.json"
    entries = [_entry(id="unchecked", detector="threat_piece"), _entry(id="manual", status="manual")]
    _write(path, {"principles": entries})
    assert client.get("/api/insights/progress").json()["day"]["habits"] == []
    detectors = ["forcing_with_mate", "free_piece_no_recapture", "clock_checkpoints", "safe_move"]
    _write(path, {"principles": entries + [_entry(id=d, detector=d) for d in detectors]})
    found = client.get("/api/insights/progress").json()
    safe, clock, forcing, free = found["day"]["habits"]
    assert safe["label"] == "Moves without a hung piece" and safe["n"] == 63
    assert clock == {"label": "Clock checkpoints on plan", "kept": 1, "n": 3, "rate": 33.3}
    assert (forcing["kept"], forcing["n"]) == (1, 2)
    assert (free["kept"], free["n"]) == (1, 2)
    adherence = found["weeks"][0]["adherence"]
    assert (adherence["count"], adherence["n"], adherence["rate"]) == (66, 70, 94.3)
    assert adherence["ci"][0] < 94.3 < adherence["ci"][1]


def test_a_habit_counts_once_from_its_first_study_day(client, tmp_path):
    _store(italian_game(), WHEN - timedelta(days=1), 800)
    _store(scholar_game(), WHEN, 808)
    _write(tmp_path / "principles.json", {"principles": [
        _entry(id="newer", studied_on="2026-12-10", detector="safe_move_no_trade"),
        _entry(id="original", studied_on="2026-12-09"),
        _entry(id="same", studied_on="2026-12-09", detector="safe_move_no_trade_confirmed"),
    ]})
    progress_data = client.get("/api/insights/progress").json()
    habit, = progress_data["day"]["habits"]
    assert habit["kept"] == habit["n"] == 3
    assert progress_data["weeks"][0]["adherence"] == {"count": 3, "n": 3, "rate": 100, "ci": [100, 100]}


def test_attempts_share_the_training_day_and_refresh_without_new_games(client, monkeypatch):
    _store(italian_game(), WHEN, 799)
    _store(scholar_game(), WHEN + timedelta(weeks=1), 807)
    state = puzzle_rating.load_state()
    monday = datetime(2026, 12, 14, 3)
    # Threats is a drill the board no longer has. Its stored answers still count in their week.
    for mode, minute, ok in [("threats", -3, True), ("scan", -2, False), ("safety", -1, True), ("scan", 0, True)]:
        puzzle_scan._file(state, mode, "card", {"at": (monday + timedelta(minutes=minute)).isoformat(), "ok": ok})
    puzzle_rating.save_state(state)
    weeks = client.get("/api/insights/progress").json()["weeks"]
    assert [w["drills"] for w in weeks] == [{"right": 2, "answered": 3}, {"right": 1, "answered": 1}]
    monkeypatch.setattr(dataset, "load_games", lambda *a: pytest.fail("Drills must reuse the weekly game statistics"))
    puzzle_scan._file(state, "scan", "card", {"at": monday.isoformat(), "ok": False})
    puzzle_rating.save_state(state)
    assert client.get("/api/insights/progress").json()["weeks"][-1]["drills"] == {"right": 1, "answered": 2}


def test_unrated_history_leaves_insights_available(client, monkeypatch):
    monkeypatch.setattr(dataset, "load_games", lambda *a: pytest.fail("No rated games"))
    history.append_record(_record(WHEN, 799, rated=False))
    history.append_record(_record(WHEN + timedelta(hours=1), 800, rated=None))
    assert client.get("/api/history").json()["day"] is None
    summary = client.get("/api/insights").json()
    assert summary["games"] == 2
    assert client.get("/api/insights/progress").json() == {"day": None, "weeks": []}


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_progress_rendering():
    subprocess.run(["node", Path(__file__).parent / "js/progress.mjs"], check=True, timeout=30)
