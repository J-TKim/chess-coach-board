"""Puzzle selection + move validation (engine-free).

`validate_step` is pinned with hand-built FENs including the mate-in-1 leaf branch tolerance;
selection is checked against a controlled in-memory pool (the real baseline is monkeypatched out)
for rating-band, theme, seen-exclusion, the per-user seeded-shuffle behaviour and the mixes of Tactics and Defense.
"""
from __future__ import annotations

import random
from collections import Counter

import chess
import pytest

from server import config
from server.core import puzzles


@pytest.fixture(autouse=True)
def _no_network_downloads(monkeypatch):
    """next_puzzle now triggers a background shard warm-up; keep these unit tests network-free and
    baseline-only (no downloaded pool) so selection behaviour is deterministic."""
    monkeypatch.setattr(puzzles.puzzle_shards, "ensure_all_bands", lambda *a, **k: None)
    monkeypatch.setattr(puzzles, "_downloaded_pool", lambda: [])
    merged_pool = puzzles._merged_pool  # cached; the tests below replace its two parts, or itself
    merged_pool.cache_clear()
    yield
    merged_pool.cache_clear()


# --- validate_step --------------------------------------------------------------------------

# Back-rank position: after the setup move ...Kg8, BOTH Ra8# and Rb8# are legal mates (the
# f7/g7/h7 pawns box the king in), so the mate-leaf branch must accept either.
MATE_PUZZLE = {
    "id": "m1",
    "fen": "7k/5ppp/8/8/8/8/8/RR4K1 b - - 0 1",
    "moves": ["h8g8", "a1a8"],
    "rating": 1000,
    "rd": 50,
    "themes": ["backRankMate", "mate", "mateIn1"],
}

# A multi-move line (move equality only; later plies need not be legal from the replayed prefix).
MULTI_PUZZLE = {
    "id": "x1",
    "fen": "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
    "moves": ["e2e4", "e7e5", "g1f3", "b8c6"],
    "rating": 1200,
    "rd": 50,
    "themes": ["opening"],
}


def test_validate_step_correct_completes():
    r = puzzles.validate_step(MATE_PUZZLE, 1, "a1a8")
    assert r["correct"] and r["is_complete"]


def test_validate_step_mate_leaf_accepts_alternative_mate():
    # Not the stored move, but a legal checkmate at the final ply -> accepted.
    r = puzzles.validate_step(MATE_PUZZLE, 1, "b1b8")
    assert r["correct"] and r["is_complete"]


def test_validate_step_rejects_wrong_move():
    r = puzzles.validate_step(MATE_PUZZLE, 1, "g1f1")
    assert not r["correct"]
    assert r["expected_uci"] == "a1a8"


def test_validate_step_intermediate_returns_forced_reply():
    r = puzzles.validate_step(MULTI_PUZZLE, 1, "e7e5")
    assert r["correct"] and not r["is_complete"]
    assert r["opponent_reply_uci"] == "g1f3"


def test_validate_step_final_move_of_multi_line():
    r = puzzles.validate_step(MULTI_PUZZLE, 3, "b8c6")
    assert r["correct"] and r["is_complete"]


# --- selection ------------------------------------------------------------------------------

def _pool():
    out = []
    for i in range(20):
        out.append({
            "id": f"p{i}",
            "fen": "8/8/8/8/8/8/8/8 w - - 0 1",
            "moves": ["a1a2", "a8a7"],
            "rating": 1000,
            "rd": 50,
            "themes": ["fork"] if i % 2 == 0 else ["pin"],
        })
    # An out-of-band puzzle that must never be chosen for a 1000 target.
    out.append({"id": "far", "fen": "8/8/8/8/8/8/8/8 w - - 0 1", "moves": ["a1a2"],
                "rating": 2600, "rd": 50, "themes": ["fork"]})
    return out


def test_selection_respects_rating_band(monkeypatch):
    monkeypatch.setattr(puzzles, "_baseline", lambda: _pool())
    for seed in range(8):
        p = puzzles.next_puzzle(1000, seed=seed)
        assert p["id"] != "far"  # the 2600 puzzle is far outside the 1000 band


def test_selection_theme_filter(monkeypatch):
    monkeypatch.setattr(puzzles, "_baseline", lambda: _pool())
    p = puzzles.next_puzzle(1000, themes=["pin"], seed=3)
    assert "pin" in p["themes"]


def test_selection_excludes_seen(monkeypatch):
    monkeypatch.setattr(puzzles, "_baseline", lambda: _pool())
    first = puzzles.next_puzzle(1000, seed=5)["id"]
    second = puzzles.next_puzzle(1000, seed=5, exclude={first})["id"]
    assert second != first


def test_seeded_shuffle_is_deterministic_per_seed_and_varies_across_seeds(monkeypatch):
    monkeypatch.setattr(puzzles, "_baseline", lambda: _pool())
    # Deterministic: same seed -> same pick.
    assert puzzles.next_puzzle(1000, seed=7)["id"] == puzzles.next_puzzle(1000, seed=7)["id"]
    # Varies: across many seeds we see more than one distinct first pick.
    picks = {puzzles.next_puzzle(1000, seed=s)["id"] for s in range(12)}
    assert len(picks) > 1


def test_side_to_move_is_after_the_setup_move(monkeypatch):
    monkeypatch.setattr(puzzles, "_baseline", lambda: [MATE_PUZZLE])
    p = puzzles.next_puzzle(1000, seed=0)
    # FEN is black-to-move; after ...Kg8 the solver (White) is on move.
    assert p["side_to_move"] == "white"


# --- the mixes of Tactics and Defense --------------------------------------------------------

# One line for each kind of first move: the opponent's move, then the solver's.
LINES = {
    "quiet move": ("4k3/8/8/8/8/8/4P3/4K3 b - - 0 1", "e8d8 e1d2"),
    "capture": ("6k1/1p6/2n5/1B6/8/8/8/6K1 b - - 0 1", "g8f8 b5c6"),
    "check": ("5k2/8/8/8/8/8/8/R5K1 b - - 0 1", "f8e8 a1a8"),
}
# The same for Defense: the opponent's move gives check or makes a new threat, here to the knight.
THREATS = {
    "quiet move": ("6k1/8/8/3r4/8/8/8/1N4K1 b - - 0 1", "d5b5 b1c3"),
    "out of check": ("r5k1/8/8/8/8/8/8/6K1 b - - 0 1", "a8a1 g1g2"),
    "capture": ("r5k1/8/8/8/8/8/1B6/6K1 b - - 0 1", "a8a1 b2a1"),
    "check": ("1r6/8/k7/8/8/8/6B1/6K1 b - - 0 1", "b8b1 g2f1"),
}
# Much like in the real database, two of three puzzles start with a check and openings with a quiet move are rare.
SIZES = {
    "quiet move, opening": 30, "quiet move, middlegame": 270, "quiet move, endgame": 90,
    "out of check, opening": 30, "out of check, middlegame": 90, "out of check, endgame": 90,
    "capture, opening": 130, "capture, middlegame": 130, "capture, endgame": 70,
    "check, opening": 130, "check, middlegame": 900, "check, endgame": 350,
}
ONLY_CAPTURES_IN_ENDGAMES = {"kind": {"capture": 1}, "phase": {"endgame": 1}}


def mixed_pool(rating=1500, scale=1, lines=LINES, themes=("fork", "defensiveMove")):
    """Made-up puzzles of all groups of these lines. Each id starts with its group."""
    pool = []
    for group, size in SIZES.items():
        kind, phase = group.split(", ")
        if kind in lines:
            fen, line = lines[kind]
            pool += [
                {"id": f"{group}, {rating}-{i}", "fen": fen, "moves": line.split(), "rating": rating, "rd": 50,
                 "themes": [*themes, phase]}
                for i in range(size // scale)
            ]
    return pool


def defense_pool(rating=1500, scale=1):
    """The puzzles of Defense do not carry its tag. Those that do carry it are here without a threat."""
    tagged = [{**puzzle, "id": f"tagged, {puzzle['id']}"} for puzzle in mixed_pool(rating, max(scale, 10))]
    return tagged + mixed_pool(rating, scale, THREATS, themes=["fork"])


def first_of_the_shuffle(pool, seed, seen=(), group=""):
    """The rule without a mix: shuffle the unseen puzzles with the seed and take the first one. With `group`,
    the first one of that group, or of those groups."""
    seen = set(seen)
    order = [puzzle["id"] for puzzle in pool if puzzle["id"] not in seen]
    random.Random(seed).shuffle(order)
    return next(puzzle_id for puzzle_id in order if puzzle_id.startswith(group))


@pytest.mark.parametrize("fen, line, kind", [
    pytest.param(*LINES["quiet move"], "quiet move", id="quiet"),
    pytest.param("4k3/8/8/8/8/8/8/4K2R b K - 0 1", "e8d7 e1g1", "quiet move", id="castling"),
    pytest.param("8/P3k3/8/8/8/8/8/6K1 b - - 0 1", "e7d6 a7a8q", "quiet move", id="quiet promotion"),
    pytest.param(*LINES["capture"], "capture", id="capture"),
    pytest.param("4k3/3p4/8/4P3/8/8/8/4K3 b - - 0 1", "d7d5 e5d6", "capture", id="en passant"),
    pytest.param(*LINES["check"], "check", id="check"),
    pytest.param("6k1/8/8/7p/8/8/8/6KR b - - 0 1", "g8h8 h1h5", "check", id="capture that gives check"),
    pytest.param("5k2/P7/8/8/8/8/8/6K1 b - - 0 1", "f8e8 a7a8q", "check", id="promotion that gives check"),
    # The setup move gives check: a quiet way out is a kind of its own, a check or a capture keeps its kind.
    pytest.param(*THREATS["out of check"], "out of check", id="in check, the king steps away"),
    pytest.param("r5k1/8/8/8/8/8/3B4/6K1 b - - 0 1", "a8a1 d2e1", "out of check", id="in check, a piece steps between"),
    pytest.param(*THREATS["capture"], "capture", id="in check, capture"),
    pytest.param(*THREATS["check"], "check", id="in check, check"),
])
def test_the_kind_of_a_puzzle_is_the_kind_of_its_first_move(fen, line, kind):
    setup, first = line.split()
    board = chess.Board(fen)
    board.push_uci(setup)
    assert puzzles.move_kind(board, board.parse_uci(first)) == ("quiet move" if kind == "out of check" else kind)
    assert puzzles._first_move_kind(fen, (setup, first)) == kind


# The first move is the opponent's.
@pytest.mark.parametrize("colour", ["white", "black"])
@pytest.mark.parametrize("fen, line, dealt", [
    *(pytest.param(*line, True, id=f"threat, {kind}") for kind, line in THREATS.items()),
    *(pytest.param(*line, False, id=f"no threat, {kind}") for kind, line in LINES.items()),
    pytest.param("3r2k1/8/8/8/8/8/3P1PPP/6K1 b - - 0 1", "d8e8 g2g3", True, id="mate in one threatened"),
    pytest.param("6k1/8/8/1r6/8/8/8/1N4K1 b - - 0 1", "g8f8 b1c3", False, id="the threat was there before"),
    pytest.param("6k1/8/8/3r4/8/8/1P6/6K1 b - - 0 1", "d5b5 b2b3", False, id="only a pawn attacked"),
    pytest.param("6k1/8/8/3r4/8/8/3N4/1N4K1 b - - 0 1", "d5b5 b1c3", False, id="a protected piece attacked"),
    # Black takes a pawn and attacks the knight.
    pytest.param("6k1/8/8/1P1r4/8/8/4B3/1N4K1 b - - 0 1", "d5b5 b1c3", True, id="capture, the knight steps away"),
    pytest.param("6k1/8/8/1P1r4/8/8/4B3/1N4K1 b - - 0 1", "d5b5 e2b5", False, id="taking back"),
    pytest.param("4k3/8/8/1P1r4/8/8/4B3/1N4K1 b - - 0 1", "d5b5 e2b5", False, id="taking back with check"),
    pytest.param("6k1/8/8/3r4/8/8/4B3/1N4K1 b - - 0 1", "d5b5 e2b5", True, id="taking a piece that took nothing"),
    # Black takes with check.
    pytest.param("r5k1/8/8/8/8/8/1B6/N5K1 b - - 0 1", "a8a1 g1g2", True, id="capture with check, the king steps away"),
    pytest.param("r5k1/8/8/8/8/8/1B6/N5K1 b - - 0 1", "a8a1 b2a1", False, id="capture with check, taking back"),
    pytest.param("6k1/8/8/8/3pP3/8/5K2/8 b - e3 0 1", "d4e3 f2f3", True, id="en passant, the king steps away"),
    pytest.param("6k1/8/8/8/3pP3/8/5K2/8 b - e3 0 1", "d4e3 f2e3", False, id="en passant, taking back"),
])
def test_defense_deals_answers_to_a_check_or_a_new_threat_and_never_taking_back(monkeypatch, fen, line, dealt, colour):
    if colour == "black":
        fen, line = chess.Board(fen).mirror().fen(), line.translate(str.maketrans("12345678", "87654321"))
    board = chess.Board(fen)
    for uci in line.split():
        board.push(board.parse_uci(uci))  # an illegal move in a made-up line fails here
    puzzle = {"id": "1", "fen": fen, "moves": line.split(), "rating": 1500, "rd": 50, "themes": ["fork"]}
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: [puzzle])
    assert bool(puzzles.next_puzzle(1500, themes=["defensiveMove"], seed=1)) is dealt


UNREADABLE = [
    {"fen": chess.STARTING_FEN, "moves": ["e2e4"]}, {"fen": chess.STARTING_FEN, "moves": []}, {"fen": chess.STARTING_FEN},
    {"fen": chess.STARTING_FEN, "moves": ["e2e5", "e7e5"]}, {"fen": chess.STARTING_FEN, "moves": ["e2e4", "e7e4"]},
    {"fen": chess.STARTING_FEN, "moves": ["e2e4", "no move"]}, {"fen": "no position", "moves": ["e2e4", "e7e5"]},
    {"fen": "8/8/8/8/8/8/8/8 w - - 0 1", "moves": ["a1a2", "a8a7"]}, {"moves": ["e2e4", "e7e5"]},
    # The opponent's move gives check, but the answer cannot be played.
    {"fen": THREATS["out of check"][0], "moves": ["a8a1", "g1h1"]}, {"fen": THREATS["out of check"][0], "moves": ["a8a1"]},
]


@pytest.mark.parametrize("kind", LINES)
def test_a_puzzle_that_cannot_be_read_has_no_kind_and_is_still_served(monkeypatch, kind):
    fen, line = LINES[kind]
    rows = [{"fen": fen, "moves": line.split()}, *UNREADABLE]
    pool = [{"id": str(i), "rating": 1500, "rd": 50, "themes": [], **row} for i, row in enumerate(rows)]
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: pool)
    for seed in range(10):
        # Number 0 is the only one with a kind, so it comes first. Then each of the others comes once.
        seen = []
        for _ in pool:
            served = puzzles.next_puzzle(
                1500, seed=seed, exclude=set(seen), mix={"kind": {kind: 1}, "phase": {"opening": 1}},
            )
            seen.append(served["id"])
        assert seen[0] == "0" and len(set(seen)) == len(pool)


def test_a_defense_puzzle_that_cannot_be_read_needs_the_tag_and_comes_last(monkeypatch):
    fen, line = THREATS["quiet move"]
    rows = [{"fen": fen, "moves": line.split(), "themes": []}] + [
        {**row, "themes": themes} for themes in (["fork"], ["defensiveMove"]) for row in UNREADABLE
    ]
    pool = [{"id": str(i), "rating": 1500, "rd": 50, **row} for i, row in enumerate(rows)]
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: pool)
    tagged = {puzzle["id"] for puzzle in pool if puzzle["themes"] == ["defensiveMove"]}
    for seed in range(10):
        seen = []
        for _ in range(1 + len(tagged)):
            seen.append(puzzles.next_puzzle(1500, themes=["defensiveMove"], seed=seed, exclude=seen)["id"])
        assert seen[0] == "0" and set(seen[1:]) == tagged


@pytest.mark.parametrize("themes, pool, count, shares", [
    # 4 quiet moves : 3 captures : 3 checks, and 4 openings : 4 middlegames : 2 endgames. The 30 openings with a
    # quiet move run out on the way. From then on the middlegame gets their share, and the endgame does not.
    pytest.param(None, mixed_pool(), 800, {
        "quiet move, opening": 0.0375, "quiet move, middlegame": 0.2825, "quiet move, endgame": 0.08,
        "capture, opening": 0.12, "capture, middlegame": 0.12, "capture, endgame": 0.06,
        "check, opening": 0.12, "check, middlegame": 0.12, "check, endgame": 0.06,
    }, id="tactics"),
    # 5 quiet moves : 2 out of check : 2 captures : 1 check, the same phases, and none of the tagged ones. The openings
    # with a quiet move run out here too, and later those out of check.
    pytest.param(["defensiveMove"], defense_pool(), 600, {
        "quiet move, opening": 0.05, "quiet move, middlegame": 0.35, "quiet move, endgame": 0.1,
        "out of check, opening": 0.05, "out of check, middlegame": 0.11, "out of check, endgame": 0.04,
        "capture, opening": 0.08, "capture, middlegame": 0.08, "capture, endgame": 0.04,
        "check, opening": 0.04, "check, middlegame": 0.04, "check, endgame": 0.02,
    }, id="defense"),
])
def test_the_stream_follows_the_mix(monkeypatch, themes, pool, count, shares):
    # The seed of a player never changes. Only the list of seen puzzles grows.
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: pool)
    seen = []
    for _ in range(count):
        seen.append(puzzles.next_puzzle(1500, themes=themes, seed=7, exclude=seen)["id"])
    assert len(set(seen)) == count
    served = Counter(puzzle_id.rsplit(", ", 1)[0] for puzzle_id in seen)
    assert {group: number / count for group, number in served.items()} == pytest.approx(shares, abs=0.025)
    # The same player at the same point gets the same puzzle.
    for n in range(20):
        assert puzzles.next_puzzle(1500, themes=themes, seed=7, exclude=seen[:n])["id"] == seen[n]


@pytest.mark.parametrize("themes, width", [(None, 100), (["fork"], 100), (["defensiveMove"], 200)])
def test_the_range_starts_wider_for_defense(monkeypatch, themes, width):
    rows = [(distance, i) for distance in (-width - 1, -width, width, width + 1) for i in range(20)]
    fen, line = THREATS["quiet move"]
    pool = [
        {"id": f"{distance}, {i}", "fen": fen, "moves": line.split(), "rating": 1500 + distance, "rd": 50, "themes": ["fork"]}
        for distance, i in rows
    ]
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: pool)
    assert {puzzles.next_puzzle(1500, themes=themes, seed=seed)["rating"] - 1500 for seed in range(30)} == {-width, width}


# The mix asks for a quiet move in this phase, and only these groups of quiet moves have unseen puzzles. The first range
# holds the puzzles rated 1500. Those rated 1750 come with a wider range, and those rated 2900 only with the whole list.
@pytest.mark.parametrize("themes, make", [
    pytest.param(None, mixed_pool, id="tactics"), pytest.param(["defensiveMove"], defense_pool, id="defense"),
])
@pytest.mark.parametrize("phase, left, served, rating", [
    pytest.param("opening", ("quiet move",), "quiet move, opening", 1500, id="both fit"),
    pytest.param("opening", ("quiet move, middlegame", "quiet move, endgame", "quiet move, opening, 1750"),
                 "quiet move, middlegame", 1500, id="opening used up"),
    pytest.param("middlegame", ("quiet move, opening", "quiet move, endgame", "quiet move, middlegame, 1750"),
                 "quiet move, opening", 1500, id="middlegame used up"),
    pytest.param("opening", ("quiet move, endgame", "quiet move, opening, 1750"), "quiet move, endgame", 1500,
                 id="opening and middlegame used up"),
    pytest.param("endgame", ("quiet move, opening", "quiet move, middlegame", "quiet move, endgame, 1750"),
                 ("quiet move, opening", "quiet move, middlegame"), 1500, id="endgame used up"),
    pytest.param("opening", ("quiet move, opening, 1750", "quiet move, middlegame, 1750", "quiet move, opening, 2900"),
                 "quiet move, opening", 1750, id="used up in the first range"),
    pytest.param("opening", ("quiet move, middlegame, 1750", "quiet move, endgame, 1750", "quiet move, opening, 2900"),
                 "quiet move, middlegame", 1750, id="opening used up in the wider range"),
    pytest.param("opening", ("quiet move, endgame, 1750", "quiet move, opening, 2900"), "quiet move, endgame", 1750,
                 id="opening and middlegame used up in the wider range"),
    pytest.param("opening", ("quiet move, opening, 2900", "quiet move, endgame, 2900"), "quiet move, opening", 2900,
                 id="used up in every range"),
    pytest.param("opening", ("quiet move, endgame, 2900",), "quiet move, endgame", 2900, id="only one group in the list"),
    pytest.param("opening", (), ("out of check", "capture", "check"), 1500, id="kind used up"),
])
def test_what_is_served_when_a_group_is_used_up(monkeypatch, themes, make, phase, left, served, rating):
    pool = [puzzle for level in (1500, 1750, 2900) for puzzle in make(level, scale=10)]
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: pool)
    seen = [
        puzzle["id"] for puzzle in pool if puzzle["id"].startswith("quiet move") and not puzzle["id"].startswith(left or "-")
    ]
    near = [puzzle for puzzle in pool if puzzle["rating"] <= rating]
    for seed in range(10):
        puzzle = puzzles.next_puzzle(
            1500, themes=themes, seed=seed, exclude=seen, mix={"kind": {"quiet move": 1}, "phase": {phase: 1}},
        )
        assert puzzle["id"] == first_of_the_shuffle(near, seed, seen, served)


@pytest.mark.parametrize("left, served, rating", [
    pytest.param((", 1500", ", 1750", "tagged"), tuple(THREATS), 1500, id="the kind is given up in the first range"),
    pytest.param((", 1750", "tagged"), tuple(THREATS), 1750, id="and then in a wider range"),
    pytest.param(("tagged",), "tagged", 1500, id="no threat is left, so the tag decides"),
])
def test_defense_keeps_the_threat_before_the_kind_and_the_tag_comes_last(monkeypatch, left, served, rating):
    # The mix asks for a quiet move, and all of those are seen.
    pool = [puzzle for level in (1500, 1750) for puzzle in defense_pool(level, scale=10)]
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: pool)
    seen = [
        puzzle["id"] for puzzle in pool
        if puzzle["id"].startswith("quiet move") or not any(part in puzzle["id"] for part in left)
    ]
    # The rule by the tag shuffles only the puzzles that carry it.
    near = [
        puzzle for puzzle in pool
        if puzzle["rating"] <= rating and (served != "tagged" or "defensiveMove" in puzzle["themes"])
    ]
    mix = {"kind": {"quiet move": 1}, "phase": {"opening": 1}}
    for seed in range(10):
        puzzle = puzzles.next_puzzle(1500, themes=["defensiveMove"], seed=seed, exclude=seen, mix=mix)
        assert puzzle["id"] == first_of_the_shuffle(near, seed, seen, served)


@pytest.mark.parametrize("options", [
    pytest.param({"themes": ["fork"]}, id="theme"),
    pytest.param({"themes": ["defensiveMove"], "mix": {}}, id="defense by its tag"),
    pytest.param({"mix": {}}, id="empty mix"),
])
def test_without_a_mix_the_first_of_the_shuffle_is_served(monkeypatch, options):
    pool = mixed_pool(scale=10)
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: pool)
    seen = set()
    for _ in range(30):
        puzzle_id = puzzles.next_puzzle(1500, seed=7, exclude=seen, **options)["id"]
        assert puzzle_id == first_of_the_shuffle(pool, 7, seen)
        seen.add(puzzle_id)


@pytest.mark.parametrize("themes", [["fork"], ["fork", "defensiveMove"]])
def test_a_mix_for_other_themes_stays_with_their_tags(monkeypatch, themes):
    # Only `defensiveMove` alone is Defense. The answers to a threat do not carry these tags here.
    tagged = mixed_pool(scale=10)
    pool = tagged + [{**puzzle, "id": f"threat, {puzzle['id']}"} for puzzle in mixed_pool(1500, 10, THREATS, themes=["skewer"])]
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: pool)
    for seed in range(10):
        served = puzzles.next_puzzle(1500, themes=themes, seed=seed, mix=ONLY_CAPTURES_IN_ENDGAMES)["id"]
        assert served == first_of_the_shuffle(tagged, seed, group="capture, endgame")


# Every puzzle of the pool below fits all of these.
STREAMS = [
    pytest.param({"themes": ["fork"]}, id="theme"),
    pytest.param({"mix": {}}, id="empty mix"),
    pytest.param({"mix": ONLY_CAPTURES_IN_ENDGAMES}, id="tactics"),
    pytest.param({"themes": ["defensiveMove"], "mix": ONLY_CAPTURES_IN_ENDGAMES}, id="defense"),
    pytest.param({"themes": ["defensiveMove"], "mix": {}}, id="defense by its tag"),
]


def rated_pool(**sizes):
    """So many captures against a check, in an endgame, at each rating: `r1500=12` makes "r1500-0" to "r1500-11"."""
    fen, line = THREATS["capture"]
    return [
        {"id": f"{name}-{i}", "fen": fen, "moves": line.split(), "rating": int(name[1:]), "rd": 50,
         "themes": ["fork", "defensiveMove", "endgame"]}
        for name, size in sizes.items() for i in range(size)
    ]


@pytest.mark.parametrize("options", STREAMS)
@pytest.mark.parametrize("unseen, rating", [
    pytest.param({1500: 12, 1750: 20, 1850: 20, 1950: 20, 2900: 20}, 1500, id="enough in the first range"),
    pytest.param({1500: 11, 1750: 1, 1850: 20, 1950: 20, 2900: 20}, 1750, id="one too few"),
    pytest.param({1500: 0, 1750: 11, 1850: 1, 1950: 20, 2900: 20}, 1850, id="one step of 100 more"),
    pytest.param({1500: 3, 1750: 3, 1850: 3, 1950: 2, 2900: 1}, 2900, id="the whole list"),
    pytest.param({1500: 0, 1750: 0, 1850: 0, 1950: 0, 2900: 1}, 2900, id="the last one"),
])
def test_the_range_is_widened_until_it_holds_enough_unseen_puzzles(monkeypatch, options, unseen, rating):
    pool = rated_pool(r1500=20, r1750=20, r1850=20, r1950=20, r2900=20)
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: pool)
    seen = [puzzle["id"] for puzzle in pool if int(puzzle["id"].split("-")[1]) >= unseen[puzzle["rating"]]]
    near = [puzzle for puzzle in pool if puzzle["rating"] <= rating]
    for seed in range(10):
        served = puzzles.next_puzzle(1500, seed=seed, exclude=seen, **options)["id"]
        assert served == first_of_the_shuffle(near, seed, seen)


@pytest.mark.parametrize("options", STREAMS)
@pytest.mark.parametrize("near, first, second", [
    pytest.param(12, "r1500-11", "r1500-10", id="enough in the usual range"),
    pytest.param(11, "r1750-4", "r1750-3", id="the usual range is a wider one"),
])
def test_when_all_puzzles_are_seen_the_one_seen_longest_ago_comes_again(monkeypatch, options, near, first, second):
    pool = rated_pool(r1500=near, r1750=5, r2900=5)
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: pool)
    # The first ones seen are far away, and one is no longer in the pool.
    seen = ["gone", *(puzzle["id"] for puzzle in reversed(pool))]
    for seed in range(10):
        assert puzzles.next_puzzle(1500, seed=seed, exclude=seen, **options)["id"] == first
        later = [puzzle_id for puzzle_id in seen if puzzle_id != first] + [first]
        assert puzzles.next_puzzle(1500, seed=seed, exclude=later, **options)["id"] == second


@pytest.mark.parametrize("options", STREAMS)
def test_puzzles_with_a_high_deviation_are_served_only_when_there_are_no_others(monkeypatch, options):
    steady = rated_pool(r1500=3)
    unsteady = [{**puzzle, "id": f"unsteady, {puzzle['id']}", "rd": 500} for puzzle in steady]
    for pool, served in ((unsteady + steady, steady), (unsteady, unsteady)):
        monkeypatch.setattr(puzzles, "_merged_pool", lambda pool=pool: pool)
        seen, order = [], []
        for _ in range(6):
            puzzle_id = puzzles.next_puzzle(1500, seed=1, exclude=seen, **options)["id"]
            seen = [other for other in seen if other != puzzle_id] + [puzzle_id]
            order.append(puzzle_id)
        # When the others are used up, they start over.
        assert sorted(order[:3]) == sorted(puzzle["id"] for puzzle in served)
        assert order[3:] == order[:3]


def test_nothing_is_served_from_an_empty_list(monkeypatch):
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: rated_pool(r1500=20))
    assert puzzles.next_puzzle(1500, themes=["pin"], seed=1, exclude=["r1500-0", "gone"]) is None
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: [])
    for themes in (None, ["fork"], ["defensiveMove"]):
        assert puzzles.next_puzzle(1500, themes=themes, seed=1, exclude=["gone"]) is None


@pytest.mark.parametrize("themes, cached", [
    pytest.param(None, "_first_move_kind", id="kind"), pytest.param(["defensiveMove"], "_answers_threat", id="threat"),
])
def test_what_is_known_about_a_puzzle_is_worked_out_only_once(monkeypatch, themes, cached):
    # No puzzle fits, so each call looks at the whole pool, and 300 positions are more than a small cache holds.
    fen, line = LINES["quiet move"]
    pool = [
        {"id": str(i), "fen": fen.replace("0 1", f"0 {i}"), "moves": line.split(), "rating": 1500, "rd": 50, "themes": []}
        for i in range(1, 301)
    ]
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: pool)
    worked_out = getattr(puzzles, cached)
    puzzles.next_puzzle(1500, themes=themes, seed=1, mix=ONLY_CAPTURES_IN_ENDGAMES)
    misses = worked_out.cache_info().misses
    assert misses >= 300
    puzzles.next_puzzle(1500, themes=themes, seed=2, mix=ONLY_CAPTURES_IN_ENDGAMES)
    assert worked_out.cache_info().misses == misses


def test_the_threat_is_worked_out_last(monkeypatch):
    # It takes the longest, so it comes after the phase and the kind. Every puzzle here has a position of its own.
    groups = {"quiet move, endgame": 50, "capture, opening": 50, "quiet move, opening": 1}
    pool = []
    for group, size in groups.items():
        kind, phase = group.split(", ")
        fen, line = THREATS[kind]
        pool += [
            {"id": f"{group}, {i}", "fen": fen.replace("0 1", f"0 {500 + i}"), "moves": line.split(), "rating": 1500,
             "rd": 50, "themes": [phase]}
            for i in range(size)
        ]
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: pool)
    for cached in (puzzles._first_move_kind, puzzles._answers_threat):
        cached.cache_clear()
    mix = {"kind": {"quiet move": 1}, "phase": {"opening": 1}}
    assert puzzles.next_puzzle(1500, themes=["defensiveMove"], seed=1, mix=mix)["id"] == "quiet move, opening, 0"
    assert puzzles._first_move_kind.cache_info().misses <= 51
    assert puzzles._answers_threat.cache_info().misses == 1


# --- merged (baseline + downloaded) pool (P3) ------------------------------------------------

def test_merged_pool_includes_downloaded_and_dedupes_by_id(monkeypatch):
    monkeypatch.setattr(puzzles, "_baseline", lambda: _pool())
    extra = {"id": "dl_new", "fen": "8/8/8/8/8/8/8/8 w - - 0 1", "moves": ["a1a2"],
             "rating": 1000, "rd": 50, "themes": ["fork"]}
    dupe = dict(_pool()[0])  # same id as a baseline puzzle
    monkeypatch.setattr(puzzles, "_downloaded_pool", lambda: [extra, dupe])
    ids = [p["id"] for p in puzzles._merged_pool()]
    assert "dl_new" in ids                 # downloaded puzzle surfaces
    assert ids.count(dupe["id"]) == 1      # the duplicate id appears once


# --- weakness themes (P3) --------------------------------------------------------------------

def test_weakness_themes_from_puzzle_stats():
    state = {"by_theme": {"fork": {"seen": 10, "solved": 3},   # 30% -> weak
                          "pin": {"seen": 10, "solved": 9},    # 90% -> strong
                          "skewer": {"seen": 2, "solved": 0}}}  # too few samples
    themes = puzzles.weakness_themes(state)
    assert "fork" in themes
    assert "pin" not in themes and "skewer" not in themes


def _engine(motif, rank, subs=()):
    return {"motif": motif, "source": "engine", "rank": rank, "subs": list(subs)}


def test_weakness_themes_maps_ranked_engine_themes(monkeypatch):
    from server.core import history
    monkeypatch.setattr(history, "get_my_profile", lambda *a, **k: {
        "recent": {"games": 20,  # enough analysed games that motif weaknesses are trusted
                   "top_motifs": [
                       # missed_tactic maps through its costliest mappable sub-type (capture has none).
                       _engine("missed_tactic", 1, subs=("capture", "pin", "fork")),
                       _engine("allowed_mate", 2, subs=("back_rank",)),
                       _engine("delayed_material", 3),  # no clean puzzle theme -> dropped
                       _engine("king_safety", 6),  # ranked, but below the top 5 -> not a weakness
                       _engine("hung_piece", None),  # not enough data -> not a weakness yet
                       {"motif": "no_tactical_motif", "source": "engine", "rank": None},
                       {"motif": "static_estimate", "source": "static", "rank": None},
                   ]}})
    assert puzzles.weakness_themes({}) == ["pin", "backRankMate"]


def test_weakness_themes_ignore_static_motif_counts(monkeypatch):
    # The old count >= 2 floor on static motifs is gone: unranked lines never bias selection.
    from server.core import history
    monkeypatch.setattr(history, "get_my_profile", lambda *a, **k: {
        "recent": {"games": 20, "top_motifs": [{"motif": "missed_fork", "count": 9}]}})
    assert puzzles.weakness_themes({}) == []


def test_weakness_themes_held_back_until_enough_games(monkeypatch):
    """A single early game must not skew the whole stream (the user asked not to be biased so soon)."""
    from server.core import history
    monkeypatch.setattr(history, "get_my_profile", lambda *a, **k: {
        "recent": {"games": 1,  # below _MIN_HISTORY_GAMES -> no motif bias yet
                   "top_motifs": [_engine("allowed_fork", 1)]}})
    assert puzzles.weakness_themes({}) == []


def test_weakness_themes_held_back_until_enough_puzzle_attempts(monkeypatch):
    from server.core import history
    monkeypatch.setattr(history, "get_my_profile", lambda *a, **k: {"recent": {"games": 0}})
    # One weak theme, but too few total attempts for the puzzle-stat signal to kick in.
    state = {"by_theme": {"fork": {"seen": 4, "solved": 0}}}
    assert puzzles.weakness_themes(state) == []


# --- "Work on" card: only trainable motifs, no metadata tags ---------------------------------

def test_weak_theme_stats_excludes_metadata_tags():
    by_theme = {
        "master": {"seen": 10, "solved": 0},     # metadata (origin) -> excluded
        "oneMove": {"seen": 10, "solved": 0},     # metadata (length) -> excluded
        "middlegame": {"seen": 10, "solved": 0},  # metadata (phase) -> excluded
        "fork": {"seen": 8, "solved": 2},         # real motif, weak (25%) -> kept
        "pin": {"seen": 8, "solved": 7},          # real motif, strong -> dropped by rate
        "skewer": {"seen": 2, "solved": 0},       # too few attempts -> dropped
    }
    weak = puzzles.weak_theme_stats(by_theme)
    names = [w["theme"] for w in weak]
    assert names == ["fork"]  # only the genuinely-weak trainable motif


def test_is_trainable_theme():
    assert puzzles.is_trainable_theme("fork")
    assert puzzles.is_trainable_theme("backRankMate")
    assert not puzzles.is_trainable_theme("master")
    assert not puzzles.is_trainable_theme("oneMove")


def test_weakness_bias_ignores_metadata_tags(monkeypatch):
    from server.core import history
    monkeypatch.setattr(history, "get_my_profile", lambda *a, **k: {"recent": {"games": 0}})
    # Plenty of attempts, but the only weak "theme" is a metadata tag -> no bias.
    state = {"by_theme": {"master": {"seen": 20, "solved": 0}}}
    assert puzzles.weakness_themes(state) == []


# --- high-RD (unrated) puzzles are kept out of selection -------------------------------------

def test_candidates_exclude_high_rd_puzzles(monkeypatch):
    fen = "8/8/8/8/8/8/8/8 w - - 0 1"
    pool = []
    for i in range(20):
        pool.append({"id": f"lo{i}", "fen": fen, "rating": 1500, "rd": 60, "themes": []})
        pool.append({"id": f"hi{i}", "fen": fen, "rating": 1500, "rd": 500, "themes": []})
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: pool)
    monkeypatch.setattr(config, "PUZZLE_MAX_RD", 130)
    cands = puzzles._candidates(1500, None)
    assert cands and all(float(c["rd"]) < 130 for c in cands)  # no unrated (high-RD) puzzles served


def test_candidates_fall_back_when_all_high_rd(monkeypatch):
    fen = "8/8/8/8/8/8/8/8 w - - 0 1"
    pool = [{"id": f"hi{i}", "fen": fen, "rating": 1500, "rd": 500, "themes": []} for i in range(20)]
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: pool)
    monkeypatch.setattr(config, "PUZZLE_MAX_RD", 130)
    # Better an unrated puzzle than none: the filter falls back when it would empty the pool.
    assert puzzles._candidates(1500, None)
