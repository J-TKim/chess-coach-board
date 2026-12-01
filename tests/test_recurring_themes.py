"""Engine-confirmed tags in history and the "recurring themes" fix.

Records store the tagger's tag per flagged move and the all-move phase losses, so the recurring
themes, the weakest phase and the coach summary read the same numbers as the importance table.
The coach summary ranks this game's top engine tag against the recent window WITHOUT this game
(by its key, not by call order) and only says "recurring" with n, window and CI.

Engine-free: positions are FEN fixtures with hand-written engine lines, and analysed games use a
fake evaluator. Every name and game id is made up.
"""
from __future__ import annotations

import io
import json
import os

import chess
import chess.pgn
import pytest

import server.insights.__main__ as cli
from server import config
from server.core import analysis_cache, game_analysis, history
from server.core.session import MoveReview, ReviewSession
from server.insights import dataset, stats

# Black to move; after ...h6 the knight's Nc7+ forks king and rook, and the engine's line cashes in.
KNIGHT_FORK_DEFENDER = "r3k3/pp4pp/8/1N6/8/8/6PP/6K1 b - - 0 1"
FORK_LINE = ["b5c7", "e8d7", "c7a8", "d7c8", "g1f2", "c8b8"]
FORK_SAFE_BEST = ["e8d7", "g1f2", "d7c6", "b5c3", "a8e8", "f2f3"]
QUIET_REPLY = ["g1f2", "e8d7", "f2e3", "a8e8"]
# White to move: Ng5?? is taken by the h6 pawn. And a back rank: Rd2?? allows ...Re1#.
HANGING_KNIGHT = "6k1/pp6/7p/8/8/5N2/PP6/6K1 w - - 0 1"
HANGING_BEST = ["a2a3", "g8g7", "b2b3", "g7g6", "g1g2"]
HANGING_REPLY = ["h6g5", "a2a3", "g8g7", "b2b3", "g7g6", "a3a4"]
BACK_RANK = "4r1k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1"


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "USERNAME", "")
    monkeypatch.setattr(config, "USERNAME_ALIASES", [])
    monkeypatch.setattr(config, "PLAYER_ELO", None)
    monkeypatch.setattr(config, "PROFILE_RECENT_WINDOW", 100)
    monkeypatch.setattr(config, "ANALYSIS_CACHE_ENABLED", True)


def _sans(fen: str, ucis: list[str]) -> list[str]:
    board = chess.Board(fen)
    out = []
    for uci in ucis:
        move = chess.Move.from_uci(uci)
        out.append(board.san(move))
        board.push(move)
    return out


def _session(fen: str, move_uci: str, best: list[str], reply: list[str], win_before: float = 60.0,
             win_after: float = 30.0) -> ReviewSession:
    # One flagged move, as a review would store it: the engine's best line, and the opponent's
    # reply line in the comment's "Played line". The reply's first move ends the game record, so two
    # sessions with different replies get different game ids.
    board = chess.Board(fen)
    side = "white" if board.turn == chess.WHITE else "black"
    move = chess.Move.from_uci(move_uci)
    after = board.copy()
    after.push(move)
    review = MoveReview(
        ply=1, move_number=board.fullmove_number, color=side, move_san=board.san(move), move_uci=move_uci,
        fen_before=fen, fen_after=after.fen(), eval_before=0.0, eval_after=-300.0, win_before=win_before,
        win_after=win_after, win_swing=round(win_before - win_after, 1), classification="blunder",
        best_move_san=_sans(fen, best)[0], best_line_uci=best, best_line_san=_sans(fen, best), accuracy=20.0,
        comment=f"Win chance {win_before}% → {win_after}%. Played line: {' '.join(_sans(after.fen(), reply))}.",
    )
    timeline = [
        {"node": 0, "fen": fen, "mate_white": None, "move_uci": move_uci, "best_uci": best[0]},
        {"node": 1, "fen": after.fen(), "mate_white": None, "move_uci": reply[0], "best_uci": reply[0]},
    ]
    return ReviewSession(
        pgn="", player=side, headers={"White": "alice", "Black": "bob", "TimeControl": "600"},
        speed="rapid", all_moves=[review], mistakes=[review], timeline=timeline, thresholds=[5.0, 10.0, 15.0],
        accuracy_white=80.0, accuracy_black=70.0,
    )


def _record(game_id: str, analyzed_at: str, tags: list[str], loss: float = 10.0, side: str = "black") -> dict:
    return {
        "schema_version": history.SCHEMA_VERSION, "game_id": game_id, "reviewed_side": side,
        "analyzed_at": analyzed_at, "player_id": "alice", "player_name": "alice", "date": analyzed_at[:10],
        "accuracy": 80.0, "counts": {"inaccuracy": 0, "mistake": len(tags), "blunder": 0},
        "phase_loss": {"opening": 0.0, "middlegame": loss * len(tags), "endgame": 0.0},
        "phase_loss_all": {"opening": 0.0, "middlegame": loss * len(tags), "endgame": 0.0},
        "phase_moves": {"opening": 10, "middlegame": 20, "endgame": 0},
        "mistakes": [
            {"ply": 2 * i + 2, "win_before": 60.0, "win_after": 60.0 - loss, "loss": loss, "motifs": [], "tag": tag,
             "sub": None, "thrown_win": False}
            for i, tag in enumerate(tags)
        ],
    }


def _write(records: list[dict]) -> None:
    os.makedirs(os.path.join(config.DATA_DIR, "history"), exist_ok=True)
    with open(os.path.join(config.DATA_DIR, "history", "games.jsonl"), "w", encoding="utf-8") as fh:
        for record in records:
            fh.write(json.dumps(record) + "\n")


# --- stored tags ----------------------------------------------------------------------------------

def test_a_record_stores_the_engine_tag_beside_the_static_motifs():
    record = history.build_game_record(_session(KNIGHT_FORK_DEFENDER, "h7h6", FORK_SAFE_BEST, FORK_LINE))
    assert record["schema_version"] == history.SCHEMA_VERSION == 2
    (mistake,) = record["mistakes"]
    assert (mistake["tag"], mistake["sub"], mistake["thrown_win"]) == ("allowed_fork", None, False)
    assert "allowed_fork" in mistake["motifs"]  # the static tag is kept as a labelled fallback
    assert record["phase_loss"] == {"opening": 0.0, "middlegame": 0.0, "endgame": 30.0}
    assert record["phase_moves"] == {"opening": 0, "middlegame": 0, "endgame": 1}


def test_the_static_fork_is_not_confirmed_when_the_engine_replies_otherwise():
    # A fork is on the board (static allowed_fork), but the engine's reply walks the king up to
    # ours instead: the engine-confirmed tag is king_safety, not allowed_fork.
    record = history.build_game_record(_session(KNIGHT_FORK_DEFENDER, "h7h6", FORK_SAFE_BEST, QUIET_REPLY))
    (mistake,) = record["mistakes"]
    assert "allowed_fork" in mistake["motifs"]
    assert mistake["tag"] == "king_safety"


def test_a_session_the_tagger_cannot_read_keeps_the_static_record():
    sess = _session(KNIGHT_FORK_DEFENDER, "h7h6", FORK_SAFE_BEST, FORK_LINE)
    sess.timeline = []
    record = history.build_game_record(sess)
    assert record["schema_version"] == 1 and "phase_moves" not in record
    assert "tag" not in record["mistakes"][0]


# --- coach summary ----------------------------------------------------------------------------------

def test_coach_summary_names_the_engine_tag_not_the_static_motif():
    text = history.coach_summary(_session(KNIGHT_FORK_DEFENDER, "h7h6", FORK_SAFE_BEST, QUIET_REPLY))
    assert "The thread to watch: exposing your king." in text
    assert "walking into forks" not in text


def test_coach_summary_has_no_thread_when_only_residual_buckets_remain(monkeypatch):
    from server.insights import tagger

    sess = _session(KNIGHT_FORK_DEFENDER, "h7h6", FORK_SAFE_BEST, QUIET_REPLY)
    monkeypatch.setattr(dataset, "session_tags", lambda s: {1: tagger.Tag("positional", None, False)})
    assert "thread to watch" not in history.coach_summary(sess)


def test_coach_summary_never_counts_the_current_game_toward_recurring():
    sess = _session(KNIGHT_FORK_DEFENDER, "h7h6", FORK_SAFE_BEST, FORK_LINE)
    current = _record(history._game_id(sess), "2026-11-30T12:00:00Z", ["allowed_fork"] * 6)
    # Five other games hold 26 engine-confirmed forks: below the 30-move floor on their own. With
    # this game's six (already in history, as after the board's job records it) they would pass.
    others = [
        _record(f"g{i}", f"2026-11-0{i + 1}T12:00:00Z", ["allowed_fork"] * n)
        for i, n in enumerate((6, 5, 5, 5, 5))
    ]
    _write(others + [current])
    text = history.coach_summary(sess)
    assert "The thread to watch: walking into forks." in text
    assert "recurring" not in text

    _write(others + [_record("g9", "2026-11-09T12:00:00Z", ["allowed_fork"] * 4), current])
    text = history.coach_summary(sess)
    assert "The thread to watch: walking into forks — also a recurring theme, your 1st costliest tactical theme: " in text
    # n counts the six other games only; the current one is left out by its key.
    assert "win%/game over the last 6 games (95% CI " in text


def test_coach_summary_counts_only_games_with_engine_tags_in_its_window():
    sess = _session(KNIGHT_FORK_DEFENDER, "h7h6", FORK_SAFE_BEST, FORK_LINE)
    others = [_record(f"g{i}", f"2026-11-0{i + 1}T12:00:00Z", ["allowed_fork"] * 6) for i in range(5)]
    static = {**_record("old", "2026-10-01T12:00:00Z", []), "schema_version": 1}
    _write([static] + others)
    assert "over 5 of the last 6 games (those with engine tags) (95% CI " in history.coach_summary(sess)


def test_coach_summary_ignores_a_theme_ranked_below_the_top_five():
    sess = _session(KNIGHT_FORK_DEFENDER, "h7h6", FORK_SAFE_BEST, FORK_LINE)
    costlier = ["missed_tactic", "hung_piece", "allowed_mate", "delayed_material", "king_safety"]
    records = [
        _record(f"g{i}", f"2026-11-0{i + 1}T12:00:00Z", [tag for tag in costlier for _ in range(6)] + ["allowed_fork"] * 6)
        for i in range(5)
    ]
    for record in records:
        for mistake in record["mistakes"]:
            if mistake["tag"] == "allowed_fork":
                mistake["win_after"], mistake["loss"] = 59.0, 1.0
    _write(records)
    text = history.coach_summary(sess)
    assert "walking into forks" in text and "recurring" not in text


# --- the profile reads the same table ---------------------------------------------------------------

def _fake_eval(board, *, depth):
    # Legal principal variations (captures first), and every 4th ply hands the opponent a big edge,
    # so the reviewed side gets flagged moves with real engine lines to tag.
    line, replay = [], board.copy()
    for _ in range(4):
        moves = sorted(replay.legal_moves, key=lambda m: (not replay.is_capture(m), m.uci()))
        if not moves:
            break
        line.append(moves[0].uci())
        replay.push(moves[0])
    win = 80.0 if board.ply() % 4 == 1 else 50.0
    return game_analysis._PosEval(win_stm=win, cp_stm=0.0, best_pv_uci=line, is_terminal=False)


def _pgn(seed: int) -> str:
    board = chess.Board()
    for i in range(40):
        moves = sorted(board.legal_moves, key=lambda m: m.uci())
        if not moves:
            break
        board.push(moves[(seed * 7 + i * 13) % len(moves)])
    game = chess.pgn.Game.from_board(board)
    game.headers.update({"White": "alice", "Black": "bob", "TimeControl": "600", "UTCDate": f"2026.11.{seed + 1:02d}",
                         "UTCTime": "12:00:00"})
    return str(game)


def test_recurring_themes_agree_with_the_importance_table(monkeypatch):
    monkeypatch.setattr(game_analysis, "_evaluate_position", _fake_eval)
    records, rows = [], []
    for seed in range(8):
        sess = game_analysis.analyze_game(_pgn(seed), player="white")
        record = history.build_game_record(sess)
        records.append(record)
        rows += dataset.move_rows(dataset.game_from(record, sess))
    themes = history._themes(records, history._window(records))
    table = stats.cost_table(rows, factors=("tag", "phase"))
    by_motif = {theme["motif"]: theme for theme in themes["top_motifs"]}
    tactical = [level for level in table["tag"] if level["level"] not in dataset.RESIDUAL_TAGS + ("below_threshold",)]
    assert tactical, "the fixture should produce at least one tactical tag"
    for level in tactical:
        theme = by_motif[level["level"]]
        for key in ("n_moves", "n_games", "total_loss", "loss_per_game", "loss_per_game_ci", "share_pct", "share_pct_ci"):
            assert theme[key] == level[key], (level["level"], key)
    residual = sum(level["total_loss"] for level in table["tag"] if level["level"] in dataset.RESIDUAL_TAGS)
    assert by_motif["no_tactical_motif"]["total_loss"] == round(residual, 1)
    assert themes["weakest_phase_text"].startswith(f"**{table['phase'][0]['level']}**: {table['phase'][0]['loss_per_game']} ")


def test_the_chat_profile_quotes_the_themes_with_n_window_and_ci():
    records = [_record(f"g{i}", f"2026-11-0{i + 1}T12:00:00Z", ["hung_piece"] * 6 + ["positional"]) for i in range(5)]
    for record in records:
        record["mistakes"][0]["motifs"] = ["time_trouble"]
    _write(records)
    text = history.format_profile_for_prompt(history.get_my_profile())
    assert "costliest tactical themes (Last 100 games (2026-11-01 … 2026-11-05)): **hanging pieces" in text
    assert "win%/game (95% CI " in text and "30 moves in 5 games" in text
    # The unranked lines stay in the prompt: the residual bucket (Q7) and the clock fact.
    assert "**no tactical motif (opening, positional and endgame slips)**: 10.0 win%/game" in text
    assert "**blundering in time pressure (low clock)**: 10.0 win%/game" in text
    assert "weakest phase **middlegame**" in text


# --- pinned counts and the same costs on both paths ----------------------------------------------

def test_retag_counts_static_and_engine_confirmed_forks_on_a_synthetic_set(capsys):
    # The 79-vs-4 check of the real games can't ship in a public repo, so this synthetic set pins the
    # same report. Two games put a fork on the board (static allowed_fork) but the engine confirms it
    # once; the others are a knight left en prise and a back-rank mate.
    sessions = [
        _session(KNIGHT_FORK_DEFENDER, "h7h6", FORK_SAFE_BEST, FORK_LINE),
        _session(KNIGHT_FORK_DEFENDER, "h7h6", FORK_SAFE_BEST, QUIET_REPLY),
        _session(HANGING_KNIGHT, "f3g5", HANGING_BEST, HANGING_REPLY),
        _session(BACK_RANK, "d1d2", ["h2h3"], ["e8e1"]),
    ]
    records = []
    for sess in sessions:
        analysis_cache.store(sess)
        record = history.build_game_record(sess)
        record["schema_version"] = 1  # as written before the engine tags were stored
        record.pop("phase_loss_all"), record.pop("phase_moves")
        for mistake in record["mistakes"]:
            for key in ("tag", "sub", "thrown_win", "loss"):
                mistake.pop(key)
        records.append(record)
    _write(records)
    assert cli.main(["retag", "--data-dir", config.DATA_DIR, "--time-class", "all"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith(
        "Records: 4 lines; 4 retagged, 0 already up to date, 0 without a cached review, 0 not matching their "
        "cached review, 0 unreadable; wrote "
    )
    assert lines[1:] == [
        "Selection: every time class: 4 of 4 cached games, 4 moves, 4 flagged.",
        "Engine tags: allowed_mate 1 · allowed_fork 1 · hung_piece 1 · king_safety 1 · missed_tactic 0 · "
        "delayed_material 0 · endgame_technique 0 · opening_inaccuracy 0 · positional 0 · other 0.",
        "Static allowed_fork: 2 moves in 2 games; the engine's reply is a fork on 1 of them (1 of all flagged "
        "moves). Engine-confirmed allowed_fork: 1 moves in 1 games.",
    ]
    assert [m["tag"] for r in history.load_records() for m in r["mistakes"]] == [
        "allowed_fork", "king_safety", "hung_piece", "allowed_mate"
    ]


def test_non_round_win_percentages_cost_the_same_on_both_paths():
    # Stored reviews can carry win% with more than one decimal. The history record and the importance
    # table's rows must take the same loss for each move, so the themes still match the table.
    pairs = [(61.37, 38.94), (55.55, 40.04), (70.06, 49.95), (66.649, 52.351), (58.25, 41.75), (64.44, 30.06)]
    records, rows = [], []
    for i, (before, after) in enumerate(pairs):
        sess = _session(KNIGHT_FORK_DEFENDER, "h7h6", FORK_SAFE_BEST, FORK_LINE, before, after)
        record = {**history.build_game_record(sess), "game_id": f"g{i}"}
        records.append(record)
        rows += dataset.move_rows(dataset.game_from(record, sess))
    assert [m["loss"] for r in records for m in r["mistakes"]] == [row["loss"] for row in rows if row["flagged"]]
    assert [m["loss"] for r in records for m in r["mistakes"]] == [22.4, 15.5, 20.1, 14.3, 16.5, 34.4]
    fork = next(t for t in history._themes(records, history._window(records))["top_motifs"] if t["motif"] == "allowed_fork")
    (level,) = [lv for lv in stats.cost_table(rows, factors=("tag",))["tag"] if lv["level"] == "allowed_fork"]
    for key in ("n_moves", "n_games", "total_loss", "loss_per_game", "loss_per_game_ci", "share_pct", "share_pct_ci"):
        assert fork[key] == level[key], key
