"""Tests for the on-disk analysed-game cache (engine-free, fast).

The cache lets the board reopen a previously-analysed game instantly instead of re-running the
~20-45s Stockfish sweep. We verify the key is derived from the move list (so a PGN can be matched
before analysis), that it round-trips a session, and that disabling/capping behave."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

from server import config
from server.core import analysis_cache, history
from server.core.session import MoveReview, ReviewSession

# "1. e4 e5 2. Nf3" — mainline UCIs the game_id keys on.
PGN = "1. e4 e5 2. Nf3 *"
UCIS = ["e2e4", "e7e5", "g1f3"]


@pytest.fixture
def cache_dir(tmp_path, monkeypatch):
    """Point the cache at a temp DATA_DIR and force it enabled."""
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "ANALYSIS_CACHE_ENABLED", True)
    monkeypatch.setattr(config, "ANALYSIS_CACHE_MAX", 1000)
    return tmp_path


def _session(side: str = "white") -> ReviewSession:
    return ReviewSession(
        pgn=PGN,
        player=side,
        headers={"White": "me", "Black": "opp"},
        sweep_depth=16,
        timeline=[{"move_uci": u} for u in UCIS] + [{}],  # trailing node has no outgoing move
    )


def test_history_and_cache_game_ids():
    sess = _session()
    reviewed = [MoveReview.model_construct(move_uci=uci) for uci in UCIS[::2]]
    for timeline, moves, expected in (
        (sess.timeline, reviewed, "c3f9fad232f36bef"),
        ([{}], reviewed, "9e0687c8f54e81d9"),
        ([], [], "da39a3ee5e6b4b0d"),
    ):
        sess.timeline, sess.all_moves = timeline, moves
        assert history._game_id(sess) == expected
        assert analysis_cache._game_id(analysis_cache._sess_ucis(sess)) == expected


def test_store_then_load_round_trip(cache_dir):
    analysis_cache.store(_session("white"))

    loaded = analysis_cache.load(PGN, "white")
    assert loaded is not None
    assert loaded.player == "white"
    assert loaded.pgn == PGN
    assert loaded.sweep_depth == 16
    # Navigation state is reset on a fresh open.
    assert loaded.current_index == 0
    assert loaded.explore_fen is None


def test_load_is_side_specific(cache_dir):
    analysis_cache.store(_session("white"))
    assert analysis_cache.load(PGN, "white") is not None
    assert analysis_cache.load(PGN, "black") is None  # different key, no entry


def test_load_auto_resolves_side(cache_dir, monkeypatch):
    # "me" plays White here; player="auto" should find the white entry via resolve_player.
    monkeypatch.setattr(config, "USERNAME", "me")
    monkeypatch.setattr(config, "USERNAME_ALIASES", [])
    analysis_cache.store(_session("white"))
    assert analysis_cache.load(PGN, "auto") is not None


def test_miss_for_unknown_game(cache_dir):
    assert analysis_cache.load("1. d4 d5 *", "white") is None


def test_disabled_stores_and_loads_nothing(cache_dir, monkeypatch):
    monkeypatch.setattr(config, "ANALYSIS_CACHE_ENABLED", False)
    analysis_cache.store(_session("white"))
    monkeypatch.setattr(config, "ANALYSIS_CACHE_ENABLED", True)
    assert analysis_cache.load(PGN, "white") is None  # nothing was written


def test_version_mismatch_is_a_miss(cache_dir, monkeypatch):
    analysis_cache.store(_session("white"))
    monkeypatch.setattr(analysis_cache, "CACHE_VERSION", analysis_cache.CACHE_VERSION + 1)
    assert analysis_cache.load(PGN, "white") is None


def test_prune_keeps_cap(cache_dir, monkeypatch):
    monkeypatch.setattr(config, "ANALYSIS_CACHE_MAX", 2)
    for i in range(5):
        sess = _session("white")
        # Distinct move lists -> distinct game_ids -> distinct files.
        sess.timeline = [{"move_uci": f"e2e{(i % 7) + 1}"}, {"move_uci": f"a7a{(i % 6) + 1}"}, {}]
        analysis_cache.store(sess)
    files = [n for n in os.listdir(analysis_cache._cache_dir()) if n.endswith(".json")]
    assert len(files) <= 2


@pytest.fixture
def default_max(tmp_path):
    """The limit without an own setting, as the app finds it when it starts."""
    env = {name: value for name, value in os.environ.items() if name != "CHESS_ANALYSIS_CACHE_MAX"}
    probe = "from server import config; print(config.ANALYSIS_CACHE_MAX)"
    found = subprocess.run(
        [sys.executable, "-c", probe], env={**env, "CHESS_DATA_DIR": str(tmp_path)}, capture_output=True, text=True, check=True,
    )
    return int(found.stdout)


def test_saved_reviews_have_no_limit_by_default(default_max):
    assert default_max == 0


def test_without_a_setting_no_saved_review_is_deleted(default_max, cache_dir, monkeypatch):
    monkeypatch.setattr(config, "ANALYSIS_CACHE_MAX", default_max)
    analysis_cache.store(_session("white"))
    # One more than the limit that there was once.
    for number in range(1001):
        with open(analysis_cache._path(str(number), "white"), "w", encoding="utf-8"):
            pass
    analysis_cache.store(_session("black"))
    assert len(os.listdir(analysis_cache._cache_dir())) == 1003
