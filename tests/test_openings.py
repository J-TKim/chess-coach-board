"""Local ECO/opening lookup (no engine — pure python-chess over the vendored Lichess dataset)."""
from __future__ import annotations

import io

import chess.pgn

from server.core import multipgn, openings


def test_najdorf_deepest_match():
    eco, name = openings.classify_from_pgn("1. e4 c5 2. Nf3 d6 3. d4 cxd4 4. Nxd4 Nf6 5. Nc3 a6")
    assert eco == "B90"
    assert name == "Sicilian Defense: Najdorf Variation"


def test_transposition_matches_via_epd():
    # Italian reached by a different move order (2...Bc4 before ...Nc6) lands on the same position.
    _, direct = openings.classify_from_pgn("1. e4 e5 2. Nf3 Nc6 3. Bc4")
    _, transposed = openings.classify_from_pgn("1. e4 e5 2. Bc4 Nc6 3. Nf3")
    assert direct == transposed == "Italian Game"


def test_classify_from_fens_keeps_deepest():
    board = chess.Board()
    fens = []
    for mv in "e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3 a6".split():
        board.push_san(mv)
        fens.append(board.fen())
    eco, name = openings.classify_from_fens(fens)
    assert (eco, name) == ("B90", "Sicilian Defense: Najdorf Variation")


def test_classify_from_fens_matches_epd_at_every_fixture_position():
    import test_chesscom
    import test_insights_build
    import test_insights_dataset
    import test_insights_routes
    import test_mistake_puzzles
    from test_endgame import ROOK, SEVEN
    from test_multipgn import TWO_GAMES

    # Games that differ only in length, headers or clocks share the same prefixes.
    pgns = [
        *multipgn.split_pgn(TWO_GAMES),
        test_chesscom._PGN,  # Also Lichess and analysis cache.
        test_chesscom._PGN_LIVE,  # Also jobs and Supabase.
        test_chesscom._PGN_FALLBACK, test_mistake_puzzles._PGN,
        "1. e4 c5 2. Nf3 d6 3. d4 cxd4 4. Nxd4 Nf6 5. Nc3 a6",
        "1. e4 e5 2. Nf3 Nc6 3. Bc4", "1. e4 e5 2. Bc4 Nc6 3. Nf3",
        "1. b3 b6", "1. a3 a6", "1. Nf3 d5",
        "1. c4 c5 2. Nc3 Nc6 3. g3", "1. c4 c5 2. Nc3 Nc6 3. e3",
        f'[FEN "{chess.STARTING_FEN.replace("0 1", "0 2")}"]\n\n2. c4 c5 3. Nc3 Nc6 4. g3',
        "Nf3 Nf6 Ng1 Ng8 " * 21,  # Longest clock fixture.
        *(test_insights_dataset._pgn(seed, {}) for seed in range(3)),
        # Build, CLI and recurring themes use the same seeded games.
        *(test_insights_build._pgn(seed, "600" if seed < 6 else "180") for seed in range(8)),
        *(test_insights_routes._pgn(seed, "600", 0) for seed in range(10)),
        test_insights_routes._pgn(9, "600", 0, prefix=test_insights_routes.TRANSPOSED),
        f'[FEN "{ROOK}"]\n\n31. a3 h6 32. b3 g6 33. c3',
        f'[FEN "{ROOK.replace(" w ", " b ")}"]\n\n31... h6 32. a3 g6',
        f'[FEN "{ROOK[:-2]}30"]\n\n30. a3', f'[FEN "{SEVEN}"]\n\n31. a3',
        *(f'[FEN "rnb3k1/5ppp/8/8/8/8/PPP5/{back} w - - 0 31"]\n\n31. a3'
          for back in ("1R4K1", "1Q4K1", "6K1", "1B4K1", "1N4K1", "1RN3K1", "1RR3K1", "1QR3K1", "1QQ3K1")),
    ]
    book = openings._book()
    for pgn in pgns:
        game = chess.pgn.read_game(io.StringIO(pgn))
        assert game is not None and not game.errors, pgn
        board = game.board()
        fens = [board.fen()]
        for move in game.mainline_moves():
            board.push(move)
            fens.append(board.fen())
        best = (None, None)
        for i, fen in enumerate(fens, 1):
            hit = book.get(chess.Board(fen).epd())
            assert openings.classify_from_fens([fen]) == (hit or (None, None)), fen
            best = hit or best
            assert openings.classify_from_fens(fens[:i]) == best, fen


def test_pseudo_legal_en_passant():
    # The queen on e2 pins the e4 pawn. The old EPD lookup drops f3.
    fen = "rnbqkb1r/ppp2ppp/5n2/3P4/4pP2/2N5/PPPPQ1PP/R1B1KBNR b KQkq f3 0 5"
    board = chess.Board(fen)
    assert board.has_pseudo_legal_en_passant() and not board.has_legal_en_passant()
    expected = ("C31", "King's Gambit Declined: Falkbeer Countergambit, Rubinstein Variation")
    assert openings._book()[board.epd()] == expected
    assert openings.classify_from_fens([board.fen()]) == expected
    assert openings.classify_from_fens([fen]) == (None, None)  # The four-field key keeps f3.


def test_no_match_returns_none():
    # A position off-book by move 1 (and an empty input) yields no name rather than raising.
    assert openings.classify_from_fens([]) == (None, None)


def test_book_loaded():
    assert len(openings._book()) > 3000
