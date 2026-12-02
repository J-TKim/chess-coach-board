"""`python -m server.insights build`: the importance table (every cost factor with share, n and a 95%
bootstrap interval), the planner block, the tag counts, the opening block and the session, hour and
opponent factors, written as insights.json, insights.md and moves.json to insights/ in the data
folder, or to insights/<filter>/ for a filtered run. `--engine` adds the time test in critical positions
and fills the shared engine cache. Games are analysed with a fake evaluator and the engine is a fake
object; every name and game id is made up."""
from __future__ import annotations

import datetime
import json
import os

import chess
import chess.engine
import chess.pgn
import pytest

import server.insights.__main__ as cli
from server import config
from server.core import analysis_cache, engine, game_analysis, history
from server.insights import critical, filters, sessions, stats

AS_OF = "2026-11-10"


def _fake_eval(board, *, depth):
    # Legal engine lines (captures first); every 4th ply hands the opponent a big edge.
    line, replay = [], board.copy()
    for _ in range(4):
        moves = sorted(replay.legal_moves, key=lambda m: (not replay.is_capture(m), m.uci()))
        if not moves:
            break
        line.append(moves[0].uci())
        replay.push(moves[0])
    win = 80.0 if board.ply() % 4 == 1 else 50.0
    return game_analysis._PosEval(win_stm=win, cp_stm=0.0, best_pv_uci=line, is_terminal=False)


def _pgn(seed: int, time_control: str) -> str:
    board = chess.Board()
    for i in range(40):
        moves = sorted(board.legal_moves, key=lambda m: m.uci())
        if not moves:
            break
        board.push(moves[(seed * 7 + i * 13) % len(moves)])
    game = chess.pgn.Game.from_board(board)
    start = datetime.datetime(2026, 11, 1 + seed, 11, 0).astimezone().astimezone(datetime.timezone.utc)
    end = start + datetime.timedelta(minutes=12)
    game.headers.update({
        "White": "alice", "Black": "bob", "WhiteElo": str(1000 + 20 * seed), "BlackElo": "1040",
        "TimeControl": time_control, "Result": ("1-0", "0-1", "1/2-1/2")[seed % 3],
        "UTCDate": start.strftime("%Y.%m.%d"), "UTCTime": start.strftime("%H:%M:%S"),
        "EndDate": end.strftime("%Y.%m.%d"), "EndTime": end.strftime("%H:%M:%S"),
    })
    return str(game)


@pytest.fixture(autouse=True)
def data(tmp_path, monkeypatch):
    # Six rapid games (seeds 0-5) and two blitz games (6, 7), one a day from 2026-11-01, both colours.
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(config, "USERNAME", "")
    monkeypatch.setattr(config, "USERNAME_ALIASES", [])
    monkeypatch.setattr(config, "PLAYER_ELO", None)
    monkeypatch.setattr(config, "ANALYSIS_CACHE_ENABLED", True)
    monkeypatch.setattr(config, "HISTORY_ENABLED", True)
    monkeypatch.setattr(game_analysis, "_evaluate_position", _fake_eval)
    for seed in range(8):
        sess = game_analysis.analyze_game(_pgn(seed, "600" if seed < 6 else "180"), player=("white", "black")[seed % 2])
        analysis_cache.store(sess)
        history.append_record(history.build_game_record(sess))
    return config.DATA_DIR


def _build(*flags: str) -> int:
    return cli.main(["build", "--data-dir", config.DATA_DIR, "--as-of", AS_OF, *flags])


def _report(folder: str = "") -> tuple[dict, str, list]:
    root = os.path.join(config.DATA_DIR, "insights", folder)
    with open(os.path.join(root, "insights.json"), encoding="utf-8") as fh:
        result = json.load(fh)
    with open(os.path.join(root, "insights.md"), encoding="utf-8") as fh:
        text = fh.read()
    with open(os.path.join(root, "moves.json"), encoding="utf-8") as fh:
        rows = json.load(fh)
    return result, text, rows


def test_build_writes_the_report_its_markdown_and_the_move_rows(capsys):
    assert _build() == 0
    result, text, rows = _report()
    assert list(result) == ["meta", "planner_inputs", "tags", "windows", "time_test", "openings", "game_factors"]
    meta = result["meta"]
    assert (meta["games"], meta["cached_games"], meta["moves"], meta["filter"]) == (6, 8, len(rows), filters.conditions({}))
    assert (meta["as_of"], meta["date_range"], meta["colors"]) == (AS_OF, ["2026-11-01", "2026-11-06"], {"white": 3, "black": 3})
    assert meta["engine"] is None and result["time_test"] is None
    assert meta["constants"]["min_games"] == stats.MIN_GAMES
    assert list(result["windows"]) == ["all", "last_14_days", "weeks"]
    assert result["windows"]["all"]["games"] == 6
    assert list(result["planner_inputs"]) == ["rankable_rule", "share_of", "last_14_days", "all"]
    assert list(result["openings"]["windows"]) == ["last_20", "last_50", "all"]
    assert list(result["game_factors"]["factors"]) == list(sessions.FACTORS)
    assert {row["game_id"] for row in rows} == {r["game_id"] for r in history.load_records() if r["speed"] == "rapid"}
    for heading in ("# Rapid importance table (as of 2026-11-10)", "## Top costs, last 14 days", "## Top costs, all data",
                    "## Time use in critical positions", "## Openings (last 20 / last 50 / all)",
                    "## Session, hour and opponent factors", "## Caveats"):
        assert heading in text, heading
    assert "Engine step skipped (add --engine to run it)." in text
    assert "6 rapid games (2026-11-01 … 2026-11-06, local time; 3 as White, 3 as Black)" in text
    assert capsys.readouterr().out.startswith(f"Wrote {os.path.join(config.DATA_DIR, 'insights')}: insights.json")


def test_the_report_reads_the_history_and_never_changes_it():
    path = history._history_path()
    with open(path, "rb") as fh:
        before = fh.read()
    assert _build() == 0
    with open(path, "rb") as fh:
        assert fh.read() == before


def test_build_needs_no_explicit_data_folder_because_it_writes_only_its_report():
    assert cli.main(["build", "--as-of", AS_OF]) == 0
    assert os.path.exists(os.path.join(config.DATA_DIR, "insights", "insights.json"))


def test_a_filtered_build_writes_the_folder_named_after_its_filter():
    assert _build("--time-class", "blitz") == 0
    assert _build("--color", "white", "--last-games", "2") == 0
    blitz, _, _ = _report("time-class-blitz")
    assert (blitz["meta"]["games"], blitz["meta"]["filter"]["time_class"]) == (2, "blitz")
    assert "# Blitz importance table (as of 2026-11-10)" in _report("time-class-blitz")[1]
    white, _, _ = _report("last-games-2_color-white")
    assert (white["meta"]["games"], white["meta"]["colors"]) == (2, {"white": 2, "black": 0})
    assert not os.path.exists(os.path.join(config.DATA_DIR, "insights", "insights.json"))


def test_the_opening_windows_are_chosen_on_the_command_line():
    assert _build("--opening-windows", "2,4") == 0
    assert list(_report()[0]["openings"]["windows"]) == ["last_2", "last_4", "all"]
    with pytest.raises(SystemExit):
        _build("--opening-windows", "0")


def test_a_filter_no_game_passes_writes_nothing(capsys):
    assert _build("--opening", "Nothing Like It") == 2
    assert "no game matches the filter" in capsys.readouterr().err
    assert not os.path.exists(os.path.join(config.DATA_DIR, "insights"))


class FakeStockfish:
    def __init__(self):
        self.id = {"name": "Fake Engine 1"}
        self.searches = 0

    def configure(self, options):
        pass

    def analyse(self, board, limit, multipv=1):
        self.searches += 1
        moves = sorted(board.legal_moves, key=lambda m: m.uci())[:multipv]
        if not moves:
            return [{"score": chess.engine.PovScore(chess.engine.Cp(0), board.turn), "pv": []}]
        return [
            {"score": chess.engine.PovScore(chess.engine.Cp(60 - 150 * i + 7 * len(moves)), board.turn), "pv": [move]}
            for i, move in enumerate(moves)
        ]

    def quit(self):
        pass


@pytest.fixture
def fake_stockfish(monkeypatch):
    # The pool runs as usual and spawns this fake instead of a process.
    spawned = []

    def popen_uci(path):
        spawned.append(FakeStockfish())
        return spawned[-1]

    monkeypatch.setattr(chess.engine.SimpleEngine, "popen_uci", popen_uci)
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", 2)
    engine.restart()
    yield spawned
    engine.restart()


def test_engine_adds_the_time_test_and_fills_the_shared_engine_cache(fake_stockfish):
    assert _build("--engine", "--depth", "6") == 0
    result, text, rows = _report()
    meta = result["meta"]["engine"]
    positions = len({row["fen_before"] for row in rows})
    searches = sum(stockfish.searches for stockfish in fake_stockfish)
    assert (meta["name"], meta["depth"], meta["multipv"], meta["engines"]) == ("Fake Engine 1", 6, 2, 2)
    assert (meta["positions"], meta["computed"], meta["cache_hits"]) == (positions, searches, 0)
    assert meta["cache_file"] == engine.store_path() and len(fake_stockfish) == 2
    with open(engine.store_path(), encoding="utf-8") as fh:
        assert len(fh.readlines()) == searches
    assert list(result["time_test"]) == list(critical.DEFINITIONS)
    assert all("only_move" in row and "threat" in row for row in rows)
    assert result["meta"]["constants"]["critical_depth"] == 6
    assert "Engine step skipped" not in text and "**Threat positions" in text
    engine.restart()
    assert _build("--engine", "--depth", "6") == 0
    again = _report()[0]
    assert (again["meta"]["engine"]["computed"], again["meta"]["engine"]["cache_hits"]) == (0, searches)
    assert sum(stockfish.searches for stockfish in fake_stockfish) == searches
    assert again["time_test"] == result["time_test"]
