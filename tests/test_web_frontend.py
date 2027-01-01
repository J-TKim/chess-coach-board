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


def test_a_notice_is_one_line_and_never_stands_over_an_exercise_or_a_review():
    css = {selector: text for around, selector, text in _rules(_served_js("styles.css")) if not around}
    assert "display: none;" in css["body:has(#task-header:not([hidden])) .setup-banner"]
    main = _served_main_js()
    assert '$("task-header").hidden = !task;' in _body(main, "function showRoute(")
    assert 'onDismiss: () => sessionStorage.setItem("hideOfflineBanner", "1")' in _body(main, "async function checkOnline(")
    sentence = css[".setup-banner summary b"]
    assert all(rule in sentence for rule in ("overflow: hidden;", "white-space: nowrap;", "text-overflow: ellipsis;"))
    assert css[".setup-banner [open] summary b"].strip() == "white-space: normal;"
    assert "min-height: var(--tap);" in css[".setup-banner summary"]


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

INIT_MODULES = ("training", "insights", "notes", "photos")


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
    assert {f"{name}.js" for name in ("main", *INIT_MODULES)} <= set(modules)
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
        "/vendor/qrcode.js",  # the QR code of Settings → Phone (loaded lazily)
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
            "init", "initNavigation", "initTransport", "initPgnDrop", "observeBoardLayout",
            "setTodayDate", "nextDayHint", "refreshDayIfStale", "scheduleDayHint",
            "configureTraining", "showNext", "refreshDrillProgress", "renderNext", "renderPreview", "loadAll", "loadHistory",
            "renderLastGame", "renderReview", "checkSetup",
        )
    ]
    for name in INIT_MODULES:
        startup.append(_body(_served_js(f"{name}.js"), f"function init{name.title()}("))

    lookups = re.findall(r'(\$|document\s*\.querySelector(?:All)?)\(\s*"([^"]+)"\s*\)', "\n".join(startup))
    selectors = {"#" + value if method == "$" else value for method, value in lookups}
    assert {"#root-back", "#settings-retry", ".brand", "#settings-list button"} <= selectors
    available = set(re.findall(r"<([\w-]+)\b", index))
    available.update("#" + key for key in re.findall(r'\sid="([^"]+)"', index))
    available.update("." + cls for group in re.findall(r'\sclass="([^"]+)"', index) for cls in group.split())
    tabs = index.split('class="tabs"', 1)[1].split("</div>", 1)[0]
    if "<button " in tabs:
        available.add(".tabs button")
    if "<button " in index.split('id="settings-list"', 1)[1].split("</div>", 1)[0]:
        available.add("#settings-list button")
    assert not selectors - available, f"Missing startup selectors: {sorted(selectors - available)}"


def test_the_task_header_has_a_top_line_and_a_sub_line():
    index = _served_js("index.html")
    header = index.split('id="task-header"', 1)[1].split("</header>", 1)[0]
    assert header.index('class="top-line"') < header.index('id="task-back"') < header.index('id="task-title"') < header.index('id="pz-quiz-day"')
    assert header.index('class="sub-line"') < header.index('id="pz-side"') < header.index('id="pz-last"') < header.index('id="win-chance"')
    assert header.index('id="pz-quiz-day"') < header.index('class="sub-line"')
    assert 'class="task-header pine" hidden' in index
    name = header.split('class="task-name"', 1)[1].split('class="task-side"', 1)[0]
    assert name.index('id="task-title"') < name.index('id="solve-difficulty"') < name.index('id="book-chapters"') < name.index('id="game-meta"')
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
    assert ".task-header h1, #game-meta, .review-place { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }" in css
    # The room of the focus ring stands outside the words on both sides, so it may not count as a part of their width.
    title = re.search(r"\n\.task-header h1 \{ (margin: .*?) \}", css)[1]
    assert title.startswith("margin: 0 -6px; padding-inline: 6px; max-width: calc(100% + 12px);")
    back = _declared("#task-back, #root-back")
    assert "margin-inline: -6px;" in back and "padding: 0 6px 0 0;" in back
    assert "white-space: nowrap;" in _declared("#insights-scope"), "the period stays on one line beside the title"
    assert "max-width: 100%;" in re.search(r"\n#game-meta \{ (.*?) \}", css)[1]
    # A long count of the day beside a title on the phone never touches it: its column is as wide as its words.
    line = _declared(".task-header > .top-line", PHONE)
    assert "column-gap: 8px;" in line
    assert "grid-template-columns: minmax(76px, 1fr) minmax(0, auto) minmax(max-content, 1fr);" in line


def test_the_line_about_the_game_shows_only_in_the_review_and_never_moves():
    main = _served_main_js()
    route = _body(main, "function showRoute(")
    assert "document.body.dataset.view = kind;" in route
    assert '$("game-meta").hidden = kind !== "review";' in route
    assert "[hidden] { display: none !important; }" in _served_js("styles.css")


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


def _media(css: str, size: str) -> str:
    """What stands in all the blocks of exactly this size, wherever they are. A rule outside of every block starts its line."""
    return "\n".join(block.split("\n}\n", 1)[0] for block in css.split(f"\n@media {size} {{\n")[1:])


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
LOW = "@media (width < 960px) and (max-height: 625px)"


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


def test_a_mark_stands_out_from_the_light_and_the_dark_squares():
    # Butter is nearly as light as a light square, so a yellow mark has a dark edge. All the others have a light one.
    for plain, yellow in ((".arrow", ".arrow.yellow"), (".ring.edge", ".ring.edge:has(+ .yellow)")):
        assert "stroke: var(--surface);" in _declared(plain), plain
        assert "stroke: var(--ink);" in _declared(yellow), yellow
    assert "stroke: var(--ink);" in _declared(".ring")


def test_the_played_arrow_is_white_with_a_green_outline_only_for_a_good_move():
    played = _declared(".arrow.played")
    assert "fill: var(--surface);" in played and "stroke: var(--played);" in played
    assert _declared(".arrow.played.good").strip() == "stroke: var(--best);"
    assert "fill: var(--best);" in _declared(".arrow.green")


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
    assert "\n.difficulty .group :focus-visible, .pz-weakness:has(input:focus-visible) { outline-color: var(--action); }\n" in css


def test_the_first_colour_of_the_browser_is_the_pine_of_the_header():
    pine = re.search(r"--action: (#\w+);", _served_js("styles.css"))[1]
    for name in ("index.html", "loading.html"):
        assert f'<meta name="theme-color" content="{pine}" />' in _served_js(name), name


def test_the_board_size_comes_from_css_alone():
    texts = [_served_js(name) for name in ("index.html", "styles.css", *_first_party_modules())]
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


TASKS = [
    ("drill", "scan"), ("solve", "lichess"), ("solve", "your_games"), ("solve", "books"), ("solve", "endgame"), ("storm", ""), ("review", ""),
]


@pytest.mark.parametrize("view, source", TASKS)
def test_the_board_stands_at_the_same_place_in_every_task(view, source):
    phone = _frame(393, 696, view, source)
    assert (phone["top-line"] + phone["sub-line"], phone["board-size"]) == (92, 393)
    tall = view == "review" or source in ("lichess", "your_games", "books")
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
    for part in (".puzzle-rail", ".reading"):
        assert "width: var(--measure); margin-inline: auto;" in _declared(part, PHONE), part
    # While a game loads there is no board yet, and the message about it stands right under the lines.
    assert "order: -1;" in _declared("main:has(> #workspace[inert]) > #route-message", PHONE)
    assert "display: none;" in _declared('[data-view="review"] #task-back span', PHONE)
    # A task has no tabs at the bottom, so what the page scrolls to may stand closer to the lower edge.
    assert "scroll-padding-bottom: calc(24px + env(safe-area-inset-bottom));" in _declared("html:has(#workspace:not([hidden]))", PHONE)
    # When a row below plays on the board, the line above it comes into sight with it: there stand the arrows and the way back.
    assert "scroll-margin-top: var(--sub-line);" in _declared("#board", PHONE)


def test_the_laptop_spreads_the_lines_over_the_columns_and_the_board_stays_in_sight():
    grid = _declared("main:has(> #task-header:not([hidden]))", LAPTOP)
    assert ("grid-template: var(--sub-line) calc(var(--upper) - var(--sub-line)) repeat(6, auto) 1fr"
            " / var(--board-size) minmax(0, 1fr);") in grid
    assert "column-gap: var(--aisle);" in grid and "padding: 0 max(32px, (100% - var(--measure)) / 2) 14px;" in grid
    assert "display: contents;" in _declared("#task-header", LAPTOP)
    for part, area in ((".task-header > .sub-line", "1 / 1"), (".task-header > .top-line", "1 / 2 / 3 / 3"), (".board-col", "2 / 1 / -1 / 2")):
        assert f"grid-area: {area};" in _declared(part, LAPTOP), part
    assert "position: sticky; top: 12px; align-self: start;" in _declared(".board-col", LAPTOP)
    for part in ("main:has(> #task-header:not([hidden])) > #route-message, .puzzle-rail", ".reading > *"):
        assert "grid-column: 2;" in _declared(part, LAPTOP), part


def test_an_exercise_shows_nothing_of_the_review_above_the_board():
    hidden = "body.puzzle-mode .side-col, body.puzzle-mode .review-place, body.puzzle-mode #win-chance"
    assert "display: none !important;" in _declared(hidden)


def test_the_small_words_of_the_header_are_big_enough_for_a_finger():
    # The line of the difficulty is 17px high: 28 above it, on the title, and 2 below make more than 44.
    assert "margin-top: -28px; padding: 28px 12px 2px;" in _declared(".difficulty summary")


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
    laptop = _media(_served_js("styles.css"), "(min-width: 960px)")
    # Both end at the same height, and the page paints its paper in the same picture: a colour under it would show as a line.
    assert "background: linear-gradient(var(--action), var(--action-deep)) 0 0 / 100% var(--field) no-repeat var(--paper);" in laptop
    assert "body:has(#task-header:not([hidden])) { --wrap: var(--measure); --field: calc(var(--mast) + var(--upper)); }" in laptop
    assert ("background: linear-gradient(var(--action) calc(-1 * var(--mast)), var(--action-deep) var(--upper), "
            "var(--paper) 0);") in laptop


def test_the_low_and_narrow_laptop_brings_the_two_columns_closer():
    css = _served_js("styles.css")
    assert "@media (min-width: 960px) and (max-width: 1120px), (min-width: 960px) and (max-height: 740px)" in css


def test_the_review_stands_in_the_order_of_use():
    index = _served_js("index.html")
    reading = index.split('class="side-col reading"', 1)[1].split("</aside>", 1)[0]
    sequence = [
        'id="review-now"', 'class="transport"', 'id="graph"', 'id="coach-lesson"', 'id="note"', "<summary>Line facts</summary>",
        "<summary>Mistakes</summary>", 'id="mistakes"', "<summary>Move list</summary>", 'id="movelist"',
        "<summary>Time used</summary>", 'id="time-usage"', "<summary>Full summary</summary>", 'id="coach-ai"',
        "<summary>Chat</summary>", 'id="chat-messages"', "<summary>Review tools</summary>", 'id="flip-board"', 'id="scoreboard"',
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
    assert "selectMistake(nextMistake())" in _body(js, "function init(")
    assert "selectMistake(i)" in _body(js, "function renderMistakeList(")
    assert 'setCoachAI("ready", session.coach_ai_text)' in _body(js, "function prepareCoachAI(")


def test_every_part_below_the_note_belongs_to_a_tab_of_the_laptop():
    more = _served_js("index.html").split('id="review-more"', 1)[1].split("</aside>", 1)[0]
    tabs = re.findall(r'<button type="button" data-tab="(\w+)"[^>]*>([^<]+)</button>', more)
    assert tabs == [("mistakes", "Mistakes"), ("moves", "All moves"), ("coach", "Coach"), ("tools", "Tools")]
    parts = re.findall(r'<details[^>]* data-tab="(\w+)"', more)
    assert more.count("<details") == len(parts) and set(parts) == {name for name, _ in tabs}
    # The phone has the summary of each part in place of the tabs, and the coach's title above the board in place of the row under it.
    phone, laptop = (
        {name for media, names, text in _rules(_served_js("styles.css")) if media == screen and "display: none;" in text
         for name in re.split(r", (?![^(]*\))", names)}
        for screen in ("@media (width < 960px)", "@media (min-width: 960px)")
    )
    assert {"#review-tabs", "#coach-lesson"} <= phone and {".more details > summary", "#coach-show"} <= laptop
    # A window that grows from the one to the other opens the parts of the tab that is pressed.
    assert """openReviewTab($("review-tabs").querySelector('[aria-pressed="true"]').dataset.tab);""" in _body(_served_main_js(), "function init(")


def test_the_buttons_of_a_review_that_show_only_an_icon_have_a_name():
    index = _served_js("index.html")
    for element, name in (("back", "Previous move"), ("fwd", "Next move"), ("coach-back", "Previous step"), ("coach-close", "Close the coach's note")):
        assert f'aria-label="{name}"' in _tag(index, element), element


def test_what_changes_under_the_board_of_a_review_is_read_aloud():
    index = _served_js("index.html")
    for element in ("verdict", "analysis-progress", "analysis-error", "note-status"):
        assert 'role="status"' in _tag(index, element), element
    for element in ("coach-opening", "note-feedback"):
        assert 'aria-live="polite"' in _tag(index, element), element


@pytest.mark.parametrize("media", [PHONE, LOW])
def test_the_title_of_a_long_coach_note_keeps_clear_of_the_letters_under_the_board(media):
    assert _px(_of(_declared("#coach-excerpt.long", media), "padding-top")) >= 5


def test_the_comparison_keeps_the_grade_and_mate_on_one_line():
    grid = _declared("#compare")
    # At 375px the measured row is 343px. Nbxd7+, Their inaccuracy and Mated in 12 take 62, 126 and 91px.
    left = 343 - _px(_of(_declared(".review-now .icon"), "width")) - 4 * _px(_of(grid, "column-gap")) - 62 - 126 - 91
    for layout in (grid, _declared("#compare", LAPTOP)):
        assert _px(re.search(r"minmax\((\d+px), 1fr\)", layout)[1]) <= left
    assert not any("#compare" in name and "width < 440px" in media for media, name, _ in _rules(_served_js("styles.css")))
    assert "--accent: var(--good);" in _declared("#compare #compare-better, #compare .good")


def test_the_keys_after_an_ending_are_lower_on_a_low_phone():
    key, low = (_px(_of(_declared(".endgame-keys button", media), "min-height")) for media in ("", LOW))
    assert 44 <= low < key


def test_the_title_of_the_coach_stands_in_the_place_of_the_line_of_the_game_on_the_phone():
    narrow = {names: text for media, names, text in _rules(_served_js("styles.css")) if media == "@media (width < 960px)"}
    assert "visibility: hidden;" in narrow[".task-name:has(#coach-show:not([hidden])) #game-meta"]
    assert "position: absolute;" in narrow["#coach-show"] and "min-height: var(--tap);" in narrow["#coach-show"]


def test_what_stands_under_the_board_of_a_review_has_the_room_that_the_board_leaves():
    rules = _rules(_served_js("styles.css"))
    sizes = {media: dict(values) for media, conditions, values in _page_sizes() if conditions == [("", "view", "review")]}
    # 124 + 69 on a phone, 110 + 60 on a low one: the rows and the buttons together are the room under the board.
    phone, low = sizes["@media (width < 960px)"], sizes["@media (width < 960px) and (max-height: 625px)"]
    assert (phone["--reserve"], phone["--now"], low["--reserve"], low["--now"]) == ("193px", "124px", "170px", "110px")
    heights = {name: text for media, name, text in rules if not media and name in (".review-now", ".review-now > *")}
    assert "height: var(--now);" in heights[".review-now"] and "height: 100%;" in heights[".review-now > *"]
    assert any(name == ".transport" and "height: calc(var(--reserve) - var(--now));" in text for _, name, text in rules)
    # The board never asks what stands beside it: no state of the review may move or resize it.
    for _, selector, text in rules:
        if re.search(r"#board\b(?!\.)|\.board-(wrap|col)", selector) and "review" in selector:
            assert ":has(" not in selector and "[hidden]" not in selector, selector
        if ":has(" in selector and re.search(r"--(board-size|reserve|letters|top-line|sub-line|now)\s*:", text):
            assert "review" not in selector and "coach" not in selector, selector


def test_phone_puzzle_answers_precede_review_and_settings():
    index = _served_js("index.html")
    task = index.split('id="task-header"', 1)[1].split('id="pz-storm-summary"', 1)[0]
    slots = [
        "solve-difficulty", "book-chapters", "pz-source-badge", "pz-prev", "pz-quiz-day", "pz-first-try", "pz-track", "pz-more", "pz-position", "pz-undo",
        "pz-change", "pz-endgame-help", "pz-scenes", "pz-review-nav", "board", "pz-storm-hint", "pz-storm-browse", "pz-storm", "pz-storm-review",
        "pz-solve", "pz-ask", "pz-ghosts", "pz-hint", "pz-solution", "pz-skip", "pz-sure",
        "pz-lines", "pz-prompt", "pz-message", "pz-scan", "pz-safety", "pz-safety-safe", "pz-safety-unsafe", "pz-confirm",
        "pz-result", "pz-game-source",
        "pz-source", "pz-controls", "pz-rating", "pz-progress", "pz-statcard", "pz-quiz-stats",
    ]
    positions = [task.index(f'id="{key}"') for key in slots]
    assert positions == sorted(positions)
    assert "hidden" in _tag(task, "pz-endgame-help")
    js = _served_js("training.js")
    assert 'setGhosts("line")' in _body(js, "async function scanCall(")
    assert 'answerPhase = "pick"' in _body(js, "function safetyUnsafe(")
    css = _served_js("styles.css")
    assert ".pz-ghosts:not(:has(> :not([hidden]))) { display: none; }" in css
    assert "flex-direction: column" in css.split("#pz-solve {", 1)[1].split("}", 1)[0]


def test_the_board_is_drawn_again_when_its_size_changes_and_only_then():
    layout = _body(_served_main_js(), "function observeBoardLayout(")
    assert layout.count("observe(") == 1 and '.observe($("board"))' in layout and "scheduleBoardRedraw" in layout


def test_every_step_of_a_question_fills_the_same_space_under_the_board_of_a_phone():
    # Confirm stands at the bottom of it, whatever the texts of the step are.
    css = _served_js("styles.css")
    phone = _media(css, "(width < 960px)")
    space = phone.split("#pz-ask:has(#pz-prompt:not([hidden])) {", 1)[1].split("}", 1)[0]
    assert ("min-height: min(100svh - env(safe-area-inset-top) - var(--top-line) - var(--sub-line) - var(--letters)"
            " - var(--board-size), 214px);") in space
    for width, height, drawn in ((393, 696, 193), (375, 560, 150)):
        for view, source in TASKS[:5]:
            frame = _frame(width, height, view, source)
            assert height - sum(frame[name] for name in ("top-line", "sub-line", "letters", "board-size")) == drawn
    assert "\n#pz-ask { position: relative; display: flex; flex-direction: column; }\n" in css
    assert "\n.question { flex: 1; display: grid;" in css


def test_a_text_that_comes_or_goes_below_the_question_moves_nothing():
    tokens = _declared(":root")
    line = {name: float(re.search(rf"--{name}: [^;/]*/([\d.]+)rem", tokens)[1]) for name in ("prose", "small")}
    # Where a move is played the room is there from the start, for the two lines that "Not quite." and their reply can take.
    played = ".pz-ghosts:not([hidden]):has(> :not([hidden])) ~ .question"
    assert f"grid-template-rows: auto minmax({2 * line['prose']}rem, auto);" in _declared(played)
    assert "font: var(--prose);" in _declared("#pz-prompt-sub, #pz-status")
    buttons, question, lines, confirm = 44 + 4, 30, 4 + 2 * 16 * line["prose"], 52
    assert buttons + question + lines + confirm + 11 <= 193, "a phone has the room"
    # On a laptop the second of them is the distance to Hint and the others.
    assert "margin" not in _declared(".pz-ghosts:not(:has(#pz-hint[hidden]))", LAPTOP)
    # A low phone has not. There the text takes the place of the question.
    assert "grid-template-rows: none;" in _declared(".pz-ghosts:not([hidden]):has(#pz-hint:not([hidden])) ~ .question", LOW)
    # A call has hardly ever a text. It hangs below the question without room of its own, as far as there is some above the buttons.
    called = ".question:has(~ .pz-call:not([hidden]))"
    assert f"line-height: {line['small']}rem;" in _declared(f':is([data-source="endgame"], {called}) #pz-status')
    assert f"margin-bottom: -{line['small']}rem;" in _declared(called + " #pz-status") and "row-gap: 0;" in _declared(called)
    for one, media in (("#pz-safety", PHONE), ("#pz-scan", LOW)):
        assert "margin-bottom: 0;" in _declared(f".question:has(~ {one}:not([hidden])) #pz-status", media), one
    # In Endgames it takes the place of the small line with the game.
    assert "font: var(--small);" in _declared('[data-source="endgame"] #pz-prompt-sub')


def test_undo_move_stands_where_the_last_move_was_and_only_a_laptop_has_room_for_the_track_of_the_day():
    css = _served_js("styles.css")
    assert "\n.position-info:has(#pz-undo:not([hidden])) :is(.last, #pz-endgame-help) { display: none; }\n" in css
    assert "\n.cells:empty, #pz-track { display: none; }\n" in css
    assert "\n  #pz-track { display: flex;" in _media(css, "(min-width: 960px)")


def test_an_exercise_without_a_card_keeps_the_place_of_the_board():
    gone = [(media, one) for media, names, text in _rules(_served_js("styles.css")) if "display: none" in text
            for one in re.split(r", (?![^(]*\))", names) if ".board-col" in one or ".board-wrap" in one]
    # Only Storm has screens without a board: its start, and on a phone its result.
    assert gone == [
        (PHONE, "#workspace:has(#pz-storm:not([hidden]) > #pz-storm-run[hidden]) .board-col"),
        (LAPTOP, "#workspace:has(#pz-storm-intro:not([hidden])) .board-col"),
    ]


def _px(text: str, height: int = 0, **names: float) -> float:
    """A length of styles.css in a window of this height, with the custom properties by name."""
    text = re.sub(r"env\([^)]*\)", "0", re.sub(r"var\(--([\w-]+)\)", lambda match: str(names[match[1].replace("-", "_")]), text))
    units = {"px": 1, "rem": 16, "svh": height / 100}
    text = re.sub(r"([\d.]+)(px|rem|svh)\b", lambda match: str(float(match[1]) * units[match[2]]), text.replace("calc", ""))
    return eval(text, {"min": min, "max": max, "clamp": lambda low, middle, high: max(low, min(middle, high))})


def _of(declarations: str, name: str) -> str:
    return re.search(rf"(?<![\w-]){name}: ([^;]+);", declarations)[1]


def _line(declarations: str) -> float:
    return 16 * float(re.search(r"font: [^;]*?/([\d.]+)rem", declarations)[1])


@pytest.mark.parametrize("low", [False, True])
def test_start_storm_stands_on_the_first_screen_of_every_phone(low):
    rail = _declared("#puzzle-rail:has(#pz-storm-intro:not([hidden]))", PHONE)
    state = 'body[data-view="storm"]:has(#pz-storm:not([hidden]) > #pz-storm-%s)'
    page, lower = _declared(state % "run[hidden]", PHONE), _declared(state % "intro:not([hidden])", LOW)
    # Both rules are equally strong, so the one for the low phone wins. It leaves the room of the tabs free.
    bottom = _of(lower if low else page, "--board-bottom")
    top, sub = (_px(_of(page, name)) for name in ("--top-line", "--sub-line"))

    def sizes(name: str) -> str:
        return (low and _declared(name, LOW)) or _declared(name, PHONE)

    icon = _px(_of(_declared(".pz-storm-rules .icon", PHONE), "height"))
    rules, goal = sizes(".pz-storm-rules"), sizes("#pz-storm-goal")
    for height in range(480, 626) if low else range(626, 1200):
        around = [_px(size, height) for size in re.findall(r"clamp\([^)]*\)|[\d.]+px", _of(rules, "margin-block"))]
        rows = [
            _px(re.search(r"grid-template-rows: minmax\(([^,]+), 1fr\);", rail)[1]),
            _px(_of(goal, "margin-top"), height) + 2 * _line(goal),
            around[0] + 2 * max(icon, _line(_declared(".pz-storm-rules", PHONE))) + _px(_of(rules, "gap")) + around[-1],
            52,
        ]
        room = _px(_of(rail, "min-height"), height, top_line=top, sub_line=sub, board_bottom=_px(bottom))
        assert top + sub + max(room, sum(rows)) <= height, height
        if height == 560:
            assert top + sub + room == 500 and sum(rows) <= room, "the button ends where the tabs of the app begin"
        if height in (560, 696):
            assert room - sum(rows[1:]) > room / 2, "the picture has more than half of the page"
    with_a_way_back = _declared("#root-header:has(#root-back:not([hidden])) .top-line", PHONE)
    assert _of(page, "--top-line") == _of(with_a_way_back, "min-height"), "the header is as high as on the other pages"
    # The record takes its room from the picture above it.
    assert "grid-template-rows: minmax(0, 1fr) auto;" in _declared(".pz-storm-scene", PHONE)
    assert "min-height: 0;" in _declared(".pz-storm-art", PHONE)
    assert "min-height: 52px;" in _declared(".primary, .secondary, .butter")


@pytest.mark.parametrize("width, height", [(393, 696), (375, 560), (320, 480)])
def test_a_storm_run_and_its_messages_have_their_room_under_the_board_of_a_phone(width, height):
    reserve = _frame(width, height, "storm")["reserve"]
    low = height <= 625
    run = _declared(".pz-storm-run", PHONE)
    assert _of(run, "min-height") == "var(--reserve)"
    band = _px(re.search(r"grid-template-rows: (clamp\(.*\)) 1fr;", run)[1], reserve=reserve)
    time, clock = ((low and _declared(name, LOW)) or _declared(name, PHONE) for name in (".pz-storm-time", ".pz-storm-clock"))
    padding, bar = _px(_of(_declared(".pz-storm-time", PHONE), "padding-bottom")), _px(_of(_declared(".bar"), "height"))
    assert _line(clock) + _px(_of(time, "row-gap")) + bar + padding <= band
    assert _of(_declared(".pz-storm-figures dt", PHONE), "font") == "var(--label)"
    word, number = _px(re.search(r"--label: [^;]*/([\d.]+rem)", _declared(":root"))[1]), _line(_declared(".pz-storm-figures dd", PHONE))
    assert word + _px(_of(_declared(".pz-storm-figures > div", PHONE), "gap")) + number <= reserve - band
    # A message takes the place of the two numbers, with a button as wide as its word beside it.
    message = ".puzzle-rail > #pz-message:has(> #pz-status:not(:empty))"
    assert 52 + 2 * _px(_of((low and _declared(message, LOW)) or _declared(message), "padding-block")) <= reserve - band
    said = "#puzzle-rail:has(> #pz-message > #pz-status:not(:empty)) .pz-storm-run"
    assert "min-height: 0;" in _declared(said, PHONE) and "display: none;" in _declared(f"{said} > .pz-storm-figures", PHONE)
    assert "flex: none; width: auto;" in _declared(".puzzle-rail > #pz-message > .secondary")


def test_the_numbers_of_a_storm_run_do_not_jump_when_they_change():
    # `font` resets the width of the digits. So their rule goes by the ids, which are stronger than the classes with the fonts.
    for number in ("#pz-storm-clock", "#pz-storm-score", "#pz-storm-combo"):
        [rule] = re.findall(rf"^.*{number}(?![\w-]).*$", _served_js("styles.css"), re.M)
        assert rule.endswith("{ font-variant-numeric: tabular-nums; }"), number
    assert "font: var(--label); font-variant-numeric: tabular-nums;" in _declared(".pz-rr-rating")
    assert "flex: none;" in _declared(".pz-rr-rating"), "beside a long theme the number would break in two"


def test_the_laptop_has_the_clock_and_the_result_of_storm_on_the_pine_and_the_first_puzzle_in_sight():
    upper, mast, board = (_frame(1280, 800, "storm")[name] for name in ("upper", "mast", "board-size"))
    above = _px(_of(_declared("#pz-storm", LAPTOP), "padding-top"))
    # The title stands above them, at the same height in the run and in the result.
    assert above == _px(_of(_declared("#task-back[aria-haspopup] + .task-name", LAPTOP), "margin-top")) + 2.875 * 16
    height = _px(_of(_declared(".pz-storm-time, .pz-storm-result", LAPTOP), "height"), upper=upper)
    assert above + height == upper
    result, again = _declared(".pz-storm-result", LAPTOP), _declared("#pz-storm-again", LAPTOP)
    total = _px(re.search(r"grid-template: (\d+px) auto auto", result)[1]) + _px(_of(_declared(".pz-storm-record p", LAPTOP), "min-height"))
    assert _px(_of(result, "padding-top")) + total + _px(_of(again, "margin-top")) + 52 <= height
    # Six puzzles and the verdict of the chosen one end well above the lower edge, and so do the buttons under the board.
    head, row = (_px(_of(_declared(name, LAPTOP), "min-height"), 800) for name in (".pz-storm-review-head", ".pz-storm-review-row"))
    verdict = _px(_of(_declared('[data-view="storm"] #pz-solve', LAPTOP), "padding-top")) + 44
    assert mast + upper + head + 6 * row + verdict + 16 <= 800
    assert _px(_of(_declared(".pz-storm-review-row", LAPTOP), "min-height"), 500) >= 44, "a row is never too low for a finger"
    assert mast + 56 + board + 20 + _px(_of(_declared(".pz-storm-browse", LAPTOP), "margin-top")) + 52 <= 800
    # Exit ends where the board ends, and none of its words reach into the title.
    leave = _declared("#task-back[aria-haspopup]", LAPTOP)
    assert "right: calc(100% + var(--aisle));" in leave and "width: max-content;" in leave
    assert "outline-offset: 2px;" in leave, "the word has no room around it, so its ring stands outside"
    # The line of the title ends below the title, so it never lies over a button.
    assert "align-self: start;" in _declared('[data-view="storm"] .task-header > .top-line', LAPTOP)


def test_storm_shows_each_part_only_where_it_says_something():
    shown = {(media, name): text.strip() for media, name, text in _rules(_served_js("styles.css"))}
    # The way out of a run asks first, and has a door in place of the arrow. The exercise has its own buttons for the rest.
    assert shown["", '#task-back:not([aria-haspopup]) .leave, #task-back[aria-haspopup] .icon:not(.leave), '
                 '[data-view="storm"] :is(#pz-ask, #pz-next)'] == "display: none;"
    assert re.findall(r'<svg class="([^"]+)"', _served_js("index.html").split('id="task-back"', 1)[1].split("</button>", 1)[0]) == ["icon", "icon leave"]
    assert shown["", ".pz-storm-record h2:not(.best) .icon"] == "display: none;"
    # The last results stand above the board of a phone, and in the run of a laptop. Only a laptop has room for the hint.
    assert shown[PHONE, "#workspace:has(#pz-storm:not([hidden]) > #pz-storm-run[hidden]) .board-col, .pz-storm-hint, .pz-storm-last"] == "display: none;"
    assert shown[LAPTOP, "#pz-storm-results"] == "display: none;"
    # On a laptop the list lies right of the board, so the arrow of the open puzzle points back at it.
    assert shown[LAPTOP, ".pz-storm-review-row .ahead"] == "transform: rotate(180deg);"
    assert shown[LAPTOP, '.pz-storm-review-row:not([aria-pressed="true"]) .ahead'] == "visibility: hidden;"
    assert "background: var(--wash);" in shown[LAPTOP, '.pz-storm-review-row[aria-pressed="true"]']
    # A mark is a tick or a cross, and the last ten seconds have a red badge: never the colour of the letters alone.
    assert "background: var(--error);" in shown["", ".pz-storm-clock.low"] and "color: var(--surface);" in shown["", ".pz-storm-time"]
    # Rings are pine on paper, and butter where the pine lies under them.
    assert "outline-color: var(--butter);" in shown["", ".pz-storm-result :focus-visible"]
    assert "outline-color: var(--butter);" in shown[LAPTOP, "#pz-storm-start:focus-visible"]


def test_the_parts_of_storm_have_a_name_and_their_changes_are_read_aloud():
    index = _served_js("index.html")
    for element, words in {
        "storm-exit": 'role="dialog" aria-modal="true" aria-labelledby="storm-exit-title"',
        "pz-storm-side": 'aria-live="polite"',
        "pz-storm-clock": 'role="timer" aria-label="Time remaining"',
        "pz-storm-bonus": 'role="status"',
        "pz-storm-review": 'aria-labelledby="pz-storm-review-title"',
        "pz-storm-earlier": 'aria-label="Previous group"',
        "pz-storm-later": 'aria-label="Next group"',
        "pz-storm-browse": 'role="group" aria-label="Run puzzles"',
        "pz-storm-next": 'aria-describedby="pz-verdict"',
        "pz-storm-summary-out": 'role="status"',
        # The end of a run puts the focus there, so that its words are read.
        "pz-storm-outcome": 'tabindex="-1"',
    }.items():
        assert words in _tag(index, element), element


def test_a_low_phone_draws_the_question_smaller_but_never_the_buttons_under_the_size_of_a_finger():
    low = _media(_served_js("styles.css"), "(width < 960px) and (max-height: 625px)")
    assert ".board-col { margin-bottom: var(--space); }" in low
    assert "#pz-ask :is(.pz-call button, #pz-confirm) { min-height: var(--tap); padding-block: 8px; }" in low


def test_a_low_phone_keeps_the_question_when_the_user_answers_for_the_opponent():
    # Where Hint is offered a message takes the place of the question. "You are the opponent now: punish it." has to stay.
    low = _media(_served_js("styles.css"), "(width < 960px) and (max-height: 625px)")
    helped = "  .pz-ghosts:not([hidden]):has(#pz-hint:not([hidden])) ~ .question"
    assert f"{helped}:has(#pz-status:not(:empty)) #pz-prompt-line {{ display: none; }}\n" in low
    assert f"{helped} #pz-status {{ grid-area: 1 / 1; }}\n" in low
    assert low.count("#pz-prompt-line { display: none; }") == low.count("grid-area: 1 / 1;") == 1


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_one_tap_answers_and_coarse_pointer_confirmation():
    subprocess.run(["node", Path(__file__).parent / "js/confirm.mjs"], check=True, timeout=30)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_every_question_up_to_the_moment_its_answer_is_sent():
    subprocess.run(["node", Path(__file__).parent / "js/question.mjs"], check=True, timeout=30)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_a_coach_note_leads_through_its_steps_on_the_board():
    subprocess.run(["node", Path(__file__).parent / "js/coach_note.mjs"], check=True, timeout=30)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_a_branch_run_from_the_openings_tree_to_its_last_card():
    subprocess.run(["node", Path(__file__).parent / "js/branch.mjs"], check=True, timeout=30)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_openings_page_leads_from_place_to_place():
    subprocess.run(["node", Path(__file__).parent / "js/openings.mjs"], check=True, timeout=30)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_a_storm_run_from_its_start_to_one_of_its_puzzles_again():
    subprocess.run(["node", Path(__file__).parent / "js/storm.mjs"], check=True, timeout=30)


def test_coarse_pointer_confirmation_has_its_own_row_and_marks_the_chosen_answer():
    index = _served_js("index.html")
    assert index.count('id="pz-confirm"') == 1
    button = _tag(index, "pz-confirm")
    assert 'class="primary"' in button and "hidden" in button and "disabled" in button
    main = _served_main_js()
    assert 'window.matchMedia("(pointer: coarse)")' in main
    assert '$("pz-confirm").hidden = !isCoarsePointer()' in _body(_served_js("training.js"), "function setGhosts(")
    assert '\n.pz-call [aria-pressed="true"] { box-shadow: inset 0 0 0 3px var(--action); }\n' in _served_js("styles.css")


def test_result_starts_with_verdict_and_next_before_the_answer_and_the_rest():
    index = _served_js("index.html")
    result = index.split(_tag(index, "pz-result"), 1)[1].split('id="pz-game-source"', 1)[0]
    slots = [
        "pz-verdict", "pz-verdict-word", "pz-verdict-line", "pz-next", "pz-story", "pz-repeat", "pz-answer", "pz-endgame-retry",
        "pz-endgame-show",
        "pz-sentences", "pz-lesson", "pz-quiz-result", "pz-rating-change", "pz-theme", "pz-explain", "pz-explain-out", "pz-chat", "pz-replay",
    ]
    positions = [result.index(f'id="{key}"') for key in slots]
    assert positions == sorted(positions)
    assert 'role="status"' in _tag(result, "pz-verdict")
    for key in ("pz-next", "pz-endgame-retry"):
        assert 'aria-describedby="pz-verdict"' in _tag(result, key)
    assert '<kbd aria-hidden="true">Enter</kbd>' in result
    assert "tabindex" not in result and "disabled" not in result
    css = _served_js("styles.css")
    for selector in ("\n.pz-result, .pz-story {", "\n.outcome {", "\n#pz-next {"):
        assert " order:" not in css.split(selector, 1)[1].split("}", 1)[0]


def test_the_verdict_and_next_stand_right_below_the_board():
    css = _served_js("styles.css")
    phone, laptop = _media(css, "(width < 960px)"), _media(css, "(min-width: 960px)")
    assert "#workspace:has(#pz-result:not([hidden])) .board-col { margin-bottom: 0; }" in phone
    assert "min-height: 68px;" in phone.split("\n  .outcome {", 1)[1].split("}", 1)[0]
    assert ".pz-story { min-height: calc(var(--reserve) - 68px); padding-block: 6px; }" in phone
    # On a laptop they stand in the pine above the rail: 90px up, with 34px of pine left below them.
    assert ".outcome { min-height: 56px; margin: -90px 0 34px; }" in laptop
    assert "\n.puzzle-mode .puzzle-rail:has(#pz-result:not([hidden])) { padding-top: 0; }" in css


def test_the_coachs_lesson_of_an_answered_card_is_in_sight_on_the_phone():
    # Under the verdict there is room for the better move, one sentence and the row.
    heading, prose = (16 * float(re.search(rf"--{name}: [^;]*/([\d.]+)rem", _declared(":root"))[1]) for name in ("section", "prose"))
    text = heading + _px(_of(_declared(".pz-story"), "gap")) + prose + 2 * _px(_of(_declared(".pz-story", PHONE), "padding-block"))
    row = _px(_of(_declared(".lesson", PHONE), "margin-top")) + _px(_of(_declared(".lesson"), "min-height"))
    assert _of(_declared(".pz-story:has(+ .lesson:not([hidden]))", PHONE), "min-height") == "0"
    assert text + row <= _px(_of(_declared("body"), "--reserve"), 696) - 68


def test_on_a_laptop_the_mouse_reaches_the_graph_and_next_below_the_title():
    # Title, graph and verdict share one field. A title as high as the field would lie over both, because it is positioned.
    css = _media(_served_js("styles.css"), "(min-width: 960px)")
    assert "  .task-header > .top-line { position: relative; grid-area: 1 / 2 / 3 / 3; align-self: start; }\n" in css
    assert "grid-area: 1 / 2 / 3 / 3; align-self: end;" in _declared(".reading > #review-graph", LAPTOP)


def test_difficulty_beside_the_title_leaves_the_cells_of_the_day_where_every_exercise_has_them():
    # In a line of its own it pushed them into the verdict, which stands at the same height in every exercise.
    laptop = _media(_served_js("styles.css"), "(min-width: 960px)")
    assert "  .task-name { grid-template-columns: minmax(0, 1fr) auto; align-items: center; }\n" in laptop
    assert "  .task-name > :not(h1, .difficulty) { grid-column: 1 / -1; }\n" in laptop
    assert "  .difficulty .group { right: -10px; left: auto; transform: none; }\n" in laptop


def test_the_row_of_books_looks_like_storm_and_moves_nothing_while_it_is_hidden():
    rules = _rules(_served_js("styles.css"))
    # Both rows have the same rules. A row of its own has only the place: 8px below Storm, and on a laptop the next line of the grid.
    alone = [(media, name, text.strip()) for media, name, text in rules
             if re.search("#pz-mode-books|#books-done", name) and not re.search("#pz-mode-storm|#train-bests", name)]
    assert alone == [("", "#pz-mode-books", "margin-top: 8px;"), (LAPTOP, "#pz-mode-books", "grid-row: 5;")]
    only_storm = [name for _, name, _ in rules if "#pz-mode-storm" in name and "#pz-mode-books" not in name]
    assert only_storm == ["#pz-mode-storm:disabled", "#pz-mode-storm[hidden] ~ #today-last"]
    # The last line of the grid takes the height that Last game and Insights need beside it, as the line of Storm did.
    assert "grid-template: auto auto auto auto 1fr / var(--side)" in _declared("#today-view", LAPTOP)
    assert "grid-area: 4 / 2;" in _declared("#pz-mode-storm, #pz-mode-books", LAPTOP)
    assert "grid-area: 2 / 4 / 6 / 5;" in _declared("#today-insights", LAPTOP)
    assert "margin-left: auto;" in _declared("#train-bests, #books-done")
    index = _served_js("index.html")
    icons = re.findall(r'id="pz-mode-(?:storm|books)".*?<svg class="icon[^"]*" viewBox="([^"]+)" aria-hidden="true">', index, re.S)
    assert icons == ["0 0 24 24"] * 2
    assert re.search('id="pz-mode-books"[^>]* hidden>', index), "nothing is shown before the count is known"


def test_progress_keeps_room_for_the_chevron_even_when_the_row_is_off():
    row = _declared("#week-day-cards button")
    assert _of(row, "min-height") == "var(--tap)"
    assert _of(row, "grid-template-columns") == "146px 1fr 64px 20px"
    assert _of(row, "width") == "calc(100% + 24px)" and _of(row, "margin-inline") == "-12px"
    assert _of(row, "padding") == "0 12px" and _of(row, "border-radius") == "12px"
    ahead = _declared("#week-day-cards .ahead")
    assert _of(ahead, "width") == _of(ahead, "height") == "17px"
    assert _of(ahead, "justify-self") == "end" and _of(ahead, "color") == "var(--action)"
    assert _of(_declared("#week-day-cards button:disabled"), "opacity") == "1"
    hidden = _declared("#week-day-cards button:disabled .ahead")
    assert _of(hidden, "visibility") == "hidden" and "display: none" not in hidden
    assert _of(_declared("#week-day-cards button:enabled:hover > :first-child"), "text-decoration") == "underline"
    first = _declared("#week-first li")
    assert _of(first, "grid-template-columns") == "146px 1fr 60px" and _of(first, "min-height") == "40px"
    shared = _declared("#week-day-cards button, #week-first li")
    assert _of(shared, "display") == "grid" and _of(shared, "align-items") == "center"
    assert _of(row, "border") == "0" and _of(row, "background") == "none" and _of(row, "text-align") == "left"
    assert _of(_declared("#week-day-cards button:enabled:active"), "background") == "var(--wash)"


def test_a_finished_chapter_has_the_check_mark_of_a_finished_exercise():
    # In the header the yellow one of a finished day, beside the count. In the list the small green one.
    assert "color: var(--butter);" in _declared("#pz-quiz-day .done")
    assert "stroke: var(--action-deep);" in _declared(":is(#today-complete, #pz-quiz-day) .done path")
    assert "display: inline-flex; align-items: center;" in _declared("#pz-quiz-day:has(.done)")
    assert "color: var(--good);" in _declared(":is(.finished, .count) .done, #book-chapters .done")


def test_the_name_of_a_long_chapter_ends_in_dots_and_its_list_shows_all_of_it():
    # On the laptop it has one line beside the title, which stays whole. On the phone it stands in the middle below the title and has two.
    assert "text-overflow: ellipsis; white-space: nowrap;" in _declared("#book-chapter") and "overflow: hidden;" in _declared("#book-chapter")
    name = _declared("#book-chapter", PHONE)
    assert "display: -webkit-box;" in name and "-webkit-box-orient: vertical;" in name and "-webkit-line-clamp: 2;" in name
    assert "white-space: normal;" in name and "text-align: center;" in name and "text-wrap: balance;" in name
    assert "line-clamp" not in _declared("#book-chapter") + _declared("#book-chapter", LAPTOP)
    # The header is no higher for it: the title, two lines and the 2px below them fill its first line. One line is still enough for a finger.
    title = _line(f"font: {_of(_declared(':root'), '--heading')};")
    line = 16 * float(_of(name, "line-height").removesuffix("rem"))
    assert title + 2 * line + 2 <= _px(_of(_declared('body[data-view="solve"]:not([data-source="endgame"])', PHONE), "--top-line"))
    assert 28 + line + 2 >= 44
    # Lines this close cut off the feet of the last letters without a pixel of room, which the header does not notice.
    assert "margin-bottom: -1px;" in name and "padding-bottom: 1px;" in name
    assert "max-width: 100%;" in _declared("#book-chapters")
    assert "grid-template-columns: auto minmax(0, 1fr);" in _declared('[data-source="books"] .task-name', LAPTOP)
    assert "justify-self: end;" in _declared("#book-chapters", LAPTOP)
    # The big button is never wider than with the longest name of an exercise.
    assert "max-width: 8rem; text-overflow: ellipsis;" in _declared('[data-source="books"] #pz-next-label')
    # In the list a long title breaks, and the count beside it stays whole. On a phone the list hangs in the middle of the page.
    row, count, menu = (_declared("#book-chapters " + part) for part in ("button", "small", ".group"))
    assert "width: 100%;" in row and "text-align: left;" in row and "height" not in row, "a button is 44px high everywhere"
    assert "flex: none;" in count and "white-space: nowrap;" in count
    assert "width: 22rem;" in menu and "height" not in menu and "overflow" not in menu.replace("overscroll", "")
    assert "position: static;" in _declared("#book-chapters", PHONE)
    assert "position: relative;" in _declared('[data-source="books"] .top-line', PHONE)
    assert 'aria-pressed="true"], [aria-current]' in "".join(name for _, name, _ in _rules(_served_js("styles.css")) if name.startswith(".difficulty "))


def test_books_asks_its_question_in_the_size_of_tactics():
    # Its problems have no rating, but the question is as short as there.
    rules = _rules(_served_js("styles.css"))
    small = [(media, name) for media, name, text in rules if "puzzle-unrated" in name and "#pz-prompt-line" in name]
    assert [media for media, _ in small] == [PHONE, LOW]
    assert all(':not([data-source="endgame"], [data-source="books"])' in name for _, name in small)
    low = next(name for media, name, _ in rules if media == LOW and '[data-source="lichess"]' in name)
    assert '[data-source="books"]' in low


def test_an_own_game_inside_tactics_has_one_name_in_the_header_of_a_phone():
    # The corner says "From your games". Opponent and date have no room beside it and stand below the answer.
    css = _served_js("styles.css")
    hidden = '[data-source="lichess"] #pz-source-badge { display: none; }'
    assert hidden in _media(css, "(width < 960px)") and css.count(hidden) == 1


def test_the_focus_ring_stands_around_words_that_have_no_box():
    # Drawn inside like on a button, it would lie over the first and the last letter.
    css = _served_js("styles.css")
    assert "  outline-offset: -3px;\n}" in css
    around = re.search(r"\n:is\(([^{]*)\):focus-visible \{ outline-offset: 2px; \}", css)[1]
    for words in ("#root-title", "#week-link", "#compare-played", "details:not(.group) > summary", ".brand", ".tile", ".finished button", ".pz-ghosts button", "#mode-chesscom", "#mode-lichess", "#op-weakest"):
        assert words in around
    assert "\n.set-check:has(input:focus-visible) { outline-offset: 2px; }" in css


def test_verdict_shows_one_mark_and_next_never_breaks():
    css = _served_js("styles.css")
    phone, laptop = _media(css, "(width < 960px)"), _media(css, "(min-width: 960px)")
    strip, key = (css.split(f"\n{selector} {{", 1)[1].split("}", 1)[0] for selector in (".outcome", "#pz-next"))
    assert "grid-auto-flow: column;" in strip, "a second button gets a place of its own"
    assert "min-width: max-content;" in key and "white-space: nowrap;" in key
    assert ".pz-verdict:not(.bad) .cross, .pz-verdict.bad .check { display: none; }" in css
    # The hint for the key is for the exercises on a laptop. Storm has two buttons of its own under the board.
    assert "#pz-next small:empty, #pz-next kbd { display: none; }" in css
    assert '[data-view="storm"] :is(#pz-ask, #pz-next) { display: none; }' in css
    assert 'body:not([data-view="storm"]) #pz-next kbd {' in laptop
    # "First try" stands once: in the verdict on the phone, next to the count on the laptop.
    assert ".task-header:not(.last-card) #pz-first-try, .last-card #pz-prev { display: none; }" in phone
    assert 'body:not([data-view="storm"]) .pz-verdict.ok p, #pz-next .icon { display: none; }' in laptop


def test_header_after_the_answer_has_the_positions_and_the_way_to_more_cards():
    css = _served_js("styles.css")
    phone, index = _media(css, "(width < 960px)"), _served_js("index.html")
    assert "#pz-position:has(~ :is(#pz-scenes, #pz-review-nav):not([hidden])) { display: none; }" in css
    line = index.split('<div class="sub-line">', 1)[1]
    assert line.index('id="pz-position"') < line.index('id="pz-scenes"') < line.index('id="pz-review-nav"') < line.index('id="pz-storm-info"')
    for key in ("pz-scenes", "pz-review-nav"):
        assert 'role="group" aria-label="Compare positions"' in _tag(index, key)
    # The way back from another line is the last button beside its counter.
    counter = line.split('id="pz-review-nav"', 1)[1].split("</div>", 1)[0]
    assert re.findall(r'<button type="button" id="([\w-]+)"', counter) == ["pz-review-prev", "pz-review-next", "pz-review-close"]
    assert 'aria-label="Back to the answer" title="Back to the answer" hidden' in _tag(index, "pz-review-close")
    # Three long names do not fit into one line of a phone: they break between words, and the row keeps its height.
    names = css.split("\n#pz-scenes button {", 1)[1].split("}", 1)[0]
    assert "\n#pz-scenes { display: flex; flex: 1; }" in css and "nowrap" not in names
    assert "#pz-scenes:has(:nth-child(5)) button { padding-inline: 4px; }" in css
    for rule in ("flex: auto;", "min-width: min-content;", "overflow-wrap: normal;", "line-height: 1;"):
        assert rule in names
    for rule in (".task-side { display: contents; }", ":is(.difficulty, #pz-source-badge) { display: none; }", ".day-line { grid-area: 2 / 2;", "#pz-more { grid-area: 1 / 3 / 3;"):
        assert f".last-card {rule}" in phone


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_result_of_every_exercise():
    subprocess.run(["node", Path(__file__).parent / "js/results.mjs"], check=True, timeout=30)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_books_from_its_row_on_today_to_the_last_chapter():
    subprocess.run(["node", Path(__file__).parent / "js/books.mjs"], check=True, timeout=30)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_a_move_of_the_line_shows_at_once_and_its_request_keeps_the_record():
    subprocess.run(["node", Path(__file__).parent / "js/ahead.mjs"], check=True, timeout=30)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_books_from_a_photo():
    subprocess.run(["node", Path(__file__).parent / "js/photos.mjs"], check=True, timeout=30)


def test_photo_boards_scroll_between_the_message_and_the_buttons():
    assert "height: min(100%, 720px);" in _declared("#book-photo .firstrun-card:has(#photo-add:not([hidden]))")
    assert not _declared("#book-photo .firstrun-card:has(#photo-list:not([hidden]))")
    assert "overflow-y: auto;" in _declared("#photo-list")
    assert "repeat(2, minmax(0, 1fr))" in _declared("#photo-boards")
    assert "grid-column: 1 / -1;" in _declared(".photo-item.picked")
    assert "width: 100%;" in _declared("#book-photo .op-thumb.cg-wrap")
    assert "position: absolute;" in _declared(".photo-grid")
    assert "repeat(8," in _declared(".photo-grid")
    assert "position: absolute;" in _declared(".photo-pieces") and "repeat(6," in _declared(".photo-pieces")
    assert "box-shadow: inset 0 0 0 2px var(--ink);" in _declared(".photo-pieces")
    assert "bottom: 0;" in _declared(".photo-pieces.bottom") and "top: 0;" in _declared(".photo-pieces.top")
    assert "var(--tap)" in _declared(".photo-pieces button")
    assert "var(--surface)" in _declared(".photo-mark::before") and "var(--error)" in _declared(".photo-mark::before")


def test_a_highlighted_photo_square_keeps_the_piece_colour():
    highlight = _declared('.photo-grid button:is(:focus-visible, [aria-expanded="true"])')
    assert "background" not in highlight
    assert "var(--ink)" in highlight and "var(--surface)" in highlight


def test_the_question_mark_on_a_photo_is_round():
    mark = _declared(".photo-mark span")
    assert _of(mark, "width") == _of(mark, "height") and "border-radius: 50%;" in mark


def test_a_picked_photo_board_leaves_room_for_both_buttons_on_a_short_phone():
    board = _declared(".photo-item.picked .photo-board")
    assert "justify-self: center;" in board
    width = _of(board, "width")
    gap = _px(_of(_declared(".photo-item.picked"), "gap"))
    turn = _px(_of(_declared("#book-photo .photo-turn"), "min-height"), tap=_px(_of(_declared(":root"), "--tap")))
    for height, available in [(560, 335), (696, 353), (1024, 416), (800, 416)]:
        size = _px(width.replace("100%", str(available)), height)
        if height == 560:
            assert 288 <= size and size + gap + turn <= 368
        else:
            assert size == available


def test_the_photo_reader_examples_in_the_readme():
    import json

    readme = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
    section = readme.split("<summary>Problems from a photo</summary>")[1].split("</details>")[0]
    assert all(len(line) <= 128 for line in section.splitlines())
    example = section.split("```json\n")[1].split("```")[0]
    read, failed, done = map(json.loads, example.splitlines())
    assert read["state"] == "read" and set(read["boards"][0]) == {"number", "fen", "unsure", "known"}
    assert failed["state"] == "failed" and failed["reason"]
    assert done["added"] == [read["boards"][0]["number"]] and done["unclear"][0]["reason"]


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


def test_an_inaccuracy_a_mistake_and_a_blunder_differ_in_shape_and_not_only_in_colour():
    css = _served_js("styles.css")
    assert ":is(.graph-legend, .time-legend, .mistakes, .movelist, .time-bar) .dot {" in css
    circle, diamond, square = (re.search(rf"\n\.dot\.{name} {{ (.*?) }}", css)[1] for name in ("inaccuracy", "mistake", "blunder"))
    assert "border-radius: 50%;" in circle and "background" not in circle
    assert "rotate(45deg)" in diamond and "background: var(--error);" in diamond
    assert square == "background: var(--error);"
    marks = _served_main_js().split("const GRAPH_MARKS = {", 1)[1].split("};", 1)[0]
    assert re.findall(r"(\w+): `<(\w+)", marks) == [("inaccuracy", "circle"), ("mistake", "path"), ("blunder", "rect")]
    legend = _served_js("index.html").split('class="graph-legend"', 1)[1].split("</div>", 1)[0]
    assert re.findall(r'class="dot (\w+)"></span>(\w+)<', legend) == [
        ("inaccuracy", "Inaccuracy"), ("mistake", "Mistake"), ("blunder", "Blunder")]


def test_rushed_mistakes_show_the_badge_and_the_matching_move_label():
    js = _served_js()
    assert "applyTimeline(tl);\n  renderMistakeList(session.time_view?.moves);" in _body(js, "async function loadAll(")
    render = _body(js, "function renderMistakeList(")
    assert "[move.ply, move.label]" in render
    rushed = render.split("if (m.rushed)", 1)[1].split("li.addEventListener", 1)[0]
    assert ">RUSHED</b>" in rushed and "labels.get(m.ply)" in rushed


def test_the_verdict_the_rows_and_the_line_facts_live_in_notes_js():
    main_js, notes_js = _served_main_js(), _served_js("notes.js")
    for name in ("renderVerdict", "renderCompare", "renderTriedFacts", "updateStatus", "renderMoveBadge", "renderExplanations"):
        assert f"export function {name}(" in notes_js, name
        assert f"function {name}(" not in main_js, f"{name} is still defined in main.js"
    assert 'from "/notes.js"' in main_js
    for element in ("verdict", "tried-facts", "explanations"):
        assert f'$("{element}")' not in main_js, f"#{element} is written only by notes.js"
    assert "renderExplanations(mistakes[i])" in _body(main_js, "async function selectMistake(")


def test_the_line_facts_show_the_best_and_played_line_explanations():
    body = _body(_served_js("notes.js"), "export function renderExplanations(")
    assert '"Better line", explain.best' in body and '"Played line", explain.played' in body
    # applySession keeps each mistake's explanation and its two sentences from /api/session (index-aligned).
    session = _body(_served_main_js(), "function applySession(")
    assert "session.explain" in session and "session.compare" in session


def test_the_note_box_stands_above_the_line_facts_and_talks_only_to_the_note_routes():
    index = TestClient(app_module.create_app()).get("/").text
    reading = index.split('class="side-col reading"', 1)[1].split("</aside>", 1)[0]
    lines = reading.split('id="review-lines"', 1)[1].split("</details>", 1)[0]
    assert lines.index('id="tried-facts"') < lines.index('id="explanations"') < lines.index('id="note-facts"')
    note = reading.split('id="note"', 1)[1].split("</section>", 1)[0]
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
    assert "recordTriedLine(" in body and "renderTriedFacts(res.facts && { ...res.facts, move: res.move }, line)" in body
    assert "factsHtml(facts, line" in _body(notes_js, "export function renderTriedFacts(")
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


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_insights_shows_what_costs_most_and_opens_each_cause():
    subprocess.run(["node", Path(__file__).parent / "js/insights.mjs"], check=True, timeout=30)


def test_insights_filters_by_time_class_and_keeps_the_servers_sentences():
    # P2: a time-class filter for the whole page. What the page draws comes first; the sentences of the
    # importance table, with their factor picker, stand under "More ways to look at it".
    from server.insights.filters import TIME_CLASSES

    index = TestClient(app_module.create_app()).get("/").text
    head = index[index.index('id="insights-class"') : index.index("</select>", index.index('id="insights-class"'))]
    assert [value for value in TIME_CLASSES if f'value="{value}"' in head] == list(TIME_CLASSES)
    parts = ("scope", "filters", "record", "causes", "phases", "weeks", "times", "progress", "costs", "factor", "cause", "status")
    order = [index.index(f'id="insights-{part}"') for part in parts]
    assert order == sorted(order)
    assert '<summary id="insights-costs-title">More ways to look at it</summary>' in index
    assert "open" not in _tag(index, "insights-costs") and 'id="insights-leaks"' not in index
    insights_js = _served_js("insights.js")
    assert "/api/insights/openings?" in insights_js
    assert "time_class=${encodeURIComponent(timeClass)}" in _body(insights_js, "function query(")
    load = _body(insights_js, "async function loadPart(")
    assert "query(insightsDays, insightsClass)" in load and "`/api/insights${path}?${q}`" in load
    # A slower, older response never paints over a newer one.
    assert "if (seq !== loads[part]) return;" in load
    assert 'classPicker("insights-class", CLASS_KEY, insightsClass' in _body(insights_js, "export function initInsights(")
    assert "lsSet(key, e.target.value)" in _body(insights_js, "function classPicker(")
    # Every ranked line is the server's formatter text; the factor names come from the server too.
    assert "renderMarkdown(t)" in _body(insights_js, "function rankedHtml(")
    assert "rankedHtml(factor.lines, [factor.unranked, factor.note])" in _body(insights_js, "function renderFactor(")
    assert "new Option(f.title, f.factor" in _body(insights_js, "function renderFactors(")
    for formatting in ("95% CI", "win%/game", "toFixed(", "Math.round("):
        assert formatting not in insights_js, formatting


def test_insights_has_a_name_for_every_cause_phase_and_clock_band_of_the_server():
    from server.insights import dataset, tagger

    insights_js = _served_js("insights.js")
    causes = insights_js.split("const causeTypes = {", 1)[1].split("\n};", 1)[0]
    assert set(re.findall(r"^  (\w+): \{ name: ", causes, re.M)) == {"small_slips", *tagger.PRIMARY_TAGS}
    for names, keys in (("phaseNames", dataset.PHASES), ("timeNames", dataset.TIME_BUCKETS)):
        line = insights_js.split(f"const {names} = {{", 1)[1].split("};", 1)[0]
        assert tuple(re.findall(r'"?([\w<+-]+)"?: "', line)) == keys


def test_a_cause_has_room_for_the_finger_and_shows_when_its_exercise_is_off():
    css = _served_js("styles.css")
    # 22px of text and 44px to press: the room around the name may not push the lines apart.
    name = css.split("\n.cause h3 button {", 1)[1].split("}", 1)[0]
    assert "margin: -11px;" in name and "padding: 11px;" in name
    assert ".cause-first > :is(.primary:enabled, .primary:enabled:active) { background: var(--butter); color: var(--ink); }" in css
    # The drawn bar is the share of everything on the phone, and as long as the biggest share allows on a laptop.
    phone, laptop = _media(css, "(width < 960px)"), _media(css, "(min-width: 960px)")
    assert ".cause .bar > span { width: calc(var(--share) * 1%); }" in phone
    assert "width: calc((100% - 58px) * var(--share) / var(--most));" in laptop
    assert "\n.report-bars .bar > span { width: calc(var(--share) * 1%); }\n" in css


def test_an_exercise_of_a_cause_shows_once_in_every_window():
    css = _served_js("styles.css")
    laptop = _media(css, "(min-width: 960px)")
    # Under its cause on the phone, in the column beside the causes on a laptop: a screen reader never meets both.
    assert "\n.brand, .desktop { display: none; }\n" in css
    assert "  .mobile { display: none; }\n" in laptop and "\n  .cause-practise > .desktop { display: grid; }\n" in laptop
    # Without an exercise there is no column, and the causes have the whole width.
    assert "\n  #insights-causes:has(.cause-exercises) { display: grid; grid-template: auto 1fr / minmax(0, 1fr) 376px;" in laptop
    # The picture beside the button can be pressed as well.
    assert "\n  .cause-exercises li { position: relative;" in laptop
    assert '\n  .cause-exercises button::after { content: ""; position: absolute; inset: 0; }\n' in laptop
    # A pine ring inside a pine button would not show.
    assert ".insights .primary:focus-visible" in re.search(r"\n#insights-record :focus-visible(.*) \{ outline-offset: 3px; \}", css)[1]


def test_the_line_of_the_weeks_has_a_dot_and_a_stem_only_where_there_is_a_number():
    css = _served_js("styles.css")
    assert "\n.report-line li[style]::before {" in css and "\n.report-line li[style]::after {" in css
    assert "\n.report-line li.latest::after { background: var(--butter); }\n" in css
    # The picture is stretched to the width of the page, its line is not. A week without a number has its dash in the middle.
    assert "\n.report-line path { vector-effect: non-scaling-stroke; }\n" in css
    assert "inset: calc((var(--y, 42.5) - 26) * .0625rem) 0 auto;" in _declared(".report-line strong")


def test_the_weekly_table_scrolls_inside_insights():
    html, css = _served_js("index.html"), _served_js("styles.css")
    main, insights = _served_main_js(), _served_js("insights.js")
    assert _tag(html, "insights-progress").startswith("<details") and "open" not in _tag(html, "insights-progress")
    assert '<summary id="insights-progress-title">Last session</summary>' in html
    assert 'aria-live="polite"' in _tag(html, "insights-progress-body")
    assert "if (subPage(route) === pages.insights) loadInsights()" in _body(main, "async function loadHistory(")
    assert _body(insights, "function initInsights(").count('navigate("games", { source: "insights" })') == 2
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


def test_four_tabs_lead_to_four_places():
    import re

    index, main = _served_js("index.html"), _served_main_js()
    tabs = index.split('class="tabs"', 1)[1].split("</div>", 1)[0]
    assert re.findall(r'data-root="(\w+)"', tabs) == ["home", "games", "openings", "settings"]
    assert re.findall(r'<button id="([\w-]+)"', tabs) == ["tab-today", "tab-games", "mode-openings", "tab-settings"]
    assert re.findall(r"</svg>(.*?)</button>", tabs, re.S) == ["Today", "Games", "Openings", "Settings"]
    # The tab that is open has a filled icon, and the other three have lines.
    icons = re.findall(r'class="icon (\w+)"', tabs)
    assert len(icons) == 4
    for icon in icons:
        assert re.search(rf"^\.tabs [^{{]*\[aria-current\][^{{]*\.{icon} ", _served_js("styles.css"), re.M), icon
    roots = main.split("const roots = {", 1)[1].split("};", 1)[0]
    views = dict(re.findall(r'(\w+): "([\w-]+)"', roots))
    assert views == {"home": "today-view", "games": "history-col", "openings": "openings-view", "settings": "settings-view"}
    for view in (*views.values(), "week-view", "insights", "add-games"):
        assert index.count(f'id="{view}"') == 1, view


def test_the_train_page_is_gone():
    for name in ("index.html", "styles.css", *_first_party_modules()):
        text = _served_js(name)
        assert "train-view" not in text and "tab-train" not in text, name


def _settings_view() -> str:
    return _served_js("index.html").split('id="settings-view"', 1)[1].split('id="task-header"', 1)[0]


def _settings_groups() -> dict[str, str]:
    import re

    return dict(re.findall(r'data-group="(\w+)".*?<strong>(.*?)</strong>', _settings_view(), re.S))


def test_every_setting_has_one_control_in_its_group():
    # Six groups instead of the one long form: none of the controls that the form had may get lost on the way.
    import re

    from server.core import settings

    view = _settings_view()
    assert _settings_groups() == {
        "accounts": "Accounts", "coaching": "Coaching", "exercises": "Exercises", "phone": "Phone", "engine": "Engine and AI", "about": "About",
    }
    panels = dict(re.findall(r'<section class="set-panel" data-panel="(\w+)"(.*?)</section>', view, re.S))
    assert {name: re.findall(r'data-setting="(\w+)"', panel) for name, panel in panels.items()} == {
        "accounts": ["chesscom_username", "chesscom_sync", "chesscom_sync_max", "username", "lichess_token", "aliases"],
        "coaching": ["player_elo", "coach_ai_auto", "personalize_history", "coach_ai_persist", "profile_recent", "profile_lifetime"],
        "exercises": ["puzzle_animations", "puzzle_auto_advance", "puzzle_mistake_interleave"],
        "phone": ["web_host"],
        "engine": ["stockfish_path", "local_llm_base_url", "local_llm_model", "local_llm_api_key", "local_llm_api_key_header",
                   "anthropic_api_key", "anthropic_model"],
        "about": [],
    }
    assert sorted(re.findall(r'data-setting="(\w+)"', view)) == sorted(settings.KEYS)
    assert all(f'aria-labelledby="settings-{name}"' in panel for name, panel in panels.items())
    form = """username chesscom chesscom-sync chesscom-sync-max aliases token coach-ai-auto personalize coach-ai-persist skill-auto elo-label
        elo profile-mode profile-hint recent lifetime puzzle-animations puzzle-auto-advance puzzle-interleave lan-access lan-hint lan-connect
        stockfish sf-status ollama-detect ollama-status local-llm-url ollama-pick-row ollama-model-select local-llm-model local-llm-key
        llm-key-header-row local-llm-key-header anthropic-key anthropic-model ai-backend version check-update update-status update-detail
        data-dir"""
    assert [name for name in form.split() if view.count(f'id="set-{name}"') != 1] == []


def test_each_setting_says_beside_it_why_it_could_not_be_saved_and_where_it_can_be():
    import re

    from server.core import settings

    rows = _settings_view().split('class="setting"')[1:]
    keys = [re.findall(r'data-setting="(\w+)"', row) for row in rows]
    assert all(len(found) <= 1 for found in keys)
    for row, found in zip(rows, keys):
        if found:
            assert row.count('<p class="set-reason" role="status"></p>') == 1, found
        assert ('<p class="set-elsewhere" hidden>Change this on your computer.</p>' in row) == (found[0] in settings.LOCAL_ONLY_KEYS if found else False), row
    # A text has its own form, so that Enter saves this one value, and a Save button that starts switched off.
    fields = [row for row in rows if re.search(r'<input [^>]*data-setting="\w+"[^>]* type="(?:text|password|number)"', row)]
    assert len(fields) == 12
    assert all(row.count('<button class="primary" disabled>Save</button>') == 1 for row in fields)
    # Wrong numbers are stopped by the browser: the server would drop them without a word.
    view = _settings_view()
    assert 'type="number" min="1" max="50" step="1" required' in _tag(view, "set-chesscom-sync-max")
    assert 'type="number" min="0" step="1" required' in _tag(view, "set-recent")
    assert r'pattern="\s*([Aa][Ll][Ll]|[0-9]+)\s*"' in _tag(view, "set-lifetime")


def test_the_word_after_a_save_is_heard_and_not_seen():
    form = _settings_view().split('<div id="settings-form" hidden>', 1)[1]
    assert form.split("<section", 1)[0].strip() == '<p id="set-saved" role="status"></p>', "in the form, and in none of its groups"
    # A screen reader passes over what is not displayed.
    look = _declared("#set-saved")
    assert "position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap;" in look
    assert not re.search(r"display|visibility", look)


def test_every_control_in_settings_has_a_name():
    import re

    view = _settings_view()
    for control in re.findall(r"<(?:input|select)\b[^>]*>", view):
        name = re.search(r'id="([\w-]+)"', control)[1]
        switch = 'type="checkbox" role="switch"' in control
        assert switch or f'<label for="{name}">' in view or 'aria-labelledby="how-strict"' in control, name
    assert view.count('type="checkbox"') == view.count('<label class="set-check">') == 9


def test_a_switch_is_as_large_as_a_finger():
    # The box of the browser is 20 pixels wide.
    rules = {selector: text for around, selector, text in _rules(_served_js("styles.css")) if not around}
    assert "min-height: 66px" in rules[".set-check"]
    assert "width: 52px" in rules[".set-check input"] and "height: var(--tap)" in rules[".set-check input"]


def test_a_message_under_a_switch_keeps_off_the_line_of_the_next_setting():
    assert "box-shadow: inset 0 1px var(--rule);" in _declared(".setting:has(.set-check) + .setting:has(.set-check)")
    assert "margin-bottom: 12px;" in _declared(".set-check ~ .set-reason:not(:empty)")
    assert "margin: 0;" in _declared(":is(.set-hint, .set-reason):empty"), "without a message nothing moves"
    switches = [row for row in _settings_view().split('class="setting"') if '<label class="set-check">' in row]
    assert len(switches) == 9 and all(row.index("</label>") < row.index('class="set-reason"') for row in switches)


def test_a_field_leaves_room_for_a_save_button_only_where_it_has_one():
    fields = re.findall(r'<(form|div)(?: id="[\w-]+")? class="setting"[^>]*>\s*<label for="([\w-]+)">[^<]*</label>\s*<input', _settings_view())
    assert [name for around, name in fields if around == "div"] == ["set-data-dir"]
    assert "grid-column: 1 / -1;" in _declared(".setting > *", PHONE)
    assert "grid-column: 2;" in _declared("#settings-form .setting > .primary", PHONE)
    assert "grid-column: 1;" in _declared("form.setting > input", PHONE) and not _declared(".setting > input", PHONE)


def test_the_switch_for_the_network_names_its_risks():
    note = " ".join(_settings_view().split('id="set-lan-hint"', 1)[1].split("</p>", 1)[0].split())
    for risk in ("The connection is not encrypted", "only enable this on a network you trust",
                 "If this computer has a public IP", "reached from the entire internet"):
        assert risk in note


def test_the_phone_strip_explains_the_second_switch_on_both_layouts():
    strip = _settings_view().split('data-panel="phone"', 1)[1].split('id="phone-access"', 1)[0]
    assert strip.index('id="set-lan-access"') < strip.index('id="set-remember"')
    assert "data-setting" not in _tag(strip, "set-remember")
    assert "hidden" not in _tag(strip, "set-remember-count")
    assert "Remember phones on this network" in strip
    assert ("<small>After one scan, a phone opens the board with the address alone, in any browser, but only on this network. "
            "Someone on this network who imitates the phone's address gets in too.</small>") in " ".join(strip.split())
    assert "color: var(--mint)" in _declared(".set-strip .set-check small", PHONE)


def test_the_code_and_help_explain_when_a_phone_can_use_the_address():
    main = _served_main_js()
    assert "Typing just the address works only on a phone that is remembered." in main
    assert "Typing just the address won't work." not in main
    assert ("<li><b>A remembered phone has to scan again.</b> See whether Remember phones on this network is still on: "
            "it goes off while a VPN is on and after a change of the router. If it is on, the phone's Wi-Fi address may have changed "
            "(on an iPhone: Private Wi-Fi Address): scan once more.</li>") in main


def test_the_readme_and_both_faqs_explain_the_address():
    from server import config

    root = Path(config.PROJECT_ROOT)
    docs = " ".join((root / "docs/index.html").read_text(encoding="utf-8").split())
    assert docs.count("The address alone works only if you let the app remember the phone.") == 2
    section = (root / "README.md").read_text(encoding="utf-8").split("## Phone or tablet", 1)[1].split("## Updating", 1)[0]
    assert all(len(line) <= 128 for line in section.splitlines())
    readme = " ".join(section.split())
    for words in ("To save further scans, turn on **Remember phones on this network** there.",
                  "the address alone, in any browser, but only on this network", "imitates", "Wi-Fi repeaters",
                  "one address", "forget", "A browser that is already paired stays paired until you use **New key**."):
        assert words in readme
    assert " ".join(section.strip().split("\n\n")[-1].split()) == (
        "On macOS 27 the switch needs a Python that macOS lets see the devices of the network. "
        "Python from Homebrew works, the one that uv downloads does not."
    )
    assert "The address alone does not work." not in docs + readme


def test_a_stored_key_is_never_put_into_the_page():
    # The page keeps only whether there is one. tests/js/places.mjs looks for a stored key everywhere on the page.
    main = _served_main_js()
    assert 'type === "password" ? !!settings[key] || secrets_hidden.includes(key) : settings[key]' in _body(main, "function takeSettings(")
    secrets = [_tag(_settings_view(), key) for key in ("set-token", "set-local-llm-key", "set-anthropic-key")]
    assert all('type="password"' in tag and 'autocomplete="off"' in tag for tag in secrets)
    assert "lsSet" not in main[main.index("// --- settings panel ---") : main.index("function openSource(")]


def test_a_help_text_names_only_places_that_exist():
    # The help of the Phone group, what the AI chat knows about the app, the page a phone gets before it is paired, what the
    # Chess.com import says without a name, the README and the web page.
    import re

    from server import claude_bridge, config
    from server.core import chesscom
    from server.web import pairing

    def source(module) -> str:
        return Path(module.__file__).read_text(encoding="utf-8")

    texts = {
        "PHONE_HELP_HTML": _served_main_js().split("const PHONE_HELP_HTML =", 1)[1].split(";\n", 1)[0],
        "_APP_HELP": claude_bridge._APP_HELP,
        "phone facts": source(claude_bridge).split("def _phone_access_facts(", 1)[1].split("\ndef ", 1)[0],
        "pairing.py": source(pairing),
    }
    for place, text in texts.items():
        assert not re.search(r"\bTrain\b|📱|⚙", text), place
        assert "Settings → Phone" in text, place
    texts["chesscom.py"] = source(chesscom)
    for name in ("README.md", "docs/index.html"):
        texts[name] = (Path(config.PROJECT_ROOT) / name).read_text(encoding="utf-8")
    names = tuple(_settings_groups().values())
    for place, text in texts.items():
        paths = re.findall(r"(?<!System )Settings → (.{20})", re.sub(r'\s+|"\s+f?"', " ", text))
        assert paths, place
        assert [path for path in paths if not path.startswith(names)] == [], place


def test_the_web_page_and_the_readme_tell_each_step_with_an_own_model_as_the_app_does():
    # Address and model are saved one by one: with a model alone Coach stays on Claude. An empty key field alone removes nothing.
    from server import config

    main = _served_main_js()
    page, readme = (
        " ".join(re.sub(r"<[^>]+>|\*\*", "", (Path(config.PROJECT_ROOT) / name).read_text(encoding="utf-8")).split())
        for name in ("docs/index.html", "README.md")
    )
    for text in (main, page, readme):
        assert "pick one, then save the address and the model." in text
    assert '"Saved (Backspace removes it)"' in main and 'button.textContent = "Remove";' in main
    assert "To go back to your subscription, empty the address and save it. Remove the API key as well: press Backspace in its " \
           "empty field, then Remove." in page


def test_the_pairing_code_is_read_only_in_the_phone_group():
    # Opening the page or Settings never asks for the key. The group does, and leaving it takes the code off the page.
    main, index = _served_main_js(), _served_js("index.html")
    assert main.count('fetch("/api/phone-access")') == 1
    assert 'fetch("/api/phone-access")' in _body(main, "async function openPhoneAccess(")
    assert 'if (group === "phone") openPhoneAccess();' in _body(main, "function showSettingsGroup(")
    assert '$("phone-access").replaceChildren();' in _body(main, "function closePhoneAccess(")
    assert "closePhoneAccess();" in _body(main, "function leaveSettings(")
    assert '<div id="phone-access" tabindex="-1"></div>' in index


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_places_of_the_app_and_the_way_between_them():
    subprocess.run(["node", Path(__file__).parent / "js/places.mjs"], check=True, timeout=30)


def test_a_list_of_choices_has_the_arrow_of_the_page():
    # The arrow is a picture behind the text: "background:" in a later rule would take it away.
    look = _declared("select")
    assert "appearance: none;" in look and "background-image: linear-gradient(45deg, var(--stroke)), linear-gradient(-45deg, var(--stroke));" in look
    for around, selector, text in _rules(_served_js("styles.css")):
        assert "select" not in re.findall(r"[\w-]+", selector) or not re.search(r"\bbackground:", text), f"{around} {selector}"


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_games_and_add_games_on_the_phone_and_on_the_laptop():
    subprocess.run(["node", Path(__file__).parent / "js/games.mjs"], check=True, timeout=30)


def test_review_game_beside_the_list_is_in_sight_on_a_laptop():
    side = _px(_of(_declared('[data-view="games"][data-source=""]', LAPTOP), "--side"))
    head, words = _declared("#game-preview header", LAPTOP), _declared("#preview-mistake", LAPTOP)
    # The last game ends 239px below the top of the window. The preview begins there.
    assert 239 + _px(_of(head, "min-height")) + side + _px(_of(words, "min-height")) + 52 <= 800
    # Two lines of words below the board do not move the button.
    assert 2 * _px(_of(words, "padding-block")) + 2 * 22 + 4 <= _px(_of(words, "min-height"))


def test_the_header_switch_has_three_activities_and_shows_without_puzzles():
    index = TestClient(app_module.create_app()).get("/").text
    nav = index.split('<nav aria-label="Main">', 1)[1].split("</nav>", 1)[0]
    for key in ("tab-today", "tab-games", "mode-openings", "tab-settings"):
        assert "hidden" not in _tag(nav, key)
    assert 'aria-current="page"' in _tag(nav, "tab-today") and nav.count("aria-current=") == 1
    for key in ("root-back", "pz-mode-storm", "task-back", "today-train", "today-review", "today-return", "today-import"):
        assert index.count(f'id="{key}"') == 1
    assert "disabled" in _tag(index, "pz-mode-storm")
    assert "pz-mode-solve" not in index and index.count('id="board"') == 1
    workspace = index.split('id="workspace"', 1)[1].split("</main>", 1)[0]
    slots = ["board", "pz-prompt", "pz-result", "pz-source", "pz-statcard"]
    positions = [workspace.index(f'id="{key}"') for key in slots]
    assert positions == sorted(positions)
    main_js, training_js = _served_main_js(), _served_js("training.js")
    activity = _body(main_js, "export async function setActivity(")
    show = _body(main_js, "function showRoute(")
    assert 'tab.dataset.root === selected' in show and 'tab.setAttribute("aria-current", "page")' in show
    assert 'tab.removeAttribute("aria-current")' in show and 'kind === "review" ? "games" : "home"' in show
    assert '$(id).hidden = id !== view' in show and '$("workspace").hidden = !task' in show
    assert 'setOpeningsMode(name === "openings", opts.report)' in activity and 'setPuzzleMode(name === "puzzles", opts)' in activity
    init = _body(main_js, "function initNavigation(")
    assert 'tab.addEventListener("click", () => navigate(tab.dataset.root))' in init
    assert '$("task-back").addEventListener("click", goBack)' in init and '$("root-back").addEventListener("click", goBack)' in init
    assert 'navigate("storm")' in init and 'navigate(choice.kind, choice)' in init and 'navigate("games", { source: "paste" })' in init
    assert 'navigate("review", liveReview)' in init and 'history.back()' in _body(main_js, "function goBack(")
    assert 'beginProvisional(pgn, side)' in _body(main_js, "async function openGame(")
    assert 'navigate("review"' in _body(main_js, "function beginProvisional(")
    route = _body(main_js, "export function navigate(")
    assert 'kind === "openings" ? "openings"' in route and '? "puzzles" : "analyze"' in route
    assert "setActivity(activity," in route and "resume: opts.resume || opts.pop" in route
    config = _body(main_js, "async function configureTraining(")
    assert '/api/puzzle/config' in config and 'trainingEnabled = !!cfg?.enabled' in config
    assert '$("today-train").hidden = $("pz-mode-storm").hidden = !trainingEnabled' in _body(main_js, "function renderTrain(")
    boot = _body(main_js, "async function boot(")
    assert "resume: true" in boot and "lsGet(" not in boot
    assert boot.index("if (validRoute(entry))") < boot.index("maybeAutoload()")
    assert '/api/puzzle/next' not in main_js
    mode = _body(training_js, "export async function setPuzzleMode(")
    assert mode.index('opts.kind === "storm"') < mode.index("setStormMode(true)") < mode.index("setPuzzleSource(")
    assert "loadNextPuzzle" not in _body(training_js, "function setStormMode(")
    source = _body(training_js, "function setPuzzleSource(")
    assert source.index("resumeCurrentPuzzle(") < source.index("|| !puzzleMode) return false;") < source.index("loadNextPuzzle()")
    for leftover in ('$("mode-analyze")', '$("mode-puzzles")', "pzLastMode", "wasInPuzzleMode"):
        assert leftover not in training_js, leftover
    css = _served_js("styles.css")
    assert "[hidden] { display: none !important; }" in css


def test_the_menu_leaves_the_board_to_a_phone_and_stays_above_it_on_a_laptop():
    css = _served_js("styles.css")
    away = 'body:has(#workspace:not([hidden])) nav[aria-label="Main"] { display: none; }'
    assert css.count(away) == 1 and away in _media(css, "(width < 960px)")
    menu = _body(css, 'nav[aria-label="Main"] {')
    assert "position: fixed" in menu and "inset: auto 0 0" in menu and "env(safe-area-inset-bottom)" in menu
    laptop = _media(css, "(min-width: 960px)").split('nav[aria-label="Main"] {', 1)[1].split("}", 1)[0]
    assert "position: relative" in laptop and "min-height: var(--mast)" in laptop
    assert "184px" not in css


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
    assert "if (openingsMode || hiddenAnswerNode >= 0) return [];" in _body(main_js, "function boardShapes(")


def test_practise_and_open_select_the_mistake_and_practice_turns_the_arrows_off():
    main_js = _served_main_js()
    opener = _body(main_js, "export async function openGameAt(")
    assert "{ practice = false } = {}" in opener and "pendingPractice = practice" in opener
    ready = _body(main_js, "async function onAnalysisReady(")
    assert "mistakes.findIndex((m) => m.node_index === node)" in ready and "selectMistake(at)" in ready
    assert "practicing = pendingPractice" in ready
    assert '$("best-toggle").checked = false' in ready and '$("threat-toggle").checked = false' in ready
    assert "!practicing && " in _body(main_js, "function boardShapes(")
    assert "practicing = false" in _body(main_js, "function beginProvisional(")


def test_a_practice_landing_hides_the_answer_until_a_move_or_show_answer():
    # The practice landing showed "Better was d4…", the better and played lines and the line chips
    # before any move. They stay hidden until a move from that position or "Show answer".
    client = TestClient(app_module.create_app())
    index = client.get("/").text
    assert "hidden" in _tag(index, "show-answer") and ">Show answer</button>" in index
    assert "Find a better move." in index.split('id="practice"', 1)[1].split("</div>", 1)[0]
    main_js, notes_js = _served_main_js(), _served_js("notes.js")
    ready = _body(main_js, "async function onAnalysisReady(")
    start = ready.index("if (practicing) {")
    assert "hideAnswerAt(node)" in ready[start : ready.index("}", start)]
    sync = _body(notes_js, "function syncAnswer(")
    assert 'return ["practice", "show-answer"];' in _body(main_js, "function reviewPlace(").splitlines()[1]
    assert '$("show-answer").addEventListener("click", revealAnswer)' in _body(notes_js, "export function initNotes(")
    # A move from that position, even the game's own move, goes through /api/evaluate: its verdict
    # shows first, then the rest. A failed evaluation reveals nothing.
    move = _body(main_js, "async function onUserMove(")
    assert "if (!exploring && cur !== hiddenAnswerNode && timeline[cur] && timeline[cur].move_uci === uci)" in move
    assert move.index("renderTriedFacts(res.facts") < move.index("if (line.node === hiddenAnswerNode) revealAnswer();")
    failed = move.index("} catch (err) {")
    assert "revealAnswer" not in move[failed : move.index("return;", failed)]
    for gate in (
        '$("review-more").hidden = hidden', '$("review-graph").hidden = hidden', '$("note").hidden = true',
        '$("review-lines").hidden = true', '$("note-facts").hidden = hidden', '$("win-chance").hidden = hidden',
    ):
        assert gate in sync
    more = index.split('id="review-more"', 1)[1].split("</aside>", 1)[0]
    for element in ("movelist", "time-usage", "mistakes", "coach-ai", "chat-messages", "scoreboard"):
        assert f'id="{element}"' in more
    assert "hiddenAnswerNode >= 0" in _body(notes_js, "function ownMoveNode(")
    assert "hiddenAnswerNode >= 0" in _body(main_js, "function renderGraph(")
    assert "hiddenAnswerNode >= 0" in _body(main_js, "function boardShapes(")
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
    # The period filter has no 90-day option, so the tab starts on all time with 30 days as the other choice.
    period = index.split('id="openings-period"', 1)[1].split("</select>", 1)[0]
    assert re.findall(r'<option value="(\d+)"( selected)?>', period) == [("0", " selected"), ("30", "")]
    insights_js = _served_js("insights.js")
    assert 'let openingsClass = "rapid";' in insights_js and "let openingsDays = 0;" in insights_js
    init = _body(insights_js, "export function initInsights(")
    assert 'classPicker("openings-class", OPENINGS_CLASS_KEY, openingsClass' in init
    load = _body(insights_js, "async function loadOpenings(")
    assert "query(openingsDays, openingsClass)" in load and "/api/insights/openings?${q}" in load
    assert "if (seq !== loads.openings) return;" in load
    render = _body(insights_js, "function renderOpenings(")
    assert "scopeHtml({ ...d, summary: d.scope })" in render and "rankedHtml(d.tags.lines, [d.tags.unranked])" in render
    assert "escapeHtml(node.text)" in _body(insights_js, "function nodeDetail(")
    assert "renderMarkdown(row.text)" in _body(insights_js, "function leakCard(")
    assert "renderMarkdown(row.text)" in _body(insights_js, "function openList(")
    # Every row opens through openGameAt; "Practise from here" adds the practice option.
    assert "openRow(row, { practice: true })" in _body(insights_js, "function leakCard(")
    assert "openRow(row)" in _body(insights_js, "function openList(") and "openRow(row)" in _body(insights_js, "function openButton(")
    for formatting in ("95% CI", "win%/game", "toFixed(", "Math.round("):
        assert formatting not in insights_js, formatting


def test_the_openings_page_reads_from_the_place_to_the_replies_to_the_lists():
    page = _served_js("index.html").split('id="openings-view"', 1)[1].split("</section>", 1)[0]
    order = [
        "openings-side", "openings-choice", "openings-results", "op-caption", "op-board", "op-back", "op-heading",
        "op-replies", "op-weakest", "op-practise", "op-detail", "openings-scope", "openings-status", "openings-body",
    ]
    assert sorted(order, key=lambda name: page.index(f'id="{name}"')) == order
    # The board is a picture with the words of the place, and a change of the place is read out.
    assert 'role="img" aria-labelledby="op-caption"' in _tag(page, "op-board")
    assert 'aria-live="polite"' in _tag(page, "op-caption")
    # On a phone these two are pictures only.
    assert [re.search(r'aria-label="([^"]+)"', _tag(page, name))[1] for name in ("op-start", "op-back")] == ["Back to start", "Back one move"]
    assert '<header id="root-header" class="pine">' in _served_js("index.html")
    assert "position: sticky" not in _body(_served_js("styles.css"), "#root-header {").split("}", 1)[0]


def _openings_rules(media: str) -> dict[str, str]:
    return {name: text for around, name, text in _rules(_served_js("styles.css")) if around == media}


def test_the_board_the_first_replies_and_practise_fill_the_first_screen_of_a_phone():
    css, phone = _openings_rules(""), _openings_rules("@media (width < 960px)")
    title, choice, steps = map(int, re.findall(r"minmax\((\d+)px, auto\)", css[".op-place"]))
    heights = [
        int(re.search(r"min-height: (\d+)px;", css[name])[1]) for name in (".op-next-head", "#op-replies button", ".op-go")
    ]
    nav = 60
    rest = title + choice + steps + sum(heights) + nav
    size = " ".join(phone['body[data-view="openings"]'].split())
    room = f"100svh - env(safe-area-inset-top) - env(safe-area-inset-bottom) - {rest}px"
    assert f"clamp( min(80vw, 393px), {room}, min(100vw, 540px) - 2 * var(--gutter) )" in size
    assert "padding-inline: calc((100% - var(--wrap)) / 2);" in css[".op-place"]
    # With more replies the last row stays above the menu, but never on top of the first replies.
    above = f"100svh - env(safe-area-inset-top) - {rest - nav}px - var(--board-size)"
    assert "position: sticky;" in css[".op-go"]
    assert f"bottom: min({nav}px + env(safe-area-inset-bottom), {above});" in css[".op-go"]
    # The lowest phone has room for the smallest board and the first replies.
    low = _openings_rules("@media (width < 960px) and (max-height: 625px)")
    rows = sum(map(int, re.findall(r"minmax\((\d+)px, auto\)", low[".op-place"])))
    head, reply = (int(re.search(r"min-height: (\d+)px;", low[name])[1]) for name in (".op-next-head", "#op-replies button"))
    assert rows + 80 * 375 // 100 + head + reply + nav <= 560


def test_the_list_of_the_openings_choices_has_room_for_a_finger():
    root = _served_js("styles.css").split(":root {", 1)[1].split("}", 1)[0]
    lines = {name: 16 * float(size) for name, size in re.findall(r"--(small|caption): .*?/([\d.]+)rem", root)}
    css, laptop = _openings_rules(""), _openings_rules("@media (min-width: 960px)")
    above, _, below = map(int, re.findall(r"-(\d+)px", css["#openings-choice::before"]))
    assert above + below + min(lines.values()) >= 44
    [line] = re.findall(r"/([\d.]+)rem", laptop[".op-choice"])
    [around, _] = map(int, re.findall(r"-(\d+)px", laptop["#openings-choice::before"]))
    assert 2 * around + 16 * float(line) >= 44


def test_the_laptop_shows_the_openings_board_beside_its_replies_on_the_pine_of_a_task():
    laptop = _openings_rules("@media (min-width: 960px)")
    sizes = laptop['body[data-view="openings"]']
    assert "--wrap: var(--measure);" in sizes and "--field: calc(var(--mast) + var(--upper));" in sizes
    main = laptop['[data-view="openings"] main']
    assert "/ var(--board-size) minmax(0, 1fr);" in main and "column-gap: var(--aisle);" in main
    [pine] = re.findall(r"background: linear-gradient\(.*?;", main)
    assert _media(_served_js("styles.css"), "(min-width: 960px)").count(pine) == 2, "the pine of a task"
    # The table with the board stands beside all that is about the place. The lists lie below both, or beside a board without a place.
    places = {
        ".op-table": "1 / 1 / 5 / 2", ".op-head": "1 / 2", '[data-view="openings"] #root-header': "1 / 2",
        '[data-view="openings"] #route-message': "2 / 2", "#op-next": "3 / 2", "#op-detail": "4 / 2",
        ".op-report": "5 / 1 / auto / -1", "#op-next[hidden] ~ .op-report": "3 / 2 / 5 / 3",
    }
    assert {name: re.search(r"grid-area: ([^;]+);", laptop[name])[1] for name in places} == places
    page = _served_js("index.html")
    assert "desktop" in _tag(page, "op-line") and '<div class="op-above desktop">' in page


def test_the_rings_and_the_bars_of_the_openings_page_stand_out():
    css, laptop = _openings_rules(""), _openings_rules("@media (min-width: 960px)")
    # The pine gives its butter ring to everything on it, also to the light list and buttons that lie there.
    assert css["#openings-filter .group :focus-visible"].strip() == "outline-color: var(--action);"
    assert laptop[".op-table .op-steps :focus-visible"].strip() == "outline-color: var(--action);"
    assert css["#op-practise:focus-visible"].strip() == "outline-color: var(--surface); outline-offset: -5px;"
    # The usual track of a bar has nearly the colour of the tile.
    assert "background: color-mix(in srgb, var(--action) 20%, var(--wash));" in css["#op-replies .bar"]


def test_the_openings_page_hides_what_has_nothing_to_say():
    css, laptop = _openings_rules(""), _openings_rules("@media (min-width: 960px)")
    empty = [css["#op-next:not(:has(.op-score)) .op-score-label"], css[".op-leaks:empty"], css[".op-leaks > :empty"], laptop["#op-line:empty"]]
    assert {rule.strip() for rule in empty} == {"display: none;"}
    assert css[".op-go:not(:has(> :not([hidden])))"].strip() == "visibility: hidden;"
    assert css["#op-weakest[hidden] + #op-practise"].strip() == "flex: 1;"
    # The arrow of the weakest line turns round when a press leads back.
    assert css['#op-weakest[aria-pressed="true"] .icon'].strip() == "transform: rotate(180deg);"


def test_a_leak_card_keeps_the_best_move_behind_show_best():
    # The card said "you played 5. Nf3 ×4; best 5. d4" right above "Practise from here". The server sends
    # the best move apart, and the card shows it only once "Show best" is tapped.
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


def test_leak_cards_and_costliest_rows_draw_small_view_only_boards():
    insights_js = _served_js("insights.js")
    assert 'import { Chessground } from "/vendor/chessground.min.js";' in insights_js
    thumbnail = _body(insights_js, "function thumbnail(")
    assert "viewOnly: true" in thumbnail and "coordinates: false" in thumbnail
    assert "lastMove: lastMove ? [lastMove.slice(0, 2), lastMove.slice(2, 4)] : undefined" in thumbnail
    assert "thumbnail(row.fen, row.side)" in _body(insights_js, "function leakCard(")
    assert "if (boards) li.appendChild(thumbnail(row.fen, row.side));" in _body(insights_js, "function openList(")
    css = _served_js("styles.css")
    assert ".op-thumb.cg-wrap {" in css


def test_a_history_entry_keeps_the_report_and_its_place():
    index = TestClient(app_module.create_app()).get("/").text
    games = index.split('id="history-col"', 1)[1].split('id="insights"', 1)[0]
    insights = index.split('id="insights"', 1)[1].split('id="openings-view"', 1)[0]
    assert 'id="insights' not in games and 'id="openings-body"' not in games + insights
    assert "Most played openings" not in _served_js("insights.js")
    main_js = _served_main_js()
    route = _body(main_js, "export function navigate(")
    assert route.index("remember()") < route.index('"pushState"')
    assert 'if (!opts.pop)' in route and 'if (kind === "games") restoreGames(state.games)' in route
    assert 'navigate(entry.kind, { entry, pop: true })' in _body(main_js, "function initNavigation(")
    assert 'restoreInsights(opts.report, opts.cause)' in _body(main_js, "export async function setActivity(")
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
    for name in ("setPuzzleMode", "onPuzzleMove", "onStormMove", "initTraining", "solutionStep", "renderExercises"):
        assert f"export function {name}(" in training_js or f"export async function {name}(" in training_js, name
    assert 'from "/training.js"' in main_js and "initTraining();" in main_js
    assert '$("pz-next")' in _body(training_js, "export function initTraining(")
    assert 'from "/main.js"' in training_js


def test_the_deck_readout_shows_due_and_new_counts():
    index = TestClient(app_module.create_app()).get("/").text
    assert 'id="pz-deck"' in index
    training_js = _served_js("training.js")
    body = _body(training_js, "function renderDeckStatus(")
    assert "${deckStatus.due} due · ${deckStatus.new} new" in body
    assert 'puzzleSource === "your_games"' in body
    assert "renderDeckStatus(p.deck)" in _body(training_js, "function applyPuzzle(")
    assert "Same mistake in ${p.games} games" in _body(training_js, "function renderPuzzleBadge(")


def test_cards_from_your_games_have_their_own_prompt_and_retry_and_solve_texts():
    js = _served_js("training.js")
    ask = _body(js, "function askForMove(")
    assert 'mine ? "Find a better move than you played" : "Find the best move";' in ask
    assert "askForMove(puzzleData);" in _body(js, "async function resumeCurrentPuzzle(")
    assert "askForMove(p);" in _body(js, "function applyPuzzle(")
    retry = _body(js, "function missText(")
    assert 'res.source === "your_games"\n    ? "Still drops too much' in retry
    assert ': "Not quite — try again."' in retry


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
        assert "story: res.story" in path


def test_from_your_games_statcard_renders_the_server_lines():
    stats = _body(_served_js("training.js"), "function renderQuizStats(")
    assert 'puzzleSource === "your_games"' in stats and 'trainingChoice(mine ? "your_games" : puzzleSource)' in stats
    assert 'st[mine ? "deck" : puzzleSource]' in stats and "escapeHtml(line)" in stats


def test_the_phone_group_names_the_interface_and_says_when_a_vpn_is_on():
    # /api/phone-access reports the interface the QR address belongs to and whether a VPN tunnel is
    # up (tests/test_phone_access.py); the Phone group turns that into one note.
    main_js = _served_main_js()
    note = _body(main_js, "function phoneNetworkNote(")
    assert "new URL(st.address || st.url).hostname" in note
    assert "This computer's address is ${escapeHtml(ip)} (${escapeHtml(st.interface)})." in note
    assert 'if (st.vpn) notes.push("A VPN is on; the phone must be on the same Wi-Fi.");' in note
    assert '`<p class="pp-note">${notes.join(" ")}</p>`' in note
    # Under the QR code's address, and with "not on a network" (when only a VPN tunnel has one).
    page = _body(main_js, "async function renderPhoneAccess(")
    assert page.count("phoneNetworkNote(st) +") == 2
    qr = page[page.index("if (st.active && st.url)") : page.index("if (st.active) {")]
    assert qr.index('<p class="pp-url">') < qr.index("phoneNetworkNote(st)")
    no_address = page[page.index("if (st.active) {") : page.index("if (st.enabled)")]
    assert "phoneNetworkNote(st)" in no_address


def test_the_phone_group_asks_before_it_makes_a_new_pairing_key():
    # The key survives restarts (tests/test_pairing.py), so a new one is made on purpose. It logs every phone out, so the
    # button first asks (tests/js/places.mjs plays it).
    main_js = _served_main_js()
    page = _body(main_js, "async function renderPhoneAccess(")
    qr = page[page.index("if (st.active && st.url)") : page.index("if (st.active) {")]
    assert qr.index("private pairing key") < qr.index('id="pp-new-key"') < qr.index('id="pp-replace" hidden') < qr.index("PHONE_HELP_HTML")
    assert qr.index('id="pp-cancel-key"') < qr.index('id="pp-replace-key"')
    assert "Paired phones stay paired when the app restarts." in qr
    assert main_js.count('fetch("/api/phone-access/new-key", { method: "POST" })') == 1
    assert 'fetch("/api/phone-access/new-key", { method: "POST" })' in _body(main_js, "async function newPairingKey(")
    # Nothing on the page still says a restart changes the key.
    assert "changes the key" not in main_js and "changes the pairing key" not in main_js


def _exercises() -> list[dict[str, str]]:
    listed = _served_js("training.js").split("export const exercises = [", 1)[1].split("];", 1)[0]
    return [dict(re.findall(r'(\w+): "?([^",}]+?)"?(?:,| })', line)) for line in listed.strip().splitlines()]


def test_one_list_names_the_exercises_in_the_order_of_today():
    # Today, Progress and Insights take the order, the names and the key of the day's numbers from here.
    keys = ("source", "day", "title", "kind", "engine")
    assert [tuple(exercise[key] for key in keys) for exercise in _exercises()] == [
        ("scan", "scan", "Tactic or not?", "drill", "false"),
        ("safety", "safety", "Safety", "drill", "false"),
        ("lines", "lines", "Line vision", "drill", "false"),
        ("lichess", "tactics", "Tactics", "solve", "false"),
        ("your_games", "your_games", "From your games", "solve", "true"),
        ("endgame", "endgame", "Endgames", "solve", "true"),
    ]
    main, training = _served_main_js(), _served_js("training.js")
    # Books has a row of its own on Today. It is none of the exercises of the day.
    assert re.findall(r'data-source="(\w+)"', _served_js("index.html")) == ["books"]
    for old in ("QUIZ_TITLES", "mountTodayPicker", "sources.set("):
        assert old not in training + main, old
    assert "for (const { source, title } of exercises) {" in _body(training, "function renderTrainStats(")
    assert "for (const { source, day: key } of exercises) {" in _body(training, "function drillProgress(")


def test_clicking_a_choice_selects_its_source():
    index = _served_js("index.html")
    main, training = _served_main_js(), _served_js("training.js")
    init = _body(main, "function initNavigation(")
    for view in ("today-view", "week-day-cards"):
        assert init.count(f'$("{view}").addEventListener("click"') == 1
        assert f'$("{view}").addEventListener("click", startSource)' in init
    click = init.split("function startSource(e) {", 1)[1].split("\n  }", 1)[0]
    assert 'e.target.closest("button[data-source]")' in click and 'route.kind !== "home"' in click
    assert "!trainingEnabled" in click and "button.disabled" in click
    assert "trainingChoice(button.dataset.source)" in click
    assert "if (choice.available) navigate(choice.kind, choice)" in click and click.count("navigate(") == 1
    assert '$("pz-src-tactics").addEventListener' not in main + training
    choice = _body(training, "export function trainingChoice(")
    assert "exercises.find(item => item.source === source)" in choice and "!exercise.engine || !!puzzleConfigCache?.has_engine" in choice
    assert "return { source," in choice
    assert "source: route.source" in _body(main, "export function navigate(")
    assert "return setPuzzleSource(opts.source, opts)" in _body(training, "export async function setPuzzleMode(")
    start = _body(training, "function setPuzzleSource(")
    assert 'const PZ_SOURCE_KEY = "pzSource"' in training
    assert start.index("puzzleSource = src;") < start.index("lsSet(PZ_SOURCE_KEY, src)") < start.index("syncSourceUI();")
    assert "src === puzzleSource" not in start and start.count("loadNextPuzzle()") == 1
    assert start.index("if (!snapshot?.result && (opts.resume || !branchRun))") < start.index("!servedAgain && (await resumeCurrentPuzzle(")
    assert start.index("if (!choice.available) return false;") < start.index("loadNextPuzzle()")
    assert "loadNextPuzzle" not in _body(training, "function refreshCatalogue(")
    assert 'id="train-stats"' in index


def test_a_row_that_unfolds_points_down_when_it_is_open():
    # One drawn arrow for all of them: rows of a page, and buttons that show more below themselves.
    rows = ".reading summary, .insights-more > summary, #train-stats summary, .pp-help summary, .stats summary, .op-games > summary, .op-best > summary"
    buttons = ".pz-progress-head, .pz-statcard-toggle, .coach-toggle, .movelist-expand"
    arrow = _declared(f":is({rows}, {buttons})::after")
    assert "border-width: 2px 2px 0 0;" in arrow and "transform: rotate(45deg);" in arrow
    assert "display: none;" in _declared(f":is({rows})::-webkit-details-marker")
    # In one :is() with the id, or the rule above would win over an open button.
    opened = ":is(.reading details, .insights-more, #train-stats, .pp-help, .stats, .op-games, .op-best)[open] > summary"
    assert "transform: rotate(135deg);" in _declared(f':is({opened}, :is({buttons})[aria-expanded="true"])::after')


def test_the_pages_draw_their_signs():
    # Typed, some of these characters are coloured pictures on a phone, and none of them has the line of the icons.
    for name in ("index.html", "styles.css", *_first_party_modules()):
        assert not set("▶◀▸◂▾▴▲▼›↩⟳×🔥") & set(_served_js(name)), name


def test_train_my_weaknesses_belongs_to_tactics():
    index, training = _served_js("index.html"), _served_js("training.js")
    assert 'class="pz-weakness"' in index and 'id="pz-weakness"' in index and "Train my weaknesses" in index
    sync = _body(training, "function syncSourceUI(")
    assert '$("pz-controls").style.display = mine || scan || safety ? "none" : "";' in sync
    load = _body(training, "async function loadNextPuzzle(")
    assert 'if (puzzleWeakness && src === "lichess") q.set("weakness", "1");' in load
    assert load.count('q.set("weakness",') == 1


def test_tactic_or_not_has_its_own_answers_and_result():
    index = TestClient(app_module.create_app()).get("/").text
    result = index.split('id="pz-result"', 1)[1].split("\n        </div>", 1)[0]
    assert result.index('id="pz-next"') < result.index('id="pz-quiz-result"')
    assert "pz-scan-odds" not in index
    assert "pz-scan-chips" not in index
    for element in ("pz-quiz-day", "pz-scan-yes", "pz-scan-no", "pz-quiz-stats"):
        assert f'id="{element}"' in index, element
    training_js = _served_js("training.js")
    wiring = _body(training_js, "export function initTraining(")
    assert '$("pz-scan-yes").addEventListener("click", () => scanCall("tactic"));' in wiring
    assert '$("pz-scan-no").addEventListener("click", () => scanCall("no_tactic"));' in wiring
    sync = _body(training_js, "function syncSourceUI(")
    assert 'const scan = puzzleSource === "scan";' in sync
    assert '$("pz-controls").style.display = mine || scan || safety ? "none" : "";' in sync
    assert '$("pz-quiz-stats").hidden = true;' in sync
    assert "loadPuzzleStatCard();" in _body(training_js, "function setPuzzleSource(")


def test_the_two_answers_look_the_same_and_have_the_keys_1_and_2():
    index = _served_js("index.html")
    for pair in (("pz-scan-yes", "pz-scan-no"), ("pz-safety-safe", "pz-safety-unsafe")):
        for key, button in enumerate(pair, 1):
            tag = " ".join(_tag(index, button).split())
            assert tag == f'<button type="button" id="{button}" class="secondary" aria-keyshortcuts="{key}">'


def test_the_scan_card_starts_locked_and_posts_only_the_call_and_id():
    training_js = _served_js("training.js")
    apply = _body(training_js, "function applyPuzzle(")
    assert "if (scan) applyScan(p);" in apply and '(!scan || scanPhase === "line")' in apply
    assert "odds" not in _body(training_js, "function applyScan(")
    call = _body(training_js, "async function scanCall(")
    assert 'sendMove("/api/puzzle/answer", { id: puzzleData.id, call })' in call
    assert "renderPuzzleBoard(true);" in call and "finishScan(res);" in call


def test_a_scan_move_plays_the_reply_retries_once_and_reveals_the_line():
    training_js = _served_js("training.js")
    assert "if (isScan()) return scanMoveResult(res, dest, myGen);" in _body(training_js, "export async function onPuzzleMove(")
    moves = _body(training_js, "async function scanMoveResult(")
    assert "res.opponent_reply_uci" in moves and 'res.verdict === "keeps"' in moves
    assert "puzzleShapes = refutationShapes(res.refutation_uci);" in moves
    # The text comes with the red mark, before the piece goes back.
    assert 'pzStatus(scanMissText(res) + (res.can_retry ? " One more try." : ""));' in moves.split("await sleep(440);", 1)[0]
    assert "await playLine(res.solution_uci || [], myGen);" in moves
    assert "finishScan(res.result, { headline: res.headline, refutation: res.refutation, tried });" in moves
    shown = _body(training_js, "async function puzzleShowSolution(")
    assert "await playLine(line, myGen);" in shown and 'finishScan(res.result, { headline: res.headline, tried: "Solution shown" });' in shown


def test_the_scan_result_and_stats_show_only_server_text():
    training_js = _served_js("training.js")
    finish = _body(training_js, "function finishScan(")
    assert "tellAnswer(!tactic ?" in finish and "renderScanResult(result," in finish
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
    start = training_js.index("function applyScan(")
    section = training_js[start : training_js.index("// --- puzzle follow-up chat", start)]
    for formatting in ("toFixed(", "Math.round(", "%"):
        assert formatting not in section, formatting


def test_safety_has_its_own_two_answers():
    index = TestClient(app_module.create_app()).get("/").text
    for element in ("pz-safety", "pz-safety-safe", "pz-safety-unsafe"):
        assert f'id="{element}"' in index, element
    training_js = _served_js("training.js")
    wiring = _body(training_js, "export function initTraining(")
    assert '$("pz-safety-safe").addEventListener("click", () => sendAnswer("safe"));' in wiring
    assert '$("pz-safety-unsafe").addEventListener("click", safetyUnsafe);' in wiring
    sync = _body(training_js, "function syncSourceUI(")
    assert 'const safety = puzzleSource === "safety";' in sync


def test_line_vision_and_endgames_share_the_day_count_beside_the_title():
    header = _served_js("index.html").split('id="task-header"', 1)[1].split("</header>", 1)[0]
    assert "hidden" in _tag(header.split('class="task-side"', 1)[1], "pz-quiz-day")
    training = _served_js("training.js")
    for finish in ("finishAnswer", "finishEndgame"):
        assert "settleDay(result.day);" in _body(training, f"function {finish}(")


def test_a_tap_on_the_board_wrapper_neither_flashes_nor_zooms():
    # iOS paints a clicked element grey and zooms on a double tap. The wrapper listens for clicks, so that would be the whole board.
    wrapper = "touch-action: manipulation; -webkit-tap-highlight-color: transparent;"
    assert ".board-wrap { position: relative; " + wrapper + " }" in _served_js("styles.css")


def test_retry_and_back_to_today_take_the_place_of_the_answers():
    assert "\n#pz-ask:has(#pz-prompt[hidden]) > :not(.question)," in _served_js("styles.css")


def test_back_to_today_sits_right_below_the_message():
    # Below the deck line and the stats it would be off the screen of a small phone.
    message = _served_js("index.html").split('id="pz-message"', 1)[1].split('id="pz-scan"', 1)[0]
    assert '<button id="pz-home" class="secondary" hidden>Back to Today</button>' in message
    assert message.index('id="pz-status"') < message.index('id="pz-retry"') < message.index('id="pz-home"')


def test_a_safety_card_shows_the_move_as_an_arrow_on_a_locked_board():
    training_js = _served_js("training.js")
    assert 'kind === "drill" ? title + " stats" : title' in _body(training_js, "function renderQuizStats(")
    assert 'p.source === "safety"' in _body(training_js, "function isSafety(")
    apply = _body(training_js, "function applyPuzzle(")
    assert "const safety = isSafety(p);" in apply and "renderPuzzleBadge(isMine || scan || safety ? p : null);" in apply
    assert "else if (safety) applySafety(p);" in apply and '$("pz-safety").hidden = !safety;' in apply
    assert "if (safety) puzzleShapes = answerShapes({ move: p.move, squares: [] });" in apply
    assert apply.index("chess.move(") < apply.index('renderPuzzleBoard(!safety && (!scan || scanPhase === "line"));')
    card, ask = _body(training_js, "function applySafety("), _body(training_js, "function askSafety(")
    assert "askSafety();" in card and "renderQuizDay(p.day);" in card and 'setGhosts("call");' in card
    assert 'answerPhase = "ask";' in ask
    assert "setQuizPrompt(puzzleData.question, `Is ${puzzleData.move_san} safe?`)" in ask


def test_unsafe_then_a_tapped_square_posts_the_answer():
    main_js, training_js = _served_main_js(), _served_js("training.js")
    assert "events: { move: onUserMove, select: onPuzzleSquare }," in main_js
    tap = _body(training_js, "export function onPuzzleSquare(")
    assert 'if (answerPhase === "pick") sendAnswer("unsafe", square);' in tap
    answer = _body(training_js, "async function sendAnswer(")
    assert 'sendMove("/api/puzzle/answer"' in answer and "{ id: puzzleData.id, call, square }" in answer
    assert 'method: "POST"' in _body(training_js, "function sending(")
    assert "pzStatus(res.error);" in answer and "finishAnswer(res);" in answer


def test_unsafe_opens_the_pick_and_change_answer_leads_back():
    # Only the piece that is sent counts, so until then both answers stay open.
    training_js = _served_js("training.js")
    pick = _body(training_js, "function safetyUnsafe(")
    assert 'answerPhase = "pick";' in pick and "sendMove" not in pick and "disabled" not in pick
    wiring = _body(training_js, "export function initTraining(")
    assert '$("pz-change").addEventListener("click", () => { if (!puzzleBusy) askSafety(); });' in wiring
    answer = _body(training_js, "async function sendAnswer(")
    assert 'answerPhase !== (call === "safe" ? "ask" : "pick")' in answer


def test_unrated_sources_hide_the_tactics_rating_chrome():
    styles = _served_js("styles.css")
    for element in ("#pz-rating", "#pz-streak", "#pz-progress"):
        assert f"body.puzzle-unrated {element}" in styles, element
    training_js = _served_js("training.js")
    assert 'return !stormShown && trainingChoice(puzzleSource).kind === "drill";' in _body(training_js, "function isQuizSource(")
    assert 'return isQuizSource() || (!stormShown && puzzleSource === "your_games");' in _body(training_js, "function isUnratedSource(")
    assert 'document.body.classList.toggle("puzzle-unrated", isUnratedSource());' in _body(training_js, "function syncSourceUI(")
    assert 'document.body.classList.toggle("puzzle-unrated", isUnratedSource());' in _body(training_js, "function setStormMode(")


def test_every_exercise_shows_its_question():
    hidden = [name for _, name, text in _rules(_served_js("styles.css")) if "clip-path" in text]
    assert not [name for name in hidden if ".question" in name or "#pz-prompt" in name]


def test_a_safe_answer_offers_explain_why_collapsed():
    training_js = _served_js("training.js")
    render = _body(training_js, "function renderAnswerResult(")
    assert "if (result.why.length) {" in render and "data-answer-why" in render and "<div hidden>${wordsList(result.why)}</div>" in render
    wiring = _body(training_js, "export function initTraining(")
    assert 'e.target.closest("[data-answer-why]")' in wiring and "why.nextElementSibling.hidden = !open;" in wiring


def test_the_safety_result_shows_only_server_text_and_marks_the_board():
    training_js = _served_js("training.js")
    finish = _body(training_js, "function finishAnswer(")
    assert "start: answerShapes(result.marks)" in finish and "renderAnswerResult(result," in finish
    assert 'result.found ? "part" : result.ok ? "ok" : "bad"' in finish
    assert '"pz-safety"' in _body(training_js, "function showOutcome(")
    render = _body(training_js, "function renderAnswerResult(")
    for text in ("result.title", "result.explain", "result.steps_lead", "result.note", "result.times.text"):
        assert f"escapeHtml({text})" in render, text
    assert "wordsList(result.steps)" in render and "lineParts(result.line.sans)" in render
    assert "renderQuizStats(st);" in _body(training_js, "async function loadPuzzleStatCard(")


def test_today_draws_a_button_with_a_picture_for_every_exercise():
    index, training = _served_js("index.html"), _served_js("training.js")
    home = index.split('id="today-view"', 1)[1].split('id="week-view"', 1)[0]
    places = ["today-next", "today-continue", "today-next-board", "today-complete", "today-training-retry", "today-train", "train-engine",
              "pz-mode-storm", "train-bests", "pz-mode-books", "books-done", "today-last", "today-review", "today-return", "today-insights"]
    found = [home.index(f'id="{key}"') for key in places]
    assert found == sorted(found) and 'id="board"' not in home
    draw = _body(training, "export function renderExercises(")
    assert 'id: "pz-src-" + exercise.day' in draw and 'data-source="${source}"' in draw and 'href="#cover-${source}"' in draw
    ids = ["pz-src-" + exercise["day"] for exercise in _exercises()]
    assert len(set(ids)) == 6 and all(f'id="{key}"' not in index for key in ids)
    assert re.findall(r'<symbol id="cover-(\w+)"', index) == [exercise["source"] for exercise in _exercises()]


def test_an_exercise_that_needs_stockfish_is_off_with_the_reason_until_there_is_one():
    index, training = _served_js("index.html"), _served_js("training.js")
    note = index.split(_tag(index, "train-engine"), 1)[1].split("</p>", 1)[0]
    assert note.endswith("require Stockfish.") and "hidden" in _tag(index, "train-engine")
    shown = '$("train-engine").hidden = exercises.every(({ source }) => trainingChoice(source).available);'
    assert shown in _body(training, "export function setPuzzleConfig(")
    assert 'available ? "" : ` disabled aria-describedby="train-engine"' in _body(training, "export function renderExercises(")


def test_today_reads_progress_without_drawing_a_card_or_overriding_a_manual_start():
    main, training = _served_main_js(), _served_js("training.js")
    boot = _body(main, "async function boot(")
    assert boot.index("await refreshReturn(") < boot.index("if (gen !== navGen || userActions) return;") < boot.index("if (validRoute(entry))")
    for body in (_body(training, "function renderExercises("), _body(training, "export function setPuzzleConfig("),
                 _body(main, "function renderTrain("), _body(main, "function renderNext("), _body(main, "function renderPreview("),
                 _body(main, "function renderLastGame(")):
        assert "loadNextPuzzle(" not in body and "resumeCurrentPuzzle(" not in body and "fetch(" not in body
    config = _body(main, "async function configureTraining(")
    assert config.index("if (gen !== configGen) return;") < config.index("setPuzzleConfig(cfg)")
    assert 'if (failed) showNext("failed", unreachable());' in config
    assert '$("today-train").hidden = $("pz-mode-storm").hidden = !trainingEnabled' in _body(main, "function renderTrain(")
    assert "renderDailyStreak(cfg.daily_streak," in _body(training, "export function setPuzzleConfig(")
    streak = _body(training, "export function renderDailyStreak(")
    assert streak.index("if (Number.isFinite(streak))") < streak.index('streak + "-day streak"')
    head = main[: main.index('} from "/training.js"')]
    assert "  renderDailyStreak," in head[head.rindex("import {") :]
    progress = _body(main, "async function refreshDrillProgress(")
    assert (
        progress.index('if (gen !== drillProgressGen || route.kind !== "home") return;')
        < progress.index("const valid = setTodayDate(days?.day)")
        < progress.index("if (!valid) {")
        < progress.index("renderDailyStreak(days.daily_streak, days.best_daily_streak)")
        < progress.index("renderNext(days, next, empty);")
        < progress.index('fetch("/api/puzzle/preview?source=" + next.source)')
        < progress.rindex('if (gen !== drillProgressGen || route.kind !== "home") return;')
        < progress.index("renderPreview(preview)")
    )
    stats = _body(training, "async function loadPuzzleStatCard(")
    assert stats.index('fetch("/api/puzzle/state")') < stats.rindex("gen !== statGen") < stats.index("renderDailyStreak(st && st.daily_streak")
    for name in ("finishAnswer", "finishScan", "finishPuzzle"):
        assert "loadPuzzleStatCard();" in _body(training, f"function {name}(")
    load = _body(training, "async function loadNextPuzzle(")
    assert load.index("await cardRequest(") < load.index("if (myGen !== puzzleGen) return;") < load.index("applyPuzzle(p)")


def test_today_shows_the_last_game_and_keeps_return_separate():
    main = _served_main_js()
    history = _body(main, "async function loadHistory(")
    assert history.index("if (seq !== historyGen) return;") < history.index("renderLastGame(true)")
    assert history.rindex("if (seq !== historyGen) return;") < history.index("historyGames = data.games") < history.index("renderLastGame();")
    last = _body(main, "function renderLastGame(")
    assert "const [game] = historyGames;" in last and "gameTitle(game, game.reviewed_side, isMine(game))" in last
    assert "renderReview();" in last and "gameFacts(game)" in last and "ratingText(game.rating, true)" in last
    init = _body(main, "function initNavigation(")
    assert '$("today-import").addEventListener("click", importGame)' in init and 'navigate("review", liveReview)' in init
    wider = main.split('PHONE_MQ.addEventListener("change", () => {', 1)[1].split("});", 1)[0]
    assert 'if (route.kind === "home") loadTodayCauses();' in wider
    assert "version !== sessionGen" in _body(main, "async function refreshReturn(")
    assert 'state.focus = outgoing.returnKey' in _body(main, "export function navigate(")
