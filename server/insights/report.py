import datetime

from server.insights.critical import CLOCK_SPLITS, FAST_SECONDS
from server.insights.explainer import ORDINALS, tag_label
from server.insights.filters import colors_text, describe
from server.insights.openings import ALL, SIDES, WORSE_THAN
from server.insights.sessions import ELO_SCALE, RATING_STEP, SESSION_GAP_MINUTES
from server.insights.stats import BOOTSTRAP_SAMPLES, MIN_GAMES, MIN_MOVES

TOP = 5
SPLIT_LABELS = {
    "all": "all clocks",
    "clock_over_half": "clock > 50% of base",
    "clock_half_or_less": "clock ≤ 50% of base",
}
DEFINITION_LABELS = {
    "threat": "Threat positions (null move gives the opponent ≥200 cp or a new mate)",
    "only_move": "Only-move positions (best beats 2nd best by ≥ the game's mistake threshold)",
    "non_critical": "Neither (control)",
}
OTHER_FACTORS = ("phase", "time_bucket", "opening", "color", "thrown_win")
COST_FACTOR_TITLES = {
    "tag": "Mistake type",
    "sub": "Mistake sub-type",
    "tactic_kind": "Missed tactic: simple capture or real tactic",
    "thrown_win": "Thrown win",
    "time_bucket": "Time spent on the move",
    "phase": "Game phase",
    "opening": "Opening family",
    "color": "Your colour",
}
GAME_FACTOR_TITLES = {
    "session_game": "Game number in the session",
    "after": "Previous game in the session",
    "hour": "Local hour of the game's end (exploratory)",
    "opponent": "Opponent rating, opponent − you",
}
GAME_LEVEL_NAMES = {
    "first": "first game",
    "after_win": "after a win",
    "after_draw": "after a draw",
    "after_loss": "after a loss",
    "after_unknown": "after an unfinished game",
    "weaker": f"{RATING_STEP}+ weaker",
    "similar": f"within {RATING_STEP - 1}",
    "stronger": f"{RATING_STEP}+ stronger",
}
HOUR_NOTE = (
    "Hour rows are exploratory: five buckets with unadjusted intervals, so one can stand out by chance; no Holm or "
    "other correction is applied, only this label."
)


def ci(values):
    return f"{values[0]} to {values[1]}" if values else "n/a"


def signed(value):
    return f"{value:+}" if value is not None else "n/a"


def level_line(level, share_of="all loss"):
    return (
        f"**{level['level']}**: {level['loss_per_game']} win%/game (95% CI {ci(level['loss_per_game_ci'])}), "
        f"{level['share_pct']}% of {share_of} ({ci(level['share_pct_ci'])}); "
        f"{level['n_moves']} moves in {level['n_games']} games"
    )


def cost_level_name(factor, level):
    if factor in OTHER_FACTORS:
        return level
    primary, _, sub = level.partition(":")
    return tag_label(primary, sub)


def scarce(flag):
    return " · not enough data" if flag else ""


def window_name(window):
    if window.get("days"):
        name = "Last day" if window["days"] == 1 else f"Last {window['days']} days"
    else:
        name = "All games" if window["size"] is None else f"Last {window['size']} games"
    return f"{name} ({window['from']} … {window['to']})" if window["games"] else name


def tagged_window(window, tagged):
    if tagged == window["games"]:
        return window_name(window)
    return f"{window_name(window)}, {tagged} of {window['games']} games with engine tags"


def span(window, tagged):
    scope = f"all {window['games']}" if window["size"] is None else f"the last {window['games']}"
    return f"{scope} games" if tagged == window["games"] else f"{tagged} of {scope} games (those with engine tags)"


def recurring_clause(level, games_span):
    return (
        f" — also a recurring theme, your {ORDINALS[level['rank'] - 1]} costliest tactical theme: "
        f"{level['loss_per_game']} win%/game over {games_span} (95% CI {ci(level['loss_per_game_ci'])})"
    )


def ranked(levels):
    return [level for level in levels if level["rank"] is not None]


def window_summary(window):
    return (
        f"{window['games']} games, {window['moves']} moves, {window['flagged']} flagged; "
        f"{window['loss_per_game']} win% lost per game in total."
    )


def unranked_line(levels):
    parts = [
        f"{level['level']} ({level['n_moves']} moves / {level['n_games']} games, {level['share_pct']}% of loss)"
        for level in levels
        if level["rank"] is None
    ]
    return "Not ranked (too little data): " + "; ".join(parts) + "." if parts else None


def window_section(title, window):
    lines = [f"## {title}", ""]
    if not window["games"]:
        return lines + ["No games in this window.", ""]
    lines.append(window_summary(window))
    lines.append("")
    tags = window["factors"]["tag"]
    for position, level in enumerate(ranked(tags)[:TOP], start=1):
        lines.append(f"{position}. {level_line(level)}")
    unranked = unranked_line(tags)
    if unranked:
        lines.append("")
        lines.append(unranked)
    kinds = window["factors"]["tactic_kind"]
    if kinds:
        parts = [
            f"{level['level']} {level['share_pct']}% of all loss ({ci(level['share_pct_ci'])}), {level['n_moves']} moves"
            for level in kinds
        ]
        lines.append("")
        lines.append("missed_tactic split: " + " · ".join(parts) + ".")
    lines.append("")
    lines.append("Other factors (share of loss with CI, then win% lost per move):")
    lines.append("")
    for factor in OTHER_FACTORS:
        parts = [
            f"{level['level']} {level['share_pct']}% ({ci(level['share_pct_ci'])}), {level['loss_per_move']}/move"
            for level in ranked(window["factors"][factor])
        ]
        if parts:
            lines.append(f"- {factor}: " + " · ".join(parts))
    lines.append("")
    return lines


def time_cell(cell):
    fast, slow, diff = cell["fast"], cell["slow"], cell["slow_minus_fast"]
    return (
        f"fast {fast['miss_rate_pct']}% miss / {fast['mean_loss']} loss (n={fast['n_moves']} moves, {fast['n_games']} games); "
        f"slow {slow['miss_rate_pct']}% / {slow['mean_loss']} (n={slow['n_moves']}, {slow['n_games']}); "
        f"slow − fast: miss {signed(diff['miss_rate_pct'])} pts ({ci(diff['miss_rate_pct_ci'])}), "
        f"loss {signed(diff['mean_loss'])} ({ci(diff['mean_loss_ci'])})"
    )


def reading(diff):
    interval = diff["miss_rate_pct_ci"]
    if not interval:
        return "too few moves on one side to compare"
    if interval[1] < 0:
        return "slow moves missed less often, and the interval excludes zero"
    if interval[0] > 0:
        return "slow moves missed more often, and the interval excludes zero"
    return "no clear difference: the interval includes zero"


def direction(block):
    interval = block["cells"]["all"]["slow_minus_fast"]["miss_rate_pct_ci"]
    if not interval:
        return "unclear"
    if interval[0] > 0:
        return "more"
    if interval[1] < 0:
        return "less"
    return "unclear"


def time_answer(time_test):
    threat, only, control = (direction(time_test[name]) for name in ("threat", "only_move", "non_critical"))
    if threat == only == control == "more":
        return (
            "Answer: in threat and only-move positions, moves that took 10 s or more were missed more often than fast "
            "ones, and the control positions show the same gap. So restricting to critical positions does not remove "
            "the difficulty effect (harder positions draw both thought and misses), and these data cannot show that "
            "taking more time would help or hurt."
        )
    if "less" in (threat, only) and control != "less":
        return (
            "Answer: in critical positions slow moves were missed less often, unlike the control positions. That "
            "pattern is consistent with time helping where it matters, but it is still an association."
        )
    return f"Answer: mixed or unclear (slow vs fast misses: threat {threat}, only-move {only}, control {control})."


def time_section(time_test):
    lines = ["## Time use in critical positions", ""]
    if time_test is None:
        return lines + ["Engine step skipped (add --engine to run it).", ""]
    lines.append(time_answer(time_test))
    lines.append("")
    lines.append(
        f"Fast = under {FAST_SECONDS:g} s, slow = {FAST_SECONDS:g} s or more. Miss = the move was flagged mistake or "
        "blunder. Clock = time left before the move. Intervals: bootstrap over games."
    )
    lines.append("")
    for definition, block in time_test.items():
        lines.append(f"**{DEFINITION_LABELS[definition]}**: {block['moves']} moves in {block['games']} games.")
        for split in CLOCK_SPLITS:
            lines.append(f"- {SPLIT_LABELS[split]}: {time_cell(block['cells'][split])}")
        lines.append(f"- Reading (all clocks): {reading(block['cells']['all']['slow_minus_fast'])}.")
        lines.append("")
    return lines


def shown(value, suffix=""):
    return "n/a" if value is None else f"{value}{suffix}"


def opening_line(stats):
    return (
        f"{stats['games']} games ({stats['wins']}-{stats['draws']}-{stats['losses']}), score {stats['score_pct']}% "
        f"(95% CI {ci(stats['score_pct_ci'])}), opp − you {signed(stats['rating_diff'])}; opening cost "
        f"{stats['opening_cost_per_game']} win%/game ({ci(stats['opening_cost_per_game_ci'])}); win% after the opening "
        f"{shown(stats['win_after_opening'])}, below {WORSE_THAN:g} in {shown(stats['worse_after_opening_pct'], '%')} "
        f"of games; an opening mistake in {stats['mistake_games']} games ({shown(stats['mistake_games_pct'], '%')}), "
        f"the first at move {shown(stats['first_mistake_move_median'])} (median)"
    )


def move_text(side, move_number, san):
    return f"{move_number}. {san}" if side == "white" else f"{move_number}... {san}"


def after_line(line):
    return f"after `{line}`" if line else "from the start position"


def counted(groups):
    return " · ".join(f"{group['family']} {group['games']}" for group in groups)


def family_notes(window):
    lines = []
    for side in SIDES:
        block = window["sides"][side]
        if block is None:
            continue
        enough = [group for group in block["families"] if not group["not_enough_data"]]
        few = [group for group in block["families"] if group["not_enough_data"]]
        parts = []
        if enough[TOP:]:
            parts.append(f"more families: {counted(enough[TOP:])}")
        if few:
            parts.append(f"too few games (<{MIN_GAMES}): {counted(few)}")
        if parts:
            lines.append(f"- {side.capitalize()}, " + "; ".join(parts) + ".")
    return lines


def branch_summary(node):
    return (
        f"{node['games']} games ({node['wins']}-{node['draws']}-{node['losses']}), score {shown(node['score_pct'])}% "
        f"(95% CI {ci(node['score_pct_ci'])}), opening cost {shown(node['opening_cost_per_game'])}/game "
        f"({ci(node['opening_cost_per_game_ci'])}){scarce(node['not_enough_data'])}"
    )


def branch_text(side, node):
    return f"{side.capitalize()} `{node['line']}`: {branch_summary(node)}"


def leak_best_text(leak):
    return f"best {move_text(leak['side'], leak['move_number'], leak['best'])}"


def repeated_text(leak, with_best=True):
    side, number = leak["side"], leak["move_number"]
    played = ", ".join(f"{move_text(side, number, san)} ×{count}" for san, count in leak["played"].items())
    orders = f" ({leak['move_orders']} move orders, latest shown)" if leak["move_orders"] > 1 else ""
    best = f"; {leak_best_text(leak)}" if with_best else ""
    return (
        f"**{side.capitalize()}, move {number}** {after_line(leak['line'])}{orders}: you played {played}{best}. "
        f"Reached in {leak['reached_games']} games, went wrong in "
        f"{leak['mistake_games']} ({shown(leak['mistake_rate_pct'], '%')}), {shown(leak['total_cost'])} win% lost "
        f"in total; {', '.join(leak['dates'])}."
    )


def leak_game_text(side, mistake):
    return (
        f"{mistake['date']}: you played {move_text(side, mistake['move_number'], mistake['played'])} "
        f"({mistake['classification']}, {shown(mistake['loss'])} win% lost)"
    )


def single_text(entry):
    side, number = entry["side"], entry["move_number"]
    mark = " Repeated leak." if entry["repeated"] else ""
    return (
        f"{entry['date']} · {side.capitalize()} · {entry['family']}: {after_line(entry['line'])} you played "
        f"{move_text(side, number, entry['played'])} ({entry['classification']}, {shown(entry['win_before'])} → "
        f"{shown(entry['win_after'])} win%); best {move_text(side, number, entry['best'])}.{mark}"
    )


def scope_line(window):
    games = f"{window['games']} games"
    return f"{games}, {window['from']} … {window['to']}" if window["games"] else games


def leak_summary(leaks, games):
    return (
        f"Opening mistakes: {leaks['opening_mistakes']} in {games} games at {leaks['positions']} positions; "
        f"{leaks['repeated_positions']} positions went wrong in two or more games."
    )


def opening_window_section(window):
    lines = [f"### {window_name(window)}", ""]
    if not window["games"]:
        return lines + ["No games in this window.", ""]
    families = []
    for side in SIDES:
        block = window["sides"][side]
        if block is not None:
            enough = [group for group in block["families"] if not group["not_enough_data"]]
            families += [f"**{side.capitalize()} · {group['family']}**: {opening_line(group)}." for group in enough[:TOP]]
    if families:
        lines.append(f"Main openings (≥{MIN_GAMES} games, most played first):")
        lines.append("")
        lines += [f"{position}. {text}" for position, text in enumerate(families, start=1)]
        lines.append("")
    lines += family_notes(window)
    branches = [branch_text(side, node) for side in SIDES for node in window["weakest_branches"][side]]
    if branches:
        lines.append(f"- Weakest branches (lines with ≥{MIN_GAMES} games, highest opening cost first, one per path):")
        lines += [f"  - {text}" for text in branches]
    leaks = window["leaks"]
    lines.append(f"- {leak_summary(leaks, window['games'])}")
    lines.append("")
    if leaks["repeated"]:
        lines.append("Repertoire leaks (same position, opening mistake in ≥2 games), by total win% lost:")
        lines.append("")
        lines += [f"{position}. {repeated_text(leak)}" for position, leak in enumerate(leaks["repeated"][:TOP], start=1)]
        lines.append("")
    if leaks["costliest"]:
        lines.append("Costliest single opening mistakes:")
        lines.append("")
        lines += [f"{position}. {single_text(entry)}" for position, entry in enumerate(leaks["costliest"][:TOP], start=1)]
        lines.append("")
    return lines


def naming_text(block):
    headers = block["pgn_opening_header_games"]
    lookup = "the Lichess chess-openings lookup over the game's positions (deepest match)"
    if not headers:
        return f"No game has a PGN Opening header, so every name comes from {lookup}."
    return f"{headers} games take the PGN Opening header; the rest come from {lookup}."


def openings_section(block):
    windows = list(block["windows"].values())
    labels = " / ".join("all" if window["size"] is None else f"last {window['size']}" for window in windows)
    lines = [
        f"## Openings ({labels})",
        "",
        f"{block['games']} games. Names come from `session.resolve_opening`. {naming_text(block)} "
        "Family = the name before ':'. Opening phase = `history._phase` (your moves up to move 12 unless "
        "material already says endgame), the same phase the cost tables use. Opening cost = win% lost on those moves "
        "per game; an opening mistake is one classified mistake or blunder. Score = (W + ½D) / games. Intervals: 95% "
        "bootstrap over games. No engine work: all values come from the cached reviews.",
        "",
        "### How the opening went",
        "",
    ]
    for window in windows:
        if not window["games"]:
            continue
        lines.append(f"- **{window_name(window)}**")
        lines.append(f"  - Both: {opening_line(window['overall'])}.")
        lines += [
            f"  - {side.capitalize()}: {opening_line(window['sides'][side])}."
            for side in SIDES
            if window["sides"][side] is not None
        ]
    lines.append("")
    for window in windows:
        lines += opening_window_section(window)
    lines += [
        "### Opening caveats",
        "",
        "- Windows count the last N selected games across both colours, so without a colour filter each side gets about "
        f"half of them; in the short windows most families have fewer than {MIN_GAMES} games and are listed, not compared.",
        "- A family name covers the whole opening, including the opponent's choice: as White most families are named "
        "after Black's reply, as Black after White's system. Your own choices show in the lines and the tree.",
        "- Names use the deepest named position, so a transposition can rename a game and split one line of play over "
        "two families. Leak positions merge transpositions (EPD); the tree and the shown lines keep move orders apart.",
        "- Opening cost counts every drop on your opening moves, including a missed win after the opponent's blunder, "
        "and gives no credit for the opponent's mistakes. Score also depends on the opponents and on everything after "
        "the opening, so all of this is association, not cause.",
        "",
    ]
    return lines


def counted_line(counted, analysed):
    if counted >= analysed:
        return None
    return (
        f"Counted {counted} of the {analysed} analysed games: the rest have no cached review or no clock, or are a "
        "second review of the same game."
    )


def game_level_text(level):
    text = (
        f"{level['games']} games, {level['moves']} moves; cost {level['cost_per_game']}/game "
        f"(95% CI {ci(level['cost_per_game_ci'])}); score {level['score_pct']}% ({ci(level['score_pct_ci'])}), "
        f"vs Elo expectation {signed(level['vs_expected_pts'])} pts ({ci(level['vs_expected_pts_ci'])}); "
        f"opponent − you {signed(level['rating_diff'])} on average"
    )
    return text + scarce(level["not_enough_data"])


def game_level_name(factor, level):
    return f"game {level}" if factor == "session_game" else GAME_LEVEL_NAMES.get(level, level)


def game_level_line(factor, level):
    return f"{game_level_name(factor, level['level'])}: {game_level_text(level)}"


def game_factors_section(block):
    lines = ["## Session, hour and opponent factors", ""]
    if not block["overall"]:
        return lines + ["No selected game has a result and both ratings.", ""]
    lines.append(
        f"{block['games']} games with a result and both ratings. A session is a run of analysed games with at most "
        f"{SESSION_GAP_MINUTES} min between one game's end and the next one's start, counted over every analysed game, "
        "so filters do not cut sessions. Cost = win% lost on your moves per game. Opponent-rating control: score minus "
        f"the Elo expectation 1 / (1 + 10^((opponent − you) / {ELO_SCALE:g})); cost is not adjusted, so each line also "
        f"gives the average opponent − you. Intervals: 95% bootstrap over the level's games; levels with fewer than "
        f"{MIN_GAMES} games or {MIN_MOVES} moves are marked not enough data."
    )
    lines.append("")
    lines.append(f"All: {game_level_text(block['overall'])}.")
    lines.append("")
    for factor, levels in block["factors"].items():
        lines.append(f"**{GAME_FACTOR_TITLES[factor]}**")
        lines.append("")
        lines += [f"- {game_level_line(factor, level)}" for level in levels]
        lines.append("")
    lines.append(
        f"{HOUR_NOTE} Games missing from your analysed history do not count toward a session. All of this is "
        "association, not cause."
    )
    lines.append("")
    return lines


def kind(wanted):
    return "games" if wanted["time_class"] == ALL else f"{wanted['time_class']} games"


def title(wanted):
    if wanted["time_class"] == ALL:
        return "Importance table, every time class"
    return f"{wanted['time_class'].capitalize()} importance table"


def selection_lines(meta):
    as_of = datetime.date.fromisoformat(meta["as_of"])
    return [
        f"Filter: {describe(meta['filter'], as_of)}. {meta['games']} of the {meta['cached_games']} cached games are "
        "selected; every section below uses only these.",
        "",
        f"{meta['games']} {kind(meta['filter'])} ({meta['date_range'][0]} … {meta['date_range'][1]}, local time; "
        f"{colors_text(meta['colors'])}), "
        f"{meta['moves']} of your moves, {meta['flagged']} flagged. Cost = win% lost on your moves, max(0, before − after).",
        "",
    ]


def caveats(meta):
    return [
        "## Caveats",
        "",
        f"- One player, {meta['games']} {kind(meta['filter'])}; intervals are wide, and most single weeks have too few games to rank.",
        f"- Levels need ≥{MIN_GAMES} games and ≥{MIN_MOVES} moves to be ranked; bootstrap B={BOOTSTRAP_SAMPLES} over games, seeded.",
        "- Tags use the cached depth-16 lines: our 12-ply best line and the opponent's 6-ply reply line, so delayed_material "
        "sees at most 3 opponent moves and long mates show no mating pattern (allowed_mate without a sub-tag).",
        "- endgame_technique, opening_inaccuracy and positional mean no tactic was found in the cached lines; they are "
        "residual buckets split by phase, not detected motifs.",
        "- Critical positions come from a fresh depth-12 search; misses use the cached depth-16 classification with each "
        "game's own thresholds.",
        "- Opening family is the Lichess-dataset lookup (deepest position match), so transpositions can relabel a game.",
        "- All comparisons are associations. Thinking time follows position difficulty, so none of this shows that "
        "spending more time would change the result.",
        "",
    ]


def render(result):
    meta = result["meta"]
    windows = result["windows"]
    lines = [f"# {title(meta['filter'])} (as of {meta['as_of']})", ""] + selection_lines(meta)
    last = windows["last_14_days"]
    lines += window_section(f"Top costs, last 14 days ({last['from']} … {last['to']})", last)
    lines += window_section("Top costs, all data", windows["all"])
    lines += time_section(result.get("time_test"))
    if result.get("openings"):
        lines += openings_section(result["openings"])
    if result.get("game_factors"):
        lines += game_factors_section(result["game_factors"])
    lines += caveats(meta)
    return "\n".join(lines)
