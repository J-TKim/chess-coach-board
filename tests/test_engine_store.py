"""The engine cache on disk (<DATA_DIR>/engine-cache.jsonl), a second tier inside engine.analyse: explicit
work such as `build --engine` writes it (persist=True), every search reads it, and a stored result is
keyed by FEN, depth, multi-PV, the engine's id name and the Threads and Hash options the pool set. The
board's own searches stay in memory. The engine here is a fake object: no process is ever started."""
from __future__ import annotations

import json
import os

import chess
import chess.engine
import pytest

from server import config
from fastapi.testclient import TestClient

from server import claude_bridge
from server.core import engine, lines
from server.core.session import ReviewSession
from server.web import app as app_module

FEN = "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3"


class FakeStockfish:
    def __init__(self, name: str):
        self.id = {"name": name}
        self.options: dict = {}
        self.searches: list[tuple] = []

    def configure(self, options: dict) -> None:
        self.options = dict(options)

    def analyse(self, board, limit, multipv=1):
        self.searches.append((board.fen(), limit.depth, multipv))
        moves = sorted(board.legal_moves, key=lambda move: move.uci())[:multipv]
        return [
            {"score": chess.engine.PovScore(chess.engine.Cp(10 * (i + 1)), board.turn), "pv": [move]}
            for i, move in enumerate(moves)
        ]

    def quit(self) -> None:
        pass


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "ENGINE_POOL_SIZE", 1)
    monkeypatch.setattr(config, "ENGINE_THREADS", 1)
    monkeypatch.setattr(config, "ENGINE_HASH_MB", 16)


@pytest.fixture
def fake(monkeypatch):
    # A fresh pool stands for a fresh process; each pool spawns the fake named in `engines["name"]`.
    engines = {"name": "Fake 1", "spawned": []}

    def popen_uci(path):
        stockfish = FakeStockfish(engines["name"])
        engines["spawned"].append(stockfish)
        return stockfish

    monkeypatch.setattr(chess.engine.SimpleEngine, "popen_uci", popen_uci)
    return engines


def _searches(engines) -> int:
    return sum(len(stockfish.searches) for stockfish in engines["spawned"])


def _stored_lines() -> list[dict]:
    with open(engine.store_path(), encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


def test_explicit_work_is_stored_and_a_new_process_reads_it_back(fake):
    first = engine._EnginePool().analyse(FEN, depth=9, multipv=2, persist=True)
    assert _searches(fake) == 1
    (stored,) = _stored_lines()
    assert {key: stored[key] for key in ("engine", "threads", "hash_mb", "depth", "multipv", "fen")} == {
        "engine": "Fake 1", "threads": 1, "hash_mb": 16, "depth": 9, "multipv": 2, "fen": FEN
    }
    assert stored["lines"] == [{"cp": ln.cp, "mate": ln.mate, "pv_uci": ln.pv_uci} for ln in first.lines]
    again = engine._EnginePool().analyse(FEN, depth=9, multipv=2)
    assert _searches(fake) == 1
    assert again.lines == first.lines
    assert fake["spawned"][-1].options == {"Threads": 1, "Hash": 16}


def test_the_boards_own_searches_stay_in_memory(fake):
    engine._EnginePool().analyse(FEN, depth=9, multipv=1)
    assert not os.path.exists(engine.store_path())
    engine._EnginePool().analyse(FEN, depth=9, multipv=1)
    assert _searches(fake) == 2


@pytest.mark.parametrize(
    "change",
    [
        lambda engines: engines.update(name="Fake 2"),
        lambda engines: setattr(config, "ENGINE_THREADS", 2),
        lambda engines: setattr(config, "ENGINE_HASH_MB", 32),
    ],
    ids=["engine name", "threads", "hash"],
)
def test_a_result_is_reused_only_for_the_same_engine_threads_and_hash(fake, change):
    engine._EnginePool().analyse(FEN, depth=9, multipv=2, persist=True)
    change(fake)
    engine._EnginePool().analyse(FEN, depth=9, multipv=2, persist=True)
    assert _searches(fake) == 2
    assert len(_stored_lines()) == 2


def test_depth_and_multipv_are_part_of_the_key(fake):
    pool = engine._EnginePool()
    pool.analyse(FEN, depth=9, multipv=2, persist=True)
    pool.analyse(FEN, depth=10, multipv=2, persist=True)
    pool.analyse(FEN, depth=9, multipv=1, persist=True)
    assert _searches(fake) == 3
    assert engine._EnginePool().stored_count() == 3


def test_the_first_result_is_kept_and_written_once(fake):
    pool = engine._EnginePool()
    pool.analyse(FEN, depth=9, multipv=2)
    pool.analyse(FEN, depth=9, multipv=2, persist=True)
    pool.analyse(FEN, depth=9, multipv=2, persist=True)
    assert _searches(fake) == 1
    assert len(_stored_lines()) == 1


def _entry(depth: int, lines) -> str:
    return json.dumps({"engine": "Fake 1", "threads": 1, "hash_mb": 16, "depth": depth, "multipv": 1, "fen": FEN,
                       "lines": lines})


def test_unreadable_or_malformed_entries_are_skipped_and_searched_again(fake):
    engine._EnginePool().analyse(FEN, depth=9, multipv=1, persist=True)
    with open(engine.store_path(), "a", encoding="utf-8") as fh:
        fh.write("not json\n{\"fen\": \"no other fields\"}\n")
        fh.write(_entry(10, [{"cp": 1}]) + "\n" + _entry(11, []) + "\n")
        fh.write(_entry(12, [{"cp": None, "mate": None, "pv_uci": []}]) + "\n")
    pool = engine._EnginePool()
    assert pool.stored_count() == 1
    pool.analyse(FEN, depth=9, multipv=1)
    assert _searches(fake) == 1
    for depth in (10, 11, 12):
        assert pool.analyse(FEN, depth=depth, multipv=1).lines
    assert _searches(fake) == 4


def test_a_line_cut_off_by_a_crash_does_not_swallow_the_next_entry(fake):
    engine._EnginePool().analyse(FEN, depth=9, multipv=1, persist=True)
    with open(engine.store_path(), "a", encoding="utf-8") as fh:
        fh.write(_entry(10, [{"cp": 5, "mate": None, "pv_uci": []}])[:40])
    engine._EnginePool().analyse(FEN, depth=11, multipv=1, persist=True)
    fresh = engine._EnginePool()
    assert fresh.stored_count() == 2
    fresh.analyse(FEN, depth=11, multipv=1)
    assert _searches(fake) == 2


def test_results_another_process_stores_later_are_read_without_a_restart(fake):
    board, other = engine._EnginePool(), engine._EnginePool()
    assert board.stored_count() == 0
    other.analyse(FEN, depth=9, multipv=1, persist=True)
    board.analyse(FEN, depth=9, multipv=1)
    assert _searches(fake) == 1
    with open(engine.store_path(), "a", encoding="utf-8") as fh:
        half = _entry(10, [{"cp": 7, "mate": None, "pv_uci": ["e1e2"]}]) + "\n"
        fh.write(half[:30])
        fh.flush()
        assert board.stored_count() == 1
        fh.write(half[30:])
    assert board.stored_count() == 2
    assert board.analyse(FEN, depth=10, multipv=1).lines[0].pv_uci == ["e1e2"]
    assert _searches(fake) == 1


def test_the_store_follows_the_data_folder(fake, tmp_path, monkeypatch):
    pool = engine._EnginePool()
    pool.analyse(FEN, depth=9, multipv=1, persist=True)
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path / "other"))
    assert pool.stored_count() == 0
    assert engine.store_path() == os.path.join(str(tmp_path / "other"), engine.STORE_FILE)


# Line facts: the engine_line calls behind /api/evaluate's `facts` and the note check read and write
# this cache. A trade left hanging (Nxb5 axb5, Bxb5 available) makes the material settling search on.
TRADE = "6k1/8/p7/Pn6/8/N7/4B3/6K1 w - - 0 1"
REVIEW = ReviewSession(pgn="", player="white")


@pytest.fixture
def process(monkeypatch):
    # Each call stands for a fresh server process: a new pool, so only the file can answer.
    def restart():
        monkeypatch.setattr(engine, "_POOL", engine._EnginePool())

    restart()
    return restart


def _evaluate(fen: str, move: str) -> dict:
    return TestClient(app_module.create_app()).post("/api/evaluate", json={"fen": fen, "move": move}).json()


def test_a_second_line_facts_request_is_served_from_the_cache_without_the_engine(fake, process):
    first = _evaluate(TRADE, "a3b5")
    searched = _searches(fake)
    assert searched >= 3 and first["facts"]["material_delta"] is not None
    assert len(_stored_lines()) == searched
    assert _evaluate(TRADE, "a3b5") == first
    assert _searches(fake) == searched
    process()
    assert _evaluate(TRADE, "a3b5") == first
    assert _searches(fake) == searched


def test_the_note_check_facts_read_and_write_the_same_cache(fake, process):
    first = claude_bridge._engine_move_facts(REVIEW, TRADE, "a3b5", "Nxb5", with_best=True)
    searched = _searches(fake)
    assert searched >= 3
    process()
    assert claude_bridge._engine_move_facts(REVIEW, TRADE, "a3b5", "Nxb5", with_best=True) == first
    assert _searches(fake) == searched


def test_the_boards_best_move_reads_what_line_facts_stored_but_stores_nothing(fake, process):
    client = TestClient(app_module.create_app())
    client.post("/api/best-move", json={"fen": TRADE})
    assert not os.path.exists(engine.store_path())
    _evaluate(TRADE, "a3b5")
    searched = _searches(fake)
    process()
    client.post("/api/best-move", json={"fen": TRADE})
    assert _searches(fake) == searched


def test_settling_material_adds_only_the_leaf_searches_to_the_cache(fake, process):
    lines.engine_line(TRADE, move="a3b5", persist=True)
    unsettled = _searches(fake)
    assert len(_stored_lines()) == unsettled
    process()
    lines.engine_line(TRADE, move="a3b5", settle_material=True, persist=True)
    assert _searches(fake) > unsettled
    assert len(_stored_lines()) == _searches(fake)
    settled = _searches(fake)
    process()
    lines.engine_line(TRADE, move="a3b5", settle_material=True, persist=True)
    assert _searches(fake) == settled


def test_line_facts_are_searched_again_at_another_depth_or_after_an_engine_change(fake, process):
    lines.engine_line(TRADE, move="a3b5", depth=9, settle_material=True, persist=True)
    first = _searches(fake)
    process()
    lines.engine_line(TRADE, move="a3b5", depth=9, settle_material=True, persist=True)
    assert _searches(fake) == first
    lines.engine_line(TRADE, move="a3b5", depth=10, settle_material=True, persist=True)
    assert _searches(fake) == 2 * first
    fake["name"] = "Fake 2"
    process()
    lines.engine_line(TRADE, move="a3b5", depth=9, settle_material=True, persist=True)
    assert _searches(fake) == 3 * first


class CappedStockfish(FakeStockfish):
    # Reports the depth its last line reached: `reach` when a time cap is set, the full depth otherwise.
    reach = 12

    def analyse(self, board, limit, multipv=1):
        self.searches.append((board.fen(), limit.depth, limit.time))
        moves = sorted(board.legal_moves, key=lambda m: m.uci())[:multipv]
        depths = [limit.depth] * (multipv - 1) + [self.reach if limit.time is not None else limit.depth]
        return [{"score": chess.engine.PovScore(chess.engine.Cp(10), board.turn), "pv": [move], "depth": depth}
                for move, depth in zip(moves, depths)]


@pytest.fixture
def capped(monkeypatch):
    engines = {"spawned": []}

    def popen_uci(path):
        stockfish = CappedStockfish("Fake 1")
        engines["spawned"].append(stockfish)
        return stockfish

    monkeypatch.setattr(chess.engine.SimpleEngine, "popen_uci", popen_uci)
    return engines


@pytest.mark.parametrize("multipv", [1, 2])
def test_a_time_capped_search_that_stops_short_is_neither_kept_nor_stored(capped, multipv):
    pool = engine._EnginePool()
    short = pool.analyse(FEN, depth=16, multipv=multipv, persist=True, seconds=3.0)
    assert short.depth == 12 and capped["spawned"][0].searches == [(FEN, 16, 3.0)]
    assert not os.path.exists(engine.store_path())
    pool.analyse(FEN, depth=16, multipv=multipv, persist=True, seconds=3.0)
    assert len(capped["spawned"][0].searches) == 2


def test_a_time_capped_search_that_reaches_its_depth_is_kept_and_stored(capped):
    CappedStockfish.reach = 16
    try:
        pool = engine._EnginePool()
        full = pool.analyse(FEN, depth=16, persist=True, seconds=3.0)
        assert full.depth == 16 and [entry["depth"] for entry in _stored_lines()] == [16]
        assert pool.analyse(FEN, depth=16, seconds=3.0).lines == full.lines
        assert len(capped["spawned"][0].searches) == 1
    finally:
        CappedStockfish.reach = 12
