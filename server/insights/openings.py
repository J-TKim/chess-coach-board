import chess

SIDES = ("white", "black")
ALL = "all"


def numbered(start, ucis):
    return chess.Board(start).variation_san([chess.Move.from_uci(uci) for uci in ucis])
