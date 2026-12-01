from server.insights.explainer import ORDINALS

TOP = 5


def ci(values):
    return f"{values[0]} to {values[1]}" if values else "n/a"


def level_line(level):
    return (
        f"**{level['level']}**: {level['loss_per_game']} win%/game (95% CI {ci(level['loss_per_game_ci'])}), "
        f"{level['share_pct']}% of all loss ({ci(level['share_pct_ci'])}); "
        f"{level['n_moves']} moves in {level['n_games']} games"
    )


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
