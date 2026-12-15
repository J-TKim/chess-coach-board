"""Mistake puzzles from the user's own games (P3.5): skill-relative ordering, recurring-motif
tie-break, spaced-repetition, multi-solution acceptance, and the guarantee they never touch Glicko.
History + engine are mocked — no network, no Stockfish."""
from __future__ import annotations

import json
from datetime import datetime

import chess
import pytest

from server.core import puzzle_mistakes as pm

FEN = "8/8/8/8/8/8/8/8 w - - 0 1"

# The real identity helpers, captured before the autouse stub replaces them, for the tests that
# exercise actual "whose games count" resolution against a temp history file.
_REAL_MY_PLAYER_ID = pm.history.my_player_id
_REAL_IDENTITY_CONFIGURED = pm.history.identity_configured


def _m(ply, uci, win_drop, best_uci=None, cls="mistake", color="white", motifs=None, tag=None):
    # Distinct default best move per mistake, so the (game_id, best_uci) dedup treats them as the
    # separate positions they're meant to be (real distinct mistakes have distinct best moves).
    best_uci = best_uci or ("b1" + uci[2:])
    return {"ply": ply, "fen_before": FEN, "uci": uci, "san": uci, "best_uci": best_uci,
            "best_san": best_uci, "win_drop": win_drop, "classification": cls,
            "color": color, "motifs": motifs or [], "tag": tag}


def _profile(*ranked_tags):
    # A coaching profile whose recent window ranks these engine tags 1, 2, ... by cost per game.
    return {"recent": {"top_motifs": [
        {"motif": tag, "source": "engine", "rank": rank} for rank, tag in enumerate(ranked_tags, start=1)
    ]}}


def _rec(game_id, side, mistakes, thresholds=(5, 10, 15)):
    return {"game_id": game_id, "reviewed_side": side, "thresholds": list(thresholds),
            "white": "me", "black": "opp", "speed": "blitz", "date": "2026.01.01",
            "game_url": "https://lichess.org/x", "mistakes": mistakes}


@pytest.fixture(autouse=True)
def _stub_identity(monkeypatch):
    monkeypatch.setattr(pm.history, "my_player_id", lambda *a, **k: "me")
    monkeypatch.setattr(pm.history, "get_my_profile", lambda *a, **k: _profile())
    monkeypatch.setattr(pm.history, "identity_configured", lambda *a, **k: False)


@pytest.fixture(autouse=True)
def _fixed_clock(monkeypatch):
    # The deck's days are local dates: pin "now" so due dates do not depend on the real calendar.
    monkeypatch.setattr(pm, "_now", lambda: datetime(2026, 12, 10, 10, 0).astimezone())


# --- skill-relative ordering --------------------------------------------------------------------

def test_ordering_is_skill_relative(monkeypatch):
    # Two clear clusters: big blunders vs subtle slips. A beginner should be fed the big cluster,
    # a strong player the subtle one (skill-relative severity), independent of the exact percentile
    # constants (_PCT_HI/_PCT_LO).
    recs = [_rec("g1", "white", [
        _m(3, "a2a3", 42),    # big-blunder cluster
        _m(9, "d2d4", 38),
        _m(11, "e2e4", 34),
        _m(5, "b2b3", 6),     # subtle cluster
        _m(7, "c2c3", 8),
        _m(13, "f2f4", 5),
    ])]
    monkeypatch.setattr(pm.history, "load_records", lambda **k: recs)
    low = pm.next_mistake_puzzle({"rating": 800})    # beginner -> big cluster
    high = pm.next_mistake_puzzle({"rating": 2200})  # strong  -> subtle cluster
    assert low["win_drop"] >= 34 and high["win_drop"] <= 8
    assert high["win_drop"] < low["win_drop"]        # strong players get more subtle mistakes
    # The single biggest blunder is served first to the beginner.
    assert low["source"] == "your_games" and low["id"] == "g1:white:3"


def test_recurring_engine_tag_breaks_ties(monkeypatch):
    # Equal swings: the position whose engine tag is one of the top-5 costliest themes wins, even
    # when the other one carries the static motif that used to count as "recurring".
    recs = [_rec("g1", "white", [
        _m(3, "a2a3", 20, motifs=["pawn_grab"], tag="hung_piece"),
        _m(5, "b2b3", 20, motifs=["missed_fork"], tag="positional"),
    ])]
    monkeypatch.setattr(pm.history, "load_records", lambda **k: recs)
    monkeypatch.setattr(pm.history, "get_my_profile", lambda *a, **k: _profile("missed_tactic", "hung_piece"))
    assert pm.next_mistake_puzzle({"rating": 1500})["ply"] == 3
    monkeypatch.setattr(pm.history, "get_my_profile", lambda *a, **k: _profile("positional"))
    pm._RECURRING_TAGS.clear()
    assert pm.next_mistake_puzzle({"rating": 1500})["ply"] == 5


@pytest.mark.parametrize("setting", ["PROFILE_RECENT_WINDOW", "PROFILE_LIFETIME"])
def test_profile_setting_rebuilds_cards_and_tags(monkeypatch, setting):
    _deck(monkeypatch, [_rec("g1", "white", [
        _m(3, "a2a3", 20, tag="hung_piece"), _m(5, "b2b3", 20, tag="allowed_fork"),
    ])])
    # Only recent tags break ties. Make a profile refresh observable for either setting.
    def profile(data_dir):
        return _profile("hung_piece" if getattr(pm.config, setting) == 1 else "allowed_fork")

    monkeypatch.setattr(pm.history, "get_my_profile", profile)
    monkeypatch.setattr(pm.config, setting, 1)
    first = pm.build_deck({})
    assert first["plan"]["fresh"] == ["g1:white:3", "g1:white:5"]
    monkeypatch.setattr(pm.config, setting, 2)
    second = pm.build_deck({})
    assert second["plan"]["fresh"] == ["g1:white:5", "g1:white:3"]
    assert second["cards"]["g1:white:3"] is not first["cards"]["g1:white:3"]


def test_a_theme_ranked_below_the_top_five_does_not_break_ties(monkeypatch):
    recs = [_rec("g1", "white", [
        _m(3, "a2a3", 20, tag="king_safety"),
        _m(5, "b2b3", 20, tag="allowed_fork"),
    ])]
    monkeypatch.setattr(pm.history, "load_records", lambda **k: recs)
    ranked = ("missed_tactic", "hung_piece", "allowed_mate", "delayed_material", "king_safety", "allowed_fork")
    monkeypatch.setattr(pm.history, "get_my_profile", lambda *a, **k: _profile(*ranked))
    assert pm.next_mistake_puzzle({"rating": 1500})["ply"] == 3


# --- spaced repetition --------------------------------------------------------------------------

def _at(day, hour="10:00:00"):
    return f"{day}T{hour}"


def _attempt(n, day, ok=True):
    return {"id": f"a{n}", "at": _at(day), "ok": ok, "played": None}


def test_retired_positions_are_skipped(monkeypatch):
    recs = [_rec("g1", "white", [_m(3, "a2a3", 40)])]
    monkeypatch.setattr(pm.history, "load_records", lambda **k: recs)
    key = pm.practice_key("g1", "white", 3)
    history = [_attempt(1, "2026-12-01"), _attempt(2, "2026-12-04"), _attempt(3, "2026-12-11")]
    state = {"rating": 1500, "practiced": {key: {"history": history}}}
    assert pm.next_mistake_puzzle(state, today="2026-12-20") is None  # the only candidate is retired


def test_record_practice_result_files_dated_attempts_and_derives_the_state(monkeypatch):
    clock = iter([datetime(2026, 12, 1, 9, 0), datetime(2026, 12, 4, 9, 0)])
    monkeypatch.setattr(pm, "_now", lambda: next(clock).astimezone())
    state = {}
    pm.record_practice_result(state, "k", solved=True, played="a2a3", secs=4.0)
    history = state["practiced"]["k"]["history"]
    assert [(a["ok"], a["played"], a["secs"]) for a in history] == [(True, "a2a3", 4.0)]
    assert history[0]["at"].startswith("2026-12-01T09:00:00")
    assert pm.deck_state(history)["due"] == "2026-12-04"
    pm.record_practice_result(state, "k", solved=False)
    assert pm.deck_state(state["practiced"]["k"]["history"]) == {
        "streak": 0, "due": "2026-12-05", "retired": False, "n": 2,
    }


def test_a_legacy_entry_becomes_dated_history_and_keeps_its_retirement():
    retired = {"successes": 2, "last": "2026-12-01T08:00:00Z"}
    one = {"successes": 1, "last": "2026-12-01T08:00:00Z"}
    missed = {"successes": 0, "last": "2026-12-01T08:00:00Z"}
    assert pm.deck_state(pm._entry_history('k', retired))["retired"] is True
    assert pm.deck_state(pm._entry_history('k', one)) == {"streak": 1, "due": "2026-12-04", "retired": False, "n": 1}
    assert pm.deck_state(pm._entry_history('k', missed))["due"] == "2026-12-02"
    assert pm._entry_history("k", {"successes": 3}) == []


def test_recording_converts_a_legacy_entry_in_place(monkeypatch):
    monkeypatch.setattr(pm, "_now", lambda: datetime(2026, 12, 20, 9, 0).astimezone())
    state = {"practiced": {"k": {"successes": 1, "last": "2026-12-01T08:00:00Z"}}}
    pm.record_practice_result(state, "k", solved=True)
    assert set(state["practiced"]["k"]) == {"history"}
    assert pm.deck_state(state["practiced"]["k"]["history"])["streak"] == 2


def test_no_candidates_returns_none(monkeypatch):
    monkeypatch.setattr(pm.history, "load_records", lambda **k: [])
    assert pm.next_mistake_puzzle({"rating": 1500}) is None


# --- the deck: due cards, then new cards, merged by position ------------------------------------

TODAY = "2026-12-10"
_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1"


def _deck(monkeypatch, recs):
    monkeypatch.setattr(pm.history, "load_records", lambda **k: recs)


def _served(state, today=TODAY):
    puzzle = pm.next_mistake_puzzle(state, today=today)
    return puzzle["key"] if puzzle else None


def test_due_cards_come_before_new_cards_and_the_oldest_due_first(monkeypatch):
    _deck(monkeypatch, [_rec("g1", "white", [
        _m(3, "a2a3", 40), _m(5, "b2b3", 30), _m(7, "c2c3", 20), _m(9, "d2d3", 10),
    ])])
    key = lambda ply: pm.practice_key("g1", "white", ply)
    state = {"rating": 1500, "practiced": {
        key(7): {"history": [_attempt(1, "2026-12-03", ok=False)]},
        key(9): {"history": [_attempt(2, "2026-12-01", ok=False)]},
    }}
    served = []
    for _ in range(4):
        puzzle = pm.next_mistake_puzzle(state, today=TODAY)
        served.append(puzzle["key"])
        pm.mark_mistake_served(state, puzzle["key"])
    assert served[:2] == [key(9), key(7)]
    assert set(served[2:]) == {key(3), key(5)}
    assert puzzle["deck"] == {"due": 2, "new": 2}


def test_a_card_not_due_yet_is_not_served(monkeypatch):
    _deck(monkeypatch, [_rec("g1", "white", [_m(3, "a2a3", 40)])])
    key = pm.practice_key("g1", "white", 3)
    state = {"rating": 1500, "practiced": {key: {"history": [_attempt(1, "2026-12-09")]}}}
    assert pm.next_mistake_puzzle(state, today=TODAY) is None
    assert pm.next_mistake_puzzle(state, today="2026-12-12")["key"] == key


def test_ten_new_cards_a_day(monkeypatch):
    moves = [f"{f}2{f}3" for f in "abcdefgh"] + [f"{f}2{f}4" for f in "abcdefgh"]
    _deck(monkeypatch, [_rec("g1", "white", [
        _m(2 * i + 1, uci, 20 + i, best_uci=f"b1c{i}") for i, uci in enumerate(moves[:12])
    ])])
    state = {"rating": 1500}
    seen = []
    for _ in range(12):
        key = _served(state)
        if key is None:
            break
        seen.append(key)
        pm.record_practice_result(state, key, solved=False)
    assert len(seen) == 10 and len(set(seen)) == 10
    status = pm.deck_status(state, today=TODAY)
    assert (status["due"], status["new"], status["cards"]) == (0, 0, 12)
    assert status["next_due"] == "2026-12-11"


def test_only_mistakes_and_blunders_are_cards(monkeypatch):
    _deck(monkeypatch, [_rec("g1", "white", [
        _m(3, "a2a3", 40, cls="blunder"), _m(5, "b2b3", 30, cls="mistake"), _m(7, "c2c3", 20, cls="inaccuracy"),
    ])])
    served = set()
    state = {"rating": 1500}
    while (key := _served(state)) is not None:
        served.add(key)
        pm.record_practice_result(state, key, solved=False)
    assert served == {pm.practice_key("g1", "white", 3), pm.practice_key("g1", "white", 5)}


def test_the_same_mistake_in_two_games_is_one_canonical_card_with_games_two(monkeypatch):
    # Two games reach the same position by different move orders (the FEN differs only in its move
    # counters) and play the same move there.
    first = {**_m(9, "g1f3", 30), "fen_before": _E4 + "", "uci": "g8f6"}
    second = {**_m(11, "g1f3", 25), "fen_before": _E4.replace(" 0 1", " 3 4"), "uci": "g8f6"}
    recs = [{**_rec("g1", "black", [first]), "date": "2026.11.01"},
            {**_rec("g2", "black", [second]), "date": "2026.11.20"}]
    _deck(monkeypatch, recs)
    state = {"rating": 1500}
    puzzle = pm.next_mistake_puzzle(state, today=TODAY)
    assert puzzle["games"] == 2
    assert puzzle["key"] == pm.practice_key("g2", "black", 11)
    assert puzzle["alias_keys"] == [pm.practice_key("g1", "black", 9)]
    pm.record_practice_result(state, puzzle["key"], solved=False)
    assert pm.next_mistake_puzzle(state, today=TODAY) is None  # the copy is never a second card


def test_an_attempt_filed_under_the_copy_counts_toward_the_canonical(monkeypatch):
    first = {**_m(9, "g1f3", 30), "fen_before": _E4, "uci": "g8f6"}
    second = {**_m(11, "g1f3", 25), "fen_before": _E4.replace(" 0 1", " 3 4"), "uci": "g8f6"}
    recs = [{**_rec("g1", "black", [first]), "date": "2026.11.01"},
            {**_rec("g2", "black", [second]), "date": "2026.11.20"}]
    _deck(monkeypatch, recs)
    copy_key = pm.practice_key("g1", "black", 9)
    history = [_attempt(1, "2026-12-01"), _attempt(2, "2026-12-04"), _attempt(3, "2026-12-11")]
    state = {"rating": 1500, "practiced": {copy_key: {"history": history}}}
    assert pm.next_mistake_puzzle(state, today="2026-12-20") is None  # three in a row retired it


def test_an_alias_whose_game_left_the_history_still_counts(monkeypatch):
    both = [
        {**_rec("g1", "black", [{**_m(9, "g1f3", 30), "fen_before": _E4, "uci": "g8f6"}]), "date": "2026.11.01"},
        {**_rec("g2", "black", [{**_m(11, "g1f3", 25), "fen_before": _E4.replace(" 0 1", " 3 4"), "uci": "g8f6"}]),
         "date": "2026.11.20"},
    ]
    _deck(monkeypatch, both)
    state = {"rating": 1500}
    pm.next_mistake_puzzle(state, today=TODAY)
    copy_key = pm.practice_key("g1", "black", 9)
    state["practiced"] = {copy_key: {"history": [_attempt(1, "2026-12-09")]}}
    _deck(monkeypatch, both[1:])
    pm._DECK_CARDS.clear()
    assert pm.next_mistake_puzzle(state, today=TODAY) is None  # filed under the vanished copy: not due


def test_more_games_with_the_same_mistake_are_served_first_among_new_cards(monkeypatch):
    repeated_a = {**_m(9, "g1f3", 10), "fen_before": _E4, "uci": "g8f6"}
    repeated_b = {**_m(9, "g1f3", 10), "fen_before": _E4, "uci": "g8f6"}
    single = _m(5, "b2b3", 40, best_uci="d1e2")
    _deck(monkeypatch, [
        {**_rec("g1", "black", [repeated_a, ]), "date": "2026.11.01"},
        {**_rec("g2", "black", [repeated_b]), "date": "2026.11.02"},
        {**_rec("g3", "white", [single]), "date": "2026.11.03"},
    ])
    assert pm.next_mistake_puzzle({"rating": 800}, today=TODAY)["games"] == 2


def test_legacy_attempts_of_merged_copies_do_not_cancel_each_other(monkeypatch):
    first = {**_m(9, "g1f3", 30), "fen_before": _E4, "uci": "g8f6"}
    second = {**_m(11, "g1f3", 25), "fen_before": _E4.replace(" 0 1", " 3 4"), "uci": "g8f6"}
    _deck(monkeypatch, [{**_rec("g1", "black", [first]), "date": "2026.11.01"},
                        {**_rec("g2", "black", [second]), "date": "2026.11.20"}])
    state = {"rating": 1500, "practiced": {
        pm.practice_key("g2", "black", 11): {"successes": 1, "last": "2026-12-05T08:00:00Z"},
        pm.practice_key("g1", "black", 9): {"successes": 2, "last": "2026-12-01T08:00:00Z"},
    }}
    assert pm.next_mistake_puzzle(state, today="2026-12-20") is None


# --- dedup + recently-served (no "essentially the same puzzle" repeats) --------------------------

def test_same_best_move_over_consecutive_plies_collapses_to_one(monkeypatch):
    # The same missed move flagged over 3 plies in a row must not resurface as 3 near-identical
    # puzzles (the user's complaint). Collapse to one, keeping the most instructive (biggest swing).
    recs = [_rec("g1", "white", [
        _m(3, "a2a3", 15, best_uci="c1f4"),
        _m(5, "b2b3", 20, best_uci="c1f4"),
        _m(7, "c2c3", 10, best_uci="c1f4"),
    ])]
    monkeypatch.setattr(pm.history, "load_records", lambda **k: recs)
    cands = pm._dedup(pm._candidate_mistakes())
    assert len(cands) == 1
    assert cands[0]["win_drop"] == 20


def test_recently_served_position_is_skipped(monkeypatch):
    recs = [_rec("g1", "white", [
        _m(3, "a2a3", 20, best_uci="c1f4"),
        _m(5, "b2b3", 20, best_uci="d1e2"),
    ])]
    monkeypatch.setattr(pm.history, "load_records", lambda **k: recs)
    state = {"rating": 1500}
    first = pm.next_mistake_puzzle(state)
    pm.mark_mistake_served(state, first["key"])
    second = pm.next_mistake_puzzle(state)
    assert second["key"] != first["key"]  # a genuinely different position after serving the first


def test_mark_mistake_served_caps_and_dedupes():
    state = {}
    for i in range(30):
        pm.mark_mistake_served(state, f"k{i}")
    assert len(state["mistake_recent"]) == pm._RECENT_MAX
    assert state["mistake_recent"][-1] == "k29"  # newest kept
    pm.mark_mistake_served(state, "k29")  # re-serving moves it to the end, no dup
    assert state["mistake_recent"].count("k29") == 1


def test_hint_on_mistake_puzzle_reveals_best_from_square(monkeypatch):
    from server.web import routes_puzzles as rp
    from server.core import puzzle_session

    puzzle = {"id": "g1:white:3", "key": "g1:white:3", "source": "your_games",
              "fen": FEN, "side_to_move": "white", "best_uci": "c1f4"}
    puzzle_session.set_current(dict(puzzle))
    resp = rp.puzzle_hint(rp.PuzzleIdBody(id="g1:white:3"))
    body = json.loads(resp.body)
    assert body["from_square"] == "c1"  # the best move's origin, NOT a 400 (was the bug)
    assert body["rated"] is False


# --- opponent's preceding move (setup animation) ------------------------------------------------

# 1.e4 e5 2.Bc4 Nc6 3.Qh5 -> Black to move on ply 6; the preceding move is White's 3.Qh5.
_PGN = "1. e4 e5 2. Bc4 Nc6 3. Qh5 Nf6 *"


def _fen_after(pgn: str, n_plies: int) -> str:
    board = chess.pgn.read_game(pm.io.StringIO(pgn)).board()
    for mv in list(chess.pgn.read_game(pm.io.StringIO(pgn)).mainline_moves())[:n_plies]:
        board.push(mv)
    return board.fen()


def test_prev_move_reconstructs_opponents_move_into_the_position():
    # Player's mistake is Black's 3...Nf6 (ply 6). The setup move is White's 3.Qh5 (ply 5), and
    # playing it from prev_fen must land exactly on the mistake position (fen after 5 plies).
    prev = pm._prev_move(_PGN, 6)
    assert prev is not None
    board = chess.Board(prev["prev_fen"])
    assert board.san(chess.Move.from_uci(prev["setup_uci"])) == prev["setup_san"] == "Qh5"
    board.push_uci(prev["setup_uci"])
    assert board.fen() == _fen_after(_PGN, 5)  # setup lands on the mistake position


def test_prev_move_degrades_gracefully():
    assert pm._prev_move(None, 6) is None          # no PGN stored (older record)
    assert pm._prev_move(_PGN, 1) is None          # mistake on ply 1 -> no preceding move
    assert pm._prev_move("not a pgn {{{", 6) is None  # unparseable PGN never raises


def test_next_mistake_puzzle_attaches_setup_and_drops_pgn(monkeypatch):
    recs = [_rec("g1", "black", [_m(6, "f6g4", 30, color="black")])]
    for r in recs:
        r["pgn"] = _PGN
    monkeypatch.setattr(pm.history, "load_records", lambda **k: recs)
    chosen = pm.next_mistake_puzzle({"rating": 1500})
    assert chosen["setup_san"] == "Qh5" and chosen["setup_uci"] == "d1h5"
    assert "pgn" not in chosen  # the raw PGN is not carried into the session/response


# --- multi-solution acceptance + Glicko is never touched (route helper) --------------------------

def _engine(swing, **extra):
    m = {"win_swing": swing, "better_move_san": "Nf3", "is_engine_best": True,
         "refutation_line_san": [], "refutation_line_uci": []}
    m.update(extra)
    return lambda fen, move=None, **k: {"move": m}


def test_mistake_move_accepts_below_threshold_and_never_rates(monkeypatch):
    from server.web import routes_puzzles as rp
    from server.core import puzzle_flow, puzzle_session

    puzzle = {"id": "g1:white:3", "key": "g1:white:3", "source": "your_games",
              "fen": chess.STARTING_FEN, "accept_swing": 5.0, "side_to_move": "white"}
    prog = puzzle_session.set_current(dict(puzzle))
    monkeypatch.setattr(rp.puzzle_rating, "load_state", lambda *a, **k: {"practiced": {}})
    monkeypatch.setattr(rp.puzzle_rating, "save_state", lambda *a, **k: None)
    monkeypatch.setattr(rp, "_has_engine", lambda: True)
    # The Glicko update must NEVER run for a mistake puzzle.
    monkeypatch.setattr(rp.puzzle_rating, "record_result",
                        lambda *a, **k: pytest.fail("mistake puzzle touched Glicko"))

    # A small drop (2 < 5) is accepted and completes the puzzle.
    monkeypatch.setattr(puzzle_flow.lines, "engine_line", _engine(2.0))
    body = json.loads(rp._mistake_move(prog, "b1c3").body)
    assert body["correct"] and body["is_complete"] and body["source"] == "your_games"


def test_mistake_move_rejects_a_slip_with_refutation(monkeypatch):
    from server.web import routes_puzzles as rp
    from server.core import puzzle_flow, puzzle_session

    puzzle = {"id": "g1:white:5", "key": "g1:white:5", "source": "your_games",
              "fen": chess.STARTING_FEN, "accept_swing": 5.0, "side_to_move": "white"}
    prog = puzzle_session.set_current(dict(puzzle))
    monkeypatch.setattr(rp.puzzle_rating, "load_state", lambda *a, **k: {"practiced": {}})
    monkeypatch.setattr(rp.puzzle_rating, "save_state", lambda *a, **k: None)
    monkeypatch.setattr(rp, "_has_engine", lambda: True)
    monkeypatch.setattr(puzzle_flow.lines, "engine_line",
                        _engine(30.0, refutation_line_uci=["h1h7"], refutation_line_san=["Qxh7"]))
    body = json.loads(rp._mistake_move(prog, "g2g4").body)
    assert not body["correct"] and body["can_retry"]
    assert body["refutation_uci"] == ["h1h7"]


# --- whose games count (issue #14) --------------------------------------------------------------

def _write_history(tmp_path, recs):
    (tmp_path / "history").mkdir()
    with open(tmp_path / "history" / "games.jsonl", "w", encoding="utf-8") as fh:
        for r in recs:
            fh.write(json.dumps({**r, "analyzed_at": "2026-01-01T00:00:00"}) + "\n")


def test_no_identity_configured_uses_all_history(monkeypatch, tmp_path):
    # No username set -> my_player_id() is "me" and nothing is stored under "me". The records keyed
    # by the raw handle must still become puzzles, not an empty "From your games".
    monkeypatch.setattr(pm.history, "my_player_id", _REAL_MY_PLAYER_ID)
    monkeypatch.setattr(pm.history, "identity_configured", _REAL_IDENTITY_CONFIGURED)
    monkeypatch.setattr(pm.history.config, "USERNAME", "")
    monkeypatch.setattr(pm.history.config, "USERNAME_ALIASES", [])
    _write_history(tmp_path, [{**_rec("g1", "white", [_m(3, "a2a3", 30)]),
                               "player_id": "DJH_24", "player_name": "DJH_24",
                               "platform": "chesscom"}])
    cands = pm._candidate_mistakes(str(tmp_path))
    assert [c["game_id"] for c in cands] == ["g1"]


def test_identity_configured_filters_to_my_handles(monkeypatch, tmp_path):
    # With a handle set, only games that resolve to the user count, including ones stored under the
    # raw handle before it was configured; an opponent-side review is excluded.
    monkeypatch.setattr(pm.history, "my_player_id", _REAL_MY_PLAYER_ID)
    monkeypatch.setattr(pm.history, "identity_configured", _REAL_IDENTITY_CONFIGURED)
    monkeypatch.setattr(pm.history.config, "USERNAME", "DJH_24")
    monkeypatch.setattr(pm.history.config, "USERNAME_ALIASES", [])
    _write_history(tmp_path, [
        {**_rec("g1", "white", [_m(3, "a2a3", 30)]),
         "player_id": "DJH_24", "player_name": "DJH_24", "platform": "chesscom"},
        {**_rec("g2", "black", [_m(4, "a7a6", 30)]),
         "player_id": "someone_else", "player_name": "someone_else", "platform": "chesscom"},
    ])
    cands = pm._candidate_mistakes(str(tmp_path))
    assert [c["game_id"] for c in cands] == ["g1"]
