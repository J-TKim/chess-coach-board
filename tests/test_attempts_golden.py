"""The `attempts` command's JSON for safety, deck and threats, pinned by `tests/golden/attempts_vectors.json`.
A reader of `attempts --mode deck` expects docs and records keyed by card id, so a change to the shape shows
up here first. The state, the history and the external file are synthetic: a deck copy whose
attempts merge into its canonical card, a legacy deck entry, an external card with and one without a setup move,
and quiz answers filed out of order. No engine, no network."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
from datetime import datetime
from pathlib import Path

import pytest

from server import config
from server.core import puzzle_mistakes as pm
from server.core import puzzle_threats
from server.insights import __main__ as insights_cli
from test_threats_cards import games

VECTORS = json.loads((Path(__file__).resolve().parent / "golden" / "attempts_vectors.json").read_text(encoding="utf-8"))


@pytest.fixture
def data_dir(tmp_path, monkeypatch, games):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path / "elsewhere"))
    monkeypatch.setattr(puzzle_threats.dataset, "load_games", lambda: (games, {}))
    monkeypatch.setattr(puzzle_threats, "_POOL", {})
    monkeypatch.setattr(pm, "_now", lambda: datetime(2026, 11, 28, 10, 0).astimezone())
    monkeypatch.setattr(pm.history, "load_records", lambda **k: [dict(record) for record in VECTORS["history"]])
    monkeypatch.setattr(pm.history, "my_player_id", lambda *a, **k: "me")
    monkeypatch.setattr(pm.history, "identity_configured", lambda *a, **k: False)
    puzzles = tmp_path / "puzzles"
    puzzles.mkdir(exist_ok=True)
    (puzzles / "state.json").write_text(json.dumps(VECTORS["state"]), encoding="utf-8")
    lines = [json.dumps(line, ensure_ascii=False) for line in VECTORS["external"]]
    (puzzles / pm.EXTERNAL_FILE).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return tmp_path


def _files(folder):
    return {str(path.relative_to(folder)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in folder.rglob("*") if path.is_file()}


@pytest.mark.parametrize("mode", insights_cli.ATTEMPT_MODES)
def test_the_attempts_output_matches_the_golden_json_and_writes_nothing(data_dir, mode):
    before = _files(data_dir)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert insights_cli.main(["attempts", "--mode", mode, "--data-dir", str(data_dir)]) == 0
    assert json.loads(out.getvalue()) == VECTORS["expect"].get(mode, {"mode": mode, "docs": {}, "records": {}, "queue": {}})
    if mode != pm.DECK:
        expected = insights_cli.ATTEMPT_MODES[mode](VECTORS["state"])
        assert out.getvalue() == json.dumps(expected, ensure_ascii=False, indent=1) + "\n"
    assert _files(data_dir) == before


def test_the_deck_docs_merge_a_copy_into_its_canonical_card_and_every_card_has_a_record():
    deck = VECTORS["expect"]["deck"]
    # g1:white:1 is a copy of g2:white:1 (same position and move), so its miss joins the canonical history.
    assert sorted(deck["docs"]) == ["external:ck-2", "g1:white:3", "g2:white:1"]
    assert [attempt["ok"] for attempt in deck["docs"]["g2:white:1"]["history"]] == [False, True]
    assert sorted(deck["records"]) == ["external:ck-1", "external:ck-2", "external:ck-3", "g1:white:3", "g2:white:1"]
    assert "played_san" not in deck["records"]["external:ck-2"] and deck["records"]["external:ck-1"]["label"]
    # The queue each day started with, as the deck first showed it ("N due · M new"), in day order.
    assert list(deck["queue"].items()) == [("2026-11-25", {"due": 0, "new": 4}), ("2026-11-26", {"due": 1, "new": 3})]
