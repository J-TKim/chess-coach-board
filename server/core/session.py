"""Process-wide review session state shared between the MCP tools and (later) the web layer.

The MCP `analyze_game` tool *writes* the session; `goto_mistake` mutates `current_index`;
the future FastAPI board will *read* it. Keeping this a single in-memory singleton is the
explicit design choice from the plan (one process, one session)."""
from __future__ import annotations

import statistics
from typing import Literal, Optional

from pydantic import BaseModel, Field

from server import config
from server.core import openings
from server.core.evaluation import (
    CLOCK_CHECKPOINT_MOVES,
    CLOCK_PLAN_TOLERANCE_SECONDS,
    CLOCK_PLANS,
    MIDDLEGAME_MOVES,
    RUSHED_CLOCK_SHARE,
    RUSHED_SECONDS,
    TIME_BAR_CAP_SECONDS,
    Classification,
    is_rushed,
    time_control_clock,
)


class MoveReview(BaseModel):
    """Full review of a single one of *my* moves."""

    ply: int  # 1-based half-move number in the game
    move_number: int  # full-move number (e.g. 4 for "4. Nf3")
    color: str  # "white" | "black" (whose move this is)
    move_san: str
    move_uci: str
    fen_before: str
    fen_after: str
    eval_before: float  # centipawns from my perspective (best available), mate -> +/-MATE
    eval_after: float  # centipawns from my perspective after my move
    win_before: float  # win% from my perspective (best available)
    win_after: float  # win% from my perspective after my move
    win_swing: float  # win_before - win_after (>=0 means I lost ground)
    classification: Classification
    best_move_san: str
    best_line_uci: list[str] = Field(default_factory=list)
    best_line_san: list[str] = Field(default_factory=list)
    accuracy: float
    comment: str = ""  # engine-grounded prose explanation (mistakes only); no LLM/extra engine cost
    # Clock context (seconds), parsed from PGN [%clk] when present — both None if the PGN has no
    # clocks. clock_after = my remaining time after this move; opp_clock = opponent's remaining
    # at their previous move. Powers the time-trouble motif.
    clock_after: Optional[float] = None
    opp_clock: Optional[float] = None
    # Seconds the player actually spent on this move (clock_before - clock_after + increment),
    # derived from [%clk] + the TimeControl increment. None when the PGN has no clocks. Lets the
    # coach tell a long-think misjudgement from a blitzed-out / time-scramble blunder.
    seconds_spent: Optional[float] = None


class ReviewSession(BaseModel):
    """Everything about one analysed game."""

    pgn: str
    player: str  # "white" | "black" — whose mistakes we reviewed
    headers: dict[str, str] = Field(default_factory=dict)
    result: str = "*"
    # Game speed bucket (bullet/blitz/rapid/classical/correspondence/unknown), from the
    # TimeControl header. Lets coaching apply mode-appropriate expectations.
    speed: str = "unknown"
    accuracy_white: float = 100.0
    accuracy_black: float = 100.0
    all_moves: list[MoveReview] = Field(default_factory=list)  # every move by `player`
    mistakes: list[MoveReview] = Field(default_factory=list)  # inaccuracy/mistake/blunder
    current_index: int = 0  # index into `mistakes`
    explore_fen: Optional[str] = None
    # Cache for the opt-in Claude-written coaching summary (generated once on demand via
    # /api/coach, then reused). Cleared naturally when a new game replaces the session.
    coach_ai_text: Optional[str] = None
    # Skill-adaptive review: the Elo we tuned the mistake thresholds to (normalized scale),
    # where it came from, the resulting (inaccuracy, mistake, blunder) win%-drop cutoffs, and
    # the sweep depth used. review_elo None -> default 5/10/15 thresholds.
    review_elo: Optional[float] = None
    elo_source: Optional[str] = None
    thresholds: Optional[list[float]] = None
    sweep_depth: Optional[int] = None
    # Per-node timeline of the whole game (both sides): one entry per position from the
    # start (node 0) to the final position. Powers the win graph, arrow-key navigation,
    # and the move/best arrows on the board. Each entry is a plain dict (see build_timeline).
    timeline: list[dict] = Field(default_factory=list)


# Module-level singleton.
_SESSION: Optional[ReviewSession] = None


def set_session(session: ReviewSession) -> None:
    global _SESSION
    _SESSION = session


def get_session() -> Optional[ReviewSession]:
    return _SESSION


def clear_session() -> None:
    global _SESSION
    _SESSION = None


def resolve_opening(sess: ReviewSession) -> str:
    """Display opening name for a session: PGN `Opening` header if present, else a local
    lookup over the timeline FENs (so Chess.com exports without opening tags still get named),
    else the bare `ECO` header, else "". Header-first keeps Lichess's own labels authoritative;
    the engine-free fallback (`openings.classify_from_fens`) mirrors what history records."""
    name = (sess.headers.get("Opening") or "").strip()
    if name:
        return name
    fens = [fen for n in sess.timeline if (fen := n.get("fen"))]
    _, classified = openings.classify_from_fens(fens)
    return classified or (sess.headers.get("ECO") or "").strip()


def format_seconds(seconds: float, style: Literal["compact", "clock", "tenths"] = "compact") -> str:
    seconds = max(0.0, seconds)
    if style == "tenths":
        return f"{seconds:.1f}s"
    minutes, remainder = divmod(int(seconds), 60)
    if style == "clock":
        return f"{minutes}:{remainder:02d}"
    if seconds < 60:
        return f"{seconds:.0f}s"
    return f"{minutes}m{remainder:02d}s"


def _clock_checkpoints(sess: ReviewSession, plan: dict[int, int] | None) -> list[dict]:
    clocks = {m.move_number: m.clock_after for m in sess.all_moves}
    final_move = sess.all_moves[-1].move_number
    checkpoints = []
    for number in CLOCK_CHECKPOINT_MOVES:
        left = clocks.get(number)
        if left is None and (plan is None or number <= final_move):
            continue
        checkpoint: dict = {"move_number": number, "clock_after": left}
        if plan is not None:
            target = plan[number]
            if left is None:
                status = "game ended"
            elif left > target + CLOCK_PLAN_TOLERANCE_SECONDS:
                status = "fast"
            elif left < target - CLOCK_PLAN_TOLERANCE_SECONDS:
                status = "slow"
            else:
                status = "on plan"
            checkpoint.update(plan=target, status=status)
        checkpoints.append(checkpoint)
    return checkpoints


def time_usage(sess: ReviewSession) -> Optional[dict]:
    clock = time_control_clock(sess.headers.get("TimeControl"))
    timed = [m for m in sess.all_moves if m.clock_after is not None]
    if clock is None or not timed:
        return None
    base = clock[0]
    spents = [m.seconds_spent for m in timed if m.seconds_spent is not None]
    first, last = MIDDLEGAME_MOVES
    last_clock_after = timed[-1].clock_after
    assert last_clock_after is not None
    middlegame = [
        m for m in timed
        if first <= m.move_number <= last and m.seconds_spent is not None
    ]
    return {
        "checkpoints": _clock_checkpoints(sess, CLOCK_PLANS.get(clock)),
        "base_used_percent": round(max(0.0, base - last_clock_after) / base * 100.0, 1),
        "median_seconds_spent": round(statistics.median(spents), 1) if spents else None,
        "avg_seconds_spent": round(sum(spents) / len(spents), 1) if spents else None,
        "rushed_middlegame_moves": sum(is_rushed(m.seconds_spent, m.clock_after, base) for m in middlegame),
        "middlegame_moves": len(middlegame),
    }


def time_view(sess: ReviewSession, usage: Optional[dict]) -> Optional[dict]:
    clock = time_control_clock(sess.headers.get("TimeControl"))
    if usage is None or clock is None:
        return None
    checkpoints = []
    for checkpoint in usage["checkpoints"]:
        parts = [f"Move {checkpoint['move_number']}"]
        if checkpoint["clock_after"] is not None:
            parts.append(f"{format_seconds(checkpoint['clock_after'], 'clock')} left")
        line = {}
        if "plan" in checkpoint:
            line["status"] = checkpoint["status"]
            parts.extend([f"plan {format_seconds(checkpoint['plan'], 'clock')}", checkpoint["status"]])
        line["text"] = " · ".join(parts)
        checkpoints.append(line)
    median = usage["median_seconds_spent"]
    median_text = (
        f"median {format_seconds(median, 'tenths')} per move" if median is not None else "median unavailable"
    )
    moves = []
    for m in sess.all_moves:
        if m.clock_after is None:
            continue
        parts = [f"Move {m.move_number}"]
        if m.seconds_spent is not None:
            parts.append(format_seconds(m.seconds_spent, "tenths"))
        parts.append(f"{format_seconds(m.clock_after, 'clock')} left")
        moves.append({
            "ply": m.ply,
            "move_number": m.move_number,
            "seconds_spent": m.seconds_spent,
            "clock_after": m.clock_after,
            "rushed": is_rushed(m.seconds_spent, m.clock_after, clock[0]),
            "label": " · ".join(parts),
        })
    first, last = MIDDLEGAME_MOVES
    rushed_count = usage["rushed_middlegame_moves"]
    return {
        "checkpoints": checkpoints,
        "moves": moves,
        "rushed_seconds": RUSHED_SECONDS,
        "bar_cap_seconds": TIME_BAR_CAP_SECONDS,
        "legend": {
            "scale": (
                f"Bar height = seconds per move ({TIME_BAR_CAP_SECONDS:g}s cap) · "
                f"dashed line = {RUSHED_SECONDS:g}s"
            ),
            "classes": ["blunder", "mistake", "inaccuracy"],
            "rushed": (
                f"Top mark = rushed ({RUSHED_SECONDS:g}s or less with over "
                f"{RUSHED_CLOCK_SHARE:.0%} of the base time left)"
            ),
        },
        "summary_text": (
            f"Base time used {usage['base_used_percent']:.0f}% · {median_text} · "
            f"rushed in moves {first}–{last}: {rushed_count} of {usage['middlegame_moves']}"
        ),
    }


def summarize_session(sess: ReviewSession) -> dict:
    """Compact, JSON-friendly summary of a session.

    Shared by the MCP `analyze_game` tool and the web `GET /api/session` route so both
    surfaces present an identical mistake list.
    """
    clock = time_control_clock(sess.headers.get("TimeControl"))
    base = clock[0] if clock else None
    mistakes = [
        {
            "index": i,
            "ply": m.ply,
            "move_number": m.move_number,
            "color": m.color,
            "move_san": m.move_san,
            "classification": m.classification,
            "win_swing": m.win_swing,
            "eval_before": round(m.eval_before / 100.0, 2),
            "eval_after": round(m.eval_after / 100.0, 2),
            "best_move_san": m.best_move_san,
            "fen_before": m.fen_before,
            "move_uci": m.move_uci,
            "comment": m.comment,
            "node_index": m.ply - 1,  # the timeline node whose outgoing move is this mistake
            "seconds_spent": m.seconds_spent,
            "clock_after": m.clock_after,
            "rushed": is_rushed(m.seconds_spent, m.clock_after, base),
        }
        for i, m in enumerate(sess.mistakes)
    ]
    # Engine-free coaching blurb (history.coach_summary) — always computed (it's free). Lazy import
    # avoids a circular dependency (history imports session); never allowed to break the summary.
    coach = None
    try:
        from server.core import history

        coach = history.coach_summary(sess)
    except Exception:
        coach = None
    return {
        "result": sess.result,
        "player": sess.player,
        "white": sess.headers.get("White", "?"),
        "black": sess.headers.get("Black", "?"),
        "opening": resolve_opening(sess),
        "speed": sess.speed,
        "time_control": sess.headers.get("TimeControl") or None,
        "accuracy_white": sess.accuracy_white,
        "accuracy_black": sess.accuracy_black,
        "num_my_moves": len(sess.all_moves),
        "num_mistakes": len(sess.mistakes),
        "mistakes": mistakes,
        "time_usage": time_usage(sess),
        "coach_summary": coach,
        "current_index": sess.current_index,
        "review_elo": sess.review_elo,
        "elo_source": sess.elo_source,
        "thresholds": sess.thresholds,
        "sweep_depth": sess.sweep_depth,
    }


def goto_core(index: int) -> dict:
    """Move the review cursor to mistake `index` and return the position before it.

    Shared by the MCP `goto_mistake` tool and the web `GET /api/position/{index}` route.
    Returns an `error` key (rather than raising) so both surfaces handle it uniformly.
    """
    sess = get_session()
    if sess is None:
        return {"error": "No game analysed yet. Call analyze_game first."}
    if not sess.mistakes:
        return {"error": "The analysed game has no flagged mistakes."}
    if index < 0 or index >= len(sess.mistakes):
        return {"error": f"index out of range 0..{len(sess.mistakes) - 1}"}

    sess.current_index = index
    sess.explore_fen = None
    m = sess.mistakes[index]
    prompt = (
        f"Move {m.move_number} ({m.color}): {m.move_san} — "
        f"{m.classification} (−{m.win_swing}% win chance)"
    )
    return {
        "index": index,
        "ply": m.ply,
        "move_number": m.move_number,
        "color": m.color,
        "fen": m.fen_before,
        "move_played_san": m.move_san,
        "classification": m.classification,
        "best_move_san": m.best_move_san,
        "best_line_san": m.best_line_san,
        "prompt": prompt,
    }
