"""The mistake deck's review rule and card merge, pinned by one shared vector file.

`tests/golden/deck_vectors.json` is read here against `puzzle_mistakes` and by
`tests/js/deck_golden.cjs` against `server/data/phone/srs.js`, so the board and the phone page
derive the same state from the same attempts and pick the same canonical card.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from server import config
from server.core import puzzle_mistakes as pm

ROOT = Path(__file__).resolve().parent
VECTORS = json.loads((ROOT / "golden" / "deck_vectors.json").read_text(encoding="utf-8"))


def _names(group: str) -> list:
    return [pytest.param(v, id=v["name"]) for v in VECTORS[group]]


def test_the_constants_match_the_vectors():
    constants = VECTORS["constants"]
    assert list(pm._REVIEW_GAPS) == constants["review_gaps"]
    assert pm._RETIRE_SUCCESSES == constants["retire_streak"]
    assert pm._NEW_PER_DAY == constants["new_per_day"]
    assert config.DAY_START_HOUR == constants["day_start_hour"]


@pytest.mark.parametrize("vector", _names("srs_state"))
def test_srs_state_from_a_history(vector):
    assert pm.deck_state(vector["history"]) == vector["expect"]


@pytest.mark.parametrize("vector", _names("merge"))
def test_cards_merge_by_four_field_fen_and_played_move(vector):
    assert pm.merge_cards(vector["cards"]) == vector["expect"]


@pytest.mark.parametrize("vector", _names("merged_state"))
def test_state_from_merged_histories(vector):
    canonical = pm.merge_cards(vector["cards"])["canonical"]
    merged = pm.merge_histories(vector["histories"], canonical)
    for card_id, expect in vector["expect"].items():
        assert pm.deck_state(merged.get(card_id, [])) == expect


@pytest.mark.parametrize("vector", _names("plan"))
def test_plan_over_ordered_ids(vector):
    plan = pm.deck_plan(vector["ids"], vector["histories"], vector["today"], vector["cap"])
    assert plan == vector["expect"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_js_side_passes_the_same_vectors():
    done = subprocess.run(
        ["node", str(ROOT / "js" / "deck_golden.cjs")], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "golden vectors passed" in done.stdout
