"""`python -m server.insights`: retag (backfill stored engine tags from cached reviews, atomic rewrite
after a timestamped .bak), import-review-cache (a folder of cached review JSON files into the cache +
history, end times as analyzed_at) and explain (the move explainer). Every run that writes needs an
explicit --data-dir, and the board's own data folder also needs --yes.

Engine-free: games are analysed with a fake evaluator; every name and game id is made up.
"""
from __future__ import annotations

import datetime
import glob
import io
import json
import os
import sys
from pathlib import Path

import chess
import chess.pgn
import pytest

import server.insights.__main__ as cli
from server import config
from server.core import analysis_cache, game_analysis, history

# Explainer fixtures (synthetic positions).
COVER = "6k1/6pp/8/5N2/6n1/8/3r1PPq/3NRK2 w - - 0 1"
SUPPORT = "5rk1/5ppp/8/7Q/8/3B4/8/6K1 b - - 0 1"
GUARDS = "4k2r/8/8/4q1B1/8/8/3N1PPP/5RK1 w k - 0 1"
RETAKE_ON_D5 = "4k3/6p1/5n2/3N4/8/8/8/4K3 b - - 0 1"


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path / "data"))
    # A run on the board's own folder first moves its folder from before the rename; keep that move
    # away from the real one.
    monkeypatch.setattr(config, "_legacy_app_dir", lambda: str(tmp_path / "old-app-folder"))
    monkeypatch.setattr(config, "USERNAME", "")
    monkeypatch.setattr(config, "USERNAME_ALIASES", [])
    monkeypatch.setattr(config, "PLAYER_ELO", None)
    monkeypatch.setattr(config, "ANALYSIS_CACHE_ENABLED", True)
    monkeypatch.setattr(config, "ANALYSIS_CACHE_MAX", 1000)
    monkeypatch.setattr(config, "HISTORY_ENABLED", True)
    monkeypatch.setattr(game_analysis, "_evaluate_position", _fake_eval)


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


def _pgn(seed: int, time_control: str = "600") -> str:
    board = chess.Board()
    for i in range(40):
        moves = sorted(board.legal_moves, key=lambda m: m.uci())
        if not moves:
            break
        board.push(moves[(seed * 7 + i * 13) % len(moves)])
    game = chess.pgn.Game.from_board(board)
    game.headers.update({"White": "alice", "Black": "bob", "TimeControl": time_control,
                         "UTCDate": f"2026.11.{seed + 1:02d}", "UTCTime": "12:00:00"})
    return str(game)


def _session(seed: int, time_control: str = "600"):
    return game_analysis.analyze_game(_pgn(seed, time_control), player="white")


def _end_time(seed: int) -> int:
    return int(datetime.datetime(2026, 11, seed + 1, 12, 9, 30, tzinfo=datetime.timezone.utc).timestamp())


def _review_folder(tmp_path, seeds, time_control: str = "600") -> str:
    folder = tmp_path / "review-games"
    folder.mkdir(exist_ok=True)
    for seed in seeds:
        sess = _session(seed, time_control)
        entry = {
            "game": {"game_id": f"10000000{seed:04d}", "end_time": _end_time(seed), "speed": "rapid"},
            "session": json.loads(sess.model_dump_json()),
            "summary": {},
        }
        (folder / f"10000000{seed:04d}.json").write_text(json.dumps(entry), encoding="utf-8")
    return str(folder)


def _here() -> list[str]:
    return ["--data-dir", config.DATA_DIR]


def _history_path() -> str:
    return os.path.join(config.DATA_DIR, "history", "games.jsonl")


def _backups() -> list[str]:
    return sorted(glob.glob(f"{_history_path()}.*.bak"))


def _lines() -> list[dict]:
    with open(_history_path(), encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _static(record: dict) -> dict:
    # The same record as written before the engine tags were stored.
    old = {key: value for key, value in record.items() if key not in ("phase_loss_all", "phase_moves")}
    old["schema_version"] = 1
    old["mistakes"] = [
        {key: value for key, value in m.items() if key not in ("tag", "sub", "thrown_win", "loss")}
        for m in record["mistakes"]
    ]
    return old


def _write(records: list[dict]) -> None:
    os.makedirs(os.path.dirname(_history_path()), exist_ok=True)
    with open(_history_path(), "w", encoding="utf-8") as fh:
        for record in records:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")


# --- import-review-cache ---------------------------------------------------------------------------

def test_import_fills_the_cache_and_history_with_end_times_as_analyzed_at(tmp_path, capsys):
    folder = _review_folder(tmp_path, [0, 1, 2])
    assert cli.main(["import-review-cache", folder, *_here()]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Imported 3 games (3 new cache entries, 0 kept, 3 with engine tags)")
    records = sorted(_lines(), key=lambda r: r["analyzed_at"])
    assert [r["analyzed_at"] for r in records] == ["2026-11-01T12:09:30Z", "2026-11-02T12:09:30Z", "2026-11-03T12:09:30Z"]
    assert all(r["schema_version"] == history.SCHEMA_VERSION for r in records)
    for record in records:
        assert analysis_cache.read(record["game_id"], record["reviewed_side"]) is not None
    assert os.path.exists(os.path.join(config.DATA_DIR, "profiles", "alice.json"))


@pytest.mark.parametrize("text", ["  The coach wrote this then.\nKeep this line.  ", ""])
def test_import_preserves_archive_metadata_and_verbatim_coach(tmp_path, monkeypatch, text):
    folder = Path(_review_folder(tmp_path, [0]))
    source, = folder.glob("*.json")
    entry = json.loads(source.read_text(encoding="utf-8"))
    entry["game"].update(rated=False, speed="daily", accuracies={"white": 71.25, "black": 92.5})
    entry["summary"]["coach_summary"] = text
    source.write_text(json.dumps(entry), encoding="utf-8")
    monkeypatch.setattr(history, "coach_summary", lambda *args: pytest.fail("recomputed stored coach text"))
    assert cli.main(["import-review-cache", str(folder), *_here()]) == 0
    record, = _lines()
    assert record["speed"] == "rapid"
    assert record["time_class"] == entry["game"]["speed"]
    for field in ("rated", "accuracies", "end_time"):
        assert record[field] == entry["game"][field]
    assert record["coach_summary"] == text


def test_import_omits_time_class_when_game_has_no_rated(tmp_path):
    folder = _review_folder(tmp_path, [0])
    assert cli.main(["import-review-cache", folder, *_here()]) == 0
    record, = _lines()
    assert record["speed"] == "rapid"
    assert "time_class" not in record


def test_import_uses_start_headers_only_for_analyzed_at(tmp_path):
    folder = Path(_review_folder(tmp_path, [0]))
    source, = folder.glob("*.json")
    entry = json.loads(source.read_text(encoding="utf-8"))
    del entry["game"]["end_time"]
    source.write_text(json.dumps(entry), encoding="utf-8")
    assert cli.main(["import-review-cache", str(folder), *_here()]) == 0
    record, = _lines()
    assert record.get("end_time") is None
    assert record["analyzed_at"] == "2026-11-01T12:00:00Z"


def test_import_skips_games_already_in_history_and_never_replaces_a_cache_entry(tmp_path, capsys):
    folder = _review_folder(tmp_path, [0, 1])
    sess = _session(1)
    sess.coach_ai_text = "kept from the board"
    analysis_cache.store(sess)
    assert cli.main(["import-review-cache", folder, *_here()]) == 0
    assert "Imported 2 games (1 new cache entries, 1 kept" in capsys.readouterr().out
    assert analysis_cache.read(history._game_id(sess), "white").coach_ai_text == "kept from the board"
    assert cli.main(["import-review-cache", folder, *_here()]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Imported 0 games") and "skipped 2 already in history" in out
    assert len(_lines()) == 2


def test_import_refuses_to_push_older_reviews_out_of_the_cache(tmp_path, monkeypatch, capsys):
    folder = _review_folder(tmp_path, [0, 1, 2])
    monkeypatch.setattr(config, "ANALYSIS_CACHE_MAX", 2)
    assert cli.main(["import-review-cache", folder, *_here()]) == 2
    assert "CHESS_ANALYSIS_CACHE_MAX=2" in capsys.readouterr().err
    assert not os.path.exists(_history_path())


def test_import_dry_run_writes_nothing(tmp_path, capsys):
    folder = _review_folder(tmp_path, [0, 1])
    assert cli.main(["import-review-cache", folder, "--dry-run"]) == 0
    assert capsys.readouterr().out.startswith("Would import 2 games")
    assert not os.path.exists(_history_path())
    assert not os.path.exists(os.path.join(config.DATA_DIR, "analysis-cache"))


def test_import_takes_rapid_games_by_default_and_every_class_on_request(tmp_path, capsys):
    _review_folder(tmp_path, [0, 1])
    folder = _review_folder(tmp_path, [2], time_control="180+2")
    assert cli.main(["import-review-cache", folder, "--dry-run"]) == 0
    assert "Would import 2 games" in capsys.readouterr().out
    assert cli.main(["import-review-cache", folder, *_here()]) == 0
    assert "skipped 0 already in history, 1 of another time class" in capsys.readouterr().out
    assert cli.main(["import-review-cache", folder, "--time-class", "all", *_here()]) == 0
    assert capsys.readouterr().out.startswith("Imported 1 games")
    assert sorted(r["speed"] for r in _lines()) == ["blitz", "rapid", "rapid"]
    assert cli.main(["import-review-cache", folder, "--time-class", "hyperbullet", *_here()]) == 2


def test_import_reports_unreadable_files_and_goes_on(tmp_path, capsys):
    folder = _review_folder(tmp_path, [0])
    with open(os.path.join(folder, "broken.json"), "w", encoding="utf-8") as fh:
        fh.write("{not json")
    assert cli.main(["import-review-cache", folder, *_here()]) == 0
    captured = capsys.readouterr()
    assert "skipped broken.json" in captured.err
    assert "Imported 1 games" in captured.out and "1 unreadable" in captured.out


# --- retag -----------------------------------------------------------------------------------------

def _old_history(seeds, cached) -> list[dict]:
    records = []
    for seed in seeds:
        sess = _session(seed)
        if seed in cached:
            analysis_cache.store(sess)
        records.append(_static(history.build_game_record(sess)))
    _write(records)
    return records


def test_retag_backfills_tags_from_cached_reviews_and_keeps_a_backup(capsys, monkeypatch):
    old = _old_history([0, 1, 2], cached={0, 1})
    old[0].update(coach_summary="  Original coaching text.\n", rated=False, time_class="daily")
    old[0]["mistakes"][0].update(best_san="Nf3", note="Saved with the original review")
    del old[1]["coach_summary"]
    _write(old)
    with open(_history_path(), encoding="utf-8") as fh:
        before = fh.read()
    with monkeypatch.context() as patch:
        patch.setattr(history, "coach_summary", lambda *args: pytest.fail("recomputed coach during retag"))
        assert cli.main(["retag", "--time-class", "all", *_here()]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Records: 3 lines; 2 retagged, 0 already up to date, 1 without a cached review")
    (backup,) = _backups()
    with open(backup, encoding="utf-8") as fh:
        assert fh.read() == before
    new = _lines()
    for seed in (0, 1):
        expected = history.build_game_record(_session(seed))
        assert new[seed]["schema_version"] == history.SCHEMA_VERSION
        assert new[seed]["phase_loss_all"] == expected["phase_loss_all"]
        assert new[seed]["phase_moves"] == expected["phase_moves"]
        tags = ("tag", "sub", "thrown_win", "loss")
        assert [tuple(m[k] for k in tags) for m in new[seed]["mistakes"]] == [
            tuple(m[k] for k in tags) for m in expected["mistakes"]
        ]
        assert _static(new[seed]) == old[seed]
    assert new[2] == old[2]  # no cached review: left as it was


@pytest.mark.parametrize(("version", "different_ply", "status"), [
    (history.SCHEMA_VERSION - 1, False, "mismatched"),
    (history.SCHEMA_VERSION, True, "mismatched"),
    (history.SCHEMA_VERSION + 1, False, "changed"),
])
def test_retag_uses_the_fresh_schema_and_compares_mistake_plies(version, different_ply, status, monkeypatch, capsys):
    old, = _old_history([0], cached={0})
    fresh = history.build_game_record(_session(0))
    fresh["schema_version"] = version
    fresh["mistakes"][0]["extra"] = "Only in the fresh review"
    if different_ply:
        fresh["mistakes"][0]["ply"] += 1

    def build_fresh(sess, *, coach_summary):
        assert coach_summary == old["coach_summary"]
        return fresh

    monkeypatch.setattr(history, "build_game_record", build_fresh)
    assert cli.main(["retag", "--json", *_here()]) == 0
    assert json.loads(capsys.readouterr().out)["counts"] == {status: 1}
    record, = _lines()
    if status == "mismatched":
        assert record == old
        assert _backups() == []
    else:
        assert record["schema_version"] == version
        assert _static(record) == old


def test_retag_dry_run_counts_without_writing(capsys):
    _old_history([0, 1], cached={0, 1})
    with open(_history_path(), encoding="utf-8") as fh:
        before = fh.read()
    assert cli.main(["retag", "--dry-run", "--time-class", "all"]) == 0
    assert "2 retagged" in capsys.readouterr().out
    with open(_history_path(), encoding="utf-8") as fh:
        assert fh.read() == before
    assert _backups() == []


def test_retag_twice_changes_nothing_the_second_time(capsys):
    _old_history([0, 1], cached={0, 1})
    assert cli.main(["retag", "--time-class", "all", *_here()]) == 0
    with open(_history_path(), encoding="utf-8") as fh:
        once = fh.read()
    capsys.readouterr()
    assert cli.main(["retag", "--time-class", "all", *_here()]) == 0
    assert "0 retagged, 2 already up to date" in capsys.readouterr().out
    with open(_history_path(), encoding="utf-8") as fh:
        assert fh.read() == once


def test_retag_prints_the_engine_and_static_fork_counts_for_the_selection(capsys):
    _old_history([0, 1, 2], cached={0, 1, 2})
    assert cli.main(["retag", "--dry-run", "--last-games", "2", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    selection = result["selection"]
    assert selection["filter"] == "rapid only, then the last 2 games"
    assert (selection["games"], selection["cached_games"]) == (2, 3)
    fork = selection["allowed_fork"]
    assert set(fork) == {"static_moves", "static_games", "static_reply_is_fork", "engine_moves", "engine_games"}
    assert sum(selection["tags"]["primary"].values()) == selection["tags"]["flagged"]
    capsys.readouterr()
    assert cli.main(["retag", "--dry-run"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[1].startswith("Selection: rapid only: 3 of 3 cached games")
    assert lines[2].startswith("Engine tags: ") and lines[3].startswith("Static allowed_fork: ")


def test_retag_refuses_a_history_that_grew_while_it_ran(monkeypatch, capsys):
    old = _old_history([0], cached={0})
    path = _history_path()
    appended = {"game_id": "g1"}
    write = cli.write_lines

    def append_then_write(*args):
        history.append_record(appended)
        return write(*args)

    monkeypatch.setattr(cli, "write_lines", append_then_write)
    assert cli.main(["retag", *_here()]) == 1
    assert capsys.readouterr().err.splitlines()[-1] == f"error: {path} changed while retagging; run retag again"
    assert _lines() == [*old, appended]
    assert not os.path.exists(f"{path}.tmp") and _backups() == []


def test_a_backup_never_overwrites_an_earlier_one(tmp_path):
    path = str(tmp_path / "games.jsonl")
    for text in ("first\n", "second\n"):
        # CRLF, as a text-mode write leaves it on Windows: the file holds more bytes than the text has
        # characters, so the size retag passes is the one it measured on disk.
        with open(path, "w", encoding="utf-8", newline="\r\n") as fh:
            fh.write(text)
        cli.write_lines(path, ["third"], size=os.path.getsize(path))
    backups = sorted(glob.glob(f"{path}.*.bak"))
    assert len(backups) == 2
    assert sorted(open(b, encoding="utf-8").read() for b in backups) == ["first\n", "second\n"]


def test_backup_keeps_the_newest_seven_by_stamp_and_number(tmp_path):
    path = tmp_path / "games.jsonl"
    protected = [path, tmp_path / "games.jsonl.tmp", tmp_path / "unrelated.txt",
                 tmp_path / "games.jsonl.manual.bak", tmp_path / "other.20010101-120000.bak",
                 tmp_path / "games.jsonl.20019999-120000.bak", tmp_path / "games.jsonl.20010101-120000-x.bak"]
    for file in protected:
        file.write_text(file.name, encoding="utf-8")
    stamps = ["20010101-120000", "20010101-120000-2", "20010101-120000-9", "20010101-120000-10",
              "20010102-120000", "20010103-120000", "20010104-120000", "20010105-120000", "20010106-120000"]
    copies = [tmp_path / f"{path.name}.{stamp}.bak" for stamp in stamps]
    for i, copy in enumerate(copies):
        copy.write_text(copy.name, encoding="utf-8")
        os.utime(copy, (100 - i, 100 - i))
    newest = Path(cli.backup(path))
    assert set(tmp_path.iterdir()) == {*protected, *copies[3:], newest}
    assert newest.read_bytes() == path.read_bytes()
    assert all(file.read_text(encoding="utf-8") == file.name for file in protected + copies[3:])


def test_backup_keeps_the_new_copy_after_the_clock_moves_back(tmp_path):
    path = tmp_path / "games.jsonl"
    path.write_text('{"game_id":"new"}\n', encoding="utf-8")
    later = [tmp_path / f"games.jsonl.9999010{day}-120000.bak" for day in range(1, 8)]
    for copy in later:
        copy.write_text(copy.name, encoding="utf-8")
    newest = Path(cli.backup(path))
    assert newest.read_bytes() == path.read_bytes()
    assert set(tmp_path.glob("*.bak")) == {newest, *later[1:]}


# --- which data folder a run may write -----------------------------------------------------------

def test_a_run_that_writes_needs_an_explicit_data_folder(tmp_path, capsys):
    folder = _review_folder(tmp_path, [0])
    assert cli.main(["import-review-cache", folder]) == 2
    assert "pass --data-dir" in capsys.readouterr().err
    assert not os.path.exists(_history_path())
    _old_history([0], cached={0})
    assert cli.main(["retag"]) == 2
    assert all(r["schema_version"] == 1 for r in _lines())
    assert cli.main(["retag", "--dry-run"]) == 0  # a dry run only reads


def test_the_boards_own_data_folder_also_needs_yes(tmp_path, monkeypatch, capsys):
    folder = _review_folder(tmp_path, [0])
    monkeypatch.setattr(config, "_default_data_dir", lambda: config.DATA_DIR)
    assert cli.main(["import-review-cache", folder, *_here()]) == 2
    assert "add --yes" in capsys.readouterr().err
    assert not os.path.exists(_history_path())
    assert cli.main(["import-review-cache", folder, *_here(), "--yes"]) == 0


def test_the_data_dir_flag_wins_over_the_environment(tmp_path, capsys):
    folder = _review_folder(tmp_path, [0])
    target = str(tmp_path / "copy")
    assert cli.main(["import-review-cache", folder, "--data-dir", target]) == 0
    assert f"data folder: {target}" in capsys.readouterr().err
    assert os.path.exists(os.path.join(target, "history", "games.jsonl"))


def test_import_backs_up_the_history_before_appending(tmp_path, capsys):
    _old_history([5], cached={5})
    with open(_history_path(), encoding="utf-8") as fh:
        before = fh.read()
    folder = _review_folder(tmp_path, [0])
    assert cli.main(["import-review-cache", folder, *_here()]) == 0
    (backup,) = _backups()
    assert f"history backed up to {backup}" in capsys.readouterr().out
    with open(backup, encoding="utf-8") as fh:
        assert fh.read() == before


def test_retag_rejects_a_bad_filter(capsys):
    _old_history([0], cached={0})
    assert cli.main(["retag", "--color", "red", *_here()]) == 2
    assert "--color" in capsys.readouterr().err


# --- explain ---------------------------------------------------------------------------------------

def _explain(capsys, monkeypatch, *argv, stdin=""):
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    code = cli.main(["explain", *argv])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_explain_prints_one_line_per_move(capsys, monkeypatch):
    code, out, _ = _explain(capsys, monkeypatch, "--fen", GUARDS, "1.h3", "Qxg5")
    assert code == 0
    assert out == (
        "Pawn h3 (h3) · blocks the h8 rook's h-file (stops Qxh2#)\n"
        "Queen g5 (Qxg5) · captures the bishop + attacks the knight\n"
    )


def test_explain_passes_the_recapture_square_to_the_first_move(capsys, monkeypatch):
    code, out, _ = _explain(capsys, monkeypatch, "--fen", RETAKE_ON_D5, "Nxd5", "--recapture-square", "d5")
    assert (code, out) == (0, "Knight d5 (Nxd5) · recaptures the knight\n")


def test_explain_json_carries_the_tags(capsys, monkeypatch):
    code, out, _ = _explain(capsys, monkeypatch, "--fen", COVER, "Ng3", "--json")
    assert code == 0
    result = json.loads(out)
    assert result["fen"] == COVER
    assert result["moves"][0]["tags"] == [{"tag": "guard", "text": "guards h1 (stops Qh1#)"}]


def test_explain_batch_keeps_order_and_ids_and_reports_bad_items_in_place(capsys, monkeypatch):
    items = [
        {"id": "a", "fen": SUPPORT, "moves": "f5"},
        {"fen": SUPPORT, "moves": ["Qxh7"]},
        7,
        {"id": "c", "fen": RETAKE_ON_D5, "moves": ["Nxd5"], "recapture_square": "d5"},
    ]
    code, out, _ = _explain(capsys, monkeypatch, "--batch", stdin=json.dumps(items))
    assert code == 0
    first, second, third, fourth = json.loads(out)
    assert (first["id"], first["moves"][0]["text"]) == (
        "a", "Pawn f5 (f5) · blocks the d3 bishop's h7 diagonal (stops Qxh7#)"
    )
    assert "id" not in second and "is not a legal move" in second["error"]
    assert third == {"error": "expected an object, got int"}
    assert fourth["moves"][0]["tags"] == [{"tag": "recapture", "text": "recaptures the knight"}]


def test_explain_batch_labels_an_item_with_a_player_and_leaves_the_others_as_they_were(capsys, monkeypatch):
    items = [
        {"id": "b", "fen": RETAKE_ON_D5, "moves": ["Nxd5"], "player": "black"},
        {"id": "w", "fen": RETAKE_ON_D5, "moves": ["Nxd5"], "player": "white"},
        {"id": "x", "fen": RETAKE_ON_D5, "moves": ["Nxd5"], "player": "me"},
        {"id": "n", "fen": RETAKE_ON_D5, "moves": ["Nxd5"]},
    ]
    code, out, _ = _explain(capsys, monkeypatch, "--batch", stdin=json.dumps(items))
    assert code == 0
    black, white, bad, plain = json.loads(out)
    assert black["moves"][0]["text"] == "You: knight takes the knight on d5 (Nxd5)"
    assert white["moves"][0]["text"] == "They: knight takes the knight on d5 (Nxd5)"
    assert black["moves"][0]["tags"] == plain["moves"][0]["tags"] == [{"tag": "capture", "text": "captures the knight"}]
    assert bad == {"id": "x", "fen": RETAKE_ON_D5, "error": "bad player 'me', expected white or black"}
    assert plain["moves"][0]["text"] == "Knight d5 (Nxd5) · captures the knight"


def test_explain_usage_errors_exit_2(capsys, monkeypatch):
    assert _explain(capsys, monkeypatch, "Nf3")[0] == 2
    assert _explain(capsys, monkeypatch, "--fen", SUPPORT, "Qxh7")[0] == 2
    assert _explain(capsys, monkeypatch, "--batch", "--fen", SUPPORT)[0] == 2
    code, _, err = _explain(capsys, monkeypatch, "--batch", stdin='{"fen": "x"}')
    assert (code, err) == (2, "error: stdin must be a JSON list\n")
