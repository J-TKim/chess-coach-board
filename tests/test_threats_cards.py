from collections import Counter

import chess
import pytest

from server import config
from server.core import puzzle_safety, puzzle_threats as threats
from server.insights import critical, dataset, tactic_cards
from test_insights_openings import synthetic_game
from test_tactic_cards import LOOSE_KNIGHT_TAKEN, game, missed_knight


@pytest.fixture
def games(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    loose = missed_knight()
    tactic_cards.review_at(loose, 5).best_line_uci = ["f3d4", "g8f6", "b1c3", "a7a6"]
    judged = synthetic_game(1, "black", ["e4", "Nc6", "Nf3", "Nd4", "h3", "d6"])
    tactic_cards.review_at(judged, 6).seconds_spent = 12
    threats.append_verdicts({
        "game_id": judged.game_id, "side": "black", "picks": [
            {"ply": 2, "expected": threats.NONE, "pv": ["g1f3", "g8f6", "b1c3", "a7a6"], "gain": 30, "missed": False},
            {"ply": 6, "expected": threats.THREAT, "pv": ["f3d4", "g8f6", "d4b5", "a7a6"], "squares": ["d4"],
             "mate": None, "won": 3, "gain": 270, "missed": True},
        ],
    })
    return [loose, judged]


def test_three_kinds_from_stored_picks_and_an_unjudged_game(games):
    quiet, threat, free = threats.threats_pool(games, threats.read_verdicts())
    assert [c["tempt"] for c in (quiet, threat, free)] == [0, 0, 2]
    assert [(c["id"], c["expected"], c["kind"], c["squares"], c["pv_san"]) for c in (quiet, threat, free)] == [
        ("thr-g1-2", "none", None, [], []),
        ("thr-g1-6", "threat", "hanging", ["d4"], ["Nxd4", "Nf6", "Nb5"]),
        ("thr-g0-5", "free", "free", ["d4"], ["Nxd4", "Nf6", "Nc3"]),
    ]
    review = tactic_cards.review_at(games[1], 6)
    assert (threat["game_id"], threat["reviewed_side"], threat["ply"]) == ("g1", "black", 6)
    assert (threat["date"], threat["move_number"], threat["color"], threat["speed"]) == ("2026-11-02", 3, "black", "rapid")
    assert (threat["game_url"], threat["white"], threat["black"]) == (None, None, None)
    assert (threat["fen"], threat["prev_fen"]) == (review.fen_before, games[1].session.timeline[4]["fen"])
    assert (threat["setup"], threat["setup_san"], threat["recapture"]) == ("h2h3", "h3", None)
    assert (threat["pv"], threat["mate"], threat["won"], threat["gain"], threat["others"]) == (
        ["f3d4", "g8f6", "d4b5"], None, 3, 270, [],
    )
    assert (threat["missed"], free["missed"], quiet["missed"]) == (True, True, False)
    assert (threat["secs"], threat["played_san"], threat["note"]) == (12, "d6", "In the game you played d6 in 12s.")
    assert threat["null_fen"] == critical.null_move_fen(review.fen_before)
    assert free["null_fen"] == free["fen"]
    assert threat["title"] == "Their threat: Nxd4"
    assert threat["explain"] == "They threaten to take your knight."
    assert free["title"] == "Free piece: Nxd4"
    assert free["explain"] == "After Nd4, their knight on d4 is left unguarded."
    assert free["note"] == "In the game you played c3."


def test_steps_and_why_describe_the_line_from_the_players_side(games):
    quiet, threat, free = threats.threats_pool(games, threats.read_verdicts())
    assert (threat["steps_lead"], free["steps_lead"]) == ("Their line", "Answer line")
    assert len(threat["steps"]) == len(free["steps"]) == 3
    assert threat["steps"][0].startswith("They: knight takes the knight on d4 (Nxd4)")
    assert free["steps"][0].startswith("You: knight takes the knight on d4 (Nxd4)")
    assert threat["steps"][1].startswith("You:") and free["steps"][1].startswith("They:")
    assert threat["why"] == free["why"] == quiet["steps"] == []
    assert quiet["title"] == "No threat"
    assert quiet["explain"] == "Even with a free move they gain little: nothing hangs and there is no mate threat."
    assert quiet["null_pv"] == ["g1f3", "g8f6", "b1c3"]
    assert len(quiet["why"]) == 3
    assert quiet["why"][0].startswith("They: knight to f3 (Nf3)")
    assert quiet["why"][1].startswith("You: knight to f6 (Nf6)")


def test_pick_wins_over_free_pieces_even_with_different_move_counters(games):
    loose, _ = games
    repeated = game(2, ["Nf3", "Nf6", "Ng1", "Ng8", *LOOSE_KNIGHT_TAKEN], lines={9: ["f3d4"]})
    threats.append_verdicts({"game_id": repeated.game_id, "side": "white", "picks": [{"ply": 9, "expected": threats.NONE}]})
    (card,) = threats.threats_pool([loose, repeated], threats.read_verdicts())
    assert (card["id"], card["expected"], card["null_pv"], card["why"], card["steps"]) == (
        "thr-g2-9", "none", None, [], [],
    )


def test_free_piece_order_prefers_the_greatest_loss_then_game(games):
    loose, _ = games
    taken = game(3, LOOSE_KNIGHT_TAKEN, lines={5: ["f3d4"]})
    other = game(2, ["a3", "a6", *LOOSE_KNIGHT_TAKEN], lines={7: ["f3d4"]})
    tied = game(4, ["h3", "h6", *LOOSE_KNIGHT_TAKEN], lines={7: ["f3d4"]})
    cards = threats.threats_pool([tied, taken, other, loose], {})
    assert [(c["id"], c["missed"]) for c in cards] == [("thr-g0-5", True), ("thr-g2-7", False), ("thr-g4-7", False)]


def test_free_piece_stops_at_the_first_illegal_cached_move(games):
    loose, _ = games
    review = tactic_cards.review_at(loose, 5)
    review.best_line_uci = ["f3d4", "a8a6", "b1c3"]
    (card,) = threats.threats_pool([loose], {})
    assert (card["pv"], card["pv_san"], len(card["steps"])) == (["f3d4"], ["Nxd4"], 1)
    review.best_line_uci = ["a1a4", "g8f6"]
    assert threats.threats_pool([loose], {}) == []


def test_free_piece_requires_a_cached_capture_line():
    assert threats.threats_pool([game(2, LOOSE_KNIGHT_TAKEN)], {}) == []


def loose_knight_on_h5(bishop):
    # 3...Nh5 leaves the knight loose to 4.Qxh5. It attacks a bishop on f4, but nothing when the bishop is on e3.
    return game(2, ["e4", "Nf6", "d3", "a6", bishop, "Nh5", "Qxh5"], lines={7: ["d1h5"]})


def test_free_piece_is_left_out_when_a_piece_of_the_player_hangs_too():
    (card,) = threats.threats_pool([loose_knight_on_h5("Be3")], {})
    assert (card["id"], card["expected"], card["squares"]) == ("thr-g2-7", "free", ["h5"])
    assert threats.threats_pool([loose_knight_on_h5("Bf4")], {}) == []
    # On h6 the bishop hangs to the g7 pawn already before 3...Nh5.
    assert threats.threats_pool([loose_knight_on_h5("Bh6")], {}) == []


def test_dropped_none_pick_does_not_come_back_as_a_free_piece():
    g = loose_knight_on_h5("Bf4")
    pick = {"ply": 7, "expected": threats.NONE}
    assert threats.threats_pool([g], {(g.game_id, "white"): {"picks": [pick]}}) == []


def test_older_pick_lists_other_first_moves(games):
    _, judged = games
    review = tactic_cards.review_at(judged, 6)
    pick = threats.read_verdicts()["g1", "black"]["picks"][1]
    card = threats.threat_card(judged, review, {**pick, "won": 5, "others": ["c2c3", "f1b5"]})
    assert card["explain"] == "They threaten to take your knight. Other threats: c3 and Bb5."
    assert card["others"] == ["c2c3", "f1b5"]


@pytest.fixture
def kingside_game():
    return synthetic_game(1, "black", ["e4", "e5", "Nf3", "Nh6", "Bc4", "f6", "Ng5", "Nf7", "a3", "a6"])


@pytest.mark.parametrize(("pv", "pieces"), [
    (["b1c3", "f8a3", "b2a3"], "bishop"),
    (["g5f7", "a7a6", "f7h8"], "knight and rook"),
    (["g5h7", "a7a6", "h7f6"], "two pawns"),
])
def test_explain_names_captured_pieces_in_order(kingside_game, pv, pieces):
    pick = {"ply": 10, "expected": threats.THREAT, "pv": pv, "won": 3}
    card = threats.threat_card(kingside_game, tactic_cards.review_at(kingside_game, 10), pick)
    assert card["explain"] == f"They threaten to take your {pieces}."


def test_en_passant_names_the_pawn_and_scores_its_original_square():
    judged = synthetic_game(1, "black", ["e4", "a6", "e5", "h6", "a3", "d5"])
    review = tactic_cards.review_at(judged, 6)
    pv = ["b1c3", "d7d5", "e5d6"]
    board = chess.Board(review.fen_before)
    null_board = chess.Board(critical.null_move_fen(review.fen_before))
    squares = threats.answer_squares(board, null_board, pv, None)
    card = threats.threat_card(judged, review, {"ply": 6, "expected": threats.THREAT, "pv": pv, "squares": squares})
    assert card["explain"] == "They threaten to take your pawn."
    assert card["squares"] == ["c3", "d7"]


@pytest.mark.parametrize(("pv", "amount", "expected"), [
    (["b7b8q"], {"won": 6}, "6 points of material"),
    (["b7b8q"], {"won": 1}, "1 point of material"),
    (["b7b8q"], {}, "8 points of material"),
    (["h2h3"], {}, "material"),
    (["h2h3"], {"won": 0}, "material"),
])
def test_no_capture_uses_stored_or_shown_material(pv, amount, expected):
    judged = synthetic_game(1, "black", ["a4", "Nc6", "a5", "h5", "a6", "h4", "axb7", "h3"])
    pick = {"ply": 8, "expected": threats.THREAT, "pv": pv, **amount}
    card = threats.threat_card(judged, tactic_cards.review_at(judged, 8), pick)
    assert card["explain"] == f"They threaten to win {expected}."


@pytest.mark.parametrize(("other_lines", "phrases"), [
    ([["g5f7", "a7a6", "f7h8"]], "Nxf7 then Nxh8"),
    ([["c4f7", "e8e7", "f7d5"], ["b1c3", "f8a3", "b2a3"]], "Bxf7+, and Nc3 then bxa3"),
    ([["g5f7", "a7a6", "f7g5"], ["c4f7"]], "Nxf7 and Bxf7+"),
])
def test_other_threats_show_the_first_move_and_third_ply_captures(kingside_game, other_lines, phrases):
    pick = {"ply": 10, "expected": threats.THREAT, "pv": ["g5h7"],
            "others": [line[0] for line in other_lines], "other_lines": other_lines}
    card = threats.threat_card(kingside_game, tactic_cards.review_at(kingside_game, 10), pick)
    assert card["explain"] == f"They threaten to take your pawn. Other threats: {phrases}."


def test_mate_pick_text():
    judged = synthetic_game(1, "black", ["e4", "e5", "Bc4", "Nc6", "Qh5", "Nf6"])
    pick = {"ply": 6, "expected": threats.THREAT, "mate": 1, "pv": ["h5f7"], "squares": ["e8", "f7"]}
    card = threats.threat_card(judged, tactic_cards.review_at(judged, 6), pick)
    assert (card["kind"], card["title"], card["explain"]) == ("mate", "Their threat: Qxf7#", "They threaten mate in 1.")


@pytest.mark.parametrize(("fen", "pv", "kind"), [
    ("4k3/8/8/8/8/8/1p6/7K w - - 0 7", ["b2b1q"], "promotion"),
    ("4k3/8/8/8/8/1p6/8/7K w - - 0 7", ["b3b2", "h1h2", "b2b1q"], "promotion"),
    ("4k3/8/8/8/1n6/8/8/R3K3 w - - 0 7", ["b4c2"], "fork"),
    ("r3k3/8/8/8/8/8/P7/R3K3 w - - 0 7", ["a8a2"], "capture"),
    ("r3k3/8/8/8/8/2N5/8/4K3 w - - 0 7", ["a8a3", "c3a2", "a3a2"], "attack"),
    ("r3k3/8/8/8/8/2N5/8/4K3 w - - 0 7", ["a8a3"], "other"),
])
def test_threat_kind_from_the_opponents_line(fen, pv, kind):
    assert threats.threat_kind(chess.Board(fen), pv, None) == kind


def test_stale_ply_or_fen_drops_a_pick(games):
    _, judged = games
    review = tactic_cards.review_at(judged, 6)
    pick = threats.read_verdicts()["g1", "black"]["picks"][1]
    assert threats.threat_card(judged, review, {**pick, "ply": 2}) is None
    assert threats.threat_card(judged, review, {**pick, "fen": chess.STARTING_FEN}) is None
    assert threats.threat_card(judged, review, {**pick, "pv": ["a1a4"]}) is None
    judged.session.timeline[5]["fen"] = chess.STARTING_FEN
    threats.append_verdicts({"game_id": judged.game_id, "side": "black", "picks": [pick, {**pick, "ply": 8}]})
    assert threats.threats_pool([judged], threats.read_verdicts()) == []


def card_before_last_move(side, moves, expected, pv):
    g = synthetic_game(5, side, moves)
    pick = {"ply": len(moves), "expected": expected, "pv": pv}
    return threats.threat_card(g, tactic_cards.review_at(g, len(moves)), pick)


@pytest.mark.parametrize(("side", "moves", "pv", "kind"), [
    pytest.param("black", ["e4", "e5", "Nc3", "Qg5", "Nb5", "Kd8"], ["b5c7"], "fork", id="unguarded-pawn-attacked"),
    pytest.param("white", ["e4", "d5", "Nf3", "dxe4", "Nc3"], ["e4f3"], "hanging", id="guarded-knight-attacked-by-a-pawn"),
    pytest.param("white", ["e4", "d5", "a3", "a6", "exd5"], ["d5e4"], "hanging", id="pawn-hanging-before-their-last-move"),
])
def test_hanging_piece_of_the_side_to_move_drops_a_none_pick_but_not_a_threat_pick(side, moves, pv, kind):
    assert card_before_last_move(side, moves, threats.NONE, pv) is None
    card = card_before_last_move(side, moves, threats.THREAT, pv)
    assert card is not None
    assert (card["expected"], card["kind"], card["pv"]) == ("threat", kind, pv)


@pytest.mark.parametrize(("side", "moves"), [
    pytest.param("black", ["e4", "Nc6", "Bb5", "a6"], id="guarded-knight-attacked-by-a-bishop"),
    pytest.param("white", ["e4", "e5", "Nc3", "Qh4", "Nf3"], id="guarded-pawn-attacked-by-the-queen"),
    pytest.param("white", ["e4", "e5", "Nf3", "a6", "Nxe5"], id="only-their-pawn-hangs"),
])
def test_none_pick_keeps_its_card_when_nothing_of_the_side_to_move_hangs(side, moves):
    card = card_before_last_move(side, moves, threats.NONE, [])
    assert card is not None and card["expected"] == "none"


def phase_cards(expected, opening, middlegame, endgame):
    return [
        {"id": f"{expected}-{stage}-{i}", "expected": expected, "missed": False, "fen": fen, "move_number": move}
        for stage, count, fen, move in [
            ("opening", opening, chess.STARTING_FEN, 10),
            ("middlegame", middlegame, chess.STARTING_FEN, 20),
            ("endgame", endgame, "4k3/p7/8/8/8/8/P7/4K3 w - - 0 10", 10),
        ]
        for i in range(count)
    ]


def test_coprime_kind_counts_fit_94_cards_with_ten_quiet_middlegames():
    cards = phase_cards("threat", 59, 23, 13) + phase_cards("none", 63, 10, 13) + phase_cards("free", 19, 28, 37)
    selected = threats.stratified_pool(cards)
    # At 95 cards the no-threat quota rises to 31 and needs an eleventh middlegame.
    assert len(selected) == 94 < len(cards)
    assert Counter(c["id"].rsplit("-", 1)[0] for c in selected) == {
        "threat-opening": 14, "threat-middlegame": 11, "threat-endgame": 9,
        "none-opening": 12, "none-middlegame": 10, "none-endgame": 8,
        "free-opening": 12, "free-middlegame": 10, "free-endgame": 8,
    }


@pytest.mark.parametrize(("middlegame", "total", "changes"), [
    (10, 94, {"none-opening": -2, "none-middlegame": 11, "none-endgame": -2}),
    (16, 144, {"threat-opening": -2, "threat-middlegame": -2, "threat-endgame": 2}),
])
def test_one_more_card_in_any_group_keeps_the_pool_stratified(middlegame, total, changes):
    cards = phase_cards("threat", 59, 23, 13) + phase_cards("none", 63, middlegame, 13) + phase_cards("free", 19, 28, 37)
    groups = {c["id"].rsplit("-", 1)[0]: c for c in cards}
    for key in [None, *groups]:
        pool = cards if key is None else [*cards, dict(groups[key], id=f"{key}-extra")]
        selected = threats.stratified_pool(pool)
        assert len(selected) == total + changes.get(key, 0) < len(pool)
        for kind, count in Counter(c["expected"] for c in pool).items():
            stages = Counter(c["id"].split("-")[1] for c in selected if c["expected"] == kind)
            size = sum(stages.values())
            assert abs(size - len(selected) * count / len(pool)) < 1
            assert stages == threats._largest_remainder_quotas(size, {"opening": 397, "middlegame": 334, "endgame": 269})


@pytest.mark.parametrize(("quiet", "expected"), [
    ((2, 2, 2), {"threat": 5, "none": 5, "free": 4}),
    ((4, 1, 1), {"threat": 5, "none": 4, "free": 4}),
])
def test_largest_remainders_break_ties_in_kind_order(quiet, expected, monkeypatch):
    monkeypatch.setattr(puzzle_safety, "shuffle_key", lambda card: card["id"])
    cards = phase_cards("free", 4, 1, 1) + phase_cards("none", *quiet) + phase_cards("threat", 2, 2, 2)
    assert Counter(c["expected"] for c in threats.stratified_pool(cards)) == expected


@pytest.mark.parametrize(("size", "expected"), [
    (1000, (397, 334, 269)),
    (125, (50, 42, 33)),   # Opening and endgame tie for the last card.
    (400, (159, 134, 107)),  # Middlegame and endgame tie for the last card.
])
def test_largest_remainders_break_ties_in_game_phase_order(size, expected):
    parts = {stage: round(share * 1000) for stage, share in threats.GAME_PHASE_SHARES.items()}
    assert threats._largest_remainder_quotas(size, parts) == dict(zip(("opening", "middlegame", "endgame"), expected))


def test_a_single_kind_can_fit_47_cards_even_when_46_would_need_an_extra_endgame():
    selected = threats.stratified_pool(phase_cards("none", 20, 16, 12))
    assert Counter(c["id"].split("-")[1] for c in selected) == {"opening": 19, "middlegame": 16, "endgame": 12}


def test_selection_prefers_missed_threats_then_shuffle_order_across_builds(monkeypatch):
    cards = phase_cards("threat", 5, 2, 1)
    opening = sorted(cards[:5], key=puzzle_safety.shuffle_key)
    opening[-1]["missed"] = True
    monkeypatch.setattr(dataset, "load_games", lambda: ([], {}))
    monkeypatch.setattr(threats, "threats_pool", lambda games, verdicts: cards)
    first = threats._build_pool()["cards"]
    assert first == threats.serving_order([opening[-1], opening[0], *cards[5:]])
    cards.reverse()
    assert threats._build_pool()["cards"] == first


def test_empty_and_tiny_pools_keep_available_cards_in_game_phase_order():
    assert threats.stratified_pool([]) == []
    opening, endgame = phase_cards("none", 1, 0, 1)
    assert threats.stratified_pool([endgame]) == [endgame]
    assert threats.stratified_pool([endgame, opening]) == [opening, endgame]


@pytest.mark.parametrize(("middlegame", "expected"), [(0, ["opening"]), (8, ["opening", "middlegame"])])
def test_a_pool_without_endgames_can_fit_fewer_than_three_cards(middlegame, expected):
    selected = threats.stratified_pool(phase_cards("none", 10, middlegame, 0))
    assert [c["id"].split("-")[1] for c in selected] == expected


def test_selection_keeps_every_card_when_a_smaller_pool_would_drop_a_phase():
    # Five threats need two middlegames, but four threats leave only two quiet cards.
    cards = phase_cards("threat", 4, 1, 1) + phase_cards("none", 1, 1, 1)
    selected = threats.stratified_pool(cards)
    assert sorted(c["id"] for c in selected) == sorted(c["id"] for c in cards)
    stages = [c["id"].split("-")[1] for c in selected]
    assert stages == sorted(stages, key=["opening", "middlegame", "endgame"].index)


@pytest.fixture
def mixed_games(monkeypatch):
    played = game(2, ["e4", "e5", "Nf3", "Nc6", "Bc4", "Bc5", "d3", "d6",
                      *(["Ng1", "Nb8", "Nf3", "Nc6"] * 4), "O-O", "Nf6", "c3"])
    picks = [{"ply": ply, "expected": "none"} for ply in (1, 3, 5, 7, 25, 27)]
    threats.append_verdicts({"game_id": played.game_id, "side": "white", "picks": picks})
    games = [played]
    for i, move in [(3, 10), (4, 11)]:
        extra = game(i, ["a3"])
        endgame = f"4k3/p7/8/8/8/8/P7/4K3 w - - 0 {move}"
        extra.session.all_moves[0].move_number = move
        extra.session.all_moves[0].fen_before = extra.session.timeline[0]["fen"] = endgame
        threats.append_verdicts({"game_id": extra.game_id, "side": "white", "picks": [{"ply": 1, "expected": "none"}]})
        games.append(extra)
    monkeypatch.setattr(dataset, "load_games", lambda: (games, {}))
    return games


def test_pool_deduplicates_before_counting_endgames(mixed_games):
    cards = threats._build_pool()["cards"]
    assert len(cards) == 5
    assert [c["game_id"] for c in cards if c["game_id"] != mixed_games[0].game_id] == ["g3"]


def test_serving_order_balances_misses_with_quiet_cards_before_the_rest():
    cards = [
        {"id": str(index), "expected": expected, "missed": missed}
        for index, (expected, missed) in enumerate([
            (threats.NONE, False), (threats.FREE, True), (threats.THREAT, False), (threats.NONE, False),
            (threats.THREAT, True), (threats.NONE, False), (threats.FREE, False), (threats.NONE, False),
        ])
    ]
    quiet = sorted((c for c in cards if c["expected"] == threats.NONE), key=puzzle_safety.shuffle_key)
    lead = [cards[1], cards[4], *quiet[:2]]
    rest = [cards[2], cards[6], *quiet[2:]]
    assert threats.serving_order(cards) == (
        sorted(lead, key=puzzle_safety.shuffle_key) + sorted(rest, key=puzzle_safety.shuffle_key)
    )


def test_pool_rebuilds_on_new_and_changed_verdict_files(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(threats, "_POOL", {})
    loose = missed_knight()
    blitz = synthetic_game(3, "white", LOOSE_KNIGHT_TAKEN, speed="blitz")
    games = [loose, blitz]
    monkeypatch.setattr(dataset, "load_games", lambda: (games, {}))
    monkeypatch.setattr(dataset, "history_key", lambda: tuple(g.game_id for g in games))
    first = threats.pool()
    assert [(c["id"], c["expected"]) for c in first["cards"]] == [("thr-g0-5", "free")]
    assert threats.pool() is first

    record = {"game_id": loose.game_id, "side": "white", "picks": [{"ply": 5, "expected": threats.NONE}]}
    threats.append_verdicts(record)
    second = threats.pool()
    assert [(c["id"], c["expected"]) for c in second["cards"]] == [("thr-g0-5", "none")]
    assert threats.pool() is second

    threats.append_verdicts({**record, "picks": []})
    threats.append_verdicts({**record, "game_id": blitz.game_id, "picks": [{"ply": 3, "expected": threats.NONE}]})
    third = threats.pool()
    assert third == first and third is not first
    assert threats.pool() is third

    games.remove(loose)
    assert threats.pool()["cards"] == []


@pytest.mark.parametrize(("fen", "setup", "previous_capture", "score"), [
    pytest.param(chess.STARTING_FEN, "g1f3", None, 0, id="quiet"),
    pytest.param("4k3/8/8/8/2p5/8/3R4/4K3 b - - 0 1", "c4c3", None, 3, id="pawn-attacks-rook"),
    pytest.param("4k3/r7/8/8/8/8/B7/4K3 b - - 0 1", "a7a6", None, 2, id="moved-rook-still-attacks-bishop"),
    pytest.param("4k3/r7/8/8/8/8/B7/4K3 b - - 0 1", "e8f8", None, 0, id="stationary-old-attack"),
    pytest.param("r3k3/8/n7/8/8/2n5/Q7/4K3 b - - 0 1", "a6c7", None, 4, id="uncovered-rook-on-attacked-queen"),
    pytest.param("r3k3/8/r7/8/8/8/B7/4K3 b - - 0 1", "a6a5", None, 2, id="rook-line-still-blocked"),
    pytest.param("4k3/1b6/2p5/8/8/8/4K3/8 b - - 0 1", "c6c5", None, 1, id="line-into-king-zone"),
    pytest.param("4k3/1b6/2p5/8/8/8/8/K7 b - - 0 1", "c6c5", None, 0, id="line-misses-king-zone"),
    pytest.param("7k/1b6/2p5/1P6/4R3/8/8/6K1 b - - 0 1", "c6b5", "a4", 5, id="fresh-capture-all-terms"),
    pytest.param("7k/1b6/2p5/1P6/4R3/8/8/6K1 b - - 0 1", "c6b5", "b5", 4, id="recapture-not-fresh"),
])
def test_setup_tempt_terms(fen, setup, previous_capture, score):
    board = chess.Board(fen)
    assert board.is_valid()
    assert threats.setup_tempt(board, board.parse_uci(setup), previous_capture) == score


@pytest.mark.parametrize(("moves", "score"), [
    (["e4", "d5", "exd5", "Qxd5", "Nc3"], 0),
    (["f4", "e5", "Nc3", "exf4", "d4"], 1),  # The fresh capture is the whole score.
])
def test_none_card_uses_the_actual_preceding_capture(moves, score):
    g = game(5, moves)
    pick = {"ply": 5, "expected": threats.NONE, "gain": 30}
    (card,) = threats.threats_pool([g], {(g.game_id, "white"): {"picks": [pick]}})
    assert card["tempt"] == score
