"""Parity with the reference "Tactic or not?" implementation (chess-insights: insights/tagger.py and
insights/tactic_cards.py), pinned by `tests/golden/tactic_vectors.json`. The vectors were produced by the
reference code: the four chips with their squares on positions from real rapid games and on hand-built ones,
both sides; the card pool and odds table of the reference's own synthetic games; the odds lines; and the
daily mix over hand-built and seeded random pools with attempt histories. The board's ports must give the
same answers on the same inputs. No engine, no network."""
from __future__ import annotations

import datetime
import json
from pathlib import Path

import chess
import pytest

from server import config
from server.insights import tactic_cards
from server.insights.tagger import TACTIC_CONDITIONS, condition_count, conditions_on
from test_insights_openings import synthetic_game

VECTORS = json.loads((Path(__file__).resolve().parent / "golden" / "tactic_vectors.json").read_text(encoding="utf-8"))
ZONE = datetime.timezone(datetime.timedelta(hours=VECTORS["zone_hours"]))
REFERENCE_FIELDS = (
    "id", "expected", "game", "date", "ply", "move_number", "color", "fen", "prev_fen", "setup", "setup_san",
    "best", "best_san", "line", "mate", "motif", "conditions", "count", "free", "fresh", "balanced", "missed", "loss",
)


def _params(group):
    return [pytest.param(vector, id=vector.get("name") or vector["fen"]) for vector in VECTORS[group]]


def test_the_vectors_cover_every_chip_on_both_sides():
    for name in TACTIC_CONDITIONS:
        assert any(vector["chips"][name] for vector in VECTORS["chips"]), name
        assert any(vector["own"][name] for vector in VECTORS["chips"]), name


@pytest.mark.parametrize("vector", _params("chips"))
def test_the_chips_and_their_squares_match_the_reference(vector):
    board = chess.Board(vector["fen"])
    theirs = tactic_cards.chip_conditions(board)
    own = conditions_on(board, board.turn, TACTIC_CONDITIONS)
    assert tactic_cards.square_names(theirs) == vector["chips"]
    assert condition_count(theirs) == vector["count"]
    assert tactic_cards.square_names(own) == vector["own"]
    assert condition_count(own) == vector["own_count"]


@pytest.mark.parametrize("vector", _params("daily_mix"))
def test_the_daily_mix_matches_the_reference(vector, monkeypatch):
    # The reference counts an answer on its calendar day; the board's training day starts at
    # config.DAY_START_HOUR, so the parity check runs with the day starting at midnight.
    monkeypatch.setattr(config, "DAY_START_HOUR", 0)
    # The reference knows no failed tries. Without any the mix is the same as before.
    cards = [dict(card, failed_try=False) for card in vector["cards"]]
    picked = tactic_cards.daily_mix(cards, vector["attempts"], datetime.date.fromisoformat(vector["today"]), ZONE)
    assert [card["id"] for card in picked] == vector["expect"]


def _game(spec):
    # The reference's own test games, rebuilt with the board's synthetic_game.
    found = synthetic_game(
        spec["number"], "white", spec["sans"],
        drops={int(ply): tuple(value) for ply, value in spec.get("drops", {}).items()},
        best={int(ply): san for ply, san in spec.get("best", {}).items()},
    )
    for review in found.session.all_moves:
        if str(review.ply) in spec.get("lines", {}):
            review.best_line_uci = spec["lines"][str(review.ply)]
        if str(review.ply) in spec.get("wins", {}):
            review.win_before, review.win_after = spec["wins"][str(review.ply)]
    return found


def test_the_pool_and_odds_table_match_the_reference():
    pool = VECTORS["pool"]
    cards, odds = tactic_cards.tactic_pool([_game(spec) for spec in pool["games"]])
    assert [{field: card[field] for field in REFERENCE_FIELDS} for card in cards] == pool["cards"]
    assert odds == pool["odds"]


def test_the_odds_lines_match_the_reference():
    found = VECTORS["odds_line"]
    assert {str(count): tactic_cards.odds_line(found["odds"], count) for count in range(6)} == found["lines"]
