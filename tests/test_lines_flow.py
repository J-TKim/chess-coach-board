from collections import Counter
from datetime import datetime, timedelta
import json
from pathlib import Path
import shutil
import subprocess
import threading
import time
from types import SimpleNamespace

import chess
import httpx
import pytest
from fastapi.testclient import TestClient

from server import config, mcp_server
from server.core import engine, lines, puzzle_endgame, puzzle_lines as pl, puzzle_mistakes as pm, puzzle_rating
from server.core import puzzle_safety, puzzle_scan, puzzle_session, puzzle_shards, puzzles
from server.insights.__main__ import ATTEMPT_MODES
from server.web import jobs, routes_puzzles as routes
from server.web.app import create_app
from test_deck_flow import REVIEW_DAYS, assert_preview_is_the_next_card, play_fourteen_days, preview
from test_english_only import HANGUL

NOW = datetime(2026, 10, 15, 12).astimezone()
LADDER = [(3, -400), (3, -300), (4, -300), (4, -200), (5, -200), (5, -100), (6, -100), (6, 0), (7, 0), (7, 100)]
KINDS = {"quiet move": 4, "capture": 3, "check": 3}
PHASES = {"opening": 4, "middlegame": 4, "endgame": 2}
# Made-up games: the moves up to the opponent's move that allows the best move, then the best move and what follows.
GAMES = {
    "check": ("a3 a6 b3 b6 c3 c6 e3 d6 Be2 f6", "Bh5+ g6 Bxg6+"),
    "capture": ("a3 a6 b3 b6 c3 c6 d3 d6 e3 e6 e4 d5", "exd5 cxd5 c4"),
    "quiet move": ("a3 a6 b3 b6 c3 c6 d3 d6 e3 e6", "e4 a5 e5"),
    "check by Black": ("h3 a6 a3 b6 b3 c6 c3 e6 d3 Be7 f3", "Bh4+ g3 Bxg3+"),
    "capture by Black": ("h3 a6 a3 b6 b3 c6 c3 d6 d3 e6 e3 e5 d4", "exd4 cxd4 c5 dxc5 bxc5 a4 a5 h4"),
    "quiet move by Black": ("h3 a6 a3 b6 b3 c6 c3 d6 d3 e6 e3", "e5 a4 e4"),
}


def made_up(played, solution, start=chess.STARTING_FEN):
    """A puzzle and the stored moves of its game, both from moves in SAN. `played` ends with the opponent's move."""
    board = chess.Board(start)
    *before, setup = [board.push_san(san) for san in played.split()]
    after = [board.push_san(san) for san in solution.split()]
    for _ in range(len(after) + 1):
        board.pop()
    puzzle = {"id": "made-up", "fen": board.fen(), "moves": [move.uci() for move in (setup, *after)]}
    for _ in before[-6:]:
        board.pop()
    return puzzle, {"id": "made-up", "fen": board.fen(), "moves": [move.uci() for move in before[-6:]]}


POSITIONS = {name: made_up(*game) for name, game in GAMES.items()}


def puzzle(number, name="quiet move", phase="middlegame", rating=1000):
    return {
        **POSITIONS[name][0], "id": f"made-up-{number}", "rating": rating, "rd": 80, "themes": [phase, "short"],
        "game": name,
        "game_url": f"https://lichess.org/{number:08}{'/black' * name.endswith('Black')}#{len(GAMES[name][0].split())}",
    }


def group_of(row):
    return row["game"].removesuffix(" by Black"), row["themes"][0]


def game_ids(rows):
    return {row["game_url"][20:28] for row in rows}


def stock(count, first=0, rating=1000):
    """Puzzles of every kind and phase in turn, all right for a player rated 1300 at the start of the ladder."""
    groups = [(name, phase) for name in GAMES for phase in PHASES]
    return [puzzle(n, *groups[n % len(groups)], rating) for n in range(first, first + count)]


def set_pool(monkeypatch, *rows):
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: list(rows))


def store(*rows):
    for row in rows:
        puzzle_scan.append_record(pl.games_path(), {**POSITIONS[row["game"]][1], "id": row["id"]})


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(config, "PUZZLES_ENABLED", True)
    monkeypatch.setattr(pm, "_now", lambda: NOW)
    monkeypatch.setattr(puzzle_session, "_CURRENT", None)
    monkeypatch.setattr(routes, "_has_engine", lambda: False)
    monkeypatch.setattr(puzzle_safety, "_POOL", {})
    monkeypatch.setattr(puzzle_scan, "pool_refresher", None)
    return TestClient(create_app())


@pytest.fixture
def lichess(monkeypatch):
    """Lichess with the games of the pool. `asked` holds the game ids of every request, `reply` can change an answer."""
    fake = SimpleNamespace(asked=[], now=5000.0, reply=lambda games: httpx.Response(200, text=ndjson(games)))

    def post(url, *, content, headers, timeout, follow_redirects):
        fake.asked.append(content.split(","))
        played = {row["game_url"][20:28]: GAMES[row["game"]] for row in puzzles._merged_pool()}
        return fake.reply({game_id: " ".join(played[game_id]) for game_id in fake.asked[-1]})

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(config, "PUZZLE_DOWNLOAD", True)
    monkeypatch.setattr(puzzle_shards, "ensure_all_bands", lambda: None)
    monkeypatch.setattr(pl, "_RETRY_AT", 0.0)
    monkeypatch.setattr(pl, "time", SimpleNamespace(time=time.time, monotonic=lambda: fake.now))
    # The thread runs at once, so an error in it would fail the test.
    monkeypatch.setattr(pl, "threading", SimpleNamespace(Thread=lambda target, daemon: SimpleNamespace(start=target)))
    return fake


def ndjson(games):
    return "".join(json.dumps({"id": game_id, "moves": moves}) + "\n" for game_id, moves in games.items())


def serve(client):
    response = client.get("/api/puzzle/next?source=lines")
    assert response.status_code == 200, response.text
    return response.json()


def answer(client, card, uci, call="reply"):
    return client.post("/api/puzzle/answer", json={"id": card["id"], "call": call, "uci": uci})


def attempt(day, ok, step, minute=0):
    """An answer of the present drill on a day counted from NOW."""
    at = (NOW + timedelta(days=day, minutes=minute)).isoformat()
    return {"at": at, "ok": ok, "kind": "reply", "plies": LADDER[step][0], "step": step}


def player(step=2, rating=1300):
    """A player whose earlier answers, all on puzzles that are not in the pool, lead to cards of `step`."""
    way = range(2, step) if step > 2 else range(2, step, -1)
    past = {
        f"lines-past-{passed}-{n}": {"history": [attempt(day - 20, step > 2, passed, n)]}
        for day, passed in enumerate(way) for n in range(10)
    }
    return {**puzzle_rating.load_state(), "rating": rating, "user_seed": 7, "quizzes": {"lines": past}}


def play(monkeypatch, state, day, count=10, ok=True):
    """Serve and answer `count` cards on a day counted from NOW and return them. `ok` is for all or one by one."""
    served = []
    for minute in range(count):
        now = NOW + timedelta(days=day, minutes=minute)
        monkeypatch.setattr(pm, "_now", lambda: now)
        card = pl.next_card(state)
        right = ok if isinstance(ok, bool) else ok[minute]
        puzzle_scan._file(state, pl.SOURCE, card["id"], attempt(day, right, card["step"], minute))
        served.append(card)
    return served


@pytest.mark.parametrize("fen,uci,us,words", [
    ("r3k2r/8/3p4/4p3/8/5N2/8/R3K2R w - - 0 1", "f3e5", chess.WHITE, "You: Nxe5"),
    ("r3k2r/8/3p4/4p3/8/5N2/8/R3K2R w - - 0 1", "a1a8", chess.BLACK, "They: Rxa8+"),
    ("7k/8/5KQ1/8/8/8/8/8 w - - 0 1", "g6g7", chess.WHITE, "You: Qg7#"),
    ("4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 2", "e5d6", chess.BLACK, "They: exd6"),
    ("4k3/8/8/8/8/8/8/4K3 b - - 0 1", "e8d7", chess.BLACK, "You: Kd7"),
    ("4k3/8/8/8/8/8/8/2B1K3 w - - 0 1", "c1e3", chess.WHITE, "You: Be3"),
    ("8/P6k/8/8/8/8/8/4K3 w - - 0 1", "a7a8q", chess.WHITE, "You: a8=Q"),
])
def test_move_text(fen, uci, us, words):
    board = chess.Board(fen)
    assert pl.move_text(board, board.parse_uci(uci), us) == words


def mirrored(record):
    """The same puzzle, or the moves of its game, with the colours changed."""
    moves, mirror = map(chess.Move.from_uci, record["moves"]), chess.square_mirror
    turned = [chess.Move(mirror(move.from_square), mirror(move.to_square), move.promotion) for move in moves]
    return {**record, "fen": chess.Board(record["fen"]).mirror().fen(), "moves": [move.uci() for move in turned]}


ALL, NONE = [3, 4, 5, 6, 7], []
ROOK, KNIGHT_AND_PAWN = "R5K1 b - - 0 20", "6k1/p7/1n2p3/8/8/8/8/"
QUEEN = "6k1/p7/2P5/8/8/8/8/6K1 b - - 0 20"


# Every puzzle that is left out here breaks one rule only.
@pytest.mark.parametrize("colours", ["as-they-are", "changed"])
@pytest.mark.parametrize(("start", "played", "solution", "lengths"), [
    pytest.param(chess.STARTING_FEN, *GAMES["check"], ALL, id="check"),
    pytest.param(chess.STARTING_FEN, *GAMES["quiet move"], ALL, id="quiet-move"),
    pytest.param(chess.STARTING_FEN, *GAMES["capture"], ALL, id="takes-a-protected-pawn"),
    pytest.param("6k1/p2p4/8/8/8/8/8/R5K1 b - - 0 20", "Kh8 Kh1 Kg8 Kg1 a6 Rd1 d5", "Rxd5 a5 Kf1", NONE,
                 id="takes-an-unprotected-pawn"),
    pytest.param(KNIGHT_AND_PAWN + ROOK, "Kh8 Kh1 Kg8 Kg1 a6 Rd1 Nd5", "Rxd5 exd5 Kf1", ALL,
                 id="takes-a-protected-piece"),
    pytest.param("6k1/p7/1n6/8/8/8/8/R5K1 b - - 0 20", "Kh8 Kh1 Kg8 Kg1 a6 Rd1 Nd5", "Rxd5 a5 Kf1", NONE,
                 id="takes-an-unprotected-piece"),
    pytest.param("3r2k1/p7/8/4p3/3P4/8/8/R5K1 b - - 0 20", "Kh8 Kh1 Kg8 Kg1 a6 Rd1 Rxd4", "Rxd4 exd4 Kf1", NONE,
                 id="takes-back"),
    pytest.param("6k1/p7/2n1p3/3p4/1P6/8/8/R5K1 b - - 0 20", "Kh8 Kh1 Kg8 Kg1 a6 Rd1 Nxb4", "Rxd5 exd5 Kf1", ALL,
                 id="takes-on-another-square-than-they-did"),
    pytest.param(KNIGHT_AND_PAWN + ROOK, "Kh8 Kh1 Kg8 Kg1 a6 Rd1 Nd5", "Rxd5", NONE, id="one-move-solution"),
    pytest.param(QUEEN, "Kh7 Kh1 Kh8 Kg1 a6 c7 a5", "c8=Q+ Kh7 Kf1", ALL, id="promotes-to-a-queen"),
    pytest.param(QUEEN, "Kh7 Kh1 Kh8 Kg1 a6 c7 a5", "c8=R+ Kh7 Kf1", NONE, id="promotes-to-a-rook"),
    pytest.param(QUEEN, "Kh7 Kh1 Kh8 Kg1 a6 c7 a5", "c8=B Kh7 Kf1", NONE, id="promotes-to-a-bishop"),
    pytest.param(QUEEN, "Kh7 Kh1 Kh8 Kg1 a6 c7 a5", "c8=N Kh7 Kf1", NONE, id="promotes-to-a-knight"),
    # The two squares work on the shown board already, whatever stands on them there.
    pytest.param(KNIGHT_AND_PAWN + ROOK, "Kh8 Kh1 Kg8 Rd1 a6 Kg1 Nd5", "Rxd5 exd5 Kf1", [4, 5, 6, 7],
                 id="the-rook-came-with-the-fourth-last-move"),
    pytest.param(KNIGHT_AND_PAWN + "R2Q2K1 b - - 0 20", "Kh8 Kh1 Kg8 Qe2 a6 Rd1 Nd5", "Rxd5 exd5 Kg1", [3],
                 id="the-queen-stood-there-before-the-rook"),
    pytest.param("6k1/p7/1n2p3/8/8/3N4/8/3R2K1 b - - 0 20", "Kh8 Kh1 Kg8 Kg1 a6 Nf2 Nd5", "Rxd5 exd5 Kf1", ALL,
                 id="the-way-was-blocked"),
    pytest.param(chess.STARTING_FEN, "e3 a6 Be2 f6", "Bh5+ g6 Bxg6+", [3, 4], id="only-three-half-moves-before-it"),
])
def test_which_puzzles_make_a_card_and_at_which_lengths(start, played, solution, lengths, colours):
    puzzle, game = made_up(played, solution, start)
    if colours == "changed":
        puzzle, game = mirrored(puzzle), mirrored(game)
    cards = [pl.line_card(puzzle, game, step) for step in range(len(LADDER))]
    assert [card and card["plies"] for card in cards] == [plies if plies in lengths else None for plies, _ in LADDER]
    without_moves = {**game, "fen": puzzle["fen"], "moves": []}
    assert not any(pl.line_card(puzzle, without_moves, step) for step in range(len(LADDER)))


@pytest.mark.parametrize(("step", "name", "fen", "side", "words"), [
    (0, "check", "rnbqkbnr/3ppppp/ppp5/8/8/PPP1P3/3P1PPP/RNBQKBNR b KQkq - 0 4", "white",
     "They: d6 You: Be2 They: f6"),
    (2, "capture", "rnbqkbnr/4pppp/pppp4/8/8/PPPP4/4PPPP/RNBQKBNR w KQkq - 0 5", "white",
     "You: e3 They: e6 You: e4 They: d5"),
    (4, "quiet move", "rnbqkbnr/2pppppp/pp6/8/8/PPP5/3PPPPP/RNBQKBNR b KQkq - 0 3", "white",
     "They: c6 You: d3 They: d6 You: e3 They: e6"),
    (6, "check by Black", "rnbqkbnr/2pppppp/pp6/8/8/PP5P/2PPPPP1/RNBQKBNR b KQkq - 0 3", "black",
     "You: c6 They: c3 You: e6 They: d3 You: Be7 They: f3"),
    (8, "capture by Black", "rnbqkbnr/3ppppp/ppp5/8/8/PP5P/2PPPPP1/RNBQKBNR w KQkq - 0 4", "black",
     "They: c3 You: d6 They: d3 You: e6 They: e3 You: e5 They: d4"),
])
def test_the_card_of_each_length(client, monkeypatch, step, name, fen, side, words):
    row = puzzle(1, name)
    set_pool(monkeypatch, row)
    store(row)
    puzzle_rating.save_state(player(step))
    card = serve(client)
    said = card.pop("words")
    # The whole card: the best move and what follows are nowhere in it.
    assert card == {
        "id": "lines-made-up-1", "source": "lines", "fen": fen, "kind": "reply", "side_to_move": side,
        "question": "Your move. Where does the best move go?",
        "day": {"done": 0, "goal": 10, "clean": 0, "text": "Today 0/10"},
    }
    assert " ".join(said) == words
    result = answer(client, card, row["moves"][1]).json()
    played, solution = GAMES[name]
    plies = LADDER[step][0]
    assert result["ok"] and result["line"]["base"] == fen
    assert result["line"]["sans"] == [*played.split()[-plies:], *solution.split()]
    assert result["line"]["ucis"][plies - 1:] == row["moves"]
    # The step of the next cards is worked out from the one stored with each answer.
    history, = puzzle_rating.load_state()["quizzes"]["lines"][card["id"]]["history"]
    assert (history["plies"], history["step"]) == (plies, step)


@pytest.mark.parametrize("right", [True, False], ids=["right", "wrong"])
@pytest.mark.parametrize(("step", "name", "story"), [
    (0, "check", ["Your bishop goes to h5 with check.", "Black's pawn goes to g6 and blocks the check.",
                  "You take the pawn on g6 with check."]),
    (2, "capture", ["You take the pawn on d5.", "Black takes back on d5.", "Your pawn goes to c4."]),
    (6, "check by Black", ["Your bishop goes to h4 with check.", "White's pawn goes to g3 and blocks the check.",
                           "You take the pawn on g3 with check."]),
    # Four moves of Black's: exd4, c5, bxc5 and a5.
    (8, "capture by Black", ["You take the pawn on d4.", "At the end your pawn goes to a5."]),
])
def test_the_result_shows_the_memorized_board_and_the_best_move(client, monkeypatch, step, name, story, right):
    row = puzzle(1, name)
    set_pool(monkeypatch, row)
    store(row)
    puzzle_rating.save_state(player(step))
    result = answer(client, serve(client), row["moves"][1] if right else "a1a2").json()
    plies = LADDER[step][0]
    assert result["ok"] is right
    assert result["show"] == {
        **result["line"], "story": story,
        "scenes": [
            {"label": f"After {plies} moves", "plies": plies},
            {"label": "Your move" if right else "Best move", "plies": plies + 1},
        ],
    }


@pytest.mark.parametrize(("answers", "step"), [
    pytest.param([], 2, id="at-the-start"),
    pytest.param([(2, "+++++++++")], 2, id="nine-right-answers"),
    pytest.param([(2, "---------")], 2, id="nine-misses"),
    pytest.param([(2, "++++++++--")], 3, id="8-of-10"),
    pytest.param([(2, "+++++++---")], 2, id="7-of-10"),
    pytest.param([(2, "++++++----")], 2, id="6-of-10"),
    pytest.param([(2, "+++++-----")], 1, id="5-of-10"),
    pytest.param([(2, "-" * 10), (1, "-" * 10), (0, "-" * 10)], 0, id="not-below-the-first"),
    pytest.param([(2, "-" * 10), (1, "-" * 10), (0, "+" * 10)], 1, id="up-from-the-first"),
    pytest.param([(step, "+" * 10) for step in range(2, 9)], 9, id="up-to-the-last"),
    pytest.param([(step, "+" * 10) for step in range(2, 10)], 9, id="not-above-the-last"),
    # Eight of the last ten are right, but the second ten has only begun.
    pytest.param([(2, "---+++++++" "+")], 2, id="the-next-ten-start-afresh"),
    pytest.param([(2, "---+++++++" "++++++++--")], 3, id="the-second-ten-decides-alone"),
    pytest.param([(2, "++++++++++"), (3, "+++++++++")], 3, id="a-new-step-starts-afresh"),
    # Step 3 has the same length as step 2.
    pytest.param([(2, "+++++++++"), (3, "++++++++++")], 2, id="another-step-does-not-count"),
])
def test_ten_first_answers_decide_the_step(answers, step):
    marks = [(past, mark) for past, tries in answers for mark in tries]
    histories = {f"lines-{n}": [attempt(0, mark == "+", past, n)] for n, (past, mark) in enumerate(marks)}
    # The time of the answers decides, not their place in the file.
    assert pl.level(dict(reversed(histories.items()))) == step


def test_old_answers_and_second_tries_do_not_count_for_the_step():
    old = [{"kind": "hanging"}, {"kind": "take", "plies": 4}, {"kind": "reply"}, {"kind": "reply", "plies": 4}]
    histories = {
        f"lines-old-{n}": [{"at": (NOW + timedelta(minutes=n)).isoformat(), "ok": True, **old[n % 4]}]
        for n in range(40)
    }
    histories |= {f"lines-{n}": [attempt(day, True, 2, n) for day in (0, 1)] for n in range(9)}
    assert pl.level(histories) == 2
    histories["lines-tenth"] = [attempt(2, True, 2)]
    assert pl.level(histories) == 3


@pytest.mark.parametrize("rating", [1300, 1650])
@pytest.mark.parametrize("step", range(10))
def test_the_step_decides_the_length_and_the_rating_of_the_puzzles(monkeypatch, step, rating):
    plies, offset = LADDER[step]
    rows = [puzzle(n, "check", rating=600 + 5 * n) for n in range(260)]
    set_pool(monkeypatch, *rows)
    store(*rows)
    # Seven of ten are right, so the step stays.
    cards = play(monkeypatch, player(step, rating), 0, count=20, ok=[turn % 10 < 7 for turn in range(20)])
    assert {(card["step"], card["plies"], len(card["line"])) for card in cards} == {(step, plies, plies)}
    ratings = [600 + 5 * int(card["id"].removeprefix("lines-made-up-")) for card in cards]
    assert ratings == list(range(rating + offset - 100, rating + offset, 5))


def test_the_kinds_and_phases_come_in_their_shares(monkeypatch):
    rows = stock(630)
    set_pool(monkeypatch, *rows)
    store(*rows)
    cards = play(monkeypatch, player(), 0, count=300, ok=[turn % 10 < 7 for turn in range(300)])
    groups = {f"lines-{row['id']}": group_of(row) for row in rows}
    kinds, phases = map(Counter, zip(*(groups[card["id"]] for card in cards)))
    assert {kind: round(count / 30) for kind, count in kinds.items()} == KINDS
    assert {phase: round(count / 30) for phase, count in phases.items()} == PHASES


def test_the_same_card_waits_until_it_is_answered(monkeypatch):
    rows, later = stock(180), stock(200, first=180)
    set_pool(monkeypatch, *rows, *later)
    store(*rows)
    state = player()
    play(monkeypatch, state, 0, ok=False)
    # Ten cards of a day with four that come back and six new ones.
    for turn in range(10):
        monkeypatch.setattr(pm, "_now", lambda: NOW + timedelta(days=1))
        waiting = pl.next_card(state)
        # More games arrive, and the puzzle list is read again in another order. Tactics takes other puzzles.
        store(*later[20 * turn:20 * turn + 20])
        set_pool(monkeypatch, *reversed(rows + later))
        others = [row["id"] for row in rows if f"lines-{row['id']}" != waiting["id"]]
        state["seen_ids"].extend(others[5 * turn:5 * turn + 5])
        state["rating"] += 3
        assert play(monkeypatch, state, 1, count=1) == [waiting]


def test_every_puzzle_comes_once_and_the_step_goes_up_with_the_right_answers(monkeypatch):
    rows = stock(120)
    set_pool(monkeypatch, *rows)
    store(*rows)
    state = player()
    state["seen_ids"] = [row["id"] for row in rows[:20]]  # met in Tactics
    cards = play(monkeypatch, state, 0, count=100)
    assert {card["id"] for card in cards} == {f"lines-{row['id']}" for row in rows[20:]}
    assert [card["step"] for card in cards] == [step for step in (2, 3, 4, 5, 6, 7, 8, 9, 9, 9) for _ in range(10)]
    assert pl.next_card(state) is None


def test_a_puzzle_that_makes_no_card_at_the_length_of_the_step_is_passed_over(monkeypatch):
    row, game = made_up("Kh8 Kh1 Kg8 Qe2 a6 Rd1 Nd5", "Rxd5 exd5 Kg1", KNIGHT_AND_PAWN + "R2Q2K1 b - - 0 20")
    three_only, other = {**puzzle(1, "capture"), "fen": row["fen"], "moves": row["moves"]}, puzzle(2, "capture")
    set_pool(monkeypatch, three_only)
    puzzle_scan.append_record(pl.games_path(), {**game, "id": three_only["id"]})
    # No other length stands in.
    served = [pl.next_card(player(step)) for step in range(10)]
    assert [card and card["plies"] for card in served] == [3, 3, *[None] * 8]
    set_pool(monkeypatch, three_only, other)
    store(other)
    served = [pl.next_card(player(step)) for step in range(10)]
    assert [card["id"][-1] for card in served] == [*"11", *"2" * 8]
    assert [card["plies"] for card in served] == [plies for plies, _ in LADDER]


def test_a_card_comes_back_after_3_days_and_is_done_after_two_right_answers_in_a_row(monkeypatch):
    row = puzzle(1)
    set_pool(monkeypatch, row)
    store(row)
    state = player()
    card = pl.next_card(state)
    for day, ok, due in REVIEW_DAYS:
        assert play(monkeypatch, state, day, count=1, ok=ok) == [card]
        monkeypatch.setattr(pm, "_now", lambda: NOW + timedelta(days=(due or 32) - 1))
        assert pl.next_card(state) is None


@pytest.mark.parametrize("ok", [True, False])
def test_four_of_ten_missed_cards_come_back_among_six_new_ones_whatever_the_answers(monkeypatch, ok):
    rows = stock(60)
    set_pool(monkeypatch, *rows)
    store(*rows)
    state = player()
    missed = [card["id"] for card in play(monkeypatch, state, 0, ok=False)]
    second = [card["id"] for card in play(monkeypatch, state, 1, ok=ok)]
    assert len(set(missed)) == 10 and len(set(second)) == 10
    assert [card_id for card_id in second if card_id in missed] == missed[:4]


def test_fourteen_days_of_returning_line_vision_cards(monkeypatch):
    rows = stock(180)
    set_pool(monkeypatch, *rows)
    store(*rows)
    state = player()

    def serve_one(day, turn, ok):
        card, = play(monkeypatch, state, day, count=1, ok=ok)
        return card["id"], pl.SOURCE

    play_fourteen_days(serve_one, (pl.SOURCE,))


@pytest.mark.parametrize(("start", "right", "back", "new"), [
    pytest.param(3, 8, {(3, 4): 2}, {(4, 5): 8}, id="after-a-step-up"),
    pytest.param(2, 5, {(2, 4): 4}, {(1, 3): 6}, id="after-a-step-down"),
])
def test_a_returning_card_keeps_its_step_and_length(monkeypatch, start, right, back, new):
    rows = stock(60)
    set_pool(monkeypatch, *rows)
    store(*rows)
    state = player(start)
    first = play(monkeypatch, state, 0, ok=[turn < right for turn in range(10)])
    second = play(monkeypatch, state, 1)
    assert Counter((card["step"], card["plies"]) for card in second if card in first) == back
    assert Counter((card["step"], card["plies"]) for card in second if card not in first) == new


# The last one is a puzzle of the pool: a card of the time when the last move of the solution was asked for.
OLD_CARDS = {
    "lines-saf-synthetic": {"kind": "hanging", "answer": "a1", "expected": "h1"},
    "lines-take-4-synthetic:white:9": {"kind": "take", "answer": "none", "expected": "c3", "plies": 4},
    "lines-synthetic:white:1": {"kind": "reply", "answer": "b1c3", "expected": "g1f3"},
    "lines-made-up-": {"kind": "reply", "answer": "e4e5", "expected": "e4e5", "plies": 4},
}


def test_the_day_of_the_switch(client, monkeypatch):
    # The four old cards were missed yesterday and are due today. Four more were answered this morning.
    docs = {
        f"{card_id}{day}": {"history": [{
            "at": (NOW + timedelta(days=day, hours=-3, minutes=n)).isoformat(timespec="seconds"),
            "ok": day == 0 and n > 0, "secs": 5.0, **fields,
        }]}
        for day in (-1, 0) for n, (card_id, fields) in enumerate(OLD_CARDS.items())
    }
    puzzle_rating.save_state({**player(), "quizzes": {"lines": docs}})
    rows = stock(20, first=-1)
    set_pool(monkeypatch, *rows)
    store(*rows)
    assert serve(client)["day"] == {"done": 4, "goal": 10, "clean": 3, "text": "Today 4/10 · right first try 3/4"}
    known = {f"lines-{row['id']}": row for row in rows}
    for done in range(5, 11):
        card = serve(client)
        assert card["id"] not in docs and len(card["words"]) == 4
        result = answer(client, card, known[card["id"]]["moves"][1]).json()
        assert (result["ok"], result["day"]["done"]) == (True, done)
    assert result["day"]["text"] == "Today 10/10 done · right first try 9/10"
    state = puzzle_rating.load_state()
    stored = state["quizzes"]["lines"]
    assert len(stored) == 14 and {card_id: stored[card_id] for card_id in docs} == docs
    export = pl.attempt_docs(state)
    assert export["docs"].keys() == export["records"].keys() == stored.keys()
    record = {"id": "lines-saf-synthetic0", "expected": "h1", "kind": "hanging"}
    assert export["records"][record["id"]] == record
    assert export["queue"] == {"2026-10-14": 10, "2026-10-15": 10}
    assert pl.stats(state) == {"n": 8, "lines": ["Line vision: right 7/8 at 4 half-moves"]}
    # The other twelve puzzles come in the next days, and later the new cards again. The old ones never come.
    later = play(monkeypatch, state, 1) + play(monkeypatch, state, 2, count=2)
    assert len({card["id"] for card in later}) == 12 and pl.next_card(state) is None
    later += play(monkeypatch, state, 8, count=18)
    assert not docs.keys() & {card["id"] for card in later}


def test_a_missing_or_partly_broken_file_of_games(monkeypatch):
    rows = stock(3)
    set_pool(monkeypatch, *rows)
    assert pl.read_games() == {} and pl.next_card(player()) is None
    good = {**POSITIONS[rows[0]["game"]][1], "id": rows[0]["id"]}
    broken = [b"\xff\xfe\n", b"\n", b"[]\n", *(json.dumps(record).encode() + b"\n" for record in (
        {**good, "id": 1}, {**good, "id": "a", "fen": None}, {**good, "id": "b", "moves": "e2e4"},
        {**good, "id": "c", "moves": [1]}, {"id": "d", "moves": []}, {"id": "e", "fen": good["fen"]},
    )), json.dumps(good).encode()[:-9]]
    Path(pl.games_path()).parent.mkdir(exist_ok=True)
    Path(pl.games_path()).write_bytes(b"".join(broken))
    assert pl.read_games() == {}
    # The next record starts on a line of its own.
    store(rows[0])
    assert pl.read_games() == {good["id"]: good}
    assert pl.next_card(player())["id"] == f"lines-{good['id']}"


def left_out(number, rating=1000):
    """Puzzles that never make a card, one for each rule that is checked before the game is asked for."""
    start, played = KNIGHT_AND_PAWN + ROOK, "Kh8 Kh1 Kg8 Kg1 a6 Rd1 Nd5"
    unlike = [
        made_up(played, "Rxd5", start), made_up(played, "Rxd5 a5 Kf1", "6k1/p7/1n6/8/8/8/8/R5K1 b - - 0 20"),
        made_up("Kh8 Kh1 Kg8 Kg1 a6 Rd1 Rxd4", "Rxd4 exd4 Kf1", "3r2k1/p7/8/4p3/3P4/8/8/R5K1 b - - 0 20"),
        made_up("Kh7 Kh1 Kh8 Kg1 a6 c7 a5", "c8=R+ Kh7 Kf1", QUEEN),
    ]
    return [
        {**puzzle(number + n, "check", list(PHASES)[n % 3], rating), "fen": row["fen"], "moves": row["moves"]}
        for n, (row, _) in enumerate(unlike * 15)
    ]


@pytest.mark.parametrize(("ready", "asked"), [
    pytest.param({}, 300, id="an-empty-file"),
    pytest.param({("quiet move", "opening"): 10, ("check", "middlegame"): 15}, 300 - 3 * (10 + 12), id="some-cards"),
])
def test_three_games_are_asked_for_each_missing_card(monkeypatch, lichess, ready, asked):
    rows = stock(400, rating=900) + stock(400, first=400, rating=1100)
    used = [row for group, count in ready.items() for row in [r for r in rows if group_of(r) == group][:count]]
    met_here, met_in_tactics = stock(180, first=2000), stock(180, first=2200)
    state = player()
    state["seen_ids"] = [row["id"] for row in met_in_tactics]
    state["quizzes"]["lines"].update({f"lines-{row['id']}": {"history": [
        {"at": NOW.isoformat(), "ok": True, "kind": "reply", "plies": 4}]} for row in met_here})
    puzzle_rating.save_state(state)
    too_easy, too_hard = stock(180, first=2400, rating=899), stock(180, first=2600, rating=1101)
    without_moves = stock(180, first=2800)
    set_pool(monkeypatch, *left_out(3000), *met_here, *met_in_tactics, *too_easy, *too_hard, *without_moves, *rows)
    store(*used)
    for row in without_moves:
        puzzle_scan.append_record(pl.games_path(), {"id": row["id"], "fen": row["fen"], "moves": []})
    assert pl.ensure_games()
    request, = lichess.asked
    assert len(request) == len(set(request)) == asked
    fresh = sorted((row for row in rows if row not in used), key=puzzle_safety.shuffle_key)
    for kind, phase in ((kind, phase) for kind in KINDS for phase in PHASES):
        missing = max(0, KINDS[kind] * PHASES[phase] - ready.get((kind, phase), 0))
        candidates = [row for row in fresh if group_of(row) == (kind, phase)]
        assert set(request) & game_ids(candidates) == game_ids(candidates[:3 * missing]), (kind, phase)


@pytest.mark.parametrize(("ready", "requests"), [(49, 1), (50, 0)])
def test_half_of_a_hundred_ready_cards_is_enough(monkeypatch, lichess, ready, requests):
    # Only the first ones are ready. The others were met, are too easy or are playable on the board of this length.
    rows, met, too_easy = stock(ready), stock(30, first=100), stock(30, first=200, rating=899)
    playable, game = made_up("Kh8 Kh1 Kg8 Qe2 a6 Rd1 Nd5", "Rxd5 exd5 Kg1", KNIGHT_AND_PAWN + "R2Q2K1 b - - 0 20")
    others = [{**puzzle(300 + n), **playable, "id": f"other-{n}"} for n in range(30)]
    set_pool(monkeypatch, *rows, *met, *too_easy, *others, *stock(40, first=400))
    store(*rows, *met, *too_easy)
    for row in others:
        puzzle_scan.append_record(pl.games_path(), {**game, "id": row["id"]})
    puzzle_rating.save_state({**player(), "seen_ids": [row["id"] for row in met]})
    assert pl.ensure_games()
    assert len(lichess.asked) == requests


def test_a_range_without_any_candidate_gets_wider(monkeypatch, lichess):
    near, wider, far = stock(18), stock(18, first=100, rating=1160), stock(18, first=200, rating=1260)
    set_pool(monkeypatch, *left_out(300), *near, *wider, *far)
    store(*near)
    puzzle_rating.save_state(player())
    for asked in (wider, far):
        pl.ensure_games()
        assert set(lichess.asked.pop()) == game_ids(asked)
    # Every game is in the file now, or can't make a card.
    pl.ensure_games()
    assert lichess.asked == []


def test_the_moves_before_each_puzzle_are_kept(monkeypatch, lichess):
    played, solution = GAMES["quiet move"]
    short = made_up("e3 a6 Be2 f6", "Bh5+ g6 Bxg6+")
    answers = {
        0: (f"{played} {solution} Ra7", POSITIONS["quiet move"][1]),
        1: ("e3 a6 Be2 f6 Bh5+ g6 Bxg6+", short[1]),
        2: (None, None),  # the game no longer exists
        3: (played.replace("e3", "h3"), None),  # another position, with the same next move
        4: (f"{played.removesuffix('e6')} e5 {solution}", None),  # another move in the same position
        5: (played.removesuffix(" e6"), None),  # the game ends before the puzzle
        6: (played.replace("c3", "Ke5"), None),  # a move that is not legal
        7: ("", None),
    }
    rows = [{**puzzle(n), **(short[0] if n == 1 else {}), "id": f"made-up-{n}"} for n in answers]
    set_pool(monkeypatch, *rows)
    lichess.reply = lambda games: httpx.Response(200, text=ndjson(
        {game_id: answers[int(game_id)][0] for game_id in games if answers[int(game_id)][0] is not None}))
    pl.ensure_games()
    assert set(lichess.asked.pop()) == game_ids(rows)
    kept = [json.loads(line) for line in Path(pl.games_path()).read_text(encoding="utf-8").splitlines()]
    without_moves = {row["id"]: {"id": row["id"], "fen": row["fen"], "moves": []} for row in rows}
    expected = {f"made-up-{n}": {**record, "id": f"made-up-{n}"} for n, (_, record) in answers.items() if record}
    assert {record["id"]: record for record in kept} == without_moves | expected and len(kept) == len(rows)
    # Nothing is left to ask for, and only the two games with moves make a card.
    pl.ensure_games()
    assert lichess.asked == []
    state = player()
    assert {card["id"] for card in play(monkeypatch, state, 0, count=2)} == {f"lines-{key}" for key in expected}
    assert pl.next_card(state) is None


def too_slow(games):
    raise httpx.ReadTimeout("too slow")


@pytest.mark.parametrize("reply", [
    pytest.param(lambda games: httpx.Response(429), id="too-many-requests"),
    pytest.param(too_slow, id="timeout"),
    pytest.param(lambda games: httpx.Response(200, text=ndjson(games)[:-9]), id="cut-off"),
    pytest.param(lambda games: httpx.Response(200, text="[]\n"), id="not-a-game"),
    pytest.param(lambda games: httpx.Response(200, text=""), id="empty"),
    pytest.param(lambda games: httpx.Response(200, text=ndjson({"99999999": "e4 e5"})), id="another-game"),
])
def test_after_a_failure_nothing_is_written_and_the_next_request_waits_a_minute(client, monkeypatch, lichess, reply):
    rows = stock(18)
    set_pool(monkeypatch, *rows)
    puzzle_rating.save_state(player())
    works, lichess.reply = lichess.reply, reply
    loading = {"error": "Loading new cards. Try again in a moment."}
    assert serve(client) == loading and len(lichess.asked) == 1
    assert not Path(pl.games_path()).exists()
    lichess.reply = works
    lichess.now += 59.9
    assert serve(client) == {"error": "No cards left. Lichess can't be reached."} and len(lichess.asked) == 1
    lichess.now += 0.1
    assert serve(client) == loading and len(lichess.asked) == 2
    # The games are there now, so the next try gives a card.
    assert serve(client)["id"] in {f"lines-{row['id']}" for row in rows}


def test_a_card_from_a_low_stock_sends_for_more_games(client, monkeypatch, lichess):
    rows = stock(18)
    set_pool(monkeypatch, *rows)
    store(rows[0])
    puzzle_rating.save_state(player())
    assert serve(client)["id"] == f"lines-{rows[0]['id']}"
    # The page has its card, and the games of the other puzzles are there before the stock is used up.
    request, = lichess.asked
    assert set(request) == game_ids(rows[1:]) and len(pl.read_games()) == len(rows)


def test_one_thread_loads_at_a_time(client, monkeypatch, lichess):
    monkeypatch.setattr(pl, "threading", threading)
    set_pool(monkeypatch, *stock(18))
    sent, arrived = threading.Event(), threading.Event()
    works = lichess.reply

    def slow(games):
        sent.set()
        assert arrived.wait(10)
        return works(games)

    def loaders():
        return [thread for thread in threading.enumerate() if thread.name.endswith("(_load_games_worker)")]

    lichess.reply = slow
    try:
        for _ in range(3):
            assert serve(client) == {"error": "Loading new cards. Try again in a moment."}
            assert sent.wait(10)
        loader, = loaders()
        assert loader.daemon and len(lichess.asked) == 1
        arrived.set()
        loader.join(10)
        assert "id" in serve(client)
    finally:
        # A thread that outlives the test would find the real Lichess and the folder of the app.
        arrived.set()
        for thread in loaders():
            thread.join(10)


def test_nothing_is_asked_for_when_downloads_are_switched_off(client, monkeypatch, lichess):
    monkeypatch.setattr(config, "PUZZLE_DOWNLOAD", False)
    set_pool(monkeypatch, *stock(18))
    assert serve(client) == {"error": "No cards left. Lichess can't be reached."}
    assert lichess.asked == []


@pytest.mark.parametrize(("name", "tapped", "given", "ok", "headline"), [
    pytest.param("check", "e2h5", "e2h5", True, "Right.", id="the-best-move"),
    pytest.param("check", "e2c4", "e2c4", False, "Not quite: Bh5+.", id="another-move"),
    pytest.param("check", "a1h8", "a1h8", False, "Not quite: Bh5+.", id="not-a-legal-move"),
    pytest.param("pawn", "c7c8", "c7c8q", True, "Right.", id="a-pawn-becomes-a-queen"),
    pytest.param("pawn", "c7d8", "c7d8q", False, "Not quite: c8=Q+.", id="another-new-queen"),
])
def test_only_the_best_move_is_right(client, monkeypatch, name, tapped, given, ok, headline):
    row, game = POSITIONS[name] if name != "pawn" else made_up(
        "Kh7 Kh1 Kh8 Kg1 a6 c7 a5", "c8=Q+ Kh7 Kf1", QUEEN)
    set_pool(monkeypatch, {**row, "rating": 1000, "rd": 80, "themes": ["endgame"]})
    puzzle_scan.append_record(pl.games_path(), game)
    result = answer(client, serve(client), tapped).json()
    assert (result["ok"], result["headline"]) == (ok, headline)
    assert (result["answer"], result["expected"]) == (given, row["moves"][1])
    # The board shows the best move and what follows it, whatever was tapped.
    assert result["marks"] == {"move": row["moves"][1], "squares": []}
    assert result["line"]["ucis"][3:] == row["moves"]


@pytest.mark.parametrize(("call", "uci", "error"), [
    ("hanging", "e2h5", "Answer the question on this card."),
    ("take", "e2h5", "Answer the question on this card."),
    ("none", None, "Answer the question on this card."),
    ("reply", None, "Answer the question on this card."),
    ("reply", "e2", "Tap the starting square and then the destination."),
    ("reply", "e2h9", "Tap the starting square and then the destination."),
    ("reply", "0000", "Tap two different squares."),
])
def test_an_answer_that_does_not_fit_the_card_is_refused(client, monkeypatch, call, uci, error):
    set_pool(monkeypatch, puzzle(1, "check"))
    store(puzzle(1, "check"))
    card = serve(client)
    refused = answer(client, card, uci, call)
    assert (refused.status_code, refused.json()) == (400, {"error": error})
    assert puzzle_scan.histories(puzzle_rating.load_state(), "lines") == {}
    assert answer(client, card, "e2h5").json()["ok"]


def test_one_exact_attempt_stats_and_day_progress(client, monkeypatch, streak_clock):
    streak_clock("2026-10-16T02:59")
    monkeypatch.setattr(puzzle_safety, "daily_goal", lambda: 0)
    monkeypatch.setattr(puzzle_scan, "today_cards", lambda state, today: [])
    monkeypatch.setattr(puzzle_endgame, "pool", lambda: {"cards": []})
    before = puzzle_rating.load_state()
    url = f"/api/puzzle/day?day={config.training_day(NOW)}"
    day = client.get(url).json()
    assert "lines" not in day and "lines" in ATTEMPT_MODES
    assert day["goals"] == {"endgame": 0, "lines": 10, "tactics": 10}
    monkeypatch.setattr(puzzle_session, "time", SimpleNamespace(time=lambda: 100.0))
    monkeypatch.setattr(pl, "time", SimpleNamespace(time=lambda: 112.34))
    first, second = puzzle(1, "check"), puzzle(2, "capture")
    set_pool(monkeypatch, first)
    store(first, second)
    card = serve(client)
    assert client.get("/api/puzzle/current").json() == {"active": False}
    for route in ("move", "hint", "giveup"):
        assert client.post("/api/puzzle/" + route, json={"id": card["id"], "uci": "e2h5"}).status_code == 400
    assert mcp_server.solve_puzzle("Bh5+") == {"error": "Answer this card on the board."}
    assert answer(client, {**card, "id": "old"}, "e2h5").status_code == 409
    result = answer(client, card, "e2h5").json()
    assert result["ok"]
    assert result["day"] == client.get(url).json()["lines"] == {
        "done": 1, "goal": 10, "clean": 1, "text": "Today 1/10 · right first try 1/1",
    }
    again = answer(client, card, "e2c4")
    assert (again.status_code, again.json()) == (400, {"error": "This card is already answered."})
    state = puzzle_rating.load_state()
    assert state.pop("quizzes") == {"lines": {"lines-made-up-1": {"history": [{
        "at": NOW.isoformat(timespec="seconds"), "ok": True, "kind": "reply",
        "answer": "e2h5", "expected": "e2h5", "secs": 12.3, "plies": 4, "step": 2,
    }]}}}
    assert state == {k: v for k, v in before.items() if k != "quizzes"} | {
        "daily_streak": 1, "best_daily_streak": 1, "last_active_date": "2026-10-15",
    }
    set_pool(monkeypatch, first, second)
    card = serve(client)
    assert (card["id"], card["day"]) == ("lines-made-up-2", result["day"])
    result = answer(client, card, "e2h5").json()
    assert not result["ok"]
    assert result["day"] == {"done": 2, "goal": 10, "clean": 1, "text": "Today 2/10 · right first try 1/2"}
    assert puzzle_rating.load_state()["daily_streak"] == 1
    assert client.get("/api/puzzle/state").json()["lines"] == {
        "n": 2, "lines": ["Line vision: right 1/2 at 4 half-moves"],
    }
    assert client.get(url).json() == {
        **day, "lines": result["day"],
        "goals": {"endgame": 0, "tactics": 10},
        "your_games": {"done": 0, "goal": 0, "clean": 0, "text": "Today 0/0"},
    }


def test_the_drill_never_asks_the_engine(client, monkeypatch):
    calls = []

    def refuse(*args, **kwargs):
        calls.append(args)
        raise RuntimeError("unexpected engine call")

    monkeypatch.setattr(engine._EnginePool, "analyse", refuse)
    monkeypatch.setattr(lines, "engine_line", refuse)
    monkeypatch.setattr(routes, "_has_engine", lambda: True)
    set_pool(monkeypatch, puzzle(1, "check"))
    store(puzzle(1, "check"))
    card = serve(client)
    assert answer(client, card, "e2c4").json()["ok"] is False
    assert calls == []


def test_only_the_next_card_reads_the_puzzle_files(client, monkeypatch):
    calls = []
    monkeypatch.setattr(puzzles, "_merged_pool", lambda: calls.append("files") or [puzzle(1, "check")])
    monkeypatch.setattr(puzzle_shards, "ensure_all_bands", lambda: calls.append("download"))
    store(puzzle(1, "check"))
    assert client.get("/api/puzzle/day").json()["goals"]["lines"] == 10
    assert client.get("/api/puzzle/state").json()["lines"] == {"n": 0, "lines": []}
    assert calls == [] and pl.SOURCE not in jobs._pool_modes
    card = serve(client)
    assert calls == ["download", "files"]
    assert answer(client, card, "e2h5").json()["ok"]
    assert client.get("/api/puzzle/day").status_code == 200
    assert calls == ["download", "files"]


def test_preview_is_the_next_card(client, monkeypatch, tmp_path):
    rows = stock(36)
    set_pool(monkeypatch, *rows)
    store(*rows)
    puzzle_rating.save_state(player())
    fens = set()
    for uci in ("a1a2", "e2h5", "e3e4", "a1a2"):
        card = assert_preview_is_the_next_card(client, "lines", tmp_path / "puzzles" / "state.json")
        assert answer(client, card, uci).status_code == 200
        fens.add(card["fen"])
    assert len(fens) > 1


def test_preview_starts_no_download(client, monkeypatch):
    calls = []
    monkeypatch.setattr(puzzle_shards, "ensure_all_bands", lambda: calls.append("puzzles"))
    monkeypatch.setattr(pl, "ensure_games", lambda: calls.append("games"))
    puzzle_rating.load_state()
    set_pool(monkeypatch)
    assert preview(client, "lines") == {}
    set_pool(monkeypatch, puzzle(1, "check"))
    store(puzzle(1, "check"))
    assert preview(client, "lines").keys() == {"fen", "last_move", "side_to_move"}
    assert calls == []
    serve(client)
    assert calls == ["puzzles", "games"]


def test_line_vision_payloads_have_no_hangul(client, monkeypatch):
    set_pool(monkeypatch, puzzle(1, "check"))
    store(puzzle(1, "check"))
    card = serve(client)
    result = answer(client, card, "e2c4").json()
    assert result["headline"] == "Not quite: Bh5+."
    for payload in (card, result, serve(client), client.get("/api/puzzle/state").json()["lines"], pl.LOADING):
        assert not HANGUL.search(json.dumps(payload, ensure_ascii=False))


@pytest.mark.parametrize(("cards", "n", "text"), [
    pytest.param([], 0, [], id="no-answers"),
    pytest.param(["hanging +", "take +", "reply -"], 0, [], id="old-cards-alone"),
    pytest.param(["4 +-", "4 -+", "4 +"], 3, ["Line vision: right 2/3 at 4 half-moves"], id="first-tries"),
    pytest.param(["reply +", "take +", "7 +", "3 -", "4 -", "3 +"], 4,
                 ["Line vision: right 1/2 at 3 half-moves · 0/1 at 4 · 1/1 at 7"], id="by-length"),
])
def test_the_stats_count_the_first_answer_on_each_new_card(cards, n, text):
    # "4 -+" is a card of four half-moves, missed at first and right the next day.
    docs = {}
    for key, tries in enumerate(cards):
        kind, marks = tries.split()
        fields = {"kind": "reply", "plies": int(kind)} if kind.isdigit() else {"kind": kind}
        if kind == "take":
            fields["plies"] = 4
        docs[str(key)] = {"history": [
            {"at": f"2026-10-{15 + day}T12:00:00", "ok": mark == "+", **fields} for day, mark in enumerate(marks)
        ]}
    assert pl.stats({"quizzes": {"lines": docs}}) == {"n": n, "lines": text}


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_line_vision_board():
    subprocess.run(["node", Path(__file__).parent / "js/lines.mjs"], check=True, timeout=30)
