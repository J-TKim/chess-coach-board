"""Time per move from PGN [%clk] clocks: seconds spent, rushed mistakes, the time-usage summary and
the coach-summary sentence. Engine-free: the position evaluator is faked so chosen plies become
blunders, and every PGN is synthetic (knight shuffles with hand-picked clocks)."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from server import config, mcp_server
from server.core import analysis_cache, game_analysis, history
from server.core import session as session_mod
from server.core.evaluation import is_rushed, time_control_clock
from server.core.session import ReviewSession
from server.web.app import create_app

_SHUFFLE = (("Nf3", "Nf6"), ("Ng1", "Ng8"))


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "PLAYER_ELO", None)
    monkeypatch.setattr(config, "USERNAME", "")
    monkeypatch.setattr(config, "USERNAME_ALIASES", [])


def _fake_eval(monkeypatch, blunder_plies: set[int] = frozenset()) -> None:
    # The position after a blunder ply looks great for the opponent (80%), so that move drops 30%.
    def fake(board, *, depth):
        win = 80.0 if board.ply() in blunder_plies else 50.0
        return game_analysis._PosEval(win_stm=win, cp_stm=0.0, best_pv_uci=[], is_terminal=False)

    monkeypatch.setattr(game_analysis, "_evaluate_position", fake)


def _clk(seconds: float) -> str:
    minutes, secs = divmod(seconds, 60)
    hours, minutes = divmod(int(minutes), 60)
    return f"{hours}:{minutes:02d}:{secs:04.1f}"


def _pgn(white: list, black: list, tc: str | None = "900+10") -> str:
    headers = '[Event "Casual game"]\n[White "alice"]\n[Black "bob"]\n[Result "*"]\n'
    if tc is not None:
        headers += f'[TimeControl "{tc}"]\n'
    tokens = []
    for i, w in enumerate(white):
        white_san, black_san = _SHUFFLE[i % 2]
        tokens.append(f"{i + 1}. {white_san}" + (f" {{[%clk {_clk(w)}]}}" if w is not None else ""))
        if i < len(black):
            b = black[i]
            tokens.append(f"{i + 1}... {black_san}" + (f" {{[%clk {_clk(b)}]}}" if b is not None else ""))
    return headers + "\n" + " ".join(tokens) + " *\n"


def _clocks(spents: list[float], base: float, inc: float) -> list[float]:
    out, clock = [], base
    for s in spents:
        clock = clock - s + inc
        out.append(clock)
    return out


def _analyze(monkeypatch, pgn: str, player: str, blunder_plies: set[int] = frozenset()) -> ReviewSession:
    _fake_eval(monkeypatch, blunder_plies)
    return game_analysis.analyze_game(pgn, player=player, depth=1)


# --- seconds spent per move ---------------------------------------------------------------------

def test_seconds_spent_adds_increment_and_uses_base_for_first_move_for_both_colours(monkeypatch):
    pgn = _pgn([905, 890, 880], [908, 870, 875], tc="900+10")
    white = _analyze(monkeypatch, pgn, "white")
    black = _analyze(monkeypatch, pgn, "black")
    # First move: 900 base - clock + 10 increment; later moves: own previous clock - clock + 10.
    assert [m.seconds_spent for m in white.all_moves] == [5.0, 25.0, 20.0]
    assert [m.seconds_spent for m in black.all_moves] == [2.0, 48.0, 5.0]
    assert [m.clock_after for m in black.all_moves] == [908.0, 870.0, 875.0]


def test_missing_clocks_leave_every_time_field_empty(monkeypatch):
    pgn = _pgn([None] * 12, [None] * 12)
    sess = _analyze(monkeypatch, pgn, "white", blunder_plies={7})
    summary = session_mod.summarize_session(sess)
    assert [m.seconds_spent for m in sess.all_moves] == [None] * 12
    (mistake,) = summary["mistakes"]
    assert mistake["seconds_spent"] is None and mistake["clock_after"] is None
    assert mistake["rushed"] is False
    assert summary["time_usage"] is None
    monkeypatch.setattr(session_mod, "_SESSION", sess)
    assert TestClient(create_app()).get("/api/session").json()["time_view"] is None
    assert "clock left" not in summary["coach_summary"]


@pytest.mark.parametrize(
    "tc, expected",
    [
        ("", None),
        ("0", None),
        ("2.5", 2.5),
        ("1/86400", None),
        ("-", None),
        ("600+bad", 600.0),
        ("600+5", 600.0),
        ("600", 600.0),
    ],
)
def test_history_time_control_base(tc, expected):
    assert history._time_control_base(tc) == expected


def test_full_clock_rejects_a_malformed_increment():
    assert time_control_clock("600+bad") is None


@pytest.mark.parametrize("tc", [None, "-", "?", "1/259200", "abc+5"])
def test_no_usable_time_control_never_flags_rushed_and_omits_time_usage(monkeypatch, tc):
    pgn = _pgn([898, 896, 894, 892], [898, 896, 894, 892], tc=tc)
    sess = _analyze(monkeypatch, pgn, "white", blunder_plies={3})
    summary = session_mod.summarize_session(sess)
    # Without a base clock the first move's think time is unknown.
    assert sess.all_moves[0].seconds_spent is None
    (mistake,) = summary["mistakes"]
    assert mistake["seconds_spent"] == 2.0 and mistake["clock_after"] == 896.0
    assert mistake["rushed"] is False
    assert summary["time_usage"] is None
    assert session_mod.time_view(sess, summary["time_usage"]) is None


# --- rushed flag ---------------------------------------------------------------------------------

@pytest.mark.parametrize(
    "spent, clock_after, base, expected",
    [
        (8.0, 880.0, 900.0, True),
        (10.0, 451.0, 900.0, True),
        (10.1, 880.0, 900.0, False),
        (8.0, 450.0, 900.0, False),
        (None, 880.0, 900.0, False),
        (8.0, None, 900.0, False),
        (8.0, 880.0, None, False),
    ],
)
def test_is_rushed_thresholds(spent, clock_after, base, expected):
    assert is_rushed(spent, clock_after, base) is expected


def test_rushed_flag_on_mistakes(monkeypatch):
    # White: 9 s with plenty left (rushed), a 60 s think (not rushed), 8 s on a low clock (not rushed).
    white = [905, 906, 856, 400, 402]
    black = [905, 900, 895, 890, 885]
    pgn = _pgn(white, black, tc="900+10")
    sess = _analyze(monkeypatch, pgn, "white", blunder_plies={3, 5, 9})
    mistakes = session_mod.summarize_session(sess)["mistakes"]
    assert [
        (m["move_number"], m["seconds_spent"], m["clock_after"], m["rushed"]) for m in mistakes
    ] == [
        (2, 9.0, 906.0, True),
        (3, 60.0, 856.0, False),
        (5, 8.0, 402.0, False),
    ]


def test_black_rushed_mistake(monkeypatch):
    pgn = _pgn([905, 900, 895], [908, 910, 870], tc="900+10")
    sess = _analyze(monkeypatch, pgn, "black", blunder_plies={4})
    (mistake,) = session_mod.summarize_session(sess)["mistakes"]
    assert (mistake["color"], mistake["move_number"]) == ("black", 2)
    assert (mistake["seconds_spent"], mistake["clock_after"], mistake["rushed"]) == (8.0, 910.0, True)


def test_rushed_and_time_trouble_do_not_overlap(monkeypatch):
    # Move 2 is fast with a full clock (rushed); move 4 is fast on 30 s left (time trouble).
    white = [895, 897, 28, 30, 35]
    black = [895, 890, 885, 880, 875]
    pgn = _pgn(white, black, tc="900+10")
    sess = _analyze(monkeypatch, pgn, "white", blunder_plies={3, 7})
    mistakes = session_mod.summarize_session(sess)["mistakes"]
    assert [(m["move_number"], m["rushed"]) for m in mistakes] == [(2, True), (4, False)]
    record = history.build_game_record(sess, config.DATA_DIR)
    assert [("time_trouble" in m["motifs"]) for m in record["mistakes"]] == [False, True]


# --- time-usage summary --------------------------------------------------------------------------

def test_time_usage_summary_values(monkeypatch):
    # 600+5. Moves 1-9 take 5 s; moves 10-40 alternate 10 s (even) / 2 s (odd); moves 41-42 take 65 s.
    spents = [5.0] * 9 + [10.0 if n % 2 == 0 else 2.0 for n in range(10, 41)] + [65.0, 65.0]
    white = _clocks(spents, 600.0, 5.0)
    black = [600.0] * len(spents)
    sess = _analyze(monkeypatch, _pgn(white, black, tc="600+5"), "white")
    assert [m.seconds_spent for m in sess.all_moves] == spents
    usage = session_mod.summarize_session(sess)["time_usage"]
    assert usage == {
        "checkpoints": [
            {"move_number": 10, "clock_after": 595.0},
            {"move_number": 20, "clock_after": 585.0},
            {"move_number": 30, "clock_after": 575.0},
            {"move_number": 40, "clock_after": 565.0},
        ],
        "base_used_percent": 25.8,
        "median_seconds_spent": 5.0,
        "avg_seconds_spent": 8.7,
        "rushed_middlegame_moves": 31,
        "middlegame_moves": 31,
    }
    view = session_mod.time_view(sess, usage)
    assert len(view.pop("moves")) == len(spents)
    assert view == {
        "checkpoints": [
            {"text": "Move 10 · 9:55 left"},
            {"text": "Move 20 · 9:45 left"},
            {"text": "Move 30 · 9:35 left"},
            {"text": "Move 40 · 9:25 left"},
        ],
        "rushed_seconds": 10.0,
        "bar_cap_seconds": 60.0,
        "legend": {
            "scale": "Bar height = seconds per move (60s cap) · dashed line = 10s",
            "classes": ["blunder", "mistake", "inaccuracy"],
            "rushed": "Top mark = rushed (10s or less with over 50% of the base time left)",
        },
        "summary_text": "Base time used 26% · median 5.0s per move · rushed in moves 10–40: 31 of 31",
    }


def test_time_usage_short_planned_game_and_never_negative_usage(monkeypatch):
    # 900+10 with 4 s moves: the clock grows, so none of the base is used up.
    spents = [4.0] * 11
    white = [900.0] * 11
    black = _clocks(spents, 900.0, 10.0)
    sess = _analyze(monkeypatch, _pgn(white, black, tc="900+10"), "black")
    usage = session_mod.time_usage(sess)
    assert [(c["move_number"], c["clock_after"]) for c in usage["checkpoints"]] == [
        (10, 960.0), (20, None), (30, None), (40, None),
    ]
    assert usage["base_used_percent"] == 0.0
    assert usage["median_seconds_spent"] == 4.0 and usage["avg_seconds_spent"] == 4.0
    assert (usage["rushed_middlegame_moves"], usage["middlegame_moves"]) == (2, 2)


def test_15_plus_10_plan_moves_and_display_text(monkeypatch):
    spents = [9.0] * 9 + [4.2] + [40.0] * 10 + [42.0] * 10
    black = _clocks(spents, 900, 10)
    sess = _analyze(monkeypatch, _pgn([900] * 30, black), "black")
    usage = session_mod.time_usage(sess)
    assert usage["checkpoints"] == [
        {"move_number": 10, "clock_after": 914.8, "plan": 840, "status": "fast"},
        {"move_number": 20, "clock_after": 614.8, "plan": 600, "status": "on plan"},
        {"move_number": 30, "clock_after": 294.8, "plan": 360, "status": "slow"},
        {"move_number": 40, "clock_after": None, "plan": 180, "status": "game ended"},
    ]
    view = session_mod.time_view(sess, usage)
    assert view["checkpoints"] == [
        {"status": "fast", "text": "Move 10 · 15:14 left · plan 14:00 · fast"},
        {"status": "on plan", "text": "Move 20 · 10:14 left · plan 10:00 · on plan"},
        {"status": "slow", "text": "Move 30 · 4:54 left · plan 6:00 · slow"},
        {"status": "game ended", "text": "Move 40 · plan 3:00 · game ended"},
    ]
    assert view["summary_text"] == "Base time used 67% · median 40.0s per move · rushed in moves 10–40: 1 of 21"
    moves = view["moves"]
    assert [m["ply"] for m in moves] == list(range(2, 61, 2))
    assert [m["move_number"] for m in moves] == list(range(1, 31))
    assert [m["seconds_spent"] for m in moves] == spents
    assert [m["clock_after"] for m in moves] == pytest.approx(black)
    assert [m["rushed"] for m in moves] == [True] * 10 + [False] * 20
    assert moves[9]["label"] == "Move 10 · 4.2s · 15:14 left"


@pytest.mark.parametrize("left, status", [(900.1, "fast"), (900, "on plan"), (780, "on plan"), (779.9, "slow")])
def test_plan_tolerance_at_move_ten(monkeypatch, left, status):
    sess = _analyze(monkeypatch, _pgn([900] * 9 + [left], [900] * 10), "white")
    assert session_mod.time_usage(sess)["checkpoints"][0]["status"] == status


def test_ten_plus_zero_only_lists_observed_checkpoints_without_a_plan(monkeypatch):
    sess = _analyze(monkeypatch, _pgn([570] * 12, [595] * 12, tc="600+0"), "white")
    usage = session_mod.time_usage(sess)
    assert usage["checkpoints"] == [{"move_number": 10, "clock_after": 570}]
    assert session_mod.time_view(sess, usage)["checkpoints"] == [{"text": "Move 10 · 9:30 left"}]


def test_middlegame_summary_requires_over_half_the_base_left(monkeypatch):
    white = [600] * 9 + [590, 302, 300, 299]
    sess = _analyze(monkeypatch, _pgn(white, [600] * len(white), tc="600+0"), "white")
    usage = session_mod.time_usage(sess)
    view = session_mod.time_view(sess, usage)
    assert [move["rushed"] for move in view["moves"][9:]] == [True, False, False, False]
    assert view["summary_text"].endswith("rushed in moves 10–40: 1 of 4")
    assert (usage["rushed_middlegame_moves"], usage["middlegame_moves"]) == (1, 4)


def test_partial_clocks_distinguish_missing_readings_from_game_end(monkeypatch):
    sess = _analyze(monkeypatch, _pgn([None] * 10 + [822], [890] * 11), "white")
    usage = session_mod.time_usage(sess)
    assert [c["move_number"] for c in usage["checkpoints"]] == [20, 30, 40]
    assert all(c["status"] == "game ended" for c in usage["checkpoints"])
    view = session_mod.time_view(sess, usage)
    assert view["moves"] == [
        {"ply": 21, "move_number": 11, "clock_after": 822.0, "seconds_spent": None,
         "rushed": False, "label": "Move 11 · 13:42 left"},
    ]
    assert view["summary_text"] == "Base time used 9% · median unavailable · rushed in moves 10–40: 0 of 0"


def test_session_route_serves_move_times_and_clock_plan(monkeypatch):
    sess = _analyze(monkeypatch, _pgn([900] * 9 + [902], [895] * 10), "white", {19})
    monkeypatch.setattr(session_mod, "_SESSION", sess)
    response = TestClient(create_app()).get("/api/session")
    assert response.status_code == 200
    summary = response.json()
    assert summary["time_usage"]["checkpoints"][0] == {
        "move_number": 10, "clock_after": 902, "plan": 840, "status": "fast",
    }
    view = summary["time_view"]
    assert view["rushed_seconds"] == 10
    assert view["bar_cap_seconds"] == 60
    assert view["checkpoints"][0] == {"status": "fast", "text": "Move 10 · 15:02 left · plan 14:00 · fast"}
    assert view["moves"][-1] == {
        "ply": 19, "move_number": 10, "seconds_spent": 8, "clock_after": 902,
        "rushed": True, "label": "Move 10 · 8.0s · 15:02 left",
    }
    assert view["summary_text"] == "Base time used 0% · median 10.0s per move · rushed in moves 10–40: 1 of 1"
    assert summary["mistakes"][0]["ply"] == 19 and summary["mistakes"][0]["rushed"]


def test_mcp_analyze_game_returns_only_compact_clock_data(monkeypatch):
    _fake_eval(monkeypatch, {19})
    monkeypatch.setattr(session_mod, "_SESSION", None)
    monkeypatch.setattr(mcp_server.web_runner, "open_board_once", lambda: None)
    monkeypatch.setattr(config, "lan_board_url", lambda: None)
    summary = mcp_server.analyze_game(_pgn([900] * 10, [895] * 10), player="white")
    web_fields = {"time_view", "moves", "text", "label", "summary_text", "legend", "rushed_seconds", "bar_cap_seconds"}
    for record in (summary, *summary["mistakes"]):
        assert web_fields.isdisjoint(record)
    assert summary["time_usage"] == {
        "checkpoints": [
            {"move_number": 10, "clock_after": 900, "plan": 840, "status": "on plan"},
            {"move_number": 20, "clock_after": None, "plan": 600, "status": "game ended"},
            {"move_number": 30, "clock_after": None, "plan": 360, "status": "game ended"},
            {"move_number": 40, "clock_after": None, "plan": 180, "status": "game ended"},
        ],
        "base_used_percent": 0,
        "median_seconds_spent": 10,
        "avg_seconds_spent": 10,
        "rushed_middlegame_moves": 1,
        "middlegame_moves": 1,
    }


# --- coach summary ---------------------------------------------------------------------------------

def test_coach_summary_counts_rushed_mistakes(monkeypatch, tmp_path):
    white = [905, 906, 850, 852, 853]
    black = [905, 900, 895, 890, 885]
    sess = _analyze(monkeypatch, _pgn(white, black, tc="900+10"), "white", blunder_plies={3, 5, 7})
    text = history.coach_summary(sess, str(tmp_path))
    assert text.endswith(
        "2 of 3 flagged moves were played in 10s or less with over 50% of your clock left."
    )

    sess = _analyze(monkeypatch, _pgn([905, 906, 850], [905, 900, 895], tc="900+10"), "white", {3})
    text = history.coach_summary(sess, str(tmp_path))
    assert text.endswith(
        "1 of 1 flagged move was played in 10s or less with over 50% of your clock left."
    )


def test_coach_summary_has_no_rushed_sentence_for_slow_mistakes(monkeypatch, tmp_path):
    white = [905, 880, 850]
    black = [905, 900, 895]
    sess = _analyze(monkeypatch, _pgn(white, black, tc="900+10"), "white", blunder_plies={3})
    assert "clock left" not in history.coach_summary(sess, str(tmp_path))


# --- stored sessions from before the time fields --------------------------------------------------

def test_older_stored_session_without_clock_fields_still_summarises(monkeypatch):
    sess = _analyze(monkeypatch, _pgn([905, 906, 850], [905, 900, 895]), "white", {3})
    stored = sess.model_dump()
    for move in stored["all_moves"] + stored["mistakes"]:
        for key in ("clock_after", "opp_clock", "seconds_spent"):
            move.pop(key)
    restored = analysis_cache.restore(stored)
    summary = session_mod.summarize_session(restored)
    (mistake,) = summary["mistakes"]
    assert (mistake["seconds_spent"], mistake["clock_after"], mistake["rushed"]) == (None, None, False)
    assert summary["time_usage"] is None
    assert session_mod.time_view(restored, summary["time_usage"]) is None
