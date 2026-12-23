"""Tests for the time-windowed insights aggregate (history.insights): the engine-tag themes ranked by
cost per game with n, window and 95% CI, the residual and clock lines, the static estimate for games
without stored engine tags, and the weakest phase from the all-move phase factor."""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from server import config
from server.core import history


def _rec(game_id: str, date: str | None, *, accuracy: float = 80.0, result: str = "win",
         motifs: list[str] | None = None, analyzed_at: str | None = None) -> dict:
    return {
        "schema_version": 1,
        "game_id": game_id,
        "reviewed_side": "white",
        "analyzed_at": analyzed_at or "2024-01-01T00:00:00Z",
        "player_id": "alice",
        "platform": "lichess",
        "player_name": "alice",
        "date": date,
        "white": "alice",
        "black": "bob",
        "result": "1-0",
        "player_result": result,
        "opening": "Petrov Defense",
        "speed": "blitz",
        "accuracy": accuracy,
        "counts": {"inaccuracy": 0, "mistake": 1, "blunder": 1},
        "phase_loss": {"opening": 0.0, "middlegame": 20.0, "endgame": 0.0},
        "mistakes": [{"motifs": motifs or ["hung_piece"]}],
    }


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "USERNAME", "alice")
    monkeypatch.setattr(config, "USERNAME_ALIASES", [])
    path = tmp_path / "history"
    path.mkdir()
    return str(tmp_path)


def _write(records: list[dict], data_dir: str) -> None:
    p = os.path.join(data_dir, "history", "games.jsonl")
    with open(p, "w", encoding="utf-8") as fh:
        for r in records:
            fh.write(json.dumps(r) + "\n")


def _day(days_ago: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime("%Y-%m-%d")


def _v2(game_id: str, date: str | None, tags: list[tuple[str, float]], *, motifs: list[str] | None = None,
        phase_loss_all: dict | None = None, phase_moves: dict | None = None,
        analyzed_at: str | None = None) -> dict:
    # A record written with the engine tags stored: one flagged move per (tag, win% lost). Its
    # mistakes-only `phase_loss` keeps the old meaning; the all-move costs sit in `phase_loss_all`.
    rec = _rec(game_id, date, analyzed_at=analyzed_at)
    rec["schema_version"] = history.SCHEMA_VERSION
    rec["mistakes"] = [
        {"ply": 2 * i + 1, "win_before": 60.0, "win_after": round(60.0 - loss, 1), "loss": loss,
         "motifs": motifs or [], "tag": tag, "sub": None, "thrown_win": False}
        for i, (tag, loss) in enumerate(tags)
    ]
    flagged = round(sum(loss for _, loss in tags), 1)
    rec["phase_loss"] = {"opening": 0.0, "middlegame": flagged, "endgame": 0.0}
    rec["phase_loss_all"] = phase_loss_all or {"opening": 5.0, "middlegame": flagged, "endgame": 0.0}
    rec["phase_moves"] = phase_moves or {"opening": 12, "middlegame": 20, "endgame": 0}
    return rec


def _themes(out: dict) -> dict:
    return {m["motif"]: m for m in out["top_motifs"]}


def test_insights_all_time(data_dir):
    _write([_rec("g1", _day(1)), _rec("g2", _day(40), accuracy=60.0, result="loss")], data_dir)
    out = history.insights(None, data_dir)
    assert out["games"] == 2
    assert out["results"] == {"win": 1, "loss": 1, "draw": 0}
    assert out["avg_accuracy"] == 70.0
    # Records without stored engine tags only feed a static estimate, never a ranking.
    (static,) = out["top_motifs"]
    assert (static["motif"], static["source"], static["rank"]) == ("static_estimate", "static", None)
    assert static["counts"] == {"hung_piece": 2}
    assert static["text"] == (
        "Static estimate for 2 games without stored engine tags: hanging pieces (leaving a piece en prise) ×2"
    )
    assert out["weakest_phase"] is None and out["weakest_phase_text"] is None
    assert out["themes_window"] == f"All games ({_day(40)} … {_day(1)}), 0 of 2 games with engine tags"
    assert out["phase_loss_total"] == {"opening": 0.0, "middlegame": 40.0, "endgame": 0.0}


def test_engine_themes_are_ranked_by_cost_per_game_with_n_window_and_ci(data_dir):
    # Six tagged games: hung_piece costs 30 per game over 36 moves, missed_tactic 10 per game over
    # 30 moves, so both pass the 5-game / 30-move floors and hung_piece ranks first. With 5 more lost
    # on unflagged opening moves, each game loses 45 in all, so hung_piece is 66.7% of the loss.
    records = [
        _v2(f"g{i}", _day(i + 1), [("hung_piece", 5.0)] * 6 + [("missed_tactic", 2.0)] * 5)
        for i in range(6)
    ]
    _write(records, data_dir)
    out = history.insights(None, data_dir)
    themes = _themes(out)
    hung, missed = themes["hung_piece"], themes["missed_tactic"]
    assert (hung["rank"], missed["rank"]) == (1, 2)
    assert (hung["n_moves"], hung["n_games"], hung["loss_per_game"]) == (36, 6, 30.0)
    assert hung["loss_per_game_ci"] == [30.0, 30.0]  # every game costs the same, so no spread
    assert hung["source"] == "engine" and hung["label"].startswith("hanging pieces")
    assert hung["text"] == (
        "**hanging pieces (leaving a piece en prise)**: 30.0 win%/game (95% CI 30.0 to 30.0), "
        "66.7% of all loss (66.7 to 66.7); 36 moves in 6 games"
    )
    assert out["themes_window"] == f"All games ({_day(6)} … {_day(1)})"
    assert out["tagged"] == 6


def test_small_levels_say_not_enough_data_and_take_no_rank(data_dir):
    records = [_v2(f"g{i}", _day(i + 1), [("missed_tactic", 2.0)] * 6) for i in range(5)]
    records[0]["mistakes"].append(
        {"ply": 99, "win_before": 60.0, "win_after": 40.0, "loss": 20.0, "motifs": [], "tag": "allowed_fork",
         "sub": None, "thrown_win": False}
    )
    _write(records, data_dir)
    fork = _themes(history.insights(None, data_dir))["allowed_fork"]
    assert fork["rank"] is None and fork["not_enough_data"] is True
    assert fork["text"].endswith("; 1 moves in 1 games · not enough data")


def test_residual_buckets_become_one_unranked_no_tactical_motif_line(data_dir):
    residual = [("positional", 4.0), ("opening_inaccuracy", 3.0), ("endgame_technique", 2.0), ("other", 1.0)]
    records = [_v2(f"g{i}", _day(i + 1), residual * 8) for i in range(5)]
    _write(records, data_dir)
    themes = _themes(history.insights(None, data_dir))
    assert set(themes) == {"no_tactical_motif"}
    line = themes["no_tactical_motif"]
    assert line["rank"] is None and line["source"] == "engine"
    assert (line["n_moves"], line["n_games"], line["loss_per_game"]) == (160, 5, 80.0)
    assert "no tactical motif" in line["text"]


def test_time_trouble_stays_as_a_clock_line_beside_the_engine_tags(data_dir):
    records = [_v2(f"g{i}", _day(i + 1), [("hung_piece", 5.0)] * 6, motifs=["time_trouble"]) for i in range(5)]
    _write(records, data_dir)
    clock = _themes(history.insights(None, data_dir))["time_trouble"]
    assert clock["source"] == "clock" and clock["rank"] is None
    assert (clock["n_moves"], clock["loss_per_game"]) == (30, 30.0)


def test_games_without_stored_engine_tags_add_a_static_line_and_the_window_counts_them(data_dir):
    records = [_v2(f"g{i}", _day(i + 1), [("hung_piece", 5.0)] * 6) for i in range(5)]
    records.append(_rec("old", _day(9), motifs=["allowed_fork", "back_rank"]))
    _write(records, data_dir)
    out = history.insights(None, data_dir)
    assert out["top_motifs"][0]["motif"] == "hung_piece"
    static = out["top_motifs"][-1]
    assert static["source"] == "static"
    assert static["text"] == (
        "Static estimate for 1 game without stored engine tags: walking into forks ×1, back-rank weaknesses ×1"
    )
    assert out["themes_window"].endswith(", 5 of 6 games with engine tags")


@pytest.mark.parametrize(("fen", "move_number", "phase"), [
    pytest.param("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", 12, "opening", id="move-12"),
    pytest.param("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", 13, "middlegame", id="move-13"),
    pytest.param("3qk3/8/8/8/8/8/8/RNB1KBN1 w - - 0 1", 5, "endgame", id="six-pieces-with-a-queen"),
    pytest.param("r2qk3/8/8/8/8/8/8/RNB1KBN1 w - - 0 1", 5, "opening", id="seven-pieces-with-a-queen"),
    pytest.param("rnb1kbn1/8/8/8/8/8/8/R2QK3 w - - 0 1", 5, "opening", id="seven-pieces-with-a-white-queen"),
    pytest.param("rnb1k1n1/8/8/8/8/8/8/RNB1K1N1 w - - 0 1", 30, "endgame", id="eight-pieces-without-queens"),
    pytest.param("rnb1k1nr/8/8/8/8/8/8/RNB1K1N1 w - - 0 1", 30, "middlegame", id="nine-pieces-without-queens"),
    pytest.param("4k3/pppppppp/8/8/8/8/PPPPPPPP/4K3 w - - 0 1", 5, "endgame", id="pawns-are-no-pieces"),
    pytest.param("not a position", 5, "middlegame", id="unreadable"),
    pytest.param("", 5, "middlegame", id="empty"),
])
def test_the_phase_comes_from_the_pieces_and_the_move_number(fen, move_number, phase):
    assert history._phase(fen, move_number) == phase


def test_weakest_phase_reads_the_all_move_phase_factor(data_dir):
    # The flagged moves are all middlegame, but most of the win% is lost on the many small
    # unflagged opening moves: the all-move phase factor says opening, as the importance table does.
    records = [
        _v2(f"g{i}", _day(i + 1), [("hung_piece", 5.0)] * 2,
            phase_loss_all={"opening": 25.0, "middlegame": 10.0, "endgame": 0.0},
            phase_moves={"opening": 12, "middlegame": 10, "endgame": 0})
        for i in range(5)
    ]
    _write(records, data_dir)
    out = history.insights(None, data_dir)
    assert out["weakest_phase"] == "opening"
    assert out["weakest_phase_text"].startswith("**opening**: 25.0 win%/game (95% CI 25.0 to 25.0)")
    # The stored mistakes-only phase_loss keeps its old meaning and its old total.
    assert out["phase_loss_total"] == {"opening": 0.0, "middlegame": 50.0, "endgame": 0.0}


def test_weakest_phase_with_too_few_games_is_shown_but_not_named(data_dir):
    _write([_v2("g1", _day(1), [("hung_piece", 5.0)])], data_dir)
    out = history.insights(None, data_dir)
    assert out["weakest_phase"] is None
    assert out["weakest_phase_text"].endswith("· not enough data")


def test_insights_window_filters_by_played_date(data_dir):
    _write([_rec("g1", _day(1)), _rec("g2", _day(40))], data_dir)
    out = history.insights(7, data_dir)
    assert out["games"] == 1
    assert out["days"] == 7


def test_insights_falls_back_to_analyzed_date(data_dir):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    _write([_rec("g1", None, analyzed_at=now)], data_dir)
    assert history.insights(7, data_dir)["games"] == 1


def test_insights_only_counts_my_games(data_dir):
    other = _rec("g9", _day(1))
    other["player_id"] = "someone_else"
    other["player_name"] = "someone_else"
    _write([_rec("g1", _day(1)), other], data_dir)
    assert history.insights(None, data_dir)["games"] == 1


def test_insights_without_identity_counts_everything(data_dir, monkeypatch):
    # No configured username (paste-only user) -> aggregate all analyzed games.
    monkeypatch.setattr(config, "USERNAME", "")
    other = _rec("g9", _day(1))
    other["player_id"] = "someone_else"
    other["player_name"] = "someone_else"
    _write([_rec("g1", _day(1)), other], data_dir)
    assert history.insights(None, data_dir)["games"] == 2


def test_insights_empty_history(data_dir):
    _write([], data_dir)
    out = history.insights(30, data_dir)
    assert out["games"] == 0


def test_the_ranking_is_reused_until_the_records_change(data_dir, monkeypatch):
    # The bootstrap runs on every profile build (each chat message, puzzle fetch and recorded game), so
    # it is kept per window and per content of the records it reads: an unchanged history reuses it,
    # and any change to those records (a new game, a retag) computes it again.
    calls = []
    real = history._rank_themes
    monkeypatch.setattr(history, "_rank_themes", lambda records, window: calls.append(1) or real(records, window))
    monkeypatch.setattr(history, "_THEMES_CACHE", {})
    records = [_v2(f"g{i}", _day(i + 1), [("hung_piece", 5.0)] * 6) for i in range(5)]
    _write(records, data_dir)
    first = history.insights(None, data_dir)
    assert history.insights(None, data_dir) == first and len(calls) == 1
    first["top_motifs"][0]["text"] = "changed by a caller"
    assert history.insights(None, data_dir)["top_motifs"][0]["text"] != "changed by a caller"
    records[0]["mistakes"][0]["tag"] = "missed_tactic"
    _write(records, data_dir)
    history.insights(None, data_dir)
    assert len(calls) == 2
