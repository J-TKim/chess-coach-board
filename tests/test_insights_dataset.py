"""The insights dataset in the fork: games come from the board's own history records joined to its
analysis cache (no separate folder of review files), with play time taken from the PGN headers in local time;
what is worked out for one game and kept until its analysis changes; and the per-game sums the profile's
themes are computed from. Engine-free; names are made up."""
from __future__ import annotations

import copy
import dataclasses
import datetime
import os
import re
from collections import Counter, defaultdict
from pathlib import Path

import chess
import chess.pgn
import pytest

from server import config
from server.core import analysis_cache, game_analysis, history, puzzle_scan
from server.insights import dataset, openings
from server.web import routes_insights
from test_insights_openings import ITALIAN, synthetic_game
from test_tactic_cards import LOOSE_KNIGHT


def _fake_eval(board, *, depth):
    win = 80.0 if board.ply() % 4 == 1 else 50.0
    move = sorted(board.legal_moves, key=lambda m: m.uci())[0]
    return game_analysis._PosEval(win_stm=win, cp_stm=0.0, best_pv_uci=[move.uci()], is_terminal=False)


def _pgn(seed: int, headers: dict) -> str:
    board = chess.Board()
    for i in range(24):
        moves = sorted(board.legal_moves, key=lambda m: m.uci())
        board.push(moves[(seed * 5 + i * 11) % len(moves)])
    game = chess.pgn.Game.from_board(board)
    game.headers.update({"White": "alice", "Black": "bob", "TimeControl": "600", **headers})
    return str(game)


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "USERNAME", "")
    monkeypatch.setattr(config, "USERNAME_ALIASES", [])
    monkeypatch.setattr(config, "PLAYER_ELO", None)
    monkeypatch.setattr(config, "ANALYSIS_CACHE_ENABLED", True)
    monkeypatch.setattr(game_analysis, "_evaluate_position", _fake_eval)
    monkeypatch.setattr(dataset, "_DERIVED", {})


def _record(seed: int, cached: bool, headers: dict) -> dict:
    sess = game_analysis.analyze_game(_pgn(seed, headers), player="white")
    if cached:
        analysis_cache.store(sess)
    record = history.build_game_record(sess)
    history.append_record(record)
    return record


def test_games_are_history_records_joined_to_the_analysis_cache():
    end = {"EndDate": "2026.11.30", "EndTime": "23:30:00"}
    first = _record(0, cached=True, headers=end)
    second = _record(1, cached=True, headers={"UTCDate": "2026.11.29", "UTCTime": "08:00:00"})
    _record(2, cached=False, headers=end)
    games, skipped = dataset.load_games()
    assert skipped == {"not_cached": 1}
    by_id = {game.game_id: game for game in games}
    assert set(by_id) == {first["game_id"], second["game_id"]}
    # Play time comes from the PGN headers (the end time when there is one), in local time.
    utc = datetime.timezone.utc
    assert by_id[first["game_id"]].played == datetime.datetime(2026, 11, 30, 23, 30, tzinfo=utc).astimezone()
    assert by_id[second["game_id"]].played == datetime.datetime(2026, 11, 29, 8, 0, tzinfo=utc).astimezone()
    assert by_id[first["game_id"]].speed == "rapid" and by_id[first["game_id"]].base == 600.0


def test_cache_repair_invalidates_pool_and_insights_with_unchanged_history(monkeypatch):
    record = _record(0, cached=True, headers={"EndDate": "2026.11.30", "EndTime": "23:30:00", "Event": "Round A"})
    game_id, side = record["game_id"], record["reviewed_side"]
    path = Path(analysis_cache._path(game_id, side))
    monkeypatch.setattr(puzzle_scan, "_POOL", {})
    monkeypatch.setattr(routes_insights, "_REPORTS", {})
    monkeypatch.setattr(routes_insights, "_build", lambda wanted, as_of: {})
    os.utime(path, (1_600_000_000, 1_600_000_000))
    stat = path.stat()
    initial_key = dataset.history_key()
    initial_pool = puzzle_scan.pool()
    initial_report = routes_insights._report("rapid", 0)
    session = analysis_cache.load(record["pgn"], side)
    assert session is not None and path.stat().st_mtime_ns != stat.st_mtime_ns
    assert dataset.history_key() == initial_key
    assert puzzle_scan.pool() is initial_pool
    assert routes_insights._report("rapid", 0) is initial_report

    session.headers["Event"] = "Round B"
    analysis_cache.update(game_id, side, session)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    replacement = path.stat()
    assert replacement.st_size == stat.st_size and replacement.st_ino != stat.st_ino
    repaired_key = dataset.history_key()
    assert repaired_key != initial_key
    assert history.my_records() == [record]
    repaired_pool = puzzle_scan.pool()
    assert repaired_pool is not initial_pool and puzzle_scan.pool() is repaired_pool
    assert routes_insights._report("rapid", 0) is not initial_report

    with path.open("ab") as cache:
        cache.write(b"\n")
    os.utime(path, ns=(replacement.st_atime_ns, replacement.st_mtime_ns))
    assert path.stat().st_ino == replacement.st_ino
    assert dataset.history_key() != repaired_key
    assert puzzle_scan.pool() is not repaired_pool
    path.unlink()
    assert dataset.history_key() == ((game_id, side, record["analyzed_at"], None),)


def test_kept_rows_never_outlive_the_analysis_they_come_from(monkeypatch):
    record = _record(0, cached=True, headers={"EndDate": "2026.11.30", "EndTime": "23:30:00"})
    path, read = Path(analysis_cache._path(record["game_id"], record["reviewed_side"])), analysis_cache.read

    def analysis(win):
        # Numbers of one length, so the size of the file never tells two analyses apart.
        return re.sub(r'"win_before": [0-9.]+', f'"win_before": {win}', path.read_text(encoding="utf-8"))

    def replace(win):
        path.with_suffix(".tmp").write_text(analysis(win), encoding="utf-8")
        path.with_suffix(".tmp").replace(path)

    def wins():
        return {row["win_before"] for row in dataset.build_rows(dataset.load_games()[0])}

    replace(51.0)
    assert wins() == {51.0}
    replace(52.0)
    assert wins() == {52.0}, "only the file is new"
    path.write_text(analysis(53.0), encoding="utf-8")
    history.append_record({**record, "analyzed_at": "2099-01-01T00:00:00Z"})
    assert wins() == {53.0}, "only analyzed_at is new"

    def replaced_after_reading(*key):
        found = read(*key)
        replace(54.0)
        return found

    monkeypatch.setattr(analysis_cache, "read", replaced_after_reading)
    assert wins() == {53.0}
    monkeypatch.setattr(analysis_cache, "read", read)
    assert wins() == {54.0}, "the file was replaced while it was read"
    session = read(record["game_id"], record["reviewed_side"])
    path.unlink()
    monkeypatch.setattr(analysis_cache, "read", lambda *key: session)
    assert wins() == {54.0}
    for review in session.all_moves:
        review.win_before = 55.0
    assert wins() == {55.0}, "without a file nothing says that the analysis is the same"


def test_a_game_reviewed_from_both_sides_counts_once_from_its_latest_review():
    # Without a configured username every record is "yours", so "Review other side" leaves two records
    # of one game. Their moves must not merge into one game; the latest review stands.
    end = {"EndDate": "2026.11.30", "EndTime": "23:30:00"}
    pgn = _pgn(0, end)
    for side, analyzed_at in (("white", "2026-11-30T23:40:00Z"), ("black", "2026-11-30T23:45:00Z")):
        sess = game_analysis.analyze_game(pgn, player=side)
        analysis_cache.store(sess)
        history.append_record({**history.build_game_record(sess), "analyzed_at": analyzed_at})
    games, skipped = dataset.load_games()
    assert [game.session.player for game in games] == ["black"]
    assert skipped == {"other_side": 1}
    assert {row["color"] for row in dataset.build_rows(games)} == {"black"}


def test_without_date_headers_the_analysis_time_stands_in():
    assert dataset.played_at({}, "2026-11-30T10:00:00Z") == datetime.datetime(
        2026, 11, 30, 10, 0, tzinfo=datetime.timezone.utc
    ).astimezone()
    assert dataset.played_at({}, None) is None


@pytest.mark.parametrize(("classification", "loss", "tag"), [
    ("inaccuracy", 11.9, "opening_inaccuracy"), ("mistake", 12.0, "missed_tactic"),
])
def test_a_capture_not_played_is_a_missed_tactic_from_the_mistake_threshold_on(classification, loss, tag):
    game = synthetic_game(1, "white", LOOSE_KNIGHT, drops={5: (classification, loss)})
    review = game.session.all_moves[2]
    review.best_line_uci = ["f3d4"]
    assert dataset.move_row(game, review)["tag"] == tag


def test_a_review_row_is_the_move_row_without_what_needs_the_position():
    # 3.c3 leaves the loose knight on d4 and throws the win away; the other three moves cost nothing.
    game = synthetic_game(1, "white", LOOSE_KNIGHT, drops={5: ("blunder", 40.0)})
    moves = game.session.all_moves
    moves[2].win_before, moves[2].win_after = 80.0, 40.0
    rows = [(dataset.review_row(game, review), dataset.move_row(game, review)) for review in moves]
    assert [(row["flagged"], row["thrown_win"]) for row, _ in rows] == [(False, False), (False, False), (True, True), (False, False)]
    for row, full in rows:
        assert full.keys() - row.keys() == {"phase", "tag", "sub", "old_tags", "reply_is_fork"}
        assert row == {key: full[key] for key in row}


def _stamped(number: int = 1) -> dataset.Game:
    game = synthetic_game(number, "white", LOOSE_KNIGHT, drops={5: ("blunder", 40.0)})
    for review in game.session.all_moves:
        review.clock_after, review.seconds_spent = 300.0, 5.0
    return dataclasses.replace(game, stamp=("made up", number))


def test_rows_without_old_tags_are_otherwise_the_same():
    game = _stamped()
    full = dataset.build_rows([game])
    assert [row["old_tags"] is None for row in full] == [True, True, False, True]
    assert dataset.build_rows([game], with_old_tags=False) == [{**row, "old_tags": None} for row in full]


@pytest.mark.parametrize("change", [
    # The same moment, but the next day in the other zone.
    {"played": _stamped().played.astimezone(datetime.timezone(datetime.timedelta(hours=14)))},
    {"opening_name": "Beta Gambit"}, {"opening_family": "other"}, {"base": 900.0}, {"increment": 10.0}, {"thresholds": [1.0, 2.0, 3.0]},
], ids=lambda change: next(iter(change)))
def test_what_a_row_takes_from_the_game_and_not_from_the_analysis_gives_other_rows(change):
    game = _stamped()
    changed = dataclasses.replace(game, **change)
    kept = dataset.move_rows(game)
    assert dataset.move_rows(changed) == dataset.move_rows(dataclasses.replace(changed, stamp=None)) != kept


def test_a_caller_never_changes_what_the_next_caller_gets():
    game = _stamped()
    rows = dataset.move_rows(game)
    record, = openings.game_records([game], rows)
    counts = dataset.derived(game, "counts", lambda: defaultdict(Counter))
    before = copy.deepcopy((rows, record))
    rows[0]["loss"] = record["mistakes"][0]["loss"] = 99.0
    rows[2]["old_tags"].append("made up")
    rows.reverse()
    rows.pop()
    record["sans"].clear()
    record["positions"].clear()
    assert not counts["read, never counted"]
    assert (dataset.move_rows(game), *openings.game_records([game], before[0])) == before
    assert dataset.derived(game, "counts", lambda: pytest.fail("kept")) == {}


def test_a_game_is_worked_out_again_without_a_stamp_or_after_it_was_the_oldest_at_the_limit(monkeypatch):
    worked, move_row = [], dataset.move_row
    monkeypatch.setattr(dataset, "move_row", lambda game, review, *rest: (
        worked.append(game.game_id) if review.ply == 1 else None) or move_row(game, review, *rest))
    monkeypatch.setattr(dataset, "_DERIVED_MAX", 2)
    games = [_stamped(number) for number in range(3)]
    for number in (0, 1, 0, 2, 1, 0):
        dataset.move_rows(games[number])
    assert worked == ["g0", "g1", "g2", "g0"] and len(dataset._DERIVED) == 2
    unstamped = dataclasses.replace(games[1], stamp=None)
    assert dataset.move_rows(unstamped) == dataset.move_rows(unstamped) and worked[4:] == ["g1", "g1"]
    for _ in range(2):  # a game without a result has no opening record, and that is an answer too
        assert dataset.derived(games[0], "opening", lambda: worked.append("no record")) is None
    assert worked[6:] == ["no record"]


@pytest.mark.parametrize(("loss", "ply"), [(12.0, 6), (17.0, 4)])
def test_deciding_row_is_the_first_biggest_loss(loss, ply):
    game = synthetic_game(1, "black", ITALIAN, outcome="loss", drops={4: ("mistake", loss), 6: ("mistake", 17.0)})
    assert dataset.deciding_row(game) == next(row for row in dataset.move_rows(game) if row["ply"] == ply)


@pytest.mark.parametrize("outcome", ["win", "draw"])
def test_deciding_row_requires_a_loss(outcome):
    game = synthetic_game(1, "white", ITALIAN, outcome=outcome, drops={5: ("blunder", 30.0)})
    assert dataset.deciding_row(game) is None


def test_deciding_row_without_player_moves():
    game = synthetic_game(1, "black", ["e4"], outcome="loss")
    assert dataset.deciding_row(game) is None


@pytest.mark.parametrize(
    ("sans", "outcome", "drops"),
    [
        pytest.param(ITALIAN, "loss", {4: ("mistake", 17.0), 6: ("mistake", 17.0), 8: ("inaccuracy", 8.0)}, id="tie"),
        # The rows round the loss to one decimal, so these two are a tie as well.
        pytest.param(ITALIAN, "loss", {4: ("mistake", 17.01), 6: ("mistake", 17.04)}, id="tie-when-rounded"),
        pytest.param(["e4", "e5"], "loss", {2: ("blunder", 30.0)}, id="one-move"),
        pytest.param(["e4"], "loss", {}, id="no-move"),
        pytest.param(ITALIAN, "win", {4: ("mistake", 17.0)}, id="won"),
    ],
)
def test_deciding_row_equals_the_costliest_of_all_rows_and_tags_one_move(sans, outcome, drops, monkeypatch):
    game = synthetic_game(1, "black", sans, outcome=outcome, drops=drops)
    rows = dataset.move_rows(game) if outcome == "loss" else []
    calls = []
    real = dataset.tag_move
    monkeypatch.setattr(dataset, "tag_move", lambda flagged: calls.append(1) or real(flagged))
    assert dataset.deciding_row(game) == max(rows, key=lambda row: row["loss"], default=None)
    assert len(calls) == (1 if rows else 0)


def test_record_sums_hold_per_game_tag_clock_and_phase_costs():
    records = [
        {
            "game_id": "g2", "phase_loss_all": {"opening": 4.0, "middlegame": 30.0, "endgame": 0.0},
            "phase_moves": {"opening": 10, "middlegame": 6, "endgame": 0},
            "mistakes": [
                {"loss": 25.0, "tag": "hung_piece", "sub": None, "motifs": ["time_trouble"]},
                {"loss": 5.0, "tag": "positional", "sub": None, "motifs": []},
            ],
        },
        {
            "game_id": "g1", "phase_loss_all": {"opening": 2.0, "middlegame": 0.0, "endgame": 12.0},
            "phase_moves": {"opening": 12, "middlegame": 0, "endgame": 8},
            "mistakes": [{"loss": 12.0, "tag": "missed_tactic", "sub": "fork", "motifs": []}],
        },
    ]
    game_loss, loss, moves, subs = dataset.record_sums(records)
    assert game_loss == [14.0, 34.0]  # games are ordered by id, as in the importance table
    assert dict(loss["tag"]["hung_piece"]) == {1: 25.0}
    assert dict(loss["tag"][dataset.NO_TACTIC]) == {1: 5.0}
    assert dict(loss["clock"][dataset.TIME_TROUBLE]) == {1: 25.0}
    assert dict(moves["phase"]["opening"]) == {0: 12, 1: 10}
    assert "endgame" not in loss["phase"] or 1 not in loss["phase"]["endgame"]  # no endgame moves in g2
    assert subs == {"missed_tactic": {"fork": 12.0}}
