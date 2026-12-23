"""The principle catalog (<DATA_DIR>/principles.json) the move notes' tags name: loading and validation,
ported with its status aliases (<DATA_DIR>/principle_aliases.json). Every problem is listed with its
principle, so a broken file says what to fix."""
from __future__ import annotations

import json

import chess
import pytest

from server import config
from server.insights import dataset, principles
from server.insights.principles import AUTO, MANUAL, load_catalog, status_names
from test_tactic_cards import LOOSE_KNIGHT, LOOSE_KNIGHT_TAKEN, SCHOLAR, game, missed_knight


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))


def _entry(**changes) -> dict:
    base = {
        "id": "safe-move",
        "name": "Safe move",
        "rule": "Check that no piece of yours can be taken for free after your move",
        "sources": [{"title": "Example video", "url": "https://example.com/v"}],
        "studied_on": "2026-01-05",
        "detector": "safe_move",
        "status": AUTO,
    }
    base.update(changes)
    return base


def _write(path, content) -> str:
    path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    return str(path)


def test_the_catalog_lives_in_the_data_folder(tmp_path):
    _write(tmp_path / "principles.json", {"principles": [_entry(), _entry(id="mate-threat", detector="mate_threat")]})
    assert [entry["id"] for entry in load_catalog()] == ["safe-move", "mate-threat"]


def test_a_missing_catalog_is_a_file_not_found():
    with pytest.raises(FileNotFoundError):
        load_catalog()


# The shape of the user's own catalog: six principles with these ids, detectors and dates. The detector
# of opponent-checks arrives with the adherence work; until then only its name is validated.
USER_SHAPE = (
    ("safe-move", "safe_move_no_trade_confirmed", "2026-11-30"),
    ("threat-response", "threat_piece_no_trade_confirmed", "2026-11-30"),
    ("mate-threat", "mate_threat", "2026-11-30"),
    ("loose-piece", "free_piece_no_recapture", "2026-12-01"),
    ("forcing-moves", "forcing_with_mate", "2026-12-01"),
    ("opponent-checks", "check_allowed_confirmed", "2026-11-30"),
)


def test_a_catalog_shaped_like_the_users_loads_with_no_problems(tmp_path):
    entries = [
        _entry(
            id=ident,
            name=f"Principle {number}",
            rule=f"Rule {number}",
            sources=[{"title": f"Source {number}", "url": f"https://example.com/{number}"}],
            studied_on=day,
            detector=detector,
        )
        for number, (ident, detector, day) in enumerate(USER_SHAPE, start=1)
    ]
    _write(tmp_path / "principles.json", {"principles": entries})
    catalog = load_catalog()
    assert [entry["id"] for entry in catalog] == [ident for ident, _, _ in USER_SHAPE]
    assert (catalog[-1]["detector"], catalog[-1]["status"]) == ("check_allowed_confirmed", AUTO)


def test_every_problem_is_listed_with_its_principle(tmp_path):
    bad = {
        "principles": [
            _entry(),
            _entry(name="  ", studied_on="2026-1-5"),
            _entry(id="safe-move", detector="fork"),
            _entry(id="threats", status="done", sources=[{"url": "https://example.com"}]),
            {"id": "partial"},
            "loose text",
        ]
    }
    path = _write(tmp_path / "principles.json", bad)
    with pytest.raises(ValueError) as caught:
        load_catalog(path)
    message = str(caught.value)
    assert message.startswith(f"{path}: ")
    for part in (
        "principle 2 (safe-move): name must be a non-empty string",
        "principle 2 (safe-move): id 'safe-move' is used twice",
        "studied_on expects YYYY-MM-DD, got '2026-1-5'",
        "principle 3 (safe-move): id 'safe-move' is used twice",
        "detector 'fork' is not one of safe_move, threat_piece",
        'principle 4 (threats): sources must be a list of {"title": text, "url": text or null, "studied_on": optional YYYY-MM-DD}',
        "principle 4 (threats): status must be auto or manual, got 'done'",
        "principle 5 (partial): missing name, rule, sources, studied_on, detector, status",
        "principle 6: not an object",
    ):
        assert part in message
    assert "principle 1 " not in message


def test_unjudged_principles_need_no_registered_detector(tmp_path):
    path = _write(
        tmp_path / "principles.json",
        {"principles": [_entry(id="a", detector=None, status=MANUAL), _entry(id="b", detector="opposition", status=MANUAL), _entry(id="c", sources=[])]},
    )
    assert [entry["id"] for entry in load_catalog(path)] == ["a", "b", "c"]


@pytest.mark.parametrize("content", [[{"id": "x"}], {"items": []}, {"principles": {}}])
def test_the_file_must_hold_an_object_with_a_principle_list(tmp_path, content):
    with pytest.raises(ValueError, match="expected an object with a 'principles' list"):
        load_catalog(_write(tmp_path / "principles.json", content))


def test_unreadable_json_is_a_value_error(tmp_path):
    with pytest.raises(ValueError):
        load_catalog(_write(tmp_path / "principles.json", "{not json"))


def test_an_older_status_name_is_read_as_its_status_through_the_alias_file(tmp_path):
    _write(tmp_path / "principle_aliases.json", {"status": {"manual": ["cannot judge"]}})
    path = _write(tmp_path / "principles.json", {"principles": [_entry(id="opposition", detector=None, status="cannot judge"), _entry()]})
    assert [entry["status"] for entry in load_catalog(path)] == [MANUAL, AUTO]
    with pytest.raises(ValueError, match="principle 1 \\(opposition\\): status must be auto or manual, got 'cannot judge'"):
        load_catalog(path, str(tmp_path / "no-aliases.json"))


@pytest.mark.parametrize("content", [{"status": {"later": ["x"]}}, {"status": {"manual": "x"}}, {"status": []}, [1, 2]])
def test_the_alias_file_must_map_a_status_to_a_list_of_names(tmp_path, content):
    with pytest.raises(ValueError, match="principle_aliases.json: expected"):
        status_names(_write(tmp_path / "principle_aliases.json", content))


def test_without_an_alias_file_only_the_two_statuses_are_read(tmp_path):
    assert status_names() == {"auto": "auto", "manual": "manual"}
    assert principles.aliases_path() == str(tmp_path / "principle_aliases.json")


def test_a_source_may_carry_its_own_later_date(tmp_path):
    later = _entry(sources=[{"title": "Video", "url": None}, {"title": "Course", "url": None, "studied_on": "2026-01-20"}])
    same_day = _entry(id="b", sources=[{"title": "Lesson", "url": None, "studied_on": "2026-01-05"}])
    catalog = load_catalog(_write(tmp_path / "principles.json", {"principles": [later, same_day]}))
    assert [source.get("studied_on") for source in catalog[0]["sources"]] == [None, "2026-01-20"]


def test_a_source_date_must_be_valid_and_not_before_the_principle(tmp_path):
    bad = {
        "principles": [
            _entry(sources=[{"title": "Course", "url": None, "studied_on": "2026-01-04"}]),
            _entry(id="b", sources=[{"title": "Book", "url": None, "studied_on": "Jan 9"}]),
        ]
    }
    with pytest.raises(ValueError) as caught:
        load_catalog(_write(tmp_path / "principles.json", bad))
    message = str(caught.value)
    assert "principle 1 (safe-move): source 'Course': studied_on 2026-01-04 is earlier than the principle's 2026-01-05" in message
    assert "principle 2 (b): source 'Book': studied_on expects YYYY-MM-DD, got 'Jan 9'" in message


def test_a_mistake_that_misses_the_newly_loose_knight():
    played = missed_knight()
    move = next(move for move in principles.user_moves(played, dataset.move_rows(played)) if move.ply == 5)
    assert principles.free_targets(move) == {"d4"}
    assert principles.free_piece_no_recapture(move) == principles.MISSED


def test_taking_the_newly_loose_knight():
    played = game(0, LOOSE_KNIGHT_TAKEN)
    move = next(move for move in principles.user_moves(played, dataset.move_rows(played)) if move.ply == 5)
    assert principles.free_piece_no_recapture(move) == principles.KEPT


def test_taking_back_the_knight_on_the_square_where_it_just_captured():
    played = missed_knight()
    move = next(move for move in principles.user_moves(played, dataset.move_rows(played)) if move.ply == 7)
    assert principles.free_targets(move) == {move.recapture} == {"f3"}
    assert principles.free_piece_no_recapture(move) is None


def test_a_quiet_best_move_with_a_newly_loose_knight():
    played = game(0, LOOSE_KNIGHT)
    move = next(move for move in principles.user_moves(played, dataset.move_rows(played)) if move.ply == 5)
    assert move.best_san == "c3"
    assert principles.free_piece_no_recapture(move) is None


@pytest.mark.parametrize("moves, ply, squares", [
    (SCHOLAR, 1, {"mine": "", "theirs": "", "mine_after": "", "mine_previous": None, "theirs_previous": None}),
    (SCHOLAR, 7, {"mine": "e4 h5", "theirs": "", "mine_after": "e4", "mine_previous": "", "theirs_previous": ""}),
    (LOOSE_KNIGHT, 7, {"mine": "", "theirs": "f3", "mine_after": "", "mine_previous": "", "theirs_previous": "d4"}),
], ids=["first move", "queen attacked", "knight takes"])
def test_the_pieces_that_hang_before_and_after_a_move(moves, ply, squares):
    played = game(0, moves)
    move = next(move for move in principles.user_moves(played, dataset.move_rows(played)) if move.ply == ply)
    for name, expected in squares.items():
        found = getattr(move, name)
        assert (None if found is None else " ".join(sorted(map(chess.square_name, found)))) == expected, name


def test_the_first_ply_has_no_previous_opponent_position():
    played = missed_knight()
    move = next(principles.user_moves(played, dataset.move_rows(played)))
    assert move.ply == 1
    assert move.theirs_previous is None
    assert principles.free_piece_no_recapture(move) is None
