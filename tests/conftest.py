"""Shared test fixtures.

The puzzle trainer fires a fire-and-forget background thread (`puzzle_shards.ensure_all_bands`,
reached from `puzzles.select_puzzle`) that downloads the full shard set from GitHub. In the suite
that thread would hit the real network and, worse, *leak past the test that spawned it* — a lingering
worker mutates shared module state and races the mocked download in `test_puzzle_shards` on the same
temp path, so a puzzle test that drives `next_puzzle` can flake an unrelated shard test (seen as an
intermittent CI-only failure). Disabling downloads by default makes every test that doesn't opt in
network-free and thread-free; `select_puzzle` still serves from the vendored baseline + cached bands,
and `ensure_band` early-returns when the flag is off, so any already-running worker goes quiet too.
`test_puzzle_shards` re-enables downloads in its own module fixture to exercise the real path."""
from __future__ import annotations

import ipaddress
import os
import struct
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone

import chess.engine
import pytest

# A thread that outlives its test finds the data folder from before the test. So that is a folder of this run from the start,
# and never the user's own one.
_RUN_DATA = tempfile.TemporaryDirectory(prefix="chess-tests-", ignore_cleanup_errors=True)
os.environ["CHESS_DATA_DIR"] = _RUN_DATA.name

from server import config
from server.core import puzzle_flow, puzzle_rating


@pytest.fixture
def streak_clock(monkeypatch):
    def set_time(at):
        now = datetime.fromisoformat(at).replace(tzinfo=timezone(timedelta(hours=9)))
        monkeypatch.setattr(puzzle_rating, "_now", lambda: now)
        return now

    return set_time


@pytest.fixture(autouse=True)
def _temporary_data_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))


@pytest.fixture(autouse=True)
def _no_thread_outlives_its_test(monkeypatch):
    # It would go on without the data folder and the fakes of its test. With `monkeypatch` as an argument they are still there
    # while the test waits for its threads. Only the idle workers of the board's own pool stay (`routes_board`).
    before = threading.enumerate()
    yield
    own = [
        thread for thread in threading.enumerate()
        if thread not in before and not thread.name.startswith("ThreadPoolExecutor-")
    ]
    end = time.monotonic() + 20
    for thread in own:
        thread.join(max(0, end - time.monotonic()))
    left = [thread.name for thread in own if thread.is_alive()]
    assert left == [], f"threads outlived the test: {left}"


@pytest.fixture(autouse=True)
def _no_background_puzzle_download(monkeypatch):
    monkeypatch.setattr(config, "PUZZLE_DOWNLOAD", False)


@pytest.fixture(autouse=True)
def _no_tablebase(monkeypatch):
    monkeypatch.setattr(config, "TABLEBASE_ENABLED", False)


@pytest.fixture(autouse=True)
def _no_search_ahead(monkeypatch):
    # A served card starts searches in threads of their own. They would reach the faked engine of a test in the middle of
    # its other calls. `test_deck_ahead` puts them back.
    monkeypatch.setattr(puzzle_flow, "search_ahead", lambda prog, places, *, free: None)


@pytest.fixture(autouse=True)
def _no_network_commands(monkeypatch):
    # lan_ip() reads this computer's routes and interfaces with route/ifconfig/ip. The suite never
    # runs them: every test starts as if the commands were missing, which is the UDP-probe fallback
    # the suite always had, and with nothing cached. Tests that need a network fake the output.
    # Anything that gets past that fake and starts one of the real commands is refused instead, and
    # fails the test that tried: a slow or hanging command on a CI runner can't stall the suite.
    attempts: list = []
    run = subprocess.run

    def missing(*argv):
        raise FileNotFoundError(f"a test tried to run {argv[0]}")

    def refuse_neighbour_table():
        attempts.append(("_neighbour_table",))
        raise OSError("a test tried to read the neighbour table")

    def refuse_network_commands(args, *rest, **kwargs):
        if isinstance(args, (list, tuple)) and args and os.path.basename(args[0]) in ("route", "ifconfig", "ip", "arp"):
            attempts.append(tuple(args))
            raise FileNotFoundError(f"a test tried to run {args[0]}")
        return run(args, *rest, **kwargs)

    monkeypatch.setattr(config, "_command_output", missing)
    monkeypatch.setattr(config, "_neighbour_table", refuse_neighbour_table)
    monkeypatch.setattr(config, "_NETWORK_CACHE", None)
    monkeypatch.setattr(subprocess, "run", refuse_network_commands)
    yield attempts
    assert attempts == [], f"a network command was run: {attempts}"


@pytest.fixture
def neighbour_entry():
    def entry(ip, address, name=b"en0"):
        mac = bytes.fromhex(address.replace(":", ""))
        destination = struct.pack("BB2x4s8x", 16, 2, ipaddress.IPv4Address(ip).packed)
        link = struct.pack("BBHBBBB", 8 + len(name) + len(mac), 18, 1, 6, len(name), len(mac), 0) + name + mac
        link += bytes(-len(link) % 4)
        header = struct.pack("HBBHii76x", 92 + len(destination) + len(link), 5, 4, 1, 0x400, 3)
        return header + destination + link

    return entry


@pytest.fixture(autouse=True)
def _no_engine(monkeypatch):
    # The suite runs without Stockfish: every engine call is faked. A machine with Stockfish on PATH
    # (the auto-detected default) would otherwise start a real engine for any unfaked call, so a
    # launch attempt is refused like a missing binary and fails the test that made it.
    attempts: list = []

    def refuse(command, *args, **kwargs):
        attempts.append(command)
        raise FileNotFoundError(f"a test tried to start the engine: {command}")

    monkeypatch.setattr(chess.engine.SimpleEngine, "popen_uci", refuse)
    yield
    assert attempts == [], f"the engine was started: {attempts}"
