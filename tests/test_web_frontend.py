"""Regression tests for the static frontend mount.

A wheel install (`uv run` for the MCP server) installs only the `server` package; the frontend
used to live as a repo-root sibling of `server/`, so it was NOT shipped in the wheel and the board
served the API but 404'd at `/` ({"detail":"Not Found"}). pyproject force-includes it as
`server/_frontend/` and `app._resolve_frontend_dir` finds it there (or in the source tree). These
tests guard both halves: the resolver locates a real directory, and `/` actually serves the UI.
"""
from __future__ import annotations

import colorsys
import functools
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import doctor
from server.web import app as app_module
from server.web import pairing


def test_frontend_dir_resolves_to_a_real_directory():
    # Whatever the install layout, the resolver must find shipped assets — not None (which would
    # mean the board has no UI and `/` 404s).
    resolved = app_module._resolve_frontend_dir()
    assert resolved is not None, "frontend assets not found — the board would 404 at '/'"
    assert (resolved / "index.html").is_file()


def test_root_serves_the_board_not_a_404():
    client = TestClient(app_module.create_app())
    # The bug: API up, UI missing. Assert the UI is actually mounted.
    assert client.get("/api/app-config").status_code == 200
    root = client.get("/")
    assert root.status_code == 200, "GET / should serve index.html, not 404"
    assert "<!doctype html>" in root.text.lower()


def test_doctor_endpoint_reports_dependency_status():
    # The setup banner (checkSetup() in main.js) reads /api/doctor; it must always return the three
    # checks with a boolean `ok`, and flag `claude` as optional so a missing CLI never reads as a
    # blocker.
    client = TestClient(app_module.create_app())
    r = client.get("/api/doctor")
    assert r.status_code == 200
    checks = r.json()["checks"]
    for name in ("python", "stockfish", "claude"):
        assert isinstance(checks[name]["ok"], bool)
    assert checks["claude"].get("optional") is True


def test_the_setup_texts_name_the_command_that_signs_in(monkeypatch, capsys):
    # `claude login` is gone from the command line; `claude auth login` took its place.
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)
    monkeypatch.setattr(doctor, "_byo_ai", lambda: "")
    doctor._check_claude()
    texts = {
        "python -m server.doctor": capsys.readouterr().out,
        "/api/doctor": doctor.status()["claude"]["hint"],
        "setup banner": _body(_served_main_js(), "async function checkSetup("),
    }
    for place, text in texts.items():
        assert "claude auth login" in text and "claude login" not in text, place


def test_packaged_frontend_location_matches_pyproject_force_include():
    # The wheel ships assets at server/_frontend/ (pyproject [tool.hatch...force-include]); the
    # resolver checks that path first. Keep the two in lockstep so a rename can't silently break
    # installed copies while source checkouts keep working.
    server_pkg = Path(app_module.__file__).resolve().parent.parent  # .../server
    assert server_pkg.name == "server"
    # The resolver's packaged candidate is server/_frontend (a sibling of server/web/).
    assert app_module._resolve_frontend_dir() in (
        server_pkg / "_frontend",
        server_pkg.parent / "frontend",
    )


# --- Offline-capable frontend (vendored chessground/chess.js, no CDN) -----------------------------


def _first_party_modules() -> list[str]:
    """Every first-party ES module of the board (main.js and the modules it imports), not vendor/."""
    return sorted(p.name for p in app_module._resolve_frontend_dir().glob("*.js"))


def test_frontend_has_no_cdn_dependencies():
    # The board must render fully offline: chessground + chess.js (JS and CSS) are vendored under
    # frontend/vendor and referenced by relative path. A reintroduced CDN URL would silently break
    # offline use, so guard index.html + every first-party module against the old hosts.
    client = TestClient(app_module.create_app())
    index = client.get("/").text
    modules = _first_party_modules()
    assert {"main.js", "notes.js", "insights.js"} <= set(modules)
    for ref in ("cdn.jsdelivr.net", "esm.sh", "unpkg.com"):
        assert ref not in index, f"index.html still references {ref} (breaks offline use)"
        for name in modules:
            assert ref not in client.get(f"/{name}").text, f"{name} still references {ref} (breaks offline use)"


def test_first_party_modules_are_served_as_javascript():
    # main.js imports notes.js and insights.js as ES modules; a wrong MIME type blanks the board.
    client = TestClient(app_module.create_app())
    for name in _first_party_modules():
        r = client.get(f"/{name}")
        assert r.status_code == 200, name
        assert r.headers["content-type"].startswith(("text/javascript", "application/javascript")), name


def test_vendored_assets_are_served():
    # The relative paths index.html/main.js import must actually resolve from the static mount.
    client = TestClient(app_module.create_app())
    for path in (
        "/vendor/chessground.min.js",
        "/vendor/chess.min.js",
        "/vendor/chessground.base.css",
        "/vendor/chessground.brown.css",
        "/vendor/chessground.cburnett.css",
        "/vendor/qrcode.js",  # 📱 Phone popover's QR code (loaded lazily)
    ):
        r = client.get(path)
        assert r.status_code == 200, f"{path} should be served, not {r.status_code}"
        assert r.content, f"{path} is empty"
    # The JS must carry a JavaScript MIME or the browser rejects the ES module import.
    ct = client.get("/vendor/chessground.min.js").headers["content-type"]
    assert ct.startswith(("text/javascript", "application/javascript")), ct


def _served_js(name: str = "main.js") -> str:
    """A first-party module as served, with line endings normalised to \n.

    On Windows git checks the file out with CRLF (core.autocrlf), so the function-body scans below
    would look for "\n}\n" in text that actually contains "\r\n}\r\n" and raise ValueError. The
    browser doesn't care either way; only these string searches do.
    """
    text = TestClient(app_module.create_app()).get(f"/{name}").text
    return text.replace("\r\n", "\n")


def _served_main_js() -> str:
    return _served_js("main.js")


def _body(module: str, signature: str) -> str:
    start = module.index(signature)
    return module[start : module.index("\n}\n", start)]


def test_startup_selectors_exist_in_served_index_at_both_widths():
    index = _served_js("index.html")
    main = _served_main_js()
    startup = [
        _body(main, f"function {name}(")
        for name in (
            "init", "initNavigation", "moveSettings", "initTransport", "initPgnDrop", "observeBoardLayout",
            "setTodayDate", "nextDayHint", "refreshDayIfStale", "scheduleDayHint",
            "configureTraining", "loadAll", "loadHistory", "renderRecent", "checkSetup",
        )
    ]
    for name in ("training", "insights", "notes"):
        startup.append(_body(_served_js(f"{name}.js"), f"function init{name.title()}("))

    # Collect both operands of responsive lookups as well as plain literal lookups.
    lookups = re.findall(
        r'(\$|document\s*\.querySelector(?:All)?)\(\s*'
        r'(?:isPhone\(\)\s*\?\s*"([^"]+)"\s*:\s*)?"([^"]+)"\s*\)',
        "\n".join(startup),
    )
    selectors = {
        "#" + value if method == "$" else value
        for method, phone, default in lookups
        for value in (phone, default) if value
    }
    assert {"#mobile-settings", "#desktop-settings", ".brand", ".set-tab-btn"} <= selectors
    available = set(re.findall(r"<([\w-]+)\b", index))
    available.update("#" + key for key in re.findall(r'\sid="([^"]+)"', index))
    available.update("." + cls for group in re.findall(r'\sclass="([^"]+)"', index) for cls in group.split())
    tabs = index.split('class="tabs"', 1)[1].split("</div>", 1)[0]
    if re.search(r'<button\b(?![^>]*id="tab-train")', tabs):
        available.add(".tabs button:not(#tab-train)")
    sources = index.split('class="game-sources"', 1)[1].split('class="game-library"', 1)[0]
    if "<form " in sources:
        available.add(".game-sources form")
    assert not selectors - available, f"Missing startup selectors: {sorted(selectors - available)}"


def test_the_task_header_has_a_top_line_and_a_sub_line():
    index = _served_js("index.html")
    header = index.split('id="task-header"', 1)[1].split("</header>", 1)[0]
    assert header.index('class="top-line"') < header.index('id="task-back"') < header.index('id="task-title"') < header.index('id="pz-quiz-day"')
    assert header.index('class="sub-line"') < header.index('id="pz-side"') < header.index('id="pz-last"') < header.index('id="win-chance"')
    assert header.index('id="pz-quiz-day"') < header.index('class="sub-line"')
    assert 'class="task-header pine" hidden' in index
    name = header.split('class="task-name"', 1)[1].split('class="task-side"', 1)[0]
    assert name.index('id="task-title"') < name.index('id="solve-difficulty"') < name.index('id="game-meta"')
    below = header.split('class="sub-line"', 1)[1]
    assert below.index('id="review-meta"') < below.index('id="flag-index"') < below.index('id="win-chance"')
    # "Move 9 · Mistake 1 of 7": the dot is only there when both are.
    assert 'content: " · ";' in _declared("#flag-index:not(:empty)::before")
    # Back and the title stay outside the part that is switched off while a game loads.
    assert index.index("</header>", index.index('id="task-header"')) < index.index('id="workspace"')
    assert _tag(index, "task-back").count('aria-label="Back"') == 1


def test_a_long_title_ends_in_dots_and_a_short_one_keeps_every_letter():
    css = _served_js("styles.css")
    assert ".task-name { display: grid; grid-template-columns: minmax(0, 1fr); justify-items: start; }" in css
    assert ".task-header h1, .review-place { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }" in css
    # The room of the focus ring stands outside the words on both sides, so it may not count as a part of their width.
    title = re.search(r"\n\.task-header h1 \{ (margin: .*?) \}", css)[1]
    assert title.startswith("margin: 0 -6px; padding-inline: 6px; max-width: calc(100% + 12px);")
    assert "max-width: 100%;" in re.search(r"\n#game-meta \{ (.*?) \}", css)[1]
    # A long count of the day beside a title on the phone never touches it.
    assert "column-gap: 8px;" in _declared(".task-header > .top-line", PHONE)


def test_the_line_about_the_game_shows_only_in_the_review_and_never_moves():
    main = _served_main_js()
    route = _body(main, "function showRoute(")
    assert "document.body.dataset.view = kind;" in route
    assert '$("game-meta").hidden = kind !== "review";' in route
    assert "[hidden] { display: none !important; }" in _served_js("styles.css")
    assert "game-meta" not in _body(main, "function moveSettings(")


def _rules(css: str) -> list[tuple[str, str, str]]:
    """Every rule of a stylesheet as (what stands around it, selector, declarations)."""
    rules, around, text = [], [], ""
    for part in re.split(r"([{}])", re.sub(r"/\*.*?\*/", "", css, flags=re.S)):
        if part == "{":
            around.append(" ".join(text.split()))
        elif part == "}":
            selector = around.pop()
            rules.append((" ".join(around), selector, text))
        text = "" if part in ("{", "}") else part
    assert not around
    return rules


def _style_sheets() -> dict[str, str]:
    loading = _served_js("loading.html").split("<style>", 1)[1].split("</style>", 1)[0]
    return {"styles.css": _served_js("styles.css"), "loading.html": loading}


COLOUR = re.compile(r"#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})\b|(?:rgb|hsl)a?\([^)]*\)")
NAMED_COLOURS = re.compile(
    r"(?<![\w-])(?:white|black|red|green|blue|yellow|orange|gold|brown|tan|pink|gr[ae]y|silver|navy|teal|cyan|aqua|lime|olive"
    r"|maroon|crimson|salmon|tomato|coral|khaki|ivory|beige|linen|snow|whitesmoke|purple|violet|magenta|fuchsia|indigo|orchid"
    r"|plum|lavender|(?:light|dark|medium|pale|deep)[a-z]+)(?![\w-])"
)


def test_colours_live_only_in_the_token_block():
    for name, css in _style_sheets().items():
        tokens = [declarations for _, selector, declarations in _rules(css) if selector == ":root"]
        assert COLOUR.search(tokens[0]), name
        for around, selector, declarations in _rules(css):
            if selector == ":root":
                continue
            for declaration in declarations.split(";"):
                value = re.sub(r"rgb\(0 0 0 / \d+%\)|var\(--[\w-]+|\"[^\"]*\"", "", declaration.partition(":")[2])
                assert not COLOUR.search(value) and not NAMED_COLOURS.search(value), f"{name}: {around} {selector} {{{declaration} }}"


def _rgb(colour: str) -> tuple[float, float, float]:
    if colour.startswith("#"):
        digits = colour[1:] if len(colour) > 5 else "".join(2 * digit for digit in colour[1:])
        return tuple(int(digits[i : i + 2], 16) for i in (0, 2, 4))
    first, second, third = (float(number) for number in re.findall(r"[\d.]+", colour)[:3])
    if colour.startswith("rgb"):
        return first, second, third
    return tuple(255 * part for part in colorsys.hls_to_rgb(first / 360, third / 100, second / 100))


def test_nothing_is_purple():
    assert [_rgb(colour) for colour in ("#806", "#80006680", "rgb(136 0 102 / 5%)")] == [(136, 0, 102), (128, 0, 102), (136, 0, 102)]
    assert [round(part) for part in _rgb("hsl(300 100% 20%)")] == [102, 0, 102]
    frontend = app_module._resolve_frontend_dir()
    files = [file for kind in ("css", "html", "js") for file in frontend.glob("*." + kind)] + [Path(pairing.__file__)]
    assert {"styles.css", "index.html", "loading.html", "main.js", "pairing.py"} <= {file.name for file in files}
    for file in files:
        text = file.read_text(encoding="utf-8")
        assert not re.search(r"\b(?:purple|violet|magenta|fuchsia|indigo|orchid|plum|lavender)\b", text, re.I), file.name
        for colour in COLOUR.findall(text):
            red, green, blue = _rgb(colour)
            assert not (red > green + 4 and blue > green + 4), f"{file.name}: {colour}"


PHONE, LAPTOP = "@media (width < 960px)", "@media (min-width: 960px)"


def _declared(selector: str, media: str = "") -> str:
    """What styles.css declares for exactly this selector, in every window or inside this media query."""
    return "".join(text for around, name, text in _rules(_served_js("styles.css")) if around == media and name == selector)


def test_the_board_wears_the_palette_and_a8_is_a_light_square():
    tokens = dict(re.findall(r"--([\w-]+): ([^;]+);", _declared(":root")))
    # The gradient turns clockwise from the top of each block of two by two squares, so its first quarter is b8.
    squares = _declared("cg-board")
    assert "var(--board-dark) 0 25%, var(--board-light) 0 50%" in squares and squares.count("25% 25%") == 1
    yellow, share = _rgb(tokens["last-move"]), float(re.search(r"/ (\d+)%", tokens["last-move"])[1]) / 100
    for square, drawn in (("board-light", "#FFE7A0"), ("board-dark", "#DDB35F")):
        seen = [share * over + (1 - share) * under for over, under in zip(yellow, _rgb(tokens[square]))]
        assert max(abs(one - other) for one, other in zip(seen, _rgb(drawn))) < 17, square
    assert "background-color: var(--last-move);" in _declared("cg-board square.last-move:where(:not(.selected))")
    assert "var(--check)" in _declared("cg-board square.check") and tokens["check"] == "#F35235"
    chosen = _declared("cg-board square.selected")
    assert "background-color: var(--butter);" in chosen and "var(--ink)" in chosen


def test_the_numbers_stand_in_the_first_file_and_the_letters_in_a_strip_under_the_board():
    assert "z-index: 3; font: 600 .8125rem/" in _declared("#board coords")
    # The small board of Openings keeps its small ones, and its pieces stand on top of them.
    assert "font: 600 .625rem/" in _declared(".cg-wrap coords") and "z-index" not in _declared(".cg-wrap coords")
    assert re.search(r"\btop: 1px; left: 1\.5px;", _declared(".cg-wrap coords.ranks"))
    # Each stands in a box of its own square. The offsets of chessground would push them out of it.
    assert "flex: 1 1 0;" in _declared(".cg-wrap coords coord") and "transform: none;" in _declared(".cg-wrap coords.ranks coord")
    assert "var(--ink)" in _declared(".cg-wrap coords:is(.ranks, .files) coord:nth-child(n)")
    letters = _declared("#board coords.files")
    assert "top: 100%; bottom: auto; left: 0;" in letters and "line-height: var(--letters);" in letters and "text-align: center;" in letters
    assert "var(--mint)" in _declared("#board coords.files coord:nth-child(n)")
    strip = _declared(".board-wrap")
    assert "width: var(--board-size);" in strip and "padding-bottom: var(--letters);" in strip and "background: var(--action-deep);" in strip
    # Numbers and marks lie over the pieces, but not over the list of the difficulty.
    assert "isolation: isolate;" in strip
    assert "width: var(--board-size); height: var(--board-size);" in _declared("#board")


def test_the_focus_ring_is_butter_on_the_pine_and_pine_on_the_white_difficulty_list():
    css = _served_js("styles.css")
    assert "\n.pine :focus-visible { outline-color: var(--butter); }\n" in css
    assert "\n.difficulty .group :focus-visible { outline-color: var(--action); }\n" in css


def test_the_first_colour_of_the_browser_is_the_pine_of_the_header():
    pine = re.search(r"--action: (#\w+);", _served_js("styles.css"))[1]
    for name in ("index.html", "loading.html"):
        assert f'<meta name="theme-color" content="{pine}" />' in _served_js(name), name


def test_the_board_size_comes_from_css_alone():
    texts = [_served_js(name) for name in ("index.html", "styles.css", "main.js", "training.js", "insights.js", "notes.js")]
    for gone in ("--board-user", "--board-extras", "chessBoardSize", "col-resizer", "applyBoardSize", "evalbar"):
        assert all(gone not in text for text in texts), gone


def test_heights_never_jump_with_the_address_bar():
    assert not re.search(r"\d[dl]?vh\b", "".join(_style_sheets().values()))


@functools.cache
def _page_sizes() -> list[tuple[str, list[tuple[str, str, str]], list[tuple[str, str]]]]:
    """The custom properties that styles.css sets on the page itself, as (media, [(not, attribute, value)], [(name, value)])."""
    sizes = []
    for media, selectors, declarations in _rules(_served_js("styles.css")):
        values = re.findall(r"(--[\w-]+): ([^;]+);", declarations)
        for selector in re.split(r", (?![^(]*\))", selectors) if values else []:
            conditions = re.findall(r'(:not\()?\[data-(\w+)="(\w+)"\]\)?', selector)
            if selector == ":root" or re.fullmatch(r'body(?:(?::not\()?\[data-\w+="\w+"\]\)?)*', selector):
                sizes.append((media, conditions, values))
    return sizes


def _frame(width: int, height: int, view: str, source: str = "", notch: int = 0) -> dict[str, float]:
    """The sizes that styles.css gives the frame of a task in a window of this size."""
    window, page = {"width": width, "height": height}, {"view": view, "source": source}

    def fits(media: str) -> bool:
        choices = [re.findall(r"\((?:(min|max)-)?(width|height)(?:: | < )(\d+)px\)", one) for one in media.split(",")]
        return any(all(window[of] >= int(px) if kind == "min" else window[of] <= int(px) - (not kind) for kind, of, px in one)
                   for one in choices if one)

    found = {}
    for place, (media, conditions, values) in enumerate(_page_sizes()):
        if (not media or fits(media)) and all((page[key] == value) != bool(negated) for negated, key, value in conditions):
            for name, value in values:
                found[name] = max(found.get(name, (-1, 0, "")), (len(conditions), place, value))

    units = {"px": 1, "vw": width / 100, "svh": height / 100}

    def value(name: str) -> float:
        text = re.sub(r"env\([^)]*\)", str(notch), found[name][2])
        text = re.sub(r"var\((--[\w-]+)\)", lambda match: str(value(match[1])), text)
        text = re.sub(r"([\d.]+)(px|vw|svh)", lambda match: str(float(match[1]) * units[match[2]]), text)
        return eval(text, {"min": min, "max": max, "clamp": lambda low, middle, high: max(low, min(middle, high))})

    sizes = ("top-line", "sub-line", "letters", "reserve", "measure", "board-size", "mast", "upper")
    return {name: value("--" + name) for name in sizes if "--" + name in found}


TASKS = [("drill", "scan"), ("solve", "lichess"), ("solve", "your_games"), ("solve", "endgame"), ("storm", ""), ("review", "")]


@pytest.mark.parametrize("view, source", TASKS)
def test_the_board_stands_at_the_same_place_in_every_task(view, source):
    phone = _frame(393, 696, view, source)
    assert (phone["top-line"] + phone["sub-line"], phone["board-size"]) == (92, 393)
    tall = view == "review" or source in ("lichess", "your_games")
    assert (phone["top-line"], phone["sub-line"]) == ((54, 38) if tall else (48, 44))
    assert phone["letters"] == 18 and phone["reserve"] == 193

    low = _frame(375, 560, view, source)
    assert (low["top-line"], low["sub-line"], low["reserve"]) == (
        (44, 28, 170) if view == "review" else (54, 38, pytest.approx(150.2)) if tall else (48, 44, pytest.approx(150.2)))
    assert low["board-size"] == pytest.approx(300)

    laptop = _frame(1280, 800, view, source)
    assert (laptop["sub-line"], laptop["letters"], laptop["reserve"], laptop["measure"], laptop["board-size"]) == (56, 20, 78, 1056, 576)
    assert (laptop["mast"], laptop["mast"] + laptop["upper"]) == (70, 366)

    # The notch is pine above the first line. The board gives its height back, never the answers.
    assert _frame(375, 667, view, source, notch=20)["board-size"] == pytest.approx(_frame(375, 667, view, source)["board-size"] - 20)


def test_the_answers_have_their_room_under_the_board_on_every_phone():
    rooms = [_frame(320, height, "drill", "scan") for height in (480, 540, 600, 696, 900)]
    assert [room["reserve"] for room in rooms] == pytest.approx([150, 150, 163, 193, 193])
    # The board takes what is left, but never less than four fifths of the width and never more than all of it.
    assert [room["board-size"] for room in rooms] == pytest.approx([256, 280, 320, 320, 320])


def test_the_review_has_shorter_lines_on_a_low_phone_only():
    frames = [_frame(375, height, "review") for height in (560, 625, 626, 696)]
    assert [(frame["top-line"], frame["sub-line"], frame["reserve"]) for frame in frames] == [(44, 28, 170)] * 2 + [(54, 38, 193)] * 2


def test_the_phone_stacks_the_lines_the_board_and_the_rest():
    assert "display: flex;" in _declared("main:has(> #task-header:not([hidden]))") and "display: contents;" in _declared("#workspace")
    header = _declared("#task-header", PHONE)
    assert "order: -2;" in header and "padding-top: env(safe-area-inset-top);" in header
    assert "padding: 0;" in _declared("body:has(#task-header:not([hidden]))", PHONE)
    # The lines are exactly this high whatever stands in them, so the board never moves.
    assert re.search(r"(?<!-)height: var\(--top-line\);", _declared(".task-header > .top-line", PHONE))
    assert re.search(r"(?<!-)height: var\(--sub-line\);", _declared(".task-header > .sub-line"))
    board = _declared(".board-col", PHONE)
    assert "order: -1;" in board and "margin-bottom: 8px;" in board
    assert "width: calc(var(--measure) - 28px);" in _declared(".transport", PHONE)
    assert "width: var(--measure);" in _declared("#analysis-progress, .question, .puzzle-rail, .reading", PHONE)
    # While a game loads there is no board yet, and the message about it stands right under the lines.
    assert "order: -1;" in _declared("main:has(> #workspace[inert]) > :is(#route-message, #analysis-progress)", PHONE)
    assert "display: none;" in _declared('[data-view="review"] #task-back span', PHONE)
    # A task has no tabs at the bottom, so what the page scrolls to may stand closer to the lower edge.
    assert "scroll-padding-bottom: calc(24px + env(safe-area-inset-bottom));" in _declared("html:has(#workspace:not([hidden]))", PHONE)


def test_the_laptop_spreads_the_lines_over_the_columns_and_the_board_stays_in_sight():
    grid = _declared("main:has(> #task-header:not([hidden]))", LAPTOP)
    assert ("grid-template: var(--sub-line) calc(var(--upper) - var(--sub-line)) repeat(6, auto) 1fr"
            " / var(--board-size) minmax(0, 1fr);") in grid
    assert "column-gap: var(--aisle);" in grid and "padding: 0 max(32px, (100% - var(--measure)) / 2) 14px;" in grid
    assert "display: contents;" in _declared("#task-header", LAPTOP)
    for part, area in ((".task-header > .sub-line", "1 / 1"), (".task-header > .top-line", "1 / 2 / 3 / 3"), (".board-col", "2 / 1 / -1 / 2")):
        assert f"grid-area: {area};" in _declared(part, LAPTOP), part
    assert "position: sticky; top: 12px; align-self: start;" in _declared(".board-col", LAPTOP)
    beside = "main:has(> #task-header:not([hidden])) > #route-message, #analysis-progress, .question, .puzzle-rail, .reading"
    assert "grid-column: 2;" in _declared(beside, LAPTOP)


def test_an_exercise_shows_nothing_of_the_review_above_the_board():
    hidden = "body.puzzle-mode .transport, body.puzzle-mode #analysis-progress, body.puzzle-mode .side-col, "
    assert "display: none !important;" in _declared(hidden + "body.puzzle-mode .review-place, body.puzzle-mode #win-chance")


def test_the_small_words_of_the_header_are_big_enough_for_a_finger():
    assert "width: var(--tap); height: var(--tap);" in _declared(".meta-open::after")
    # The line of the difficulty is 17px high: 26 above it, on the title, and 1 below make 44.
    assert "inset: -26px -20px -1px;" in _declared(".difficulty summary::after")


@pytest.mark.parametrize("view, source", TASKS)
def test_the_board_and_what_belongs_to_it_fit_in_every_window(view, source):
    for width in range(320, 1700, 20):
        for height in range(480, 1240, 40):
            frame = _frame(width, height, view, source)
            board, above = frame["board-size"], frame["sub-line"] + frame["letters"] + frame["reserve"]
            if width < 960:
                floor = min(0.8 * width, 393)
                assert floor <= board <= min(width, 540) + 0.01
                assert board == floor or board + above + frame["top-line"] <= height + 0.01
            else:
                gap = 36 if width <= 1120 or height <= 740 else 60
                assert 420 <= board <= frame["measure"] - gap - 420 + 0.01
                assert frame["measure"] == pytest.approx(min(width - 64, max(1056, board + gap + 420)))
                assert board == 420 or 70 + board + above <= height + 0.01


def test_the_pine_of_a_laptop_task_runs_on_from_the_menu_into_the_page():
    laptop = _body(_served_js("styles.css"), "@media (min-width: 960px)")
    # Both end at the same height, and the page paints its paper in the same picture: a colour under it would show as a line.
    assert ("background: linear-gradient(var(--action), var(--action-deep)) 0 0 / 100% "
            "calc(var(--mast) + var(--upper)) no-repeat var(--paper);") in laptop
    assert ("background: linear-gradient(var(--action) calc(-1 * var(--mast)), var(--action-deep) var(--upper), "
            "var(--paper) 0);") in laptop


def test_the_low_and_narrow_laptop_brings_the_two_columns_closer():
    css = _served_js("styles.css")
    assert "@media (min-width: 960px) and (max-width: 1120px), (min-width: 960px) and (max-height: 740px)" in css


def test_time_block_precedes_mistakes_in_the_side_column_and_phone_layout():
    index = _served_js("index.html")
    reading = index.split('class="side-col reading"', 1)[1].split("</aside>", 1)[0]
    sequence = [
        'id="coach-excerpt"', 'id="comment"', "<summary>Move list", "<summary>Win chance graph",
        "<summary>Timing", 'id="time-usage"', "<summary>Mistakes</summary>", 'id="mistakes"',
        "<summary>Full summary", 'id="coach-ai"', "<summary>Chat",
    ]
    positions = [reading.index(item) for item in sequence]
    assert positions == sorted(positions)
    css = _served_js("styles.css")
    for rule in css.split("}"):
        selector, _, declarations = rule.rpartition("{")
        if any(name in selector for name in (".reading", ".more", ".coach", "#time-usage", "#mistakes")):
            assert "order:" not in declarations.split()
    transport = index.split('class="transport"', 1)[1].split("</section>", 1)[0]
    assert transport.index('id="back"') < transport.index('id="fwd"') < transport.index('id="next-mistake"')
    js = _served_main_js()
    assert "selectMistake(currentMistake + 1)" in _body(js, "function init(")
    assert "selectMistake(i)" in _body(js, "function renderMistakeList(")
    assert '$("review-graph").addEventListener("toggle", renderGraph)' in js
    assert 'setCoachAI("ready", session.coach_ai_text)' in _body(js, "function prepareCoachAI(")
    assert "currentMistake !== 0" in _body(js, "function syncCoachExcerpt(")


def test_phone_puzzle_answers_precede_review_and_settings():
    index = _served_js("index.html")
    task = index.split('id="task-header"', 1)[1].split('id="pz-storm"', 1)[0]
    slots = [
        "pz-quiz-day", "pz-position", "board", "pz-prompt", "pz-solve",
        "pz-scan-call", "pz-scan-note", "pz-safety-instruction", "pz-safety-safe",
        "pz-safety-unsafe", "pz-ghosts", "pz-hint", "pz-solution", "pz-skip", "pz-confirm",
        "pz-endgame-help", "pz-prev", "pz-result", "pz-review-nav", "pz-game-source",
        "pz-source", "pz-controls", "pz-rating", "pz-progress", "pz-statcard", "pz-quiz-stats",
    ]
    positions = [task.index(f'id="{key}"') for key in slots]
    assert positions == sorted(positions)
    ghosts = task.split('id="pz-ghosts"', 1)[1].split("</div>", 1)[0]
    tip = _tag(ghosts, "pz-endgame-help")
    assert "hidden" in tip and f"Confirm</button> {tip}" in " ".join(ghosts.split())
    assert 'id="pz-prev"' in ghosts
    js = _served_js("training.js")
    prompt = _body(js, "function setQuizPrompt(")
    assert 'text.indexOf("?") + 1' in prompt and "text = full || fallback" in prompt
    assert '$("pz-prompt-line").textContent = text.slice(0, split)' in prompt
    assert '$("pz-prompt-sub").textContent = text.slice(split).trim()' in prompt
    assert 'setGhosts("line")' in _body(js, "async function scanCall(")
    assert 'answerPhase = "pick"' in _body(js, "function safetyUnsafe(")
    css = _served_js("styles.css")
    assert ".pz-ghosts:not(:has(> :not([hidden])))" in css
    assert "#pz-endgame-help, #pz-confirm { flex-basis: 100%; }" in css
    phone = _body(css[css.rindex("@media (max-width: 640px)") :], "@media (max-width: 640px)")
    assert '[data-view="drill"] .question { display: block;' in css
    assert "pz-prompt-short" not in css and "main:has(#board.safety-pick) .pz-safety-instruction" in phone
    assert "flex-direction: column" in css.split("#pz-solve {", 1)[1].split("}", 1)[0]
    assert "nav.hidden = true" in _body(js, "function updateSolutionNav(").split("if (!p) {", 1)[1]


def test_phone_drill_source_badge_expands_without_resizing_the_board():
    assert 'class="pz-source-badge"' in _tag(_served_js("index.html"), "pz-source-badge")
    phone = _body(_served_js("styles.css"), "@media (width < 960px)")
    clamp = phone.split(".history .reason, .pz-source-badge:not(.expanded) {", 1)[1].split("}", 1)[0]
    assert "display: -webkit-box;" in clamp and "-webkit-box-orient: vertical;" in clamp
    assert "-webkit-line-clamp: 2;" in clamp and "overflow: hidden;" in clamp
    assert "\n  .pz-source-badge:not(.expanded) { -webkit-line-clamp: 1; }" in phone.split(clamp, 1)[1]
    wiring = _body(_served_js("training.js"), "export function initTraining(")
    assert 'const badge = $("pz-source-badge");' in wiring
    handler = wiring.split('badge.addEventListener("click", () => {', 1)[1].split("});", 1)[0]
    assert 'badge.classList.toggle("expanded")' in handler


def test_the_board_is_drawn_again_when_its_size_changes_and_only_then():
    layout = _body(_served_main_js(), "function observeBoardLayout(")
    assert layout.count("observe(") == 1 and '.observe($("board"))' in layout and "scheduleBoardRedraw" in layout


def test_phone_drill_steps_keep_the_same_space_for_prompts_and_controls():
    css = _served_js("styles.css")
    phone = _body(css, "@media (width < 960px)")
    assert "#workspace:has(#pz-safety:not([hidden])) .pz-prompt-line," in phone
    assert ".pz-safety-instruction { min-height: 2lh; }" in phone
    assert "#pz-safety:has(#pz-safety-unsafe:disabled) { display: none; }" in css.split("@media (width < 960px)", 1)[0]
    assert ".pz-scan, #pz-ghosts { row-gap: var(--space); }" in phone
    assert '.pz-scan-btn, #pz-confirm, [data-view="solve"] .outline { min-height: var(--tap);' in phone
    assert ".puzzle-rail:has(#pz-scan-odds) #pz-status { display: block; min-height: 1lh; order: -1; }" in phone
    assert "#pz-solve:has(#pz-scan-odds) #pz-scan { display: contents; }" in phone
    assert "#pz-solve:has(#pz-scan-odds) .pz-ghosts { order: -1; }" in phone
    wide, line = (part.split("#pz-lines .pz-scan-words {", 1)[1].split("}", 1)[0] for part in (css, phone))
    assert "display: grid;" in line and "grid-template-columns: 1fr 1fr;" in line and "gap: var(--space) 12px;" in line
    assert "#pz-lines li + li { margin-top: 0; }" in phone
    assert "grid" not in wide and "#pz-lines li + li { margin-top: var(--space); }" in css.split("@media (width < 960px)", 1)[0]
    # Five half-moves stand in three rows. They and the empty status row give way, so Confirm stays on the screen.
    assert "#pz-lines .pz-scan-words:has(:nth-child(5)) { row-gap: 0; line-height: 1.25rem; }" in phone
    assert '[data-view="drill"] main:has(#pz-lines:not([hidden]) :nth-child(5)) #pz-status { min-height: var(--space); }' in phone
    # The result plays the line on the board, so the words make room for "Next card" there.
    assert "#workspace:has(#pz-result:not([hidden])) .question:has(#pz-lines:not([hidden])) { display: none; }" in phone


def test_an_exercise_without_a_card_shows_the_message_and_no_empty_board():
    css = _served_js("styles.css")
    assert "\nmain:has(#pz-home:not([hidden])) .board-col { display: none; }\n" in css
    assert ".puzzle-rail:has(#pz-home:not([hidden])) { padding-top: 20px; }" in _body(css, "@media (width < 960px)")


def test_a_low_phone_gives_the_empty_rows_under_the_board_to_the_answers():
    low = _body(_served_js("styles.css"), "@media (width < 960px) and (max-height: 625px)")
    rail = ':is([data-view="drill"], [data-view="solve"]) .puzzle-rail:has(#pz-result[hidden]) #pz-status'
    assert ".board-col { margin-bottom: var(--space); }" in low
    assert rail + " { min-height: var(--space); }" in low
    assert "#workspace:has([data-endgame-show]) .question { display: none; }" in low
    # A verdict of two lines leaves "Next card" on the screen, so the page need not scroll and the board stays where it was.
    assert "#pz-result { row-gap: var(--space); }" in low and "#pz-result .pz-verdict { padding-block: var(--space); }" in low


def test_endgame_step_bar_stands_right_below_the_board_only_while_the_move_is_not_shown():
    css = _served_js("styles.css")
    phone = _body(css, "@media (width < 960px)")
    bar = "#pz-solve:has([data-endgame-show]) #pz-review-nav { order: -1; }"
    assert css.count(bar) == 1 and bar not in phone
    assert css.count("#pz-review-nav") == 1
    assert ":is(#pz-solve, #pz-result):has([data-endgame-show]) { row-gap: var(--space); }" in phone
    assert "#pz-result:has([data-endgame-show]) .pz-verdict { padding-block: var(--space); }" in phone


def test_drill_hint_line_reserves_space_before_a_square_is_tapped():
    css = _served_js("styles.css")
    hint = css.split('[data-view="drill"] .puzzle-rail:has(#pz-result[hidden]) #pz-status {', 1)[1].split("}", 1)[0]
    assert "display: block;" in hint and "min-height: 1lh;" in hint
    assert 'pzStatus("Tap Safe or Unsafe first.")' in _body(_served_js("training.js"), "function onPuzzleSquare(")


def test_a_message_below_the_board_does_not_push_confirm_off_the_phone():
    phone = _body(_served_js("styles.css"), "@media (width < 960px)")
    line = '[data-view="solve"] .puzzle-rail:has(#pz-result[hidden]) #pz-status { display: block; min-height: 1lh; }'
    assert line in phone


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_one_tap_answers_and_coarse_pointer_confirmation():
    subprocess.run(["node", Path(__file__).parent / "js/confirm.mjs"], check=True, timeout=30)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_a_coach_note_leads_through_its_steps_on_the_board():
    subprocess.run(["node", Path(__file__).parent / "js/coach_note.mjs"], check=True, timeout=30)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_a_branch_run_from_the_openings_tree_to_its_last_card():
    subprocess.run(["node", Path(__file__).parent / "js/branch.mjs"], check=True, timeout=30)


def test_coarse_pointer_confirmation_has_its_own_row_and_preserves_the_unsafe_toggle():
    index = _served_js("index.html")
    assert index.count('id="pz-confirm"') == 1
    button = _tag(index, "pz-confirm")
    assert 'class="pz-next"' in button and "hidden" in button and "disabled" in button
    main = _served_main_js()
    assert 'window.matchMedia("(pointer: coarse)")' in main
    assert '$("pz-confirm").hidden = !isCoarsePointer()' in _body(_served_js("training.js"), "function setGhosts(")
    css = _served_js("styles.css")
    assert "#pz-confirm { flex-basis: 100%; }" in css
    pressed = _body(css, '.difficulty [aria-pressed="true"]')
    assert '.pz-scan-btn[aria-pressed="true"]:not(#pz-safety-unsafe)' in pressed
    assert "background: var(--wash)" in pressed and "box-shadow: inset 0 0 0 1px var(--action)" in pressed
    assert '#pz-safety-unsafe[aria-pressed="true"] { background: var(--danger)' in css


def test_result_starts_with_verdict_and_optional_retry_before_next():
    index = _served_js("index.html")
    verdict, button = _tag(index, "pz-verdict"), _tag(index, "pz-next")
    retry = _tag(index, "pz-endgame-retry")
    result = index.split(_tag(index, "pz-result"), 1)[1].split('id="pz-review-nav"', 1)[0]
    assert " ".join(result.split()).startswith(f'{verdict}</div> <div class="pz-actions"> {retry}Try again</button> {button}')
    assert 'class="secondary"' in retry and "hidden" in retry
    assert 'aria-live="polite"' in verdict and 'aria-describedby="pz-verdict"' in button
    assert "tabindex" not in result and "disabled" not in button
    css = _served_js("styles.css")
    layout = _body(css, ".pz-result {")
    assert "flex-direction: column" in layout and "gap: 10px" in layout
    for selector in ("\n.pz-actions {", "\n#pz-next {"):
        assert "width: 100%" in css.split(selector, 1)[1].split("}", 1)[0]
    js = _served_js("training.js")
    for name in ("finishAnswer", "finishScan", "finishPuzzle", "restorePrevPuzzle", "openStormReview"):
        assert "presentResult()" in _body(js, f"function {name}(")
    assert "if (puzzleAdvanceTimer === null) next.focus(" in _body(js, "function presentResult(")
    assert 'ratingChange: $("pz-rating-change").textContent' in _body(js, "function capturePrevPuzzle(")
    assert '$("pz-rating-change").textContent = s.ratingChange' in _body(js, "function restorePrevPuzzle(")
    assert '$("pz-rating-change").textContent = ""' in _body(js, "function openStormReview(")


def test_result_actions_keep_their_order_under_the_verdict_at_every_width():
    css = _served_js("styles.css")
    media = "@media (max-width: 640px)"
    phone = _body(css[css.rindex(media) :], media)
    for rule in (".pz-verdict { order: -2; }", ".pz-actions {"):
        assert rule not in phone
        assert css.count(rule) == 1
        before_rule = css[: css.index(rule)]
        assert before_rule.count("{") == before_rule.count("}")
    assert "order: -1;" in _body(css, ".pz-actions {")
    assert "order:" not in _body(css, "#pz-next {")
    assert "#pz-result:has(#pz-scan-odds) > :not(#pz-quiz-result) { display: none; }" in css

    index = _served_js("index.html")
    result = index.split('id="pz-result"', 1)[1].split("\n        </div>", 1)[0]
    actions = result.split('<div class="pz-actions">', 1)[1].split("</div>", 1)[0]
    assert 'id="pz-next"' in actions


def test_session_renders_clock_text_and_clickable_bars_for_reviewed_plies():
    js = _served_js()
    assert "renderTimeUsage(session.time_view)" in _body(js, "function applySession(")
    render = _body(js, "function renderTimeUsage(")
    assert 'block.textContent = "This game has no clock data.";' in render
    assert "checkpoint.text" in render and "status.textContent = checkpoint.status" in render
    assert "summary.textContent = usage.summary_text" in render
    assert "for (const move of usage.moves)" in render and "bar.title = move.label" in render
    assert 'bar.classList.toggle("rushed", move.rushed)' in render and "classes.get(move.ply)" in render
    assert "usage.rushed_seconds" in render and "Math.min(move.seconds_spent ?? 0, cap)" in render
    assert "const cap = usage.bar_cap_seconds;" in render and "60" not in render
    assert "border-top: 1px dashed" in _body(_served_js("styles.css"), ".time-strip::after")


def test_time_bar_click_selects_a_mistake_or_navigates_to_the_played_ply():
    js = _served_js()
    load = _body(js, "async function loadAll(")
    assert load.index('await fetch("/api/timeline")') < load.index("applySession(session);\n  applyTimeline(tl);")
    render = _body(js, "function renderTimeUsage(")
    assert 'bar.addEventListener("click", () => onMoveClick(move.ply - 1))' in render
    click = _body(js, "function onMoveClick(")
    assert "const nd = timeline[i]" in click
    assert "if (nd && nd.mistake_index != null) selectMistake(nd.mistake_index)" in click
    assert "else gotoNode(i + 1)" in click


def test_time_legend_below_the_strip_uses_server_text_and_classification_dots():
    render = _body(_served_js(), "function renderTimeUsage(")
    assert 'legend.className = "time-legend"' in render
    assert "legend.textContent = usage.legend.scale" in render and "usage.legend.rushed" in render
    assert "for (const classification of usage.legend.classes)" in render
    assert 'swatch.classList.add("dot", classification)' in render
    assert 'label.append(swatch, ` ${classification}`)' in render and 'legend.append(" · ", label)' in render
    assert "block.append(summary, strip, legend)" in render
    assert ".time-legend .dot, .mistakes li .dot" in _served_js("styles.css")


def test_rushed_mistakes_show_the_badge_and_the_matching_move_label():
    js = _served_js()
    assert "renderMistakeList(session.time_view?.moves)" in _body(js, "function applySession(")
    render = _body(js, "function renderMistakeList(")
    assert "[move.ply, move.label]" in render
    rushed = render.split("if (m.rushed)", 1)[1].split("li.addEventListener", 1)[0]
    assert ">RUSHED</b>" in rushed and "labels.get(m.ply)" in rushed


def test_the_verdict_status_and_comment_block_live_in_notes_js():
    # P1 extends the comment block with the explainer lines, so the verdict / status section and the
    # comment line moved out of main.js into notes.js in the same change (no deferred refactor).
    main_js, notes_js = _served_main_js(), _served_js("notes.js")
    for name in ("renderVerdict", "updateStatus", "renderMoveBadge", "renderComment"):
        assert f"export function {name}(" in notes_js, name
        assert f"function {name}(" not in main_js, f"{name} is still defined in main.js"
    assert 'from "/notes.js"' in main_js
    assert '$("comment")' not in main_js, "the comment block is written only by notes.js"
    assert "renderComment(mistakes[i])" in _body(main_js, "async function selectMistake(")


def test_the_comment_shows_the_best_and_played_line_explanations():
    body = _body(_served_js("notes.js"), "export function renderComment(")
    assert "escapeHtml(mistake.comment" in body
    assert '"Better line", explain.best' in body and '"Played line", explain.played' in body
    # applySession keeps each mistake's explanation from /api/session (index-aligned `explain`).
    assert "session.explain" in _body(_served_main_js(), "function applySession(")


def test_the_note_box_sits_under_the_comment_and_talks_only_to_the_note_routes():
    index = TestClient(app_module.create_app()).get("/").text
    reading = index.split('class="side-col reading"', 1)[1].split("</aside>", 1)[0]
    analysis = reading.split('class="analysis"', 1)[1].split('class="more"', 1)[0]
    assert analysis.index('id="comment"') < analysis.index('id="note"') < analysis.index('id="verdict"')
    note = analysis.split('id="note"', 1)[1].split("</section>", 1)[0]
    assert _tag(note, "note-text").startswith("<textarea")
    for element in ('id="note-save"', 'id="note-check"', "Check my reasoning", 'id="note-feedback"'):
        assert element in note, element
    main_js, notes_js = _served_main_js(), _served_js("notes.js")
    for route in ('"/api/notes"', '"/api/note"', '"/api/note/check"'):
        assert route in notes_js, route
    assert "/api/note" not in main_js, "the note box is written only by notes.js"
    assert "loadNotes()" in _body(main_js, "async function loadAll(")
    # The box follows the cursor: every status refresh re-targets it.
    assert "renderNote()" in _body(notes_js, "export function updateStatus(")
    assert "drafts.clear()" not in _body(notes_js, "export async function loadNotes(")
    assert "reviewKey()" in _body(notes_js, "function draftKey(")
    assert "draftKey(nd.ply)" in _body(notes_js, "function renderNote(")


def test_a_tried_move_shows_its_line_facts_and_feeds_the_check():
    main_js, notes_js = _served_main_js(), _served_js("notes.js")
    body = _body(main_js, "async function onUserMove(")
    assert "recordTriedLine(" in body and "renderVerdict(res, line)" in body
    assert "factsHtml(payload.facts, line" in _body(notes_js, "export function renderVerdict(")
    # The game move it is compared with comes back from /api/evaluate at the tried move's depth, not
    # from the timeline's sweep numbers.
    assert "move: uci, played })" in body
    game_line = _body(notes_js, "function gameMoveLine(")
    assert "facts.game_move" in game_line and "win_white" not in game_line
    check = _body(notes_js, "async function checkNote(")
    assert "triedLines.get(nd.fen)" in check
    # A follow-up question in the Coach chat threads onto the check, like the puzzle chat does.
    assert "setChatSession(res.session_id)" in check


def test_the_insights_panel_lives_in_insights_js_and_shows_the_formatter_text():
    # P1 changes what the panel shows (ranked themes with n, window and CI), so the panel moved out of
    # main.js into insights.js. The text comes from the server's formatter as is; no JS formatter.
    main_js, insights_js = _served_main_js(), _served_js("insights.js")
    assert "function renderInsights(" not in main_js and "insightsDays" not in main_js
    assert 'import { initInsights, loadInsights, openingsMode, setOpeningsMode } from "/insights.js"' in main_js
    body = _body(insights_js, "function renderInsights(")
    assert "renderMarkdown(m.text)" in body and "d.themes_window" in body
    assert "renderMarkdown(d.weakest_phase_text)" in body
    assert "m.count" not in body


def test_the_insights_panel_filters_by_time_class_and_ranks_only_while_a_section_is_open():
    # P2: a time-class filter for the whole panel and "What costs you most" with a factor picker, which
    # loads when opened. #28 moved the opening blocks to the Openings tab; the drawer keeps a pointer last.
    from server.insights.filters import TIME_CLASSES

    index = TestClient(app_module.create_app()).get("/").text
    head = index[index.index('id="insights-class"') : index.index("</select>", index.index('id="insights-class"'))]
    assert [value for value in TIME_CLASSES if f'value="{value}"' in head] == list(TIME_CLASSES)
    assert "What costs you most" in index and 'id="insights-factor"' in index
    order = ['id="insights-progress"', 'id="insights-body"', 'id="insights-costs"', 'id="insights-openings"']
    assert [index.index(element) for element in order] == sorted(index.index(element) for element in order)
    assert 'id="insights-leaks"' not in index
    insights_js = _served_js("insights.js")
    assert "/api/insights/importance?" in insights_js and "/api/insights/openings?" in insights_js
    assert "time_class=${encodeURIComponent(timeClass)}" in _body(insights_js, "function query(")
    load = _body(insights_js, "export async function loadInsights(")
    assert '$("insights-costs").open) loadImportance()' in load and "query(insightsDays, insightsClass)" in load
    # A slower, older response never paints over a newer one.
    assert "if (seq !== loads.summary) return;" in load
    assert "if (seq !== loads.importance) return;" in _body(insights_js, "async function loadImportance(")
    init = _body(insights_js, "export function initInsights(")
    assert '"toggle"' in init and 'classPicker("insights-class", CLASS_KEY, insightsClass' in init
    assert "lsSet(key, e.target.value)" in _body(insights_js, "function classPicker(")
    # Every ranked line is the server's formatter text; the factor names come from the server too.
    assert "renderMarkdown(t)" in _body(insights_js, "function rankedHtml(")
    ranked = _body(insights_js, "function renderImportance(")
    assert "rankedHtml(factor.lines, [factor.unranked, factor.note])" in ranked and "f.title" in ranked
    for formatting in ("95% CI", "win%/game", "toFixed("):
        assert formatting not in insights_js, formatting


def test_progress_loads_independently_only_while_open():
    insights = _served_js("insights.js")
    load = _body(insights, "export async function loadInsights(")
    assert 'if ($("insights-progress").open) loadProgress();' in load
    assert "await loadProgress" not in load and "renderProgress" not in _body(insights, "function renderInsights(")
    progress = _body(insights, "async function loadProgress(")
    assert "query(insightsDays, insightsClass)" in progress and "/api/insights/progress?" in progress
    assert "q !== progressQuery" in progress and "Loading progress…" in progress
    assert "const seq = ++loads.progress" in progress and "if (seq !== loads.progress) return;" in progress
    assert progress.index('if (!$("insights-progress").open) return;') < progress.index("renderProgress(data)")
    toggle = _body(insights, "function initInsights(").split('$("insights-progress").addEventListener("toggle"', 1)[1]
    assert "loads.progress++" in toggle and 'progressQuery = ""' in toggle and "loadProgress()" in toggle


def test_today_opens_progress_and_the_weekly_table_scrolls_inside_insights():
    html, css = _served_js("index.html"), _served_js("styles.css")
    main, insights = _served_main_js(), _served_js("insights.js")
    assert _tag(html, "today-progress").startswith("<button") and "hidden" in _tag(html, "today-progress")
    assert html.index('id="today-view"') < html.index('class="recent"') < html.index('id="today-progress"') < html.index('id="today-return"')
    assert _tag(html, "insights-progress").startswith("<details") and "open" in _tag(html, "insights-progress")
    assert '<summary id="insights-progress-title">Progress</summary>' in html
    assert 'aria-live="polite"' in _tag(html, "insights-progress-body")
    history = _body(main, "async function loadHistory(")
    assert "renderTodayProgress(data.day)" in history and "/api/history?time_class=" in history
    assert 'if (route.kind === "games") loadInsights()' in history
    assert 'navigate("games", { anchor: "insights-progress-title" })' in _body(insights, "function initInsights(")
    assert "target.scrollIntoView" in _body(main, "function finishEntry(")
    assert 'class="progress-scroll"' in insights and "ratingCurveSvg(ratings, true)" in insights
    assert "overflow-x: auto" in css.split(".progress-scroll {", 1)[1].split("}")[0]
    assert "min-width: 0" in css.split(".progress-weeks {", 1)[1].split("}")[0]


def test_a_leak_row_opens_its_game_at_the_position():
    insights_js, main_js, training_js = _served_js("insights.js"), _served_main_js(), _served_js("training.js")
    assert "openGameAt(row.game_id, row.side, row.node, options)" in _body(insights_js, "async function openRow(")
    opener = _body(main_js, "export async function openGameAt(")
    assert '(await fetch("/api/history").then((r) => r.json())).games' in opener
    assert "pendingGotoPly = node" in opener and "openGame(row.pgn, row.reviewed_side)" in opener
    # "Replay in full game" from a mistake puzzle takes the same path.
    replay = _body(training_js, "async function replayMistake(")
    assert "openGameAt(p.game_id, p.reviewed_side" in replay and "/api/history" not in replay


# --- #28 Openings tab ------------------------------------------------------------------------------


def _tag(index: str, element_id: str) -> str:
    start = index.rindex("<", 0, index.index(f'id="{element_id}"'))
    return index[start : index.index(">", start) + 1]


def test_the_header_switch_has_three_activities_and_shows_without_puzzles():
    index = TestClient(app_module.create_app()).get("/").text
    nav = index.split('<nav aria-label="Main">', 1)[1].split("</nav>", 1)[0]
    tabs = {"tab-today": "home", "tab-train": "train", "tab-games": "games", "mode-openings": "openings"}
    order = [nav.index(f'id="{key}"') for key in tabs]
    assert order == sorted(order)
    for key, root in tabs.items():
        assert f'data-root="{root}"' in _tag(nav, key) and "hidden" not in _tag(nav, key)
    assert 'aria-current="page"' in _tag(nav, "tab-today")
    for key in ("train-start", "pz-mode-storm", "task-back", "today-train", "today-return", "today-import"):
        assert index.count(f'id="{key}"') == 1
    assert "hidden" in _tag(index, "train-start") and "hidden" in _tag(index, "pz-mode-storm")
    assert "pz-mode-solve" not in index and index.count('id="board"') == 1
    assert index.count('id="settings-toggle"') == 1
    workspace = index.split('id="workspace"', 1)[1].split("</main>", 1)[0]
    slots = ["board", "pz-prompt", "pz-result", "pz-review-nav", "pz-source", "pz-statcard"]
    positions = [workspace.index(f'id="{key}"') for key in slots]
    assert positions == sorted(positions)
    main_js, training_js = _served_main_js(), _served_js("training.js")
    assert 'const ACTIVITIES = ["analyze", "puzzles", "openings"];' in main_js
    activity = _body(main_js, "export async function setActivity(")
    show = _body(main_js, "function showRoute(")
    assert 'tab.dataset.root === selected' in show and 'tab.setAttribute("aria-current", "page")' in show
    assert 'tab.removeAttribute("aria-current")' in show and 'kind === "review" ? "games" : "train"' in show
    assert '$(id).hidden = kind !== key' in show and '$("workspace").hidden = !task' in show
    assert 'lsSet(ACTIVITY_KEY, name === "puzzles" ? "1" : name)' in activity
    assert 'setOpeningsMode(name === "openings", opts.report)' in activity and 'setPuzzleMode(name === "puzzles", opts)' in activity
    assert 'if (saved === "1") return "puzzles";' in _body(main_js, "function savedActivity(")
    assert 'const ACTIVITY_KEY = "pzLastMode";' in main_js
    assert 'ACTIVITIES.includes(saved)' in _body(main_js, "function savedActivity(")
    init = _body(main_js, "function initNavigation(")
    assert 'tab.addEventListener("click", () => navigate(tab.dataset.root))' in init
    assert '$("task-back").addEventListener("click", goBack)' in init and 'navigate("storm")' in init
    assert 'navigate(choice.kind, choice)' in init
    assert 'navigate("train")' in init and 'setMode("paste")' in init
    assert 'navigate("review", liveReview)' in init and 'history.back()' in _body(main_js, "function goBack(")
    recent = _body(main_js, "function renderRecent(")
    assert 'g.speed === "rapid" && g.has_pgn && g.pgn' in recent and ".slice(0, 6)" in recent
    assert 'openGame(g.pgn, g.reviewed_side)' in recent
    assert 'beginProvisional(pgn, side)' in _body(main_js, "async function openGame(")
    assert 'navigate("review"' in _body(main_js, "function beginProvisional(")
    route = _body(main_js, "export function navigate(")
    assert 'kind === "openings" ? "openings"' in route and '? "puzzles" : "analyze"' in route
    assert "setActivity(activity," in route and "resume: opts.resume || opts.pop" in route
    config = _body(main_js, "async function configureTraining(")
    assert '/api/puzzle/config' in config and 'trainingEnabled = !!cfg?.enabled' in config
    assert '$("train-start").hidden = $("pz-mode-storm").hidden = !trainingEnabled' in _body(main_js, "function renderTrain(")
    boot = _body(main_js, "async function boot(")
    assert 'saved === "puzzles"' in boot and 'resume: true' in boot and 'saved === "openings"' in boot
    assert 'legacy === "analyze" && liveReview' in boot
    assert boot.index("if (validRoute(entry))") < boot.index('if (saved === "puzzles")')
    assert '/api/puzzle/next' not in main_js
    mode = _body(training_js, "export async function setPuzzleMode(")
    assert mode.index('opts.kind === "storm"') < mode.index("setStormMode(true)") < mode.index("setPuzzleSource(")
    assert "loadNextPuzzle" not in _body(training_js, "function setStormMode(")
    source = _body(training_js, "function setPuzzleSource(")
    assert source.index("resumeCurrentPuzzle(") < source.index("if (opts.traverse || !puzzleMode) return false;") < source.index("loadNextPuzzle()")
    for leftover in ('$("mode-analyze")', '$("mode-puzzles")', "pzLastMode", "wasInPuzzleMode"):
        assert leftover not in training_js, leftover
    css = _served_js("styles.css")
    assert "[hidden] { display: none !important; }" in css
    assert 'body:has(#workspace:not([hidden])) nav[aria-label="Main"] { display: none; }' in css
    assert "@media (min-width: 960px)" in css and "width: 184px;" in css


def test_opening_a_game_leaves_openings_and_the_hotkeys_skip_it():
    main_js, insights_js = _served_main_js(), _served_js("insights.js")
    opener = _body(main_js, "export async function openGameAt(")
    assert 'await setActivity("analyze")' in opener and "setPuzzleMode(" not in opener
    assert "if (puzzleMode || openingsMode) return;" in _body(main_js, "function init(")
    mode = _body(insights_js, "export function setOpeningsMode(")
    assert 'document.body.classList.toggle("openings-mode", on)' in mode
    # Leaving redraws chessground, whose cached bounds went stale while the board was hidden.
    assert "ground.redrawAll();\n      drawArrows();" in mode and "loadOpenings()" in mode
    # The hidden board has no size, so its arrows would get NaN coordinates: Openings draws none.
    arrows = _body(main_js, "export function drawArrows(")
    assert "if (openingsMode) {\n    ground.setAutoShapes([]);" in arrows


def test_practise_and_open_select_the_mistake_and_practice_turns_the_arrows_off():
    main_js = _served_main_js()
    opener = _body(main_js, "export async function openGameAt(")
    assert "{ practice = false } = {}" in opener and "pendingPractice = practice" in opener
    ready = _body(main_js, "async function onAnalysisReady(")
    assert "mistakes.findIndex((m) => m.node_index === node)" in ready and "selectMistake(at)" in ready
    assert "practicing = pendingPractice" in ready
    assert '$("best-toggle").checked = false' in ready and '$("threat-toggle").checked = false' in ready
    assert "!practicing && " in _body(main_js, "export function drawArrows(")
    assert "practicing = false" in _body(main_js, "function beginProvisional(")


def test_a_practice_landing_hides_the_answer_until_a_move_or_show_answer():
    # The practice landing showed "Better was d4…", the better and played lines and the line chips
    # before any move. They stay hidden until a move from that position or "Show answer".
    client = TestClient(app_module.create_app())
    index = client.get("/").text
    assert "hidden" in _tag(index, "show-answer") and ">Show answer</button>" in index
    assert index.index('id="show-answer"') < index.index('id="comment"') < index.index('id="note"')
    main_js, notes_js = _served_main_js(), _served_js("notes.js")
    ready = _body(main_js, "async function onAnalysisReady(")
    start = ready.index("if (practicing) {")
    assert "hideAnswerAt(node)" in ready[start : ready.index("}", start)]
    sync = _body(notes_js, "function syncAnswer(")
    for toggle in ('$("comment").hidden = hidden', '$("note-facts").hidden = hidden', '$("show-answer").hidden = !hidden'):
        assert toggle in sync, toggle
    assert '$("show-answer").addEventListener("click", revealAnswer)' in _body(notes_js, "export function initNotes(")
    # A move from that position, even the game's own move, goes through /api/evaluate: its verdict
    # shows first, then the rest. A failed evaluation reveals nothing.
    move = _body(main_js, "async function onUserMove(")
    assert "if (!exploring && cur !== hiddenAnswerNode && timeline[cur] && timeline[cur].move_uci === uci)" in move
    assert move.index("renderVerdict(res, line);") < move.index("if (line.node === hiddenAnswerNode) revealAnswer();")
    failed = move.index("} catch (err) {")
    assert "revealAnswer" not in move[failed : move.index("return;", failed)]
    analysis = index.split('class="analysis"', 1)[1].split('class="more"', 1)[0]
    assert analysis.split(">", 1)[1].lstrip().startswith(_tag(index, "show-answer"))
    assert 'id="comment"' in analysis and 'id="note"' in analysis
    for gate in (
        '$("review-more").hidden = hidden', '$("coach-excerpt").hidden = true', '$("note").hidden = true',
        '$("review-lines").hidden = true', '$("win-chance").hidden = hidden',
    ):
        assert gate in sync
    more = index.split('id="review-more"', 1)[1].split("</aside>", 1)[0]
    for element in ("movelist", "graph", "time-usage", "mistakes", "coach-ai", "chat-messages", "status"):
        assert f'id="{element}"' in more
    assert "hiddenAnswerNode >= 0" in _body(notes_js, "function ownMoveNode(")
    assert "hiddenAnswerNode >= 0" in _body(main_js, "function syncCoachExcerpt(")
    assert "hiddenAnswerNode >= 0" in _body(main_js, "export function drawArrows(")
    assert move.index("if (!res?.move || res.error) throw") < failed


def test_the_quick_coach_summary_hides_with_the_answer():
    # The quick summary can name the better move ("… d4 was stronger."), so it stays hidden while the
    # answer is, its "Show quick summary" toggle too, and comes back with the rest.
    main_js, notes_js = _served_main_js(), _served_js("notes.js")
    assert "syncQuickSummary();" in _body(notes_js, "function syncAnswer(")
    assert "syncQuickSummary," in notes_js[: notes_js.index('} from "/main.js";')]
    quick = _body(main_js, "export function syncQuickSummary(")
    gate = quick.index("if (!quickSummaryHasText || hiddenAnswerNode >= 0) {")
    assert quick.index("el.hidden = true;", gate) < quick.index("toggle.hidden = true;", gate) < quick.index("return;", gate)
    # Every other path that shows the summary goes through syncQuickSummary, so the gate holds.
    assert "syncQuickSummary();" in _body(main_js, "function renderCoach(")
    assert "syncQuickSummary();" in _body(main_js, "function setCoachAI(")
    assert '$("coach").hidden = false' not in main_js


def test_opening_a_game_without_practice_never_hides_the_answer():
    main_js, notes_js = _served_main_js(), _served_js("notes.js")
    assert main_js.count("hideAnswerAt(") == 1, "only the practice landing hides the answer"
    assert "revealAnswer();" in _body(main_js, "function beginProvisional(")
    assert "export let hiddenAnswerNode = -1;" in notes_js
    assert "hiddenAnswerNode = -1;" in _body(notes_js, "export function revealAnswer(")
    assert "hiddenAnswerNode = node;" in _body(notes_js, "export function hideAnswerAt(")
    # With nothing hidden, the quick summary keeps its old rules: shown outright, or behind its toggle
    # once an AI summary is up.
    quick = _body(main_js, "export function syncQuickSummary(")
    assert "if (!coachAiReady) {\n    el.hidden = false;\n    toggle.hidden = true;" in quick
    assert "el.hidden = !quickSummaryUserExpanded;" in quick


def test_the_openings_tab_defaults_to_rapid_and_shows_only_server_text():
    from server.insights.filters import TIME_CLASSES

    index = TestClient(app_module.create_app()).get("/").text
    start = index.index('id="openings-class"')
    picker = index[start : index.index("</select>", start)]
    assert [value for value in TIME_CLASSES if f'value="{value}"' in picker] == list(TIME_CLASSES)
    assert '<option value="rapid" selected>' in picker
    # The period filter has no 90-day option, so the tab starts on all time with 30 days one tap away.
    period = index[index.index('id="openings-period"') : index.index("</div>", index.index('id="openings-period"'))]
    assert 'class="active" data-days="0"' in period and 'data-days="30"' in period
    insights_js = _served_js("insights.js")
    assert 'let openingsClass = "rapid";' in insights_js and "let openingsDays = 0;" in insights_js
    init = _body(insights_js, "export function initInsights(")
    assert 'classPicker("openings-class", OPENINGS_CLASS_KEY, openingsClass' in init
    assert 'segment("openings-period", "days"' in init and 'segment("openings-side", "side"' in init
    load = _body(insights_js, "async function loadOpenings(")
    assert "query(openingsDays, openingsClass)" in load and "/api/insights/openings?${q}" in load
    assert "if (seq !== loads.openings) return;" in load
    render = _body(insights_js, "function renderOpenings(")
    assert "scopeHtml({ ...d, summary: d.scope })" in render and "rankedHtml(d.tags.lines, [d.tags.unranked])" in render
    assert "escapeHtml(node.text)" in _body(insights_js, "function treeNode(")
    assert "renderMarkdown(row.text)" in _body(insights_js, "function leakCard(")
    assert "renderMarkdown(row.text)" in _body(insights_js, "function openList(")
    # Every row opens through openGameAt; "Practise from here" adds the practice option.
    assert "openRow(row, { practice: true })" in _body(insights_js, "function leakCard(")
    assert "openRow(row)" in _body(insights_js, "function openList(") and "openRow(row)" in _body(insights_js, "function openButton(")
    for formatting in ("95% CI", "win%/game", "toFixed(", "Math.round("):
        assert formatting not in insights_js, formatting


def test_the_openings_tree_renders_its_board_before_the_move_list():
    insights_js = _served_js("insights.js")
    side = _body(insights_js, "function renderSide(")
    assert 'wrapper.className = "op-board-tree";' in side
    assert 'treeBoardElement.className = "op-board";' in insights_js
    assert 'list.className = "op-tree";' in _body(insights_js, "function treeList(")
    assert 'const treeBoardCaption = document.createElement("figcaption");' in insights_js
    assert 'treeBoardCaption.className = "op-board-caption";' in insights_js
    assert "figure.append(treeBoardElement, treeBoardCaption);" in side
    assert "wrapper.append(figure, treeList(side.tree, null));" in side
    assert "treeBoardCaption.append" not in insights_js
    assert 'treeBoardCaption.textContent = `${node.label} · ${node.games} games`;' in _body(insights_js, "function selectTreeNode(")
    assert "treeBoardCaption.textContent = leak.line;" in _body(insights_js, "function showLeak(")
    assert "box.appendChild(wrapper);" in side


def test_the_openings_board_draws_weak_arrows_last_and_weights_by_games():
    select = _body(_served_js("insights.js"), "function selectTreeNode(")
    order = "const children = [...node.children].sort((a, b) => Number(a.weak) - Number(b.weak));"
    assert select.index(order) < select.index("treeBoard.setAutoShapes(children.map(")
    assert 'brush: child.weak ? "red" : "paleBlue"' in select
    assert "lineWidth: 4 + Math.floor(9 * child.games / node.games)" in select


def test_selected_weak_row_shows_up_to_three_leaks_inline_and_clicking_one_draws_its_arrows():
    js = _served_js("insights.js")
    assert 'treeLeaks.className = "op-leaks";' in js
    select = _body(js, "function selectTreeNode(")
    assert "const { row } = treeRows.get(node);" in select
    assert select.index("treeLeaks.remove();") < select.index("treeLeaks.replaceChildren();") < select.index("if (!node.weak) return;")
    assert select.index("openings.leaks.filter(") < select.index("if (!matches.length) return;") < select.index("row.after(treeLeaks);")
    assert "if (selectionChanged && node.children.length)" in select and "row.parentElement.open = true;" in select
    assert "clickEvent?.preventDefault();" in select
    assert 'leak.side === node.side && (leak.line === node.line || leak.line.startsWith(node.line + " "))' in select
    assert "matches.slice(0, 3)" in select and "button.textContent = leak.summary;" in select
    assert 'button.addEventListener("click", () => showLeak(leak, button));' in select
    assert (
        select.index("row.after(treeLeaks);")
        < select.index("treeLeaks.appendChild(button);")
        < select.index('treeLeaks.scrollIntoView({ block: "nearest" });')
    )
    show = _body(js, "function showLeak(")
    assert "fen: leak.fen" in show and "orientation: leak.side" in show and "lastMove: leak.last_uci ?" in show
    assert '[[leak.played_uci, "red"], [leak.best_uci, "green"]]' in show and "treeBoard.setAutoShapes(arrows.map(" in show
    assert 'leakWhy.textContent = leak.why.join(" → ");' in show and "button.after(leakWhy);" in show
    assert "selectedNode =" not in show


def test_left_from_a_leak_restores_its_node_before_normal_tree_navigation():
    js = _served_js("insights.js")
    navigate = _body(js, "function navigateTree(")
    back = navigate[navigate.index("if (activeLeakButton)") : navigate.index("selectTreeNode(parent);")]
    assert back.index('if (e.key === "ArrowLeft")') < back.index("selectTreeNode(selectedNode);") < back.index("return;")
    assert "activeLeakButton = null;" in _body(js, "function selectTreeNode(")
    assert 'e.key === "ArrowRight"' in navigate and "selectTreeNode(child);" in navigate


def test_clicking_an_open_unselected_row_preserves_it_and_a_selected_row_toggles():
    node = _body(_served_js("insights.js"), "function treeNode(")
    click = node.split('row.addEventListener("click", (e) => {', 1)[1].split("});", 1)[0]
    assert "const returningFromLeak = activeLeakButton && node === selectedNode;" in click
    guard = "if (returningFromLeak || (node !== selectedNode && item.open && e.detail > 0)) e.preventDefault();"
    assert click.index(guard) < click.index("selectTreeNode(node, e);")
    assert click.count("preventDefault(") == 1


def test_the_openings_board_sticks_beside_the_tree_and_marks_the_selected_row():
    css = _served_js("styles.css")
    assert 'id="root-header" class="today"' in _served_js("index.html")
    assert "position: sticky" not in css.split(".today {", 1)[1].split("}", 1)[0]
    layout = _body(css, ".op-board-tree {")
    assert "display: grid;" in layout and "align-items: start;" in layout and "gap: var(--gutter);" in layout
    assert "grid-template-columns: minmax(0, var(--default-track)) minmax(0, 1fr);" in layout
    assert ".op-board-tree { --default-track: min(60%, 600px, max(400px, 100svh - 200px)); }" in css
    assert ".op-board-tree { --default-track: calc(100% - 330px - var(--gutter)); }" in css
    figure = _body(css, ".op-board-tree > figure {")
    assert "position: sticky;" in figure and "top: calc(16px + env(safe-area-inset-top));" in figure
    assert ".op-board-tree > figure:has(" not in css
    assert "width: 100%; height: auto; aspect-ratio: 1;" in css.split(".op-board {", 1)[1].split("}", 1)[0]
    assert "text-align: center;" in css.split(".op-board-caption {", 1)[1].split("}", 1)[0]
    assert "outline: 2px solid var(--action);" in css.split(".op-row.op-selected {", 1)[1].split("}", 1)[0]


def test_the_phone_openings_board_leaves_space_for_three_tree_rows():
    css = _served_js("styles.css")
    phone = _body(css, "@media (max-width: 640px), (640px < width < 960px)")
    stack = phone.split(".op-board-tree {", 1)[1].split("}", 1)[0]
    assert "display: block;" in stack
    assert "--op-rows: max(var(--op-measured-rows, 0px), 3 * (var(--op-row-min-height) + 2em));" in stack
    figure = phone.split(".op-board-tree > figure {", 1)[1].split("}", 1)[0]
    assert "position: static;" not in figure and "top: env(safe-area-inset-top);" in figure
    assert "width: 100%;" in css.split(".op-board {", 1)[1].split("}", 1)[0]
    board = phone.split(".op-board {", 1)[1].split("}", 1)[0]
    assert "max-width: max(0px, 100svh - env(safe-area-inset-top) - var(--op-tabs, 60px) - env(safe-area-inset-bottom)" in board
    assert "- var(--op-caption, 1lh) - 16px - var(--op-rows));" in board
    measure = _body(_served_js("insights.js"), "function measureTree(")
    assert "row.offsetHeight" in measure and "if (++rows === 3) break;" in measure
    assert "treeBoardCaption.offsetHeight" in measure and 'document.querySelector(".tabs").offsetHeight' in measure
    assert 'figure.classList.toggle("op-unpinned", limit < 120)' in measure
    assert ".op-board-tree > figure.op-unpinned { position: static; }" in phone


def test_a_leak_card_keeps_the_best_move_behind_show_best():
    # The card said "you played 5. Nf3 ×4; best 5. d4" right above "Practise from here". The server sends
    # the best move apart, and the card shows it only once "Show best ▾" is tapped.
    insights_js = _served_js("insights.js")
    card = _body(insights_js, "function leakCard(")
    assert "text.innerHTML = renderMarkdown(row.text);" in card
    assert "best.innerHTML = renderMarkdown(row.best);" in card
    assert 'text.appendChild(disclosure("op-best", "Show best", best));' in card
    assert 'disclosure("op-games", `${row.games.length} games`, openList(row.games, false))' in card
    box = _body(insights_js, "function disclosure(")
    assert 'document.createElement("details")' in box and 'document.createElement("summary")' in box
    assert ".open" not in box, "the best move starts hidden"
    css = _served_js("styles.css")
    assert '.op-games > summary::after, .op-best > summary::after { content: " ▾"; white-space: pre; }' in css
    assert '.op-games[open] > summary::after, .op-best[open] > summary::after { content: " ▴"; }' in css


def test_leak_cards_and_costliest_rows_draw_small_view_only_boards():
    insights_js = _served_js("insights.js")
    assert 'import { Chessground } from "/vendor/chessground.min.js";' in insights_js
    thumbnail = _body(insights_js, "function thumbnail(")
    assert "viewOnly: true" in thumbnail and "coordinates: false" in thumbnail
    assert "thumbnail(row.fen, row.side)" in _body(insights_js, "function leakCard(")
    assert "if (boards) li.appendChild(thumbnail(row.fen, row.side));" in _body(insights_js, "function openList(")
    css = _served_js("styles.css")
    assert ".op-thumb.cg-wrap {" in css


def test_the_drawer_points_to_the_openings_tab():
    index = TestClient(app_module.create_app()).get("/").text
    start = index.index('id="insights-openings"')
    pointer = index[start : index.index("</p>", start)]
    games = index.split('id="history-col"', 1)[1].split("</aside>", 1)[0]
    assert games.index('id="insights"') < games.index(pointer)
    assert 'id="insights-openings-link"' in pointer and ">Explore openings →</button>" in pointer
    assert 'id="openings-body"' not in games
    insights_js = _served_js("insights.js")
    assert "Most played openings" not in insights_js
    init = _body(insights_js, "export function initInsights(")
    assert '$("insights-openings-link").addEventListener("click", () => navigate("openings"))' in init
    main_js = _served_main_js()
    route = _body(main_js, "export function navigate(")
    assert route.index("remember()") < route.index('"pushState"')
    assert 'if (!opts.pop)' in route and 'if (kind === "games") restoreGames(state.games)' in route
    assert 'navigate(e.state.kind, { entry: e.state, pop: true })' in _body(main_js, "function initNavigation(")
    assert 'restoreInsights(opts.report)' in _body(main_js, "export async function setActivity(")
    assert 'state.focus = outgoing.returnKey' in route and 'state.y' in _body(main_js, "function finishEntry(")


def test_review_other_side_rechecked_after_timeline_loads():
    # Regression guard: "Review other side" needs the game's timeline, but applySession() checks the
    # button BEFORE applyTimeline() fills it in, so the button stayed hidden for every opened game.
    # applyTimeline() must re-check it once the timeline exists.
    main_js = _served_main_js()
    start = main_js.index("function applyTimeline(")
    body = main_js[start : main_js.index("\n}\n", start)]
    assert "updateFlipReviewButton()" in body, "applyTimeline() must re-check the Review other side button"


def test_cloud_tab_opens_stored_analysis_and_analyzes_only_on_click():
    # The Cloud (Supabase) tab must reopen a stored analysis without the engine: opening a game
    # posts /api/supabase/open and never /api/analyze. A game with no stored analysis only offers
    # the normal Analyze button, which runs the usual openGame() path when clicked.
    index = TestClient(app_module.create_app()).get("/").text
    assert 'id="mode-supabase"' in index and "Cloud (Supabase)" in index
    main_js = _served_main_js()
    start = main_js.index("async function openSupabaseGame(")
    body = main_js[start : main_js.index("\n}\n", start)]
    assert "/api/supabase/open" in body
    assert "/api/analyze" not in body and "openGame(" not in body
    start = main_js.index("function showNotAnalysed(")
    body = main_js[start : main_js.index("\n}\n", start)]
    assert "Not analysed yet" in body
    assert body.index('addEventListener("click"') < body.index("openGame(")


def test_leaving_puzzle_mode_cancels_pending_puzzle_work():
    # Regression guard: puzzle handlers (the delayed setup move, a pending "Next puzzle" fetch, a
    # solution playback) only stop when puzzleGen changes. Leaving Puzzles mode didn't bump it, so
    # "Next puzzle" followed quickly by Analyze played a puzzle move onto the analysis board.
    body = _body(_served_js("training.js"), "export async function setPuzzleMode(")
    assert "puzzleGen++" in body, "leaving Puzzles mode must bump puzzleGen to cancel pending puzzle work"


def test_a_board_press_drops_chessgrounds_cached_board_position():
    # Chessground caches where the board sits on screen and clears that only on scroll or resize. The
    # scoreboard (or a banner) appears above the board after load and pushes it down, so the first
    # clicks landed on the wrong square until the page scrolled. Clearing the cache on every press
    # (before Chessground reads it) makes the first click count.
    main_js = _served_main_js()
    start = main_js.index("function init(")
    body = main_js[start : main_js.index("\n}\n", start)]
    assert "ground.state.dom.bounds.clear()" in body
    assert '"mousedown"' in body and '"touchstart"' in body and "capture: true" in body
    assert body.index("Chessground(") < body.index("ground.state.dom.bounds.clear()")


def test_js_served_with_javascript_mime_even_if_registry_says_text_plain(monkeypatch):
    # Windows footgun: some installs map `.js` -> `text/plain` in the registry, which makes the
    # browser refuse `<script type="module">` (and thus the vendored chessground/chess.js imports),
    # blanking the offline board. `server.web.app` calls mimetypes.add_type at import to override
    # that. Simulate the hostile mapping, reload the module, and confirm the override wins.
    import importlib
    import mimetypes

    monkeypatch.setitem(mimetypes.types_map, ".js", "text/plain")
    importlib.reload(app_module)
    try:
        assert mimetypes.guess_type("vendor/chessground.min.js")[0] == "text/javascript"
        assert mimetypes.guess_type("main.js")[0] == "text/javascript"
    finally:
        importlib.reload(app_module)  # restore clean module state for the rest of the suite


def test_connectivity_endpoint_reports_shape(monkeypatch):
    # The offline banner (checkOnline() in main.js) reads /api/connectivity; it must always return
    # booleans for `online` and `local_llm` so the page can decide the warning wording. Mock the
    # probe so the test never hits the network (and exercises the offline branch deterministically).
    from server.web import routes_board

    monkeypatch.setattr(routes_board, "_probe_online", lambda: False)
    client = TestClient(app_module.create_app())
    r = client.get("/api/connectivity")
    assert r.status_code == 200
    body = r.json()
    assert body["online"] is False
    assert isinstance(body["local_llm"], bool)


# --- Local-only request guard (CSRF / DNS-rebinding defence) -------------------------------------


def test_same_origin_request_is_allowed():
    # The board's own frontend sends Origin: http://127.0.0.1:<port> — must pass.
    client = TestClient(app_module.create_app())
    r = client.get("/api/app-config", headers={"origin": "http://127.0.0.1:8765"})
    assert r.status_code == 200


def test_cross_origin_request_is_blocked():
    # A page on evil.com that makes the browser POST to the board must be rejected before any route
    # runs (so it can't spend Claude quota). The Host stays local; the Origin gives it away.
    client = TestClient(app_module.create_app())
    r = client.post("/api/chat", headers={"origin": "https://evil.com"}, json={"question": "hi"})
    assert r.status_code == 403


def test_non_local_host_is_blocked():
    # DNS rebinding: the IP resolves to 127.0.0.1 but the browser still sends the attacker's Host.
    client = TestClient(app_module.create_app())
    r = client.get("/api/app-config", headers={"host": "attacker.example"})
    assert r.status_code == 403


def test_opaque_origin_allowed_for_reads_blocked_for_writes():
    # The file:// loading splash (Origin: null) polls /api/app-config — allow that GET; but a
    # sandboxed iframe also gets Origin: null, so never let it reach a state-changing POST.
    client = TestClient(app_module.create_app())
    assert client.get("/api/app-config", headers={"origin": "null"}).status_code == 200
    assert client.post("/api/chat", headers={"origin": "null"}, json={"question": "hi"}).status_code == 403


def test_the_puzzle_panel_lives_in_training_js():
    # P3 extends the Puzzles panel, so its sections (state, solve, chat, storm, post-run review) moved
    # out of main.js into training.js in the same change; main.js only imports its entry points.
    main_js, training_js = _served_main_js(), _served_js("training.js")
    for name in ("loadNextPuzzle", "startStorm", "sendPuzzleChat", "summarizeStormRun", "puzzleExplain", "renderPuzzleBadge"):
        assert f"function {name}(" in training_js, name
        assert f"function {name}(" not in main_js, f"{name} is still defined in main.js"
    for name in ("setPuzzleMode", "onPuzzleMove", "onStormMove", "initTraining", "solutionStep"):
        assert f"export function {name}(" in training_js or f"export async function {name}(" in training_js, name
    assert 'from "/training.js"' in main_js and "initTraining();" in main_js
    wiring = _body(training_js, "export function initTraining(")
    assert '$("pz-next")' in wiring and '$("pz-src-mine")' in wiring
    assert 'from "/main.js"' in training_js


def test_the_deck_readout_shows_due_and_new_counts():
    index = TestClient(app_module.create_app()).get("/").text
    assert 'id="pz-deck"' in index
    training_js = _served_js("training.js")
    body = _body(training_js, "function renderDeckStatus(")
    assert "${deckStatus.due} due · ${deckStatus.new} new" in body
    assert 'puzzleSource === "your_games"' in body
    assert "renderDeckStatus(p.deck)" in _body(training_js, "function applyPuzzle(")
    assert "same mistake in ${p.games} games" in _body(training_js, "function renderPuzzleBadge(")


def test_cards_from_your_games_have_their_own_prompt_and_retry_and_solve_texts():
    js = _served_js("training.js")
    prompt = 'return isMine ? "Find a better move than you played" : "Find the best move";'
    assert prompt in _body(js, "function puzzlePrompt(")
    for function in ("async function resumeCurrentPuzzle(", "function applyPuzzle("):
        assert '$("pz-prompt-sub").textContent = puzzlePrompt(isMine);' in _body(js, function)
    retry = _body(js, "function takeBackTry(")
    assert 'res.source === "your_games"\n      ? "Still drops too much' in retry
    assert ': "Not quite — try again."' in retry
    finish = _body(js, "function finishPuzzle(")
    assert '"✓ Solved (after a miss)"' in finish and "if (isMine && solved) {" in finish


def test_completing_a_puzzle_clears_the_status_line():
    move = _body(_served_js("training.js"), "export async function onPuzzleMove(")
    complete = move.split("if (res.is_complete) {", 1)[1].split("finishPuzzle(", 1)[0]
    assert 'pzStatus("");' in complete


def test_a_solve_from_your_games_shows_the_move_played_and_a_reveal_the_stored_one():
    js = _served_js("training.js")
    move = _body(js, "export async function onPuzzleMove(")
    shown = _body(js, "async function puzzleShowSolution(")
    assert "ucis: [uci]" in move and "sans: [mv.san]" in move
    assert "await playLine(line, myGen)" in shown and "ucis: line" in shown
    for path in (move, shown):
        assert "base: puzzleData.solve_fen" in path and "turned: res.turned" in path
    assert "startSolutionPlayback({ solved, line: revealedLine });" in _body(js, "function finishPuzzle(")
    playback = _body(js, "async function startSolutionPlayback(")
    assert "const rest = restAt ?? fens.length - 1;" in playback and "solutionGotoStep(rest);" in playback


def test_from_your_games_statcard_renders_the_server_lines():
    stats = _body(_served_js("training.js"), "function renderQuizStats(")
    assert 'puzzleSource === "your_games"' in stats and 'mine ? "From your games"' in stats
    assert 'st[mine ? "deck" : puzzleSource]' in stats and "escapeHtml(line)" in stats


def test_the_phone_popover_names_the_interface_and_says_when_a_vpn_is_on():
    # /api/phone-access reports the interface the QR address belongs to and whether a VPN tunnel is
    # up (tests/test_phone_access.py); the popover turns that into one note.
    main_js = _served_main_js()
    note = _body(main_js, "function phoneNetworkNote(")
    assert "new URL(st.address || st.url).hostname" in note
    assert "This computer's address is ${escapeHtml(ip)} (${escapeHtml(st.interface)})." in note
    assert 'if (st.vpn) notes.push("A VPN is on; the phone must be on the same Wi-Fi.");' in note
    assert '`<div class="pp-note">${notes.join(" ")}</div>`' in note
    # Under the QR code's address, and with "not on a network" (when only a VPN tunnel has one).
    popover = _body(main_js, "async function renderPhonePop(")
    assert popover.count("phoneNetworkNote(st) +") == 2
    qr = popover[popover.index("if (st.active && st.url)") : popover.index("if (st.active) {")]
    assert qr.index('<div class="pp-url">') < qr.index("phoneNetworkNote(st)")
    no_address = popover[popover.index("if (st.active) {") : popover.index("if (st.enabled)")]
    assert "phoneNetworkNote(st)" in no_address


def test_the_phone_popover_can_make_a_new_pairing_key():
    # The key now survives restarts (tests/test_pairing.py), so the popover offers a new one on purpose,
    # as a button in the same row style as "Turn on", next to the note that explains what it does.
    main_js = _served_main_js()
    popover = _body(main_js, "async function renderPhonePop(")
    qr = popover[popover.index("if (st.active && st.url)") : popover.index("if (st.active) {")]
    button = '<div class="pp-actions"><button type="button" class="pp-btn" id="pp-new-key">New pairing key</button></div>'
    assert button in qr
    assert qr.index("private pairing key") < qr.index(button) < qr.index("PHONE_HELP_HTML")
    assert "Paired phones stay paired when the app restarts." in qr
    assert '$("pp-new-key").onclick = newPairingKey;' in qr
    action = _body(main_js, "function newPairingKey(")
    assert 'runPhonePopAction($("pp-new-key"), "Making a new key…",' in action
    assert 'fetch("/api/phone-access/new-key", { method: "POST" })' in action
    # Same busy-button / redraw flow as "Turn on": the QR is redrawn from /api/phone-access.
    assert "runPhonePopAction(" in _body(main_js, "function turnOnPhoneAccess(")
    runner = _body(main_js, "async function runPhonePopAction(")
    assert 'fetch("/api/phone-access")' in runner and "await renderPhonePop(st);" in runner
    # Nothing on the page still says a restart changes the key.
    assert "changes the key" not in main_js and "changes the pairing key" not in main_js


def _source_groups(index: str) -> dict[str, list[tuple[str, str, str]]]:
    train = index.split('id="train-view"', 1)[1].split('id="history-col"', 1)[0]
    assert index.count(" data-picker") == 1 and index.count(" data-source=") == 6
    picker, extra = train.split('id="train-start"', 1)[1].split(" data-picker>", 1)[1].split('class="train-more"', 1)
    assert picker.count(" data-source=") == 5
    assert re.findall(r' data-source="([^"]+)"', extra) == ["lines"]
    groups = {}
    for name, body in re.findall(r"<h2[^>]*>(.*?)</h2>(.*?)</section>", picker, re.S):
        buttons = []
        for tag, content in re.findall(r"(<button [^>]*>)(.*?)</button>", body, re.S):
            key = tag.split('id="')[1].split('"')[0]
            source = tag.split('data-source="')[1].split('"')[0]
            label = re.sub(r'<span [^>]*aria-hidden="true">.*?</span>', "", content)
            assert 'type="button"' in tag and index.count(f'id="{key}"') == 1
            buttons.append((key, source, re.sub(r"<[^>]+>", "", label).strip()))
        groups[name] = buttons
    assert list(groups) == ["Drills", "Solve"]
    return groups


def test_solve_offers_three_choices_without_a_hole_between_them():
    # On a phone Tactics has the first row of Train and the other two share the second one. From 600 px on they are
    # three columns. Today shows three rows at every width. A line is only where two of them meet.
    assert _source_groups(_served_js("index.html"))["Solve"] == [
        ("pz-src-tactics", "lichess", "Tactics"),
        ("pz-src-mine", "your_games", "From your games"),
        ("pz-src-endgame", "endgame", "Endgames"),
    ]
    styles = _served_js("styles.css")
    assert """
.choices { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); }
.choice { min-height: 68px; padding: 8px 6px; line-height: 1.25rem; color: var(--action); }
.choice:first-child { grid-column: 1 / -1; }
.choice + .choice { border-top: 1px solid var(--rule); }
.choice:last-child { border-left: 1px solid var(--rule); }
@media (min-width: 600px) {
  .choices { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .choice:first-child { grid-column: auto; }
  .choice + .choice { border-top: 0; border-left: 1px solid var(--rule); }
}
""" in styles
    assert """
#today-train .choices { grid-template-columns: minmax(0, 1fr); }
#today-train .choice { border-left: 0; padding-inline: 16px; text-align: left; }
#today-train .choice + .choice { border-top: 1px solid var(--rule); }
""" in styles


def test_clicking_a_choice_selects_its_source():
    index = _served_js("index.html")
    main, training = _served_main_js(), _served_js("training.js")
    init = _body(main, "function initNavigation(")
    assert init.count('$("train-start").addEventListener("click"') == 1
    click = init.split('$("train-start").addEventListener("click"', 1)[1].split("});", 1)[0]
    assert 'e.target.closest("button[data-source]")' in click and 'route.kind !== "train"' in click
    assert "trainingChoice(button.dataset.source)" in click and "button.disabled" in click
    assert "if (choice.available) navigate(choice.kind, choice)" in click and click.count("navigate(") == 1
    assert '$("pz-src-tactics").addEventListener' not in main + training
    wiring = _body(training, "export function initTraining(")
    assert '$("train-start").querySelectorAll("button[data-source]")' in wiring
    assert 'const mine = $("pz-src-mine")' in wiring and "requiresEngine: button === mine" in wiring
    assert "sources.set(button.dataset.source," in wiring
    choice = _body(training, "function trainingChoice(")
    assert "sources.get(source)" in choice and "puzzleConfigCache?.has_engine" in choice
    assert "return { source," in choice
    assert "source: route.source" in _body(main, "export function navigate(")
    assert "return setPuzzleSource(opts.source, opts)" in _body(training, "export async function setPuzzleMode(")
    start = _body(training, "function setPuzzleSource(")
    assert 'const PZ_SOURCE_KEY = "pzSource"' in training
    assert start.index("puzzleSource = src;") < start.index("lsSet(PZ_SOURCE_KEY, src)") < start.index("syncSourceUI();")
    assert "src === puzzleSource" not in start and start.count("loadNextPuzzle()") == 1
    assert start.index("if (opts.resume && !opts.snapshot?.result)") < start.index("!isQuizSource() && (await resumeCurrentPuzzle(")
    assert start.index("if (!choice.available) return false;") < start.index("loadNextPuzzle()")
    assert "loadNextPuzzle" not in _body(training, "function refreshCatalogue(")
    assert 'id="train-stats"' in index and 'aria-describedby="train-engine"' in _tag(index, "pz-src-mine")


def test_selecting_a_source_activates_its_button_only():
    groups = _source_groups(_served_js("index.html"))
    sources = [source for buttons in groups.values() for _, source, _ in buttons]
    assert len(sources) == len(set(sources)) == 5
    sync = _body(_served_js("training.js"), "function syncSourceUI(")
    assert 'for (const button of document.querySelectorAll("[data-picker] button[data-source]"))' in sync
    assert "const active = button.dataset.source === puzzleSource;" in sync
    assert 'button.classList.toggle("active", active);' in sync


def test_train_my_weaknesses_belongs_to_tactics():
    index, training = _served_js("index.html"), _served_js("training.js")
    assert 'class="pz-weakness"' in index and 'id="pz-weakness"' in index and "Train my weaknesses" in index
    sync = _body(training, "function syncSourceUI(")
    assert '$("pz-controls").style.display = mine || scan || safety ? "none" : "";' in sync
    load = _body(training, "async function loadNextPuzzle(")
    assert 'if (puzzleWeakness && src === "lichess") q.set("weakness", "1");' in load
    assert load.count('q.set("weakness",') == 1


def test_tactic_or_not_is_in_the_second_puzzle_source_row():
    index = TestClient(app_module.create_app()).get("/").text
    groups = _source_groups(index)
    assert [source for _, source, _ in groups["Solve"]] == ["lichess", "your_games", "endgame"]
    assert ("pz-src-scan", "scan", "Tactic or not?") in groups["Drills"]
    result = index.split('id="pz-result"', 1)[1].split("\n        </div>", 1)[0]
    assert result.index('id="pz-next"') < result.index('id="pz-quiz-result"')
    assert "#pz-result:has(#pz-scan-odds) > :not(#pz-quiz-result) { display: none; }" in _served_js("styles.css")
    assert "pz-scan-odds" not in index
    assert "pz-scan-chips" not in index
    for element in ("pz-quiz-day", "pz-scan-yes", "pz-scan-no", "pz-scan-note", "pz-quiz-stats"):
        assert f'id="{element}"' in index, element
    training_js = _served_js("training.js")
    wiring = _body(training_js, "export function initTraining(")
    assert "sources.set(button.dataset.source," in wiring
    assert "trainingChoice(button.dataset.source)" in _body(_served_main_js(), "function initNavigation(")
    assert '$("pz-scan-yes").addEventListener("click", () => scanCall("tactic"));' in wiring
    assert '$("pz-scan-no").addEventListener("click", () => scanCall("no_tactic"));' in wiring
    sync = _body(training_js, "function syncSourceUI(")
    assert 'const scan = puzzleSource === "scan";' in sync
    assert "button.dataset.source === puzzleSource" in sync and 'classList.toggle("active", active)' in sync
    assert '$("pz-controls").style.display = mine || scan || safety ? "none" : "";' in sync
    assert '$("pz-quiz-stats").hidden = true;' in sync
    assert "loadPuzzleStatCard();" in _body(training_js, "function setPuzzleSource(")


def test_tactic_calls_start_with_the_same_outline_as_safety():
    index = _served_js("index.html")
    for button in ("pz-scan-yes", "pz-scan-no", "pz-safety-safe", "pz-safety-unsafe"):
        assert 'class="pz-scan-btn no"' in _tag(index, button)
    assert 'aria-pressed="false"' in _tag(index, "pz-scan-yes")


def test_the_scan_card_starts_locked_and_posts_only_the_call_and_id():
    training_js = _served_js("training.js")
    apply = _body(training_js, "function applyPuzzle(")
    assert "if (scan) applyScan(p);" in apply and '(!scan || scanPhase === "line")' in apply
    assert "odds" not in _body(training_js, "function applyScan(")
    call = _body(training_js, "async function scanCall(")
    assert 'cardRequest("/api/puzzle/answer", () => ({ id: puzzleData.id, call }))' in call
    assert call.index('cardRequest("/api/puzzle/answer"') < call.index('const result = $("pz-quiz-result")') < call.index("escapeHtml(res.odds)")
    assert '$("pz-result").hidden = false;' in call and "renderPuzzleBoard(true);" in call
    assert "finishScan(res);" in call


def test_a_scan_move_plays_the_reply_retries_once_and_reveals_the_line():
    training_js = _served_js("training.js")
    assert "if (isScan()) return scanMoveResult(res, dest, myGen);" in _body(training_js, "export async function onPuzzleMove(")
    moves = _body(training_js, "async function scanMoveResult(")
    assert "res.opponent_reply_uci" in moves and 'res.verdict === "keeps"' in moves
    assert "puzzleShapes = refutationShapes(res.refutation_uci);" in moves
    # After a miss, the note offers another move or Show line and the board scrolls into view.
    assert (
        moves.index("if (res.can_retry) {")
        < moves.index('showScanNote(res.headline, res.refutation, "One more try: play another move on the board, or tap Show line.");')
        < moves.index('$("board").scrollIntoView({ block: "nearest" });')
        < moves.index("\n  }", moves.index("if (res.can_retry) {"))
    )
    assert 'pzStatus("One more try' not in moves
    note = _body(training_js, "function showScanNote(")
    assert "refutation && refutation.why ?" in note
    assert '`<p class="pz-scan-retry">${escapeHtml(tail)}</p>`' in note
    assert "await playLine(res.solution_uci || [], myGen);" in moves
    assert "finishScan(res.result, { headline: res.headline, refutation: res.refutation });" in moves
    shown = _body(training_js, "async function puzzleShowSolution(")
    assert "await playLine(line, myGen);" in shown and "finishScan(res.result, { headline: res.headline });" in shown


def test_the_scan_result_and_stats_show_only_server_text():
    training_js = _served_js("training.js")
    finish = _body(training_js, "function finishScan(")
    assert "verdict.textContent = result.headline;" in finish and "renderScanResult(result, extra);" in finish
    render = _body(training_js, "function renderScanResult(")
    assert 'wrong.why ? `: ${wrong.why}` : ""' in render
    for text in ("result.credit.text", "result.free", "result.note", "result.odds", "result.times.text", "t.text"):
        assert f"escapeHtml({text})" in render, text
    assert "chipRows(result.chips)" in render and 'data-scan-play="line"' in render
    # Three tries in the server's order, the rest behind the server's "Show all (N)" label.
    assert "result.tries.slice(0, result.tries_shown)" in render and "result.tries.slice(result.tries_shown)" in render
    assert "escapeHtml(result.tries_more)" in render and "escapeHtml(result.tries_note)" in render
    wiring = _body(training_js, "export function initTraining(")
    assert 'e.target.closest("[data-scan-more]")' in wiring and '.querySelector(".pz-scan-more").hidden = false;' in wiring
    rows = _body(training_js, "function chipRows(")
    assert "escapeHtml(c.label)" in rows and "escapeHtml(c.text)" in rows
    stats = _body(training_js, "function renderQuizStats(")
    assert "block.lines.concat(block.motifs ? [block.motifs] : [])" in stats and "block.chips" not in training_js
    start = training_js.index("function isScan(")
    section = training_js[start : training_js.index("// --- puzzle follow-up chat", start)]
    for formatting in ("toFixed(", "Math.round(", "%"):
        assert formatting not in section, formatting


def test_the_sources_sit_in_two_rows_and_safety_ends_the_second():
    index = TestClient(app_module.create_app()).get("/").text
    groups = _source_groups(index)
    assert groups["Drills"] == [
        ("pz-src-scan", "scan", "Tactic or not?"),
        ("pz-src-safety", "safety", "Safety"),
    ]
    for element in ("pz-safety", "pz-safety-safe", "pz-safety-unsafe"):
        assert f'id="{element}"' in index, element
    training_js = _served_js("training.js")
    wiring = _body(training_js, "export function initTraining(")
    assert "sources.set(button.dataset.source," in wiring
    assert "trainingChoice(button.dataset.source)" in _body(_served_main_js(), "function initNavigation(")
    assert '$("pz-safety-safe").addEventListener("click", () => sendAnswer("safe"));' in wiring
    assert '$("pz-safety-unsafe").addEventListener("click", safetyUnsafe);' in wiring
    sync = _body(training_js, "function syncSourceUI(")
    assert 'const safety = puzzleSource === "safety";' in sync
    assert "button.dataset.source === puzzleSource" in sync and 'classList.toggle("active", active)' in sync


def test_line_vision_and_endgames_share_the_day_count_beside_the_title():
    header = _served_js("index.html").split('id="task-header"', 1)[1].split("</header>", 1)[0]
    assert "hidden" in _tag(header.split('class="task-side"', 1)[1], "pz-quiz-day")
    training = _served_js("training.js")
    titles = training.split("const QUIZ_TITLES =", 1)[1].split(";", 1)[0]
    assert 'lines: "Line vision stats"' in titles and "endgame" not in titles
    count = _body(training, "function renderQuizDay(")
    assert "const show = !stormShown && !!day?.text;" in count and "classList" not in count
    for finish in ("finishAnswer", "finishEndgame"):
        assert "renderQuizDay(result.day);" in _body(training, f"function {finish}(")


def test_a_tap_on_the_board_wrapper_neither_flashes_nor_zooms():
    # iOS paints a clicked element grey and zooms on a double tap. The wrapper listens for clicks, so that would be the whole board.
    wrapper = "touch-action: manipulation; -webkit-tap-highlight-color: transparent;"
    assert ".board-wrap { position: relative; " + wrapper + " }" in _served_js("styles.css")


def test_retry_and_back_to_today_take_the_place_of_the_answers():
    shown = '[data-view="drill"] .puzzle-rail:has(:is(#pz-retry, #pz-home):not([hidden])) .answers'
    assert shown + " { display: none; }" in _served_js("styles.css")


def test_back_to_today_sits_right_below_the_message():
    # Below the deck line and the stats it would be off the screen of a small phone.
    assert '<button id="pz-home" class="secondary" hidden>Back to Today</button>' in _served_js("index.html")
    below = ".puzzle-mode .puzzle-rail:has(#pz-result[hidden]) :is(#pz-status, #pz-home) { order: -1; }"
    assert below in _served_js("styles.css")


def test_a_safety_card_shows_the_move_as_an_arrow_on_a_locked_board():
    training_js = _served_js("training.js")
    assert 'safety: "Safety stats"' in training_js
    assert 'p.source === "safety"' in _body(training_js, "function isSafety(")
    apply = _body(training_js, "function applyPuzzle(")
    assert "const safety = isSafety(p);" in apply and "renderPuzzleBadge(isMine || scan || safety ? p : null);" in apply
    assert "else if (safety) applySafety(p);" in apply and '$("pz-safety").hidden = !safety;' in apply
    assert "if (safety) puzzleShapes = answerShapes({ move: p.move, squares: [] });" in apply
    assert apply.index("chess.move(") < apply.index('renderPuzzleBoard(!safety && (!scan || scanPhase === "line"));')
    card = _body(training_js, "function applySafety(")
    assert 'answerPhase = "ask";' in card and "renderQuizDay(p.day);" in card
    assert "setQuizPrompt(p.question, `Is ${p.move_san} safe?`)" in card and 'setGhosts("call");' in card
    assert "day.text" in _body(training_js, "function renderQuizDay(")


def test_unsafe_then_a_tapped_square_posts_the_answer():
    main_js, training_js = _served_main_js(), _served_js("training.js")
    assert "events: { move: onUserMove, select: onPuzzleSquare }," in main_js
    tap = _body(training_js, "export function onPuzzleSquare(")
    assert 'if (answerPhase === "pick") sendAnswer("unsafe", square);' in tap
    assert '$("pz-safety-unsafe").setAttribute("aria-pressed", "true");' in _body(training_js, "function safetyUnsafe(")
    answer = _body(training_js, "async function sendAnswer(")
    assert 'cardRequest("/api/puzzle/answer"' in answer and "{ id: puzzleData.id, call, square }" in answer
    assert 'method: "POST"' in _body(training_js, "function cardRequest(")
    assert "pzStatus(res.error);" in answer and "finishAnswer(res);" in answer


def test_unsafe_locks_the_pick_until_a_piece_is_tapped():
    # The first pick is the score: after Unsafe, Safe is disabled and "‹ Previous" hidden, so the
    # only way on is to name the piece you lose.
    training_js = _served_js("training.js")
    pick = _body(training_js, "function safetyUnsafe(")
    assert '$("pz-safety-safe").disabled = true;' in pick and '$("pz-prev").hidden = true;' in pick
    assert '$("pz-safety-safe").disabled = false;' in _body(training_js, "function applySafety(")
    answer = _body(training_js, "async function sendAnswer(")
    assert 'answerPhase !== (call === "safe" ? "ask" : "pick")' in answer


def test_phone_safety_pick_shows_the_board_instruction_only_while_waiting():
    js = _served_js("training.js")
    pick = _body(js, "function safetyUnsafe(")
    assert "↑ Tap the piece you lose on the board (your king if it's mate)" in pick
    assert pick.index('answerPhase = "pick"') < pick.index("syncSafetyPick()")
    cue = _body(js, "function syncSafetyPick(")
    assert 'isSafety() && answerPhase === "pick" && !puzzleBusy && !puzzleDone' in cue
    assert '$("board").classList.toggle("safety-pick", waiting)' in cue
    send = _body(js, "async function sendAnswer(")
    assert send.index("puzzleBusy = true") < send.index("syncSafetyPick()") < send.index("await cardRequest(")
    assert send.index("if (myGen !== puzzleGen) return") < send.index("if (res.error)") < send.rindex("syncSafetyPick()")
    for change in ("async function loadNextPuzzle(", "function setStormMode(", "async function setPuzzleMode("):
        assert "syncSafetyPick()" in _body(js, change)

    css = _served_js("styles.css")
    phone = css[css.rindex("@media (max-width: 640px)") :]
    assert "#board.safety-pick { outline:" in phone
    waiting = "main:has(#board.safety-pick)"
    assert f"{waiting} .pz-prompt-line {{ display: none; }}" in phone
    assert f'[data-view="drill"] {waiting} .question {{ padding: 0; }}' in phone
    assert f"{waiting} .pz-prompt-sub {{ display: none; }}" in phone
    assert f"{waiting} .pz-safety-instruction {{" in phone


def test_unrated_sources_hide_the_tactics_rating_chrome():
    styles = _served_js("styles.css")
    for element in ("#pz-rating", "#pz-streak", "#pz-progress"):
        assert f"body.puzzle-unrated {element}" in styles, element
    training_js = _served_js("training.js")
    assert "return !stormShown && !!QUIZ_TITLES[puzzleSource];" in _body(training_js, "function isQuizSource(")
    assert 'return isQuizSource() || (!stormShown && puzzleSource === "your_games");' in _body(training_js, "function isUnratedSource(")
    assert 'document.body.classList.toggle("puzzle-unrated", isUnratedSource());' in _body(training_js, "function syncSourceUI(")
    assert 'document.body.classList.toggle("puzzle-unrated", isUnratedSource());' in _body(training_js, "function setStormMode(")
    assert "if (!puzzleMode || isQuizSource()) {" in _body(training_js, "function updateSolutionNav(")


def test_the_question_is_hidden_in_tactics_and_visible_on_an_own_card():
    # "Find the best move" is for screen readers only. A card from the player's own games that is mixed into Tactics
    # asks for something else.
    styles = _served_js("styles.css")
    assert '\n[data-view="solve"] .question { display: block; padding: 18px var(--inset); }' in styles
    rules = re.findall(r"([^{}]+){([^{}]*)}", styles)
    clipped = [selector.strip() for selector, rule in rules if ".question" in selector and "clip-path" in rule]
    assert clipped == ['[data-view="solve"]:not(.puzzle-unrated) .question']


def test_a_safe_answer_offers_explain_why_collapsed():
    training_js = _served_js("training.js")
    render = _body(training_js, "function renderAnswerResult(")
    assert "if (result.why.length) {" in render and "data-answer-why" in render and "<div hidden>${wordsList(result.why)}</div>" in render
    wiring = _body(training_js, "export function initTraining(")
    assert 'e.target.closest("[data-answer-why]")' in wiring and "why.nextElementSibling.hidden = !open;" in wiring
    styles = _served_js("styles.css")
    assert ".pz-scan-result .pz-statcard-toggle { align-self: flex-start; }" in styles


def test_the_safety_result_shows_only_server_text_and_marks_the_board():
    training_js = _served_js("training.js")
    finish = _body(training_js, "function finishAnswer(")
    assert "verdict.textContent = result.headline;" in finish and "renderAnswerResult(result);" in finish
    assert "puzzleShapes = answerShapes(result.marks);" in finish and "renderPuzzleBoard(false);" in finish
    assert 'result.ok ? "ok" : result.outcome === "wrong_piece" ? "part" : "bad"' in finish
    for body in (finish, _body(training_js, "function restorePrevPuzzle(")):
        assert '$("pz-safety").hidden = true;' in body
    render = _body(training_js, "function renderAnswerResult(")
    for text in ("result.title", "result.explain", "result.steps_lead", "result.note", "result.times.text"):
        assert f"escapeHtml({text})" in render, text
    assert "wordsList(result.steps)" in render and "data-answer-play" in render
    assert "startSolutionPlayback({ solved: result.ok, animate: true, line: result.line, restAt });" in _body(training_js, "function playAnswerLine(")
    assert "renderQuizStats(st);" in _body(training_js, "async function loadPuzzleStatCard(")


def test_today_mounts_the_train_picker_with_unique_ids_and_local_labels():
    index, training = _served_js("index.html"), _served_js("training.js")
    home = index.split('id="today-view"', 1)[1].split('id="train-view"', 1)[0]
    assert home.index('id="today-streak"') < home.index('id="today-train"') < home.index('id="recent-games"')
    assert "hidden" in _tag(home, "today-train") and 'id="board"' not in home
    groups = _source_groups(index)
    assert [(src, label) for _, src, label in groups["Drills"]] == [
        ("scan", "Tactic or not?"), ("safety", "Safety"),
    ]
    assert [(src, label) for _, src, label in groups["Solve"]] == [
        ("lichess", "Tactics"), ("your_games", "From your games"), ("endgame", "Endgames"),
    ]
    assert _body(training, "export function initTraining(").count("mountTodayPicker();") == 1
    mount = _body(training, "function mountTodayPicker(")
    assert '$("train-start").querySelector("[data-picker]").cloneNode(true)' in mount
    append = 'picker.querySelector(".drills").append($("pz-src-lines").cloneNode(true))'
    assert mount.count(append) == 1 and mount.index(append) < mount.index('picker.querySelectorAll("[id]")')
    assert 'picker.querySelectorAll("[id]")) el.id = "today-" + el.id' in mount
    assert '["aria-labelledby", "aria-describedby"]' in mount and 'el.setAttribute(attr, "today-" + el.getAttribute(attr))' in mount
    assert '$("today-train").replaceChildren(picker)' in mount and "data-source" not in mount
    picker = index.split(" data-picker>", 1)[1].split('class="train-more"', 1)[0]
    picker += _tag(index, "pz-src-lines")
    ids = re.findall(r' id="([^"]+)"', picker)
    assert len(ids) == len(set(ids)) and all(f'id="today-{key}"' not in index for key in ids)
    assert set(re.findall(r'aria-(?:labelledby|describedby)="([^"]+)"', picker)) <= set(ids)


def test_today_and_train_start_one_chosen_source_and_share_availability_and_selection():
    main, training = _served_main_js(), _served_js("training.js")
    init = _body(main, "function initNavigation(")
    for host in ("today-train", "train-start"):
        assert init.count(f'$("{host}").addEventListener("click", startSource)') == 1
    start = init.split("function startSource(e) {", 1)[1].split("\n  }", 1)[0]
    assert 'e.target.closest("button[data-source]")' in start and "button.disabled" in start
    assert '!trainingEnabled' in start and 'route.kind !== "train"' in start and 'route.kind !== "home"' in start
    assert start.count("navigate(") == 1 and "trainingChoice(button.dataset.source)" in start
    assert "if (choice.available) navigate(choice.kind, choice)" in start
    assert 'kind: QUIZ_TITLES[source] ? "drill" : "solve"' in _body(training, "function trainingChoice(")
    config = _body(training, "export function setPuzzleConfig(")
    assert 'document.querySelectorAll("[data-picker]")' in config and '[data-source="your_games"]' in config
    assert "trainingChoice(mine.dataset.source)" in config and "mine.disabled = !available" in config
    assert "note.hidden = available" in config and 'mine.setAttribute("aria-describedby", note.id)' in config
    sync = _body(training, "function syncSourceUI(")
    assert '[data-picker] button[data-source]' in sync and "const active = button.dataset.source === puzzleSource" in sync
    assert 'button.setAttribute("aria-current", String(active))' in sync


def test_today_reads_progress_without_drawing_a_card_or_overriding_a_manual_start():
    main, training = _served_main_js(), _served_js("training.js")
    boot = _body(main, "async function boot(")
    assert boot.index("await refreshReturn(") < boot.index("if (gen !== navGen || userActions) return;") < boot.index("if (validRoute(entry))")
    for body in (_body(training, "function mountTodayPicker("), _body(training, "export function setPuzzleConfig("),
                 _body(main, "function renderTrain("), _body(main, "function renderRecent(")):
        assert "loadNextPuzzle(" not in body and "resumeCurrentPuzzle(" not in body and "fetch(" not in body
    config = _body(main, "async function configureTraining(")
    assert config.index("if (gen !== configGen) return;") < config.index("setPuzzleConfig(cfg)")
    assert '$("today-training-retry").hidden = !failed' in config
    assert '$("today-train").hidden = !trainingEnabled' in _body(main, "function renderTrain(")
    assert "renderDailyStreak(cfg.daily_streak," in _body(training, "export function setPuzzleConfig(")
    streak = _body(training, "export function renderDailyStreak(")
    assert streak.index("if (Number.isFinite(streak))") < streak.index('streak + "-day training streak"')
    head = main[: main.index('} from "/training.js"')]
    assert "  renderDailyStreak," in head[head.rindex("import {") :]
    progress = _body(main, "async function refreshDrillProgress(")
    assert (
        progress.index('if (gen !== drillProgressGen || route.kind !== "home") return;')
        < progress.index("const valid = setTodayDate(days?.day)")
        < progress.index("if (!valid) return;")
        < progress.index("renderDailyStreak(days.daily_streak, days.best_daily_streak)")
    )
    stats = _body(training, "async function loadPuzzleStatCard(")
    assert stats.index('fetch("/api/puzzle/state")') < stats.rindex("gen !== statGen") < stats.index("renderDailyStreak(st && st.daily_streak")
    for name in ("finishAnswer", "finishScan", "finishPuzzle"):
        assert "loadPuzzleStatCard();" in _body(training, f"function {name}(")
    load = _body(training, "async function loadNextPuzzle(")
    assert load.index("await cardRequest(") < load.index("if (myGen !== puzzleGen) return;") < load.index("applyPuzzle(p)")


def test_today_reopens_the_latest_rapid_by_game_and_side_and_keeps_return_separate():
    main = _served_main_js()
    history = _body(main, "async function loadHistory(")
    assert history.index("if (seq !== historyGen) return;") < history.index("renderRecent(true)")
    assert history.rindex("if (seq !== historyGen) return;") < history.index("historyGames = data.games") < history.index("renderRecent();")
    recent = _body(main, "function renderRecent(")
    assert 'historyGames.filter(g => g.speed === "rapid" && g.has_pgn && g.pgn).slice(0, 6)' in recent
    assert 'button.dataset.key = "rapid-" + g.game_id + "-" + g.reviewed_side' in recent
    assert 'g.reviewed_side === "white"' in recent and "white ? g.black : g.white" in recent
    assert "timeControl(g.pgn)" in recent and "resultClass(g.player_result)" in recent
    assert 'button.addEventListener("click", () => openGame(g.pgn, g.reviewed_side))' in recent
    assert '$("today-import").hidden = failed || !!recent.length' in recent and '$("today-retry").hidden = !failed' in recent
    init = _body(main, "function initNavigation(")
    assert '$("today-import").addEventListener("click", importGame)' in init and 'navigate("review", liveReview)' in init
    assert "version !== sessionGen" in _body(main, "async function refreshReturn(")
    assert 'state.focus = outgoing.returnKey' in _body(main, "export function navigate(")
