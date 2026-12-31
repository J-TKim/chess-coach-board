// The Openings page: one place of the repertoire at a time, the ways there and back, and a run of cards from it. The whole page
// runs on the real index.html, in a small browser, with a server that has made-up games.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { load } from "./dom.mjs";

const read = name => readFileSync(new URL("../../frontend/" + name, import.meta.url), "utf8");
const html = read("index.html");
const script = name => read(name).replace(/^import [^;]+;/gm, "").replace(/^export /gm, "");
// Two of the files have a function of the same name.
const app = [
  script("notes.js"), script("training.js"), script("insights.js").replaceAll("renderProgress(", "renderRatingProgress("),
  script("photos.js"), script("main.js"), "({ navigate })",
].join("\n");
const { Chess, validateFen } = await import("data:text/javascript;base64," + Buffer.from(read("vendor/chess.min.js")).toString("base64"));
const noop = () => {};
const text = el => el.textContent.replace(/\s+/g, " ").trim();
const plain = value => JSON.parse(JSON.stringify(value));

// --- what the server answers ---
const percent = ([won, drawn, lost]) => Math.round(100 * (won + drawn / 2) / (won + drawn + lost));
const results = ([wins, draws, losses]) => ({ wins, draws, losses, score: percent([wins, draws, losses]), few: wins + draws + losses < 5 });
// A place of the tree: the moves that lead to it, its results, and the places after it.
function place(sans, record, { side = "white", children = [], ...extra } = {}) {
  const position = new Chess(), played = sans.split(" ").map(san => position.move(san));
  const last = played.at(-1), black = last.color === "b", number = Math.ceil(played.length / 2);
  return {
    label: `${number}${black ? "..." : ". "}${last.san}`, move: `${number}${black ? "…" : "."}${last.san}`,
    line: played.map(({ san }, at) => (at % 2 ? "" : `${at / 2 + 1}. `) + san).join(" "), moves: played.map(({ lan }) => lan).join(),
    name: `Opening ${sans}`, uci: last.lan, fen: position.fen(), games: record[0] + record[1] + record[2], ...results(record),
    text: `All about ${sans}`, weak: false, game_id: "game-" + played.length, side, node: played.length, positions: 0, children, ...extra,
  };
}
const colour = (record, tree, extra) => ({ summary: "This colour in words", families: "Made-up Opening 9", weakest: null, ...results(record), tree, ...extra });
const declined = place("d4 d5 c4 e6", [2, 0, 2], { positions: 1 });
const gambit = place("d4 d5 c4", [2, 2, 4], { positions: 3, weak: true, children: [declined] });
const closed = place("d4 d5", [3, 2, 4], { positions: 5, children: [gambit] });
const knight = place("d4 Nf6", [2, 0, 3], { positions: 2, weak: true });
const others = [place("d4 f5", [2, 0, 1]), place("d4 e6", [1, 0, 2]), place("d4 c5", [0, 0, 3])];
const pawn = place("d4", [12, 2, 12], { positions: 9, children: [closed, knight, ...others] });
const white = colour([15, 2, 13], [pawn, place("c4", [2, 0, 1])], { weakest: knight.moves });
const defence = place("e4 d5", [2, 0, 3], { side: "black" });
const black = colour([3, 0, 3], [place("e4", [2, 0, 3], { side: "black", children: [defence] })]);
const row = (at, node) => ({ text: `Game ${node} of ${at.line}`, fen: at.fen, game_id: "game-" + node, side: at.side, node });
// A mistake that was made more than once in one place: the move that was played there, and a better one.
function leak(at, node, played, better) {
  for (const uci of [played, better]) new Chess(at.fen).move({ from: uci.slice(0, 2), to: uci.slice(2) });
  return {
    ...row(at, node), line: at.line, last_uci: at.uci, played_uci: played, best_uci: better, why: ["First this", "then that"],
    summary: `Mistake ${node} of ${at.line}`, best: "best `" + better + "`", games: [row(at, node), row(at, node + 10)],
  };
}
const answer = {
  filter: "rapid only", games: 36, counted: "Counted 36 of the 40 games", scope: "36 games in January", summary: "Mistakes in words",
  leaks: [
    leak(black.tree[0], 1, "g7g5", "e7e5"), leak(declined, 2, "c1g5", "b1c3"),
    leak(place("d4 Nf6 c4", [0, 0, 1], { side: "black" }), 9, "f6e4", "e7e6"),
    ...[3, 4, 5, 6].map(node => leak(knight, node, "c1g5", "c2c4")), leak(place("d4 Nf6 c4 e6", [0, 0, 1]), 7, "c1g5", "b1c3"),
  ],
  costliest: [row(closed, 8)], sides: { white, black }, tags: { lines: ["**hanging pieces**"], unranked: "Not ranked: forks" },
};
const url = (days = 0, timeClass = "rapid") => `/api/insights/openings?days=${days}&time_class=${timeClass}`;
const position = new Chess();
const card = { id: "card-1", source: "your_games", side_to_move: "white", fen: position.fen(), solve_fen: position.fen() };
const usual = {
  "/api/puzzle/config": { enabled: true, has_engine: true },
  "/api/puzzle/day": { day: "2026-01-05" },
  "/api/puzzle/next": card,
  "/api/puzzle/current": { active: true, ...card },
  "/api/history": { games: [] },
  "/api/insights/openings": answer,
};

// One load of the page, with Openings open.
async function start(changes = {}, options) {
  const answers = { ...usual, ...changes }, board = {};
  const page = load(html, app, url => {
    const answer = answers[url.split("?")[0]] ?? {};
    return typeof answer === "function" ? answer(url) : answer;
  }, () => ({
    Chess, validateFen, AbortSignal,
    Chessground(element, config) {
      const drawn = element.id === "op-board" ? Object.assign(board, config) : {};
      // The library keeps the size it measured last, and a board of a hidden page has none.
      let measured = true;
      return {
        state: { dom: { bounds: { clear() { measured = element.shown; } }, redraw: noop }, drawable: { brushes: {} } },
        // A board that is turned is drawn at once, with the arrows it has by then. The redraw after that can be lost.
        set(config) {
          if (config.orientation !== drawn.orientation) drawn.seen = drawn.shapes;
          Object.assign(drawn, config);
        },
        setAutoShapes(shapes) {
          assert.ok(measured || drawn !== board, "the arrows are drawn on a board without a size");
          board.below = page.$("openings-body").children.length;
          drawn.shapes = shapes;
          measured = false;
        },
        setShapes: noop, cancelMove: noop, stop: noop, redrawAll: noop,
      };
    },
  }), options);
  page.window.getSelection = () => ({ isCollapsed: !page.selected });
  for (const way of ["press", "key"]) page[way] = (act => async target => {
    await act(target);
    await page.pass(100);
  })(page[way]);
  page.choose = async (id, value) => {
    page.$(id).value = value;
    page.$(id).fire("change");
    await page.pass(100);
  };
  await page.pass(1000);
  options?.restore?.(page);
  await page.press("mode-openings");
  return Object.assign(page, { board, answers });
}

const keyed = (page, key) => page.document.querySelectorAll("[data-key]").find(el => el.dataset.key === key);
const tile = (page, at) => keyed(page, "reply-" + at.moves);
const told = el => el.shown ? text(el) : null;
// The library knows the start position by that name.
const shown = ({ board }) => board.fen === "start" ? position.fen() : board.fen;
const at = page => told(page.$("op-caption"));
const tiles = page => page.$("op-replies").children.map(text);
const leaks = page => page.$("op-detail").inside.filter(el => el.dataset.key?.startsWith("inline-"));
const focused = ({ document: { activeElement } }) => activeElement.isConnected && (activeElement.dataset.key || activeElement.id);
// Whether the page keeps a key from the browser.
const taken = ({ document }, key, init) => document.body.fire("keydown", { key, ...init }).defaultPrevented;
const pressed = (page, id) => page.$(id).children.filter(el => el.getAttribute("aria-pressed") === "true").map(text);
const line = page => page.$("op-line").children.map(text);
const arrows = ({ board }) => plain(board.shapes).map(({ orig, dest, customSvg: { html } }) =>
  [orig + dest, html.match(/arrow (\w+)"/)[1], 2 * (50 - html.match(/M([\d.]+) /)[1])]);
const lists = ({ $ }) => $("openings-body").querySelectorAll("h2").map(text);

// The page opens after the move that was played most, with every number as the server sends it.
{
  const page = await start();
  const { $, board } = page;
  assert.deepEqual(page.asked(url()).length, 1);
  assert.equal(text($("openings-choice")), "Rapid · All time");
  assert.equal(text($("openings-results")), "15 won · 2 drawn · 13 lost");
  assert.deepEqual(pressed(page, "openings-side"), ["White"]);
  assert.equal(at(page), "1.d4 Opening d4 26 games score 50%");
  assert.deepEqual([shown(page), board.orientation, plain(board.lastMove), board.viewOnly], [pawn.fen, "white", ["d2", "d4"], true]);
  assert.equal(text($("op-heading")), "Black's replies");
  assert.equal(text($("op-others")), "3 other games");
  assert.deepEqual(tiles(page), [
    "1…d5 9 games 44%", "1…Nf6 5 games Weak 40%", "1…f5 3 games Few games so far 67%", "1…e6 3 games Few games so far 33%",
    "1…c5 3 games Few games so far 0%",
  ]);
  assert.deepEqual($("op-replies").querySelectorAll(".bar > span").map(el => el.getAttribute("style")), ["width: 44%", "width: 40%"]);
  // The arrow of a weak line lies on top, and a move is as thick as its share of the games.
  assert.deepEqual(arrows(page), [["d7d5", "paleGrey", 7], ["f7f5", "paleGrey", 5], ["e7e6", "paleGrey", 5], ["c7c5", "paleGrey", 5], ["g8f6", "red", 5]]);
  assert.equal(told($("op-weakest")), "Weakest: 1…Nf6 in 5 games");
  assert.equal(told($("op-practise")), "Practise 9 positions");
  assert.deepEqual([$("op-start").disabled, $("op-back").disabled], [false, false]);
  assert.deepEqual([line(page), text($("op-side")), $("op-side").querySelector(".disk").className], [["1.d4"], "Black to move", "disk black"]);
  assert.match(told($("op-detail")), /^Opening d4 All about d4/);
  assert.equal(text($("openings-scope")), "rapid only: 36 games in JanuaryCounted 36 of the 40 games");
  assert.deepEqual(lists(page), ["Repeated leaks", "Costliest opening mistakes", "Opening loss by mistake type"]);
  assert.match(text($("openings-body")), /^This colour in words ?Most played: Made-up Opening 9/);
  assert.deepEqual(page.asked("/api/puzzle/next"), []);
  assert.equal(board.animation.enabled, true);
  const calm = await start({}, { still: true });
  assert.equal(calm.board.animation.enabled, false);
}

// Every reply shows its piece in the colour that moves. The way ahead leads to the first of the replies that were played equally often.
{
  const sans = "e4 e5 Nf3 Nc6 Bb5 Nf6".split(" ");
  const replies = ["Ke2", "Qe2", "Rg1", "Bxc6", "Nc3", "d3", "O-O"].map(san => place([...sans, san].join(" "), [2, 0, 1]));
  const tree = sans.reduceRight((children, _, at) => [place(sans.slice(0, at + 1).join(" "), [12, 0, 9], { children })], replies);
  const page = await start({ "/api/insights/openings": { ...answer, sides: { black, white: colour([12, 0, 9], tree) } } });
  const pieces = () => page.$("op-replies").querySelectorAll("piece").map(el => el.className);
  assert.deepEqual(pieces(), ["pawn black"]);
  for (const _ of sans.slice(1)) await page.key("ArrowRight");
  assert.deepEqual(pieces(), ["king", "queen", "rook", "bishop", "knight", "pawn", "king"].map(piece => piece + " white"));
  assert.equal(tiles(page).at(-1), "4.O-O 3 games Few games so far 67%");
  await page.key("ArrowRight");
  assert.equal(shown(page), replies[0].fen);
}

// The first button leads to the start position. It has the numbers of the colour, its first moves, and no cards: a run without
// moves would serve the whole deck.
{
  const page = await start();
  const { $, board } = page;
  await page.press("op-start");
  assert.equal(at(page), "Start position 30 games score 53%");
  assert.deepEqual([shown(page), board.lastMove], [position.fen(), undefined]);
  assert.deepEqual([text($("op-heading")), text($("op-side")), text($("op-others"))], ["Your moves", "White to move", "1 other game"]);
  assert.deepEqual(tiles(page), ["1.d4 26 games 50%", "1.c4 3 games Few games so far 67%"]);
  assert.deepEqual(arrows(page), [["d2d4", "paleGrey", 11], ["c2c4", "paleGrey", 4]]);
  assert.deepEqual([told($("op-practise")), told($("op-detail")), line(page)], [null, null, []]);
  assert.deepEqual([$("op-start").disabled, $("op-back").disabled], [true, true]);
  assert.equal(told($("op-weakest")), "Weakest: 1…Nf6 in 5 games");
  // The button that was pressed cannot keep the focus.
  assert.equal(focused(page), "reply-d2d4");
}

// A press on a move leads to its place, down to a place without a reply, and Back leads the same way up again.
{
  const page = await start();
  const { $, board } = page;
  await page.press(tile(page, closed));
  assert.equal(at(page), "1…d5 Opening d4 d5 9 games score 44%");
  assert.deepEqual([text($("op-heading")), tiles(page), text($("op-others"))], ["Your moves", ["2.c4 8 games Weak 38%"], "1 other game"]);
  assert.equal(focused(page), "reply-" + gambit.moves);
  await page.press(tile(page, gambit));
  let jumps;
  const { focus } = $("op-back");
  $("op-back").focus = options => {
    jumps = !options.preventScroll;
    focus.call($("op-back"));
  };
  await page.press(tile(page, declined));
  assert.equal(jumps, false);
  delete $("op-back").focus;
  assert.equal(at(page), "2…e6 Opening d4 d5 c4 e6 4 games Few games so far score 50%");
  assert.deepEqual([tiles(page), arrows(page)], [["The tree ends here."], []]);
  assert.deepEqual([text($("op-others")), told($("op-practise"))], ["", "Practise 1 position"]);
  assert.equal(focused(page), "op-back");
  // The last three moves are buttons too.
  assert.deepEqual([line(page), pressed(page, "op-line")], [["1…d5", "2.c4", "2…e6"], ["2…e6"]]);
  await page.press(keyed(page, "line-" + closed.moves));
  assert.deepEqual([shown(page), line(page), focused(page)], [closed.fen, ["1.d4", "1…d5"], "line-" + closed.moves]);
  await page.press("op-back");
  assert.equal(shown(page), pawn.fen);
  await page.press("op-back");
  assert.equal(at(page), "Start position 30 games score 53%");
}

// The arrow keys go back and then the same way again, else after the move that was played most.
{
  const page = await start();
  const { $, board } = page;
  await page.key("ArrowRight");
  assert.equal(shown(page), closed.fen);
  await page.press("op-back");
  await page.press(tile(page, others[1]));
  await page.key("ArrowRight");
  assert.equal(shown(page), others[1].fen);
  for (const expected of [pawn.fen, position.fen(), position.fen()]) {
    await page.key("ArrowLeft");
    assert.equal(shown(page), expected);
  }
  for (const expected of [pawn.fen, others[1].fen]) {
    await page.key("ArrowRight");
    assert.equal(shown(page), expected);
  }
  // A press on another move leaves that way.
  await page.press("op-back");
  await page.press(tile(page, closed));
  await page.press("op-back");
  await page.key("ArrowRight");
  assert.equal(shown(page), closed.fen);
  // The keys belong to a list that is open, to the browser and to marked text.
  $("openings-class").focus();
  await page.key("ArrowLeft");
  $("root-title").focus();
  $("root-title").fire("keydown", { key: "ArrowLeft", altKey: true });
  page.selected = true;
  await page.key("ArrowLeft");
  assert.equal(shown(page), closed.fen);
  page.selected = false;
  // They belong to what lies over the page, to another screen, and to whoever has answered them already.
  $("firstrun").hidden = false;
  await page.key("ArrowLeft");
  $("firstrun").hidden = true;
  taken(page, "ArrowLeft", { defaultPrevented: true });
  await page.press("tab-games");
  await page.key("ArrowLeft");
  await page.press("mode-openings");
  assert.equal(shown(page), closed.fen);
  // The browser keeps a key that leads nowhere.
  assert.deepEqual([taken(page, "ArrowLeft"), shown(page)], [true, pawn.fen]);
  assert.deepEqual([taken(page, "ArrowLeft"), taken(page, "ArrowLeft"), shown(page)], [true, false, position.fen()]);
  assert.deepEqual([taken(page, "ArrowRight"), shown(page)], [true, pawn.fen]);
  await page.press(tile(page, others[1]));
  assert.equal(taken(page, "ArrowRight"), false);
}

// The weakest line is one press away from everywhere, and so is the place it was pressed at.
{
  const page = await start();
  const { $, board } = page;
  const weakest = () => [shown(page), $("op-weakest").getAttribute("aria-pressed"), text($("op-weakest"))];
  const name = "Weakest: 1…Nf6 in 5 games";
  await page.press(tile(page, closed));
  await page.press(tile(page, gambit));
  assert.deepEqual(weakest(), [gambit.fen, "false", name]);
  await page.press("op-weakest");
  assert.deepEqual(weakest(), [knight.fen, "true", name]);
  assert.equal(focused(page), "op-weakest");
  await page.press("op-weakest");
  assert.deepEqual(weakest(), [gambit.fen, "false", name]);
  // Whoever walked there goes back to the place before it.
  await page.press("op-start");
  await page.press(tile(page, pawn));
  await page.press(tile(page, knight));
  assert.deepEqual(weakest(), [knight.fen, "true", name]);
  await page.press("op-weakest");
  assert.deepEqual(weakest(), [pawn.fen, "false", name]);

  // That place is forgotten as soon as another button moves the tree.
  for (const walk of [
    async deeper => {
      await deeper.press(tile(deeper, declined));
      await deeper.press("op-back");
    },
    async deeper => {
      await deeper.press(tile(deeper, declined));
      await deeper.press(deeper.document.querySelectorAll("#op-line button").find(button => text(button) === "2.c4"));
    },
    async deeper => {
      await deeper.key("ArrowLeft");
      await deeper.key("ArrowRight");
    },
    async deeper => {
      for (const id of ["op-start", "op-weakest", "op-weakest", "op-weakest"]) await deeper.press(id);
      await deeper.press("op-start");
      for (const node of [pawn, closed, gambit]) await deeper.press(tile(deeper, node));
    },
  ]) {
    const deeper = await start({ "/api/insights/openings": { ...answer, sides: { black, white: { ...white, weakest: gambit.moves } } } });
    await deeper.press("op-weakest");
    await walk(deeper);
    assert.equal(shown(deeper), gambit.fen);
    await deeper.press("op-weakest");
    assert.equal(shown(deeper), closed.fen);
  }
}

// The words of one line can begin like those of another: castling short, and castling long.
{
  const sans = "d4 d5 Nc3 Nc6 Bf4 Bf5 Qd2 Qd7 Nf3 Nf6 e3 e6 Be2 Be7".split(" "), before = sans.join(" ");
  const short = place(before + " O-O", [0, 0, 5], { weak: true }), long = place(before + " O-O-O", [4, 0, 0]);
  const tree = sans.reduceRight((children, _, at) => [place(sans.slice(0, at + 1).join(" "), [4, 0, 5], { children })], [short, long]);
  const page = await start({ "/api/insights/openings": {
    ...answer, leaks: [leak(long, 21, "a7a6", "h7h6"), leak(short, 22, "a7a5", "h7h5")],
    sides: { black, white: colour([4, 0, 5], tree, { weakest: short.moves }) },
  } });
  await page.press("op-weakest");
  assert.equal(shown(page), short.fen);
  assert.deepEqual(leaks(page).map(text), [`Mistake 22 of ${short.line}`]);
}

// Under a weak line stand up to three of its repeated mistakes. A press shows one of them on the board, with the reason.
{
  const page = await start();
  const { $, board } = page;
  assert.deepEqual(leaks(page), []);
  await page.press(tile(page, knight));
  assert.deepEqual(leaks(page).map(text), [3, 4, 5].map(node => `Mistake ${node} of 1. d4 Nf6`));
  assert.equal(at(page), "1…Nf6 Opening d4 Nf6 5 games Weak score 40%");
  let scrolled = 0;
  $("op-board").scrollIntoView = ({ block }) => { scrolled += block === "nearest"; };
  await page.press(leaks(page)[1]);
  assert.deepEqual([at(page), arrows(page), scrolled], ["1. d4 Nf6", [["c1g5", "played", 14], ["c2c4", "green", 14]], 1]);
  assert.match(text($("op-detail")), /Mistake 4 of 1\. d4 Nf6 ?First this → then that ?Mistake 5/);
  assert.deepEqual(leaks(page).map(el => el.getAttribute("aria-current")), [null, "true", null]);
  assert.equal(focused(page), leaks(page)[1].dataset.key);
  // Left closes the mistake first, and Right waits for that.
  await page.key("ArrowLeft");
  assert.equal(at(page), "1…Nf6 Opening d4 Nf6 5 games Weak score 40%");
  assert.doesNotMatch(text($("op-detail")), /First this/);
  await page.key("ArrowLeft");
  assert.equal(shown(page), pawn.fen);
  // A weak line without such a mistake has none, and neither has a line that is not weak.
  await page.press(tile(page, closed));
  assert.deepEqual(leaks(page), []);
  await page.press(tile(page, gambit));
  assert.deepEqual(leaks(page).map(text), ["Mistake 2 of 1. d4 d5 2. c4 e6"]);
  // It can be deeper than the line. The words above the board are about the board, the others about the line.
  assert.deepEqual([text($("op-side")), text($("op-last")), text($("op-heading"))], ["Black to move", "Last move 2.c4", "Black's replies"]);
  await page.press(leaks(page)[0]);
  assert.deepEqual([shown(page), at(page)], [declined.fen, "1. d4 d5 2. c4 e6"]);
  assert.deepEqual([text($("op-side")), text($("op-last")), text($("op-heading"))], ["White to move", "", "Black's replies"]);
  assert.deepEqual(plain(board.lastMove), ["e7", "e6"]);
  await page.key("ArrowRight");
  assert.equal(at(page), "1. d4 d5 2. c4 e6");
}

// The other colour has its own lines. The page goes to its first one and asks for nothing. Without a draw there is room for the
// number of games.
{
  const page = await start();
  const { $, board } = page;
  page.asked(url());
  await page.press(tile(page, closed));
  await page.press($("openings-side").children[1]);
  assert.equal(board.seen, board.shapes);
  assert.deepEqual(pressed(page, "openings-side"), ["Black"]);
  assert.equal(at(page), "1.e4 Opening e4 5 games score 40%");
  assert.equal(text($("openings-results")), "6 games · 3 won · 3 lost");
  assert.deepEqual([board.orientation, text($("op-heading")), text($("op-side"))], ["black", "Your moves", "Black to move"]);
  assert.deepEqual([told($("op-weakest")), told($("op-practise"))], [null, null]);
  await page.press("op-start");
  assert.deepEqual([text($("op-heading")), arrows(page)], ["White's replies", [["e2e4", "paleGrey", 11]]]);
  assert.deepEqual(page.asked(url()), []);
  await page.press($("openings-side").children[0]);
  assert.equal(shown(page), pawn.fen);
  await page.press("tab-games");
  await page.press("mode-openings");
  assert.equal(focused(page), "openings-side-white");
}

// A colour can have no games, or no line that repeats. The lists below are about both colours and stay.
{
  const page = await start({ "/api/insights/openings": { ...answer, sides: { white, black: null } } });
  const { $, board } = page;
  await page.press($("openings-side").children[1]);
  assert.deepEqual([at(page), told($("op-next")), told($("op-detail")), text($("openings-results"))], ["", null, null, ""]);
  assert.deepEqual([shown(page), board.orientation, arrows(page)], [position.fen(), "black", []]);
  assert.deepEqual([$("op-start").disabled, $("op-back").disabled], [true, true]);
  assert.match(text($("openings-body")), /^No game with this colour matches the filter\./);
  assert.equal(lists(page).length, 3);
  await page.key("ArrowLeft");
  assert.equal(at(page), "");

  const single = await start({ "/api/insights/openings": { ...answer, sides: { white: colour([1, 0, 1], []), black: null } } });
  assert.equal(at(single), "Start position 2 games Few games so far score 50%");
  assert.deepEqual(tiles(single), ["No line repeats often enough for a tree yet."]);
  assert.equal(text(single.$("op-others")), "");
}

// Games of another class or period: a new request, a new page from its first line, and the class is remembered.
{
  const saved = {};
  const page = await start({}, { saved });
  const { $, board } = page;
  await page.press(tile(page, closed));
  page.answers["/api/insights/openings"] = { games: 0, filter: "blitz only" };
  await page.choose("openings-class", "blitz");
  assert.equal(page.asked(url(0, "blitz")).length, 1);
  assert.deepEqual([text($("openings-choice")), saved.openingsTimeClass], ["Blitz · All time", "blitz"]);
  assert.equal(text($("openings-scope")), "No games match: blitz only.");
  assert.deepEqual([text($("openings-body")), at(page), told($("op-next")), told($("op-detail"))], ["", "", null, null]);
  page.answers["/api/insights/openings"] = answer;
  await page.choose("openings-period", "30");
  assert.equal(page.asked(url(30, "blitz")).length, 1);
  assert.equal(text($("openings-choice")), "Blitz · Last 30 days");
  assert.equal(shown(page), pawn.fen);
  const again = await start({}, { saved });
  assert.equal(text(again.$("openings-choice")), "Blitz · All time");

  // Nothing is left of the way ahead, nor of the way back from the weakest line.
  const walk = await start();
  await walk.press(tile(walk, closed));
  await walk.press("op-weakest");
  await walk.press("op-back");
  await walk.press(tile(walk, others[1]));
  await walk.press("op-back");
  await walk.choose("openings-period", "30");
  await walk.key("ArrowRight");
  assert.equal(shown(walk), closed.fen);
  await walk.press("op-back");
  await walk.press(tile(walk, knight));
  await walk.press("op-weakest");
  assert.equal(shown(walk), pawn.fen);
}

// A browser fills in the lists as they were before a reload. They show what the page asks for.
{
  const page = await start({}, { saved: { openingsTimeClass: "blitz" }, restore: ({ $ }) => {
    $("openings-class").value = "rapid";
    $("openings-period").value = "30";
  } });
  assert.deepEqual(["openings-class", "openings-period"].map(id => page.$(id).value), ["blitz", "0"]);
  assert.equal(page.asked(url(0, "blitz")).length, 1);
  assert.equal(text(page.$("openings-choice")), "Blitz · All time");
}

// The list of the two choices closes as the one of the difficulty does.
{
  const page = await start();
  const menu = page.$("openings-filter");
  menu.open = true;
  await page.press("op-back");
  assert.equal(menu.open, false);
  menu.open = true;
  page.$("openings-period").focus();
  assert.equal(page.document.activeElement.fire("keydown", { key: "Escape" }).defaultPrevented, true);
  assert.deepEqual([menu.open, focused(page)], [false, "openings-choice"]);
  assert.equal(page.document.activeElement.fire("keydown", { key: "Escape" }).defaultPrevented, false);
  menu.open = true;
  page.history.back();
  await page.pass(100);
  assert.deepEqual([page.$("openings-view").shown, menu.open], [false, false]);
}

// While the first answer is on its way the page says so. An answer for an older choice does not replace a newer one.
{
  const page = await start();
  const { $ } = page;
  const slow = page.hold(url(30));
  page.answers["/api/insights/openings"] = { games: 0, filter: "too late" };
  await page.choose("openings-period", "30");
  page.answers["/api/insights/openings"] = answer;
  assert.equal(text($("openings-scope")), "Reading your openings… the first load takes a few seconds.");
  assert.deepEqual([$("openings-body").getAttribute("aria-busy"), text($("openings-body")), at(page), told($("op-next"))], ["true", "", "", null]);
  await page.press($("openings-side").children[1]);
  assert.equal(text($("openings-scope")), "Reading your openings… the first load takes a few seconds.");
  await page.choose("openings-period", "0");
  assert.equal(at(page), "1.e4 Opening e4 5 games score 40%");
  await slow();
  assert.equal(at(page), "1.e4 Opening e4 5 games score 40%");
  assert.deepEqual([$("openings-body").hasAttribute("aria-busy"), text($("openings-choice"))], [false, "Rapid · All time"]);
}

// A failure is told with a way to try again, which leads to the same place.
for (const failure of [new Error("offline"), { error: "Could not read the games." }]) {
  const page = await start();
  const { $, board } = page;
  await page.press(tile(page, closed));
  await page.press("tab-games");
  page.answers["/api/insights/openings"] = failure;
  await page.press("mode-openings");
  assert.equal(text($("openings-status")), failure.error || "Could not load your openings.");
  assert.deepEqual([text($("openings-scope")), at(page), told($("op-next")), text($("openings-body"))], ["", "", null, "Retry"]);
  const slow = page.hold(url());
  page.answers["/api/insights/openings"] = answer;
  await page.press($("openings-body").children[0]);
  assert.deepEqual([text($("openings-status")), text($("openings-body"))], ["", ""]);
  assert.match(text($("openings-scope")), /^Reading your openings/);
  await slow();
  assert.equal(shown(page), closed.fen);
}

// Whoever chooses something else after a failure starts at its first line, also when that has the old place too.
{
  const both = [...black.tree, place("d4", [2, 0, 1], { side: "black", children: [place("d4 d5", [2, 0, 1], { side: "black" })] })];
  const answers = { "/api/insights/openings": { ...answer, sides: { white, black: { ...black, tree: both } } } };
  for (const [choose, first] of [
    [page => page.choose("openings-period", "30"), pawn], [page => page.choose("openings-class", "blitz"), pawn],
    [async page => {
      await page.press(page.$("openings-side").children[1]);
      await page.press(page.$("openings-body").children[0]);
    }, both[0]],
  ]) {
    const page = await start(answers);
    await page.press(tile(page, closed));
    await page.press("tab-games");
    page.answers["/api/insights/openings"] = new Error("offline");
    await page.press("mode-openings");
    Object.assign(page.answers, answers);
    await choose(page);
    assert.equal(shown(page), first.fen);
  }
}

// The way back can lead to a page with another choice. Its place, height and focus wait for the answer.
{
  const page = await start();
  const { $ } = page;
  await page.press(tile(page, closed));
  page.window.scrollTo(0, 700);
  await page.press("tab-games");
  await page.press("mode-openings");
  await page.choose("openings-class", "blitz");
  const slow = page.hold(url());
  for (const _ of [1, 2]) {
    page.history.back();
    await page.pass(100);
  }
  assert.deepEqual([at(page), text($("openings-choice"))], ["", "Rapid · All time"]);
  await slow();
  await page.pass(100);
  assert.deepEqual([shown(page), page.window.scrollY, focused(page)], [closed.fen, 700, "reply-" + gambit.moves]);
}

// Another screen in between: the same choice, colour and place, the same open mistake and the same way ahead. The page shows
// what it knows at once and asks again.
{
  const page = await start();
  const { $, board } = page;
  await page.choose("openings-period", "30");
  await page.press(tile(page, closed));
  await page.press("op-weakest");
  await page.press(leaks(page)[0]);
  const card = $("openings-body").querySelector(".op-best");
  card.open = true;
  page.asked(url(30));
  page.window.scrollTo(0, 700);
  await page.press("tab-games");
  const slow = page.hold(url(30));
  await page.press("mode-openings");
  for (const answered of [noop, slow]) {
    await answered();
    // The lists stay while the board is measured, else the page gets short and the reader loses the place.
    assert.deepEqual([page.window.scrollY, focused(page), board.below > 3], [700, leaks(page)[0].dataset.key, true]);
    assert.equal(at(page), "1. d4 Nf6");
    assert.deepEqual(leaks(page).map(el => el.getAttribute("aria-current")), ["true", null, null]);
    assert.deepEqual($("openings-body").querySelectorAll(".op-best").map(el => el.open), [true, ...Array(7).fill(false)]);
    assert.equal(text($("openings-choice")), "Rapid · Last 30 days");
  }
  assert.equal(page.asked(url(30)).length, 1);
  await page.press("op-weakest");
  assert.equal(shown(page), closed.fen);

  await page.press("op-start");
  await page.press(tile(page, pawn));
  await page.press(tile(page, others[2]));
  await page.press("op-back");
  await page.press("tab-games");
  page.history.back();
  await page.pass(100);
  assert.equal(shown(page), pawn.fen);
  await page.key("ArrowRight");
  assert.equal(shown(page), others[2].fen);

  // What was pressed while the new answer was on its way counts.
  await page.press("tab-games");
  const late = page.hold(url(30));
  await page.press("mode-openings");
  await page.press("op-start");
  await late();
  assert.equal(at(page), "Start position 30 games score 53%");
  assert.equal(focused(page), "reply-d2d4");

  // The way ahead can be missing in the new answer.
  await page.press(tile(page, pawn));
  await page.press(tile(page, others[1]));
  await page.press("op-back");
  await page.press("tab-games");
  page.answers["/api/insights/openings"] = { ...answer, sides: { black, white: { ...white, tree: [{ ...pawn, children: [closed, knight] }] } } };
  await page.press("mode-openings");
  await page.key("ArrowRight");
  assert.equal(shown(page), closed.fen);
}

// Practise starts a run of the cards of this place, and Back leads to the same place with the count of now.
{
  const page = await start();
  const { $, board } = page;
  await page.press(tile(page, closed));
  await page.press("op-practise");
  assert.equal($("openings-view").shown, false);
  assert.deepEqual(plain(page.history.state.branch), { side: "white", moves: closed.moves, label: "1. d4 d5", total: 5, done: 0 });
  assert.equal(page.asked("/api/puzzle/next?source=your_games&side=white&moves=d2d4%2Cd7d5").length, 1);
  const fewer = place("d4 d5", [3, 2, 4], { positions: 4, children: [gambit] });
  page.answers["/api/insights/openings"] = {
    ...answer, sides: { black, white: { ...white, tree: [{ ...pawn, children: [fewer, knight, ...others] }] } },
  };
  await page.press("task-back");
  assert.deepEqual([shown(page), told($("op-practise"))], [closed.fen, "Practise 4 positions"]);
}

// Without Stockfish no line has a button to practise. A place without cards has none either.
{
  const page = await start({ "/api/puzzle/config": { enabled: true, has_engine: false } });
  assert.equal(told(page.$("op-practise")), null);
  const engine = await start();
  await engine.press(tile(engine, others[0]));
  assert.equal(told(engine.$("op-practise")), null);
}

// Open leads to the last game of the place. When it cannot be opened the page says so.
{
  const page = await start();
  const open = page.$("op-detail").querySelector("button");
  assert.deepEqual([text(open), open.getAttribute("aria-label")], ["Open", "Open game at 1. d4"]);
  await page.press(open);
  assert.match(text(page.$("openings-status")), /^Could not open that game here/);
  page.answers["/api/history"] = { games: [{ game_id: "game-1", reviewed_side: "white", has_pgn: true, pgn: "1. d4 d5" }] };
  const slow = page.hold("/api/history");
  await page.press(open);
  assert.equal(text(page.$("openings-status")), "");
  // Whoever goes on before the game is there stays here.
  await page.press(tile(page, closed));
  await slow();
  await page.pass(100);
  assert.deepEqual([page.document.body.dataset.view, shown(page)], ["openings", closed.fen]);
  await page.press("op-back");
  await page.press(page.$("op-detail").querySelector("button"));
  assert.equal(page.document.body.dataset.view, "review");
  await page.press("task-back");
  assert.deepEqual([page.document.body.dataset.view, shown(page), focused(page)], ["openings", pawn.fen, "open-game-1-white-1"]);
  page.answers["/api/history"] = { games: [] };
  await page.press(page.$("op-detail").querySelector("button"));
  assert.match(text(page.$("openings-status")), /^Could not open that game here/);
  await page.press(tile(page, closed));
  assert.equal(text(page.$("openings-status")), "");
}

// A server that is older than the page has no short moves, no scores and no weakest line. The page leaves out what it does not know.
{
  const older = node => Array.isArray(node) ? node.map(older) : node && typeof node === "object" ? Object.fromEntries(
    Object.entries(node).filter(([key]) => !["move", "wins", "draws", "losses", "score", "few", "weakest"].includes(key))
      .map(([key, value]) => [key, older(value)])) : node;
  const page = await start({ "/api/insights/openings": older(answer) });
  const { $ } = page;
  assert.deepEqual([at(page), text($("openings-results"))], ["1. d4 Opening d4 26 games", ""]);
  assert.deepEqual(tiles(page), ["1...d5 9 games", "1...Nf6 5 games Weak", "1...f5 3 games", "1...e6 3 games", "1...c5 3 games"]);
  assert.deepEqual([told($("op-weakest")), told($("op-practise"))], [null, "Practise 9 positions"]);
  await page.press("op-start");
  assert.deepEqual([at(page), text($("op-others"))], ["Start position", ""]);
  assert.deepEqual(arrows(page), [["d2d4", "paleGrey", 4], ["c2c4", "paleGrey", 4]]);
  assert.doesNotMatch(text($("openings-view")), /undefined|NaN|null/);
}
