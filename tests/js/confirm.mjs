import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

const read = name => readFileSync(new URL("../../frontend/" + name, import.meta.url), "utf8");
const html = read("index.html");
const helpers = read("main.js").match(/const COARSE_MQ = .+|export const isCoarsePointer = .+|let boardSizeRoute = .+|(?:export )?function (?:computeDests|turnColor|isPromotion|drawArrows|boardExtras|applyBoardSize|initBoardResizer|observeBoardLayout)\([^]*?\n\}/g);
const training = read("training.js").split('from "/main.js";')[1];
const { Chess, validateFen } = await import("data:text/javascript;base64," + Buffer.from(read("vendor/chess.min.js")).toString("base64"));
const chess = new Chess();
const start = chess.fen();
const noop = () => {};
const tick = () => new Promise(resolve => setImmediate(resolve));
const elements = new Map();
function $(id) {
  if (!elements.has(id)) {
    const tag = html.match(new RegExp('id="' + id + '"([^>]*)>([^<]*)'));
    assert.ok(tag, "missing #" + id);
    elements.set(id, {
      id, hidden: tag[1].includes("hidden"), disabled: tag[1].includes("disabled"), textContent: tag[2],
      parentElement: {}, style: {}, classList: { add: noop, remove: noop, toggle: noop },
      querySelector() { return this; }, querySelectorAll: () => [], cloneNode() { return this; },
      append: noop, replaceChildren: noop, scrollIntoView: noop,
      setAttribute(name, value) { this[name] = value; },
      removeAttribute(name) { delete this[name]; },
      addEventListener(type, handler) { this["on" + type] = handler; },
    });
  }
  return elements.get(id);
}

const coarse = {
  matches: false,
  addEventListener(type, fn) { this["on" + type] = fn; },
  change(matches) { this.matches = matches; this.onchange(this); },
};
const board = {};
const frames = [];
const paint = () => frames.splice(0).forEach(fn => fn());
const surface = $("board");
surface.offsetWidth = 375;
let svh = 844, top = 124, controls = 222, layout;
const size = () => surface.parentElement.style["--board-user"];
surface.getBoundingClientRect = () => ({ left: 12, top: top - ctx.window.scrollY, bottom: top - ctx.window.scrollY + surface.offsetWidth });
const belowBoard = distance => ({ bottom: surface.getBoundingClientRect().bottom + distance });
const files = { offsetHeight: 14, getBoundingClientRect: () => belowBoard(14) };
const wrap = surface.parentElement = {
  contains: el => el === wrap || el === surface,
  addEventListener(type, handler) { this["on" + type] = handler; },
  get clientWidth() { return ctx.window.innerWidth - 12; },
  style: {
    setProperty(name, value) { this[name] = value; },
    removeProperty(name) { delete this[name]; },
  },
};
$("workspace").hidden = false;
$("workspace").style.setProperty = (name, value) => { $("workspace").style[name] = value; };
const clicks = [], posts = [], days = [];
let card, response, now = 0;
const ctx = {
  $, Chess, chess, validateFen, URLSearchParams, AbortSignal, performance: { now: () => now },
  window: {
    innerWidth: 390, scrollY: 0, scrollTo: noop,
    matchMedia(query) { assert.equal(query, "(pointer: coarse)"); return coarse; },
    addEventListener(type, handler) { this["on" + type] = handler; },
  },
  getComputedStyle(el) {
    assert.equal(el, surface.parentElement);
    assert.equal($("workspace").style["--board-extras"], top + "px");
    const room = svh - parseFloat($("workspace").style["--board-extras"]);
    return { maxWidth: size() || room + "px" };
  },
  ResizeObserver: class {
    constructor(callback) { this.callback = callback; }
    observe(el) { if (el === $("puzzle-rail")) layout = this.callback; }
  },
  positionResizer: noop, resetBoardSize: noop, reviewReady: false, openingsMode: false,
  document: {
    body: { classList: { toggle: noop, remove: noop } }, createElement: () => ({}),
    querySelector: () => ({}),
    querySelectorAll(selector) {
      if (!selector.includes("#pz-confirm")) return [];
      return selector.split(", ").map(s => s === "#board coords.files" ? files : $(s.slice(1)));
    },
    addEventListener(type, fn, capture) { if (type === "click") clicks.push({ fn, capture }); },
  },
  ground: {
    state: { dom: { bounds: { clear() { board.bounds = null; } } } },
    set: opts => Object.assign(board, opts), cancelMove: noop, stop: noop, setShapes: noop,
    getKeyAtDomPos([x, y]) {
      assert.equal(confirm.disabled, false, "the page changed before the square was read");
      const at = board.bounds ??= { ...surface.getBoundingClientRect(), width: surface.offsetWidth, height: surface.offsetWidth };
      const file = "abcdefgh"[Math.floor(8 * (x - at.left) / at.width)], rank = "87654321"[Math.floor(8 * (y - at.top) / at.height)];
      return file && rank && file + rank;
    },
    setAutoShapes(shapes) {
      board.bounds ??= { width: surface.offsetWidth, height: surface.offsetWidth };
      if (shapes.length) assert.ok(Number.isFinite(board.bounds.width / board.bounds.height));
      board.shapes = structuredClone(shapes);
    },
    redrawAll() {
      assert.ok(surface.offsetWidth);
      assert.equal(surface.style.visibility, "hidden");
      assert.ok(size());
      assert.equal(board.fen, card.setup_move && !card.active ? card.solve_fen : card.fen);
    },
  },
  setOrient: side => { ctx.orient = side; }, reducedMotion: { matches: true },
  setTimeout: fn => fn(), sleep: noop, requestAnimationFrame: fn => frames.push(fn),
  isPhone: () => true,
  lsGet: noop, lsSet: noop, escapeHtml: String, clearBoardShapes: noop, closeHistoryDrawer: noop, updateTrainingRoute: noop,
  async fetch(url, options) {
    if (url.startsWith("/api/puzzle/next?")) {
      return { ok: !card.error, status: card.error ? 404 : 200, json: () => ({ ...card }) };
    }
    if (url === "/api/puzzle/day" && days.length) return days.shift();
    if (url === "/api/puzzle/current") return { json: () => card };
    if (!options) return { json: () => ({}) };
    posts.push([url, options.method, JSON.parse(options.body)]);
    return { json: () => response };
  },
};
runInNewContext((helpers.join("\n") + "\n" + training).replace(/^export /gm, "") + `
  initTraining();
  initBoardResizer();
  observeBoardLayout();
  for (const source of ["lichess", "defense", "your_games", "scan", "safety", "lines", "endgame"]) sources.set(source, {});
  setPuzzleConfig({ enabled: true, has_engine: true });
`, ctx);

ctx.renderDailyStreak(1);
assert.equal($("today-streak").hidden, false);
assert.equal($("today-streak").querySelector("strong").textContent, "1-day training streak");
ctx.renderDailyStreak(0);
assert.equal($("today-streak").hidden, true);

const confirm = $("pz-confirm");
Object.defineProperty(confirm, "offsetHeight", { get: () => confirm.hidden || $("pz-ghosts").hidden ? 0 : 44 });
confirm.getBoundingClientRect = () => belowBoard(controls);
Object.defineProperty($("pz-next"), "offsetHeight", { get: () => $("pz-result").hidden ? 0 : 52 });
$("pz-next").getBoundingClientRect = () => belowBoard(114);
const move = "/api/puzzle/move", answer = "/api/puzzle/answer";
const reply = { correct: true, is_complete: false, opponent_reply_uci: "e7e5" };
const solved = { correct: true, is_complete: true };
const done = { phase: "done", ok: true, headline: "Right.", marks: { squares: [] }, line: { ucis: [] } };
async function enter(source, fields = {}) {
  card = { id: source, source, fen: start, side_to_move: "white", ...fields };
  ctx.route = ctx.trainingChoice(source);
  const loading = ctx.setPuzzleMode(true, ctx.route);
  assert.equal(surface.style.visibility, "hidden");
  await loading;
  assert.equal(surface.style.visibility, "hidden");
  paint();
  assert.equal(surface.style.visibility, "");
  assert.equal($("pz-ghosts").hidden, false);
  assert.equal($("pz-endgame-help").hidden, source !== "endgame" || !fields.tip);
  assert.equal(confirm.hidden, !coarse.matches);
  assert.equal(confirm.disabled, true);
  assert.equal(confirm.textContent, "Confirm");
}
function click(id, target = $(id), at = {}) {
  const event = { target, ...at };
  for (const listener of clicks) if (listener.capture) listener.fn(event);
  if (target !== wrap) $(id).onclick?.(event);
  if (wrap.contains(target)) wrap.onclick?.(event);
  for (const listener of clicks) if (!listener.capture) listener.fn(event);
}
async function pending(label) {
  await tick();
  assert.equal(surface.style.visibility, "");
  assert.deepEqual(posts, []);
  assert.equal($("pz-ghosts").hidden, false);
  assert.equal(confirm.hidden, false);
  assert.equal(confirm.disabled, !label);
  assert.equal(confirm.textContent, label ? "Confirm " + label : "Confirm");
}
async function submit(result, expected) {
  response = result;
  click("pz-confirm");
  click("pz-confirm");
  await tick();
  assert.deepEqual(posts.splice(0), [expected]);
  assert.equal(confirm.disabled, true);
  assert.equal($("board").inert, false);
  assert.equal(surface.style.visibility, "");
}
async function pressShowIt() {
  click("pz-solution");
  if (coarse.matches) {
    await pending("Show it");
    click("pz-confirm");
  }
  await tick();
}

// A card finishes loading while the workspace has no width.
surface.offsetWidth = 0;
await enter("scan");
assert.equal($("workspace").style["--board-extras"], undefined);
assert.deepEqual(board.bounds, { width: 0, height: 0 });

// The first played-move arrow needs fresh bounds before the resize observer runs.
surface.offsetWidth = 375;
await enter("your_games", { played_uci: "e2e4" });
assert.deepEqual(board.shapes, [{ orig: "e2", dest: "e4", brush: "grey" }]);

// The card fits the width, then a rotation makes height the limit. Toolbar movement alone does nothing.
coarse.change(true);
await enter("scan");
assert.equal(size(), "378px");
svh = 667;
ctx.window.onresize();
assert.equal(size(), "378px");
ctx.window.scrollY = 60;
ctx.window.innerWidth = 375;
ctx.window.onresize();
assert.equal(size(), "313px");
ctx.window.scrollY = 0;

// Status text, confirmation and the result change the rail height on the same card.
controls += 20;
ctx.pzStatus("Try again.");
layout();
assert.equal(size(), "313px");
click("pz-scan-yes");
layout();
assert.equal(size(), "313px");
await submit({ ok: true, tries: [], chips: [] }, [answer, "POST", { id: "scan", call: "tactic" }]);
controls = 0;
layout();
ctx.window.onresize();
assert.equal(size(), "313px");
svh = 600;
ctx.window.innerWidth = 393;
ctx.window.onresize();
assert.equal(size(), "354px");

// Rotation on a drill result sets the size for Next and Previous too.
controls = 222;
card = { ...card, id: "next" };
click("pz-next");
await tick();
paint();
assert.equal(size(), "354px");
click("pz-prev");
assert.equal(size(), "354px");

// A taller header on the next Tactics card cannot resize the board, even while hidden.
svh = 710;
await enter("lichess");
assert.equal(size(), "356px");
card = { ...card, id: "next" };
click("pz-skip");
await tick();
top = 204;
layout();
assert.equal(size(), "356px");
paint();
assert.equal(size(), "356px");

// Defense also serves Lichess cards. Its first header changes between layout and paint.
ctx.route = ctx.trainingChoice("defense");
card = { ...card, id: "defense", trained_themes: ["defensiveMove"] };
top = 154;
await ctx.setPuzzleMode(true, ctx.route);
layout();
assert.equal(size(), "326px");
top = 204;
paint();
assert.equal(size(), "276px");
svh = 770;
ctx.window.onresize();
assert.equal(size(), "276px");
ctx.window.innerWidth = 375;
ctx.window.onresize();
assert.equal(size(), "336px");

// A repeated mistake can push the board down while open, but its size stays fixed.
const badge = $("pz-source-badge");
const classes = new Set();
badge.classList.remove = name => classes.delete(name);
badge.classList.toggle = (name, on = !classes.has(name)) => {
  if (on) classes.add(name);
  else classes.delete(name);
  return on;
};
badge.prepend = (title, space) => { badge.textContent = title.textContent + space + badge.textContent; };
await enter("your_games", {
  game_id: "game", reviewed_side: "white", badge: { black: "X", speed: "rapid", date: "2026-12-10" },
  win_drop: 23, games: 4, dates: ["2026-11-20", "2026-11-27", "2026-12-03", "2026-12-10"],
});
assert.equal(badge.hidden, false);
assert.equal(badge.textContent, "vs X · 2026-12-10 · cost −23% win chance · " +
  "same mistake in 4 games: 2026-11-20, 2026-11-27, 2026-12-03, 2026-12-10");
assert.equal(classes.has("expanded"), false);
assert.equal(badge["aria-expanded"], "false");
const before = [size(), $("workspace").style["--board-extras"]];
for (const expanded of [true, false, true]) {
  click(badge.id);
  top = expanded ? 244 : 204;
  layout();
  assert.equal(classes.has("expanded"), expanded);
  assert.equal(badge["aria-expanded"], String(expanded));
  assert.deepEqual([size(), $("workspace").style["--board-extras"]], before);
}
card = { ...card, id: "next", games: 1 };
click("pz-skip");
assert.equal(badge.hidden, true);
assert.equal(classes.has("expanded"), false);
assert.equal(badge["aria-expanded"], "false");
await tick();
paint();
assert.equal(badge.hidden, false);
assert.equal(badge.textContent, "vs X · 2026-12-10 · cost −23% win chance");
assert.equal(classes.has("expanded"), false);
assert.equal(badge["aria-expanded"], "false");

// A new visit uses the 80% floor until the board alone needs the entire remaining height.
svh = 600;
top = 124;
await enter("scan");
assert.equal(size(), "300px");
await ctx.setPuzzleMode(false);
svh = 350;
await enter("scan");
assert.equal(size(), "226px");

// Defense has a sentence above the board. On a very short screen its board gives way down to 70%.
controls = 126;
svh = 560;
for (const [activity, fields, header, px] of [
  ["lichess", {}, 131, "300px"], ["defense", { source: "lichess", trained_themes: ["defensiveMove"] }, 165, "263px"],
]) {
  top = header;
  await enter(activity, fields);
  assert.equal(size(), px, activity);
}
controls = 222;
svh = 770;
top = 183;
ctx.window.innerWidth = 393;
await enter("scan");
assert.equal(size(), "357px");
coarse.change(false);

// In Tactics the label tells an own card from the others. In From your games every card is one.
const own = { source: "your_games", game_id: "game", reviewed_side: "black", badge: { white: "X", speed: "rapid" } };
for (const [activity, fields, text] of [
  ["lichess", { badge: {} }, ""],
  ["lichess", own, "From your game vs X"], ["your_games", own, "vs X"], ["your_games", { ...own, badge: {} }, ""],
]) {
  await enter(activity, fields);
  assert.deepEqual([badge.hidden, badge.textContent], [!text, text]);
}

// A drill says that its card is from a game, and nothing about a card without one.
const source = $("pz-game-source");
source.replaceChildren = () => { source.textContent = ""; };
source.append = part => { source.textContent += part.textContent; };
for (const [game_id, text] of [["game", "From your game"], [undefined, ""]]) {
  await enter("scan", { game_id });
  assert.deepEqual([source.hidden, source.textContent], [!game_id, text]);
}

// A fine pointer posts directly. Keep the actual requests for comparison on touch.
await enter("lichess");
response = reply;
await ctx.onPuzzleMove("e2", "e4");
const desktopMove = posts[0];
assert.deepEqual(posts.splice(0), [[move, "POST", { id: "lichess", uci: "e2e4" }]]);
const safety = { fen: "7k/8/8/8/8/8/Rp6/7K w - - 0 1", move: "a2a1", move_san: "Ra1" };
await enter("safety", safety);
response = done;
click("pz-safety-safe");
await tick();
const desktopButton = posts[0];
assert.deepEqual(posts.splice(0), [[answer, "POST", { id: "safety", call: "safe", square: null }]]);
await enter("lichess");
const hint = ["/api/puzzle/hint", "POST", { id: "lichess" }];
const giveup = ["/api/puzzle/giveup", "POST", { id: "lichess" }];
response = { from_square: "d2" };
for (const [activity, note] of [["your_games", "."], ["lichess", " (now unrated)."]]) {
  await enter(activity);
  click("pz-hint");
  await tick();
  assert.deepEqual(posts.splice(0), [[hint[0], "POST", { id: activity }]]);
  assert.equal($("pz-status").textContent, "Hint: move the piece on d2" + note);
}
response = { solution_uci: ["e2e4"] };
click("pz-solution");
await tick();
assert.deepEqual(posts.splice(0), [giveup]);

// From your games: a wrong move the player has played before says so.
const retry = " Try another move.";
for (const [played_uci, repeat, text] of [
  ["d2d4", "You played this in the game too.", "You played this in the game too." + retry],
  ["e2e4", "You tried this on 9 Dec too.", "You tried this on 9 Dec too." + retry],
  ["e2e4", null, "Still drops too much — try another move."],
]) {
  await enter("your_games", { solve_fen: start, played_uci });
  response = { correct: false, source: "your_games", repeat };
  await ctx.onPuzzleMove("d2", "d4");
  assert.deepEqual(posts.splice(0), [[move, "POST", { id: "your_games", uci: "d2d4" }]]);
  assert.equal($("pz-status").textContent, text);
}

// Tactics and Defense: every wrong move shows its clue, and the first one still takes a rated loss off the rating.
for (const [mode, trained_themes] of [["lichess", []], ["defense", ["defensiveMove"]]]) {
  for (const [rated, shown] of [[true, 1488], [false, 1500]]) {
    await enter(mode, { source: undefined, trained_themes });
    ctx.updatePuzzleStats(1500, 3);
    for (const [rating, clue] of [
      [{ rated, rating_after: shown, streak: 0 }, "a check that wins a rook"],
      [null, "a quiet move"],
    ]) {
      response = { correct: false, is_complete: false, can_retry: true, rating, clue };
      await ctx.onPuzzleMove("d2", "d4");
      assert.deepEqual(posts.splice(0), [[move, "POST", { id: mode, uci: "d2d4" }]]);
      assert.equal($("pz-status").textContent, `Not quite. Clue: ${clue}.`);
      assert.equal($("pz-rating").querySelector("b").textContent, shown);
    }
  }
}

// A wrong move later in the line keeps their last reply as the last move.
await enter("lichess");
response = reply;
await ctx.onPuzzleMove("e2", "e4");
response = { correct: false, can_retry: true };
await ctx.onPuzzleMove("g1", "h3");
assert.equal(posts.splice(0).length, 2);
assert.equal($("pz-last").textContent, "e5");
assert.equal($("pz-status").textContent, "Not quite — try again.");

// The line about what had just turned comes with the result, as plain text. A card without it shows nothing there.
ctx.escapeHtml = text => text.replaceAll("<", "&lt;");
for (const [fields, shown] of [
  [{ turned: "Their last move gave you <b>+19</b>." }, /^Their last move gave you &lt;b>\+19&lt;\/b>\.$/],
  [{ turned: null }, /^$/],
]) {
  await enter("your_games", { solve_fen: start });
  response = { ...solved, source: "your_games", ...fields };
  await ctx.onPuzzleMove("e2", "e4");
  assert.equal($("pz-verdict").textContent, "✓ Better than your game move!");
  assert.match($("pz-theme").innerHTML, shown);
  await enter("your_games", { solve_fen: start });
  response = { solution_uci: ["e2e4"], solution_san: ["e4"], ...fields };
  $("pz-theme").innerHTML = "the card before";
  click("pz-solution");
  await tick();
  assert.match($("pz-theme").innerHTML, shown);
  assert.equal(posts.splice(0).length, 2);
}
ctx.escapeHtml = String;

// The board stays moved and locked until a click cancels or confirms each user move.
await enter("lichess");
coarse.change(true);
ctx.onPuzzleMove("e2", "e4");
await pending("e4");
coarse.change(false);
assert.equal(confirm.hidden, true);
assert.equal(board.fen, start);
coarse.change(true);
click("pz-confirm");
await pending();
for (const target of ["board", "task-title"]) {
  ctx.onPuzzleMove("e2", "e4");
  await pending("e4");
  assert.notEqual(board.fen, start);
  assert.equal(board.movable.color, undefined);
  assert.deepEqual([...board.lastMove], ["e2", "e4"]);
  click(target);
  await pending();
  assert.equal(board.fen, start);
  assert.equal(board.lastMove, undefined);
  assert.equal(board.movable.color, "white");
}
ctx.onPuzzleMove("e2", "e4");
await pending("e4");
await submit(reply, desktopMove);
assert.equal(board.movable.color, "white");
const afterReply = board.fen;
ctx.onPuzzleMove("g1", "f3");
await pending("Nf3");
ctx.onPuzzleSquare("f3");
await pending();
assert.equal(board.fen, afterReply);
assert.equal(board.lastMove.join(""), "e7e5");
ctx.onPuzzleMove("g1", "f3");
await pending("Nf3");
await submit(solved, [move, "POST", { id: "lichess", uci: "g1f3" }]);
assert.equal($("pz-ghosts").hidden, true);

// Dismissing either action leaves the puzzle playable and eligible for a clean solve.
for (const [id, label] of [["pz-hint", "Hint"], ["pz-solution", "Show solution"]]) {
  await enter("lichess");
  ctx.pzStatus("Your move.");
  click(id);
  await pending(label);
  assert.equal($(id)["aria-pressed"], "true");
  assert.equal(surface.inert, true);
  click(id);
  await pending();
  assert.equal($(id)["aria-pressed"], undefined);
  assert.equal(surface.inert, false);
  assert.equal(board.movable.color, "white");
  assert.deepEqual(board.shapes, []);
  assert.equal($("pz-status").textContent, "Your move.");
  ctx.onPuzzleMove("e2", "e4");
  await pending("e4");
  await submit(solved, desktopMove);
  assert.equal(ctx.trainingSnapshot().result.data._outcome, "solved_first_try");
}

// Switching from Hint to Show solution sends only the confirmed giveup.
await enter("lichess");
click("pz-hint");
await pending("Hint");
click("pz-solution");
await pending("Show solution");
assert.equal($("pz-hint")["aria-pressed"], undefined);
await submit({ solution_uci: ["e2e4"] }, giveup);

// A miss in Defense or From your games leaves a fresh confirmation for the retry.
for (const source of ["defense", "your_games"]) {
  await enter(source, source === "defense" ? { source: "lichess", trained_themes: ["defensiveMove"] } : { solve_fen: start });
  ctx.onPuzzleMove("d2", "d4");
  await pending("d4");
  await submit({ correct: false, source: card.source }, [move, "POST", { id: source, uci: "d2d4" }]);
  assert.equal(board.fen, start);
  ctx.onPuzzleMove("e2", "e4");
  await pending("e4");
  await submit(solved, [move, "POST", { id: source, uci: "e2e4" }]);
  assert.equal($("pz-verdict").className, "pz-verdict part");
}

// A complete answer posts on the first tap. Neither a second tap while waiting nor review posts again.
for (const [id, expected, fields] of [
  ["pz-safety-safe", desktopButton, safety],
  ["pz-scan-no", [answer, "POST", { id: "scan", call: "no_tactic" }], {}],
]) {
  await enter(expected[2].id, fields);
  let release;
  response = new Promise(resolve => { release = resolve; });
  click(id);
  await tick();
  assert.deepEqual(posts, [expected]);
  assert.equal($(id)["aria-pressed"], undefined);
  assert.equal(confirm.disabled, true);
  click(id);
  const day = { text: "Today 3/10 · right first try 2/3" };
  release({ ...done, tries: [], chips: [], day });
  await tick();
  assert.equal($("pz-verdict").textContent, done.headline);
  assert.equal($("pz-quiz-day").textContent, day.text);
  assert.equal($("pz-ghosts").hidden, true);
  click(id);
  card = { ...card, id: "next" };
  click("pz-next");
  assert.equal(surface.style.visibility, "hidden");
  await tick();
  paint();
  assert.equal(surface.style.visibility, "");
  assert.equal($("pz-prev").hidden, false);
  click("pz-prev");
  await tick();
  assert.equal(ctx.trainingSnapshot().result.data._outcome, "solved_first_try");
  assert.equal($("pz-verdict").textContent, done.headline);
  assert.equal($("pz-quiz-day").textContent, day.text);
  assert.deepEqual(posts.splice(0), [expected]);
}

// No tactic cancels a pending Tactic instead of also sending it. The detector found nothing in this position.
await enter("scan");
assert.equal($("pz-prompt-line").textContent, "Do you have a tactic?");
click("pz-scan-yes");
await pending("Tactic");
response = { ok: true, tries: [], odds: "", chips: [
  { name: "line", label: "On one line", detector: false, finds: [], text: "" },
] };
click("pz-scan-no");
click("pz-confirm");
await tick();
assert.deepEqual(posts.splice(0), [[answer, "POST", { id: "scan", call: "no_tactic" }]]);
assert.equal($("pz-scan-yes")["aria-pressed"], undefined);
assert.equal(surface.inert, false);
assert.match($("pz-quiz-result").innerHTML, /No conditions detected\./);
assert.doesNotMatch($("pz-quiz-result").innerHTML, /data-scan-chip|On one line/);

// Tactic still waits for confirmation before line play.
await enter("scan", { solve_fen: start });
assert.equal($("pz-scan-yes")["aria-pressed"], "false");
click("pz-scan-yes");
await pending("Tactic");
assert.equal($("pz-scan-yes")["aria-pressed"], "true");
await submit({ phase: "line", odds: "" }, [answer, "POST", { id: "scan", call: "tactic" }]);
assert.equal($("pz-scan-yes")["aria-pressed"], undefined);
ctx.onPuzzleMove("e2", "e4");
await pending("e4");
await submit({ ...solved, result: { ok: true, tries: [], odds: "", chips: [
  { name: "loose", label: "Loose and attacked", detector: true, finds: [["b8"]], text: "knight b8" },
  { name: "line", label: "On one line", detector: false, finds: [], text: "" },
] } }, [move, "POST", { id: "scan", uci: "e2e4" }]);
assert.match($("pz-quiz-result").innerHTML, /Conditions in their position.*data-scan-chip="loose".*Loose and attacked.*knight b8/);
assert.doesNotMatch($("pz-quiz-result").innerHTML, /On one line|No conditions detected|You [✓–]|Detector [✓–]/);
click("pz-quiz-result", { closest: () => ({ dataset: { scanChip: "loose" } }) });
assert.deepEqual(board.shapes, [{ orig: "b8", brush: "yellow" }]);

// The same button reveals the line only after confirmation.
await enter("scan", { solve_fen: start });
click("pz-scan-yes");
await submit({ phase: "line", odds: "" }, [answer, "POST", { id: "scan", call: "tactic" }]);
click("pz-solution");
await pending("Show line");
await submit({ result: { ok: false, tries: [], chips: [] } }, ["/api/puzzle/giveup", "POST", { id: "scan" }]);

// A right No tactic goes on when the game move was bad: the player says what to play instead.
{
  const status = $("pz-status"), result = $("pz-quiz-result"), question = "Right, no tactic. So what do you play?";
  const showIt = ["/api/puzzle/giveup", "POST", { id: "scan" }], escapeHtml = ctx.escapeHtml;
  const offline = { then: (_, reject) => reject(new Error("offline")) };
  ctx.escapeHtml = text => String(text).replaceAll("<", "&lt;");
  for (const { side, sans, setup, last, played: [from, to, san], engine: [orig, dest, engineSan], bad, best, tries } of [
    {
      side: "white", sans: ["e4", "e5", "Nf3", "Nc6"], setup: ["b8", "c6"], last: "2…Nc6", played: ["f1", "c4", "Bc4"], engine: ["f1", "b5", "Bb5"],
      bad: "Bc4 loses 14% win chance after Nf6. The engine plays Bb5.", best: "The engine plays Bb5.",
      tries: [{ text: "Nxe5: loses your knight for their pawn", ucis: ["f3e5", "c6e5"], sans: ["Nxe5", "Nxe5"] }],
    },
    {
      side: "black", sans: ["e4", "e5", "Nf3"], setup: ["g1", "f3"], last: "2.Nf3", played: ["g8", "f6", "Nf6"], engine: ["b8", "c6", "Nc6"],
      bad: "Nf6 loses 14% win chance after Nxe5. The engine plays Nc6.", best: "The engine plays Nc6.", tries: [],
    },
  ]) {
    const game = new Chess(), other = side === "white" ? "black" : "white";
    for (const move of sans.slice(0, -1)) game.move(move);
    const fields = { fen: game.fen(), side_to_move: side, setup_move: setup.join(""), setup_san: sans.at(-1), ply: sans.length + 1 };
    game.move(sans.at(-1));
    fields.solve_fen = game.fen();
    const legal = game.moves({ verbose: true }).map(m => m.lan);
    const ask = { phase: "prove", fen: game.fen(), legal_moves: legal, prompt: question };
    const right = {
      phase: "done", ok: true, outcome: "correct_no", headline: "Right: no tactic here", proof_note: null, tries, tries_shown: 3,
      chips: [], odds: "", day: { text: "Today 1/10 · right first try 1/1" },
    };
    const noted = text => ({ ...right, proof_note: text, best: { ucis: [orig + dest], sans: [engineSan] } });
    const day = { text: "Today 0/10" };

    async function call(response_, fresh = () => enter("scan", { ...fields, day })) {
      await fresh();
      response = response_;
      click("pz-scan-no");
      await tick();
      assert.deepEqual(posts.splice(0), [[answer, "POST", { id: "scan", call: "no_tactic" }]]);
    }
    function asking(text = "") {
      assert.equal(board.fen, fields.solve_fen);
      assert.deepEqual([...board.lastMove], setup);
      assert.equal(board.orientation, side);
      assert.equal(board.turnColor, side);
      assert.equal(board.movable.color, side);
      assert.deepEqual([...board.movable.dests].flatMap(([orig, dests]) => dests.map(dest => orig + dest)).sort(), [...legal].sort());
      assert.deepEqual(board.shapes, []);
      assert.equal($("pz-prompt").hidden, false);
      assert.deepEqual(["pz-prompt-line", "pz-prompt-sub"].map(id => $(id).textContent), [question, ""]);
      assert.equal($("pz-side").textContent, side === "white" ? "White to move" : "Black to move");
      assert.equal($("pz-last").textContent, last);
      assert.equal(status.textContent, text);
      assert.deepEqual(["pz-scan-call", "pz-hint", "pz-solution", "pz-skip", "pz-prev"].filter(id => !$(id).hidden), ["pz-solution"]);
      assert.equal($("pz-solution").textContent, "Show it");
      assert.equal($("pz-result").hidden, true);
      assert.equal($("pz-quiz-day").textContent, day.text);
      assert.equal(confirm.disabled, true);
    }
    const open = async fresh => { await call(ask, fresh); asking(); };
    const shown = () => ({
      fen: board.fen, lastMove: board.lastMove && [...board.lastMove], movable: board.movable.color, shapes: board.shapes,
      verdict: $("pz-verdict").textContent, colour: $("pz-verdict").className, day: $("pz-quiz-day").textContent, status: status.textContent,
      hidden: ["pz-prompt", "pz-ghosts", "pz-scan", "pz-result"].map(id => $(id).hidden),
      outcome: ctx.trainingSnapshot().result.data._outcome,
    });
    async function play(response_) {
      const expected = [move, "POST", { id: "scan", uci: from + to }];
      ctx.onPuzzleMove(from, to);
      if (coarse.matches) {
        await pending(san);
        return submit(response_, expected);
      }
      response = response_;
      await tick();
      assert.deepEqual(posts.splice(0), [expected]);
    }

    for (const touching of [false, true]) {
      coarse.change(touching);

      // Without the step the card ends as it always did.
      await call(right);
      const plain = shown(), plainHtml = result.innerHTML;
      assert.deepEqual([plain.verdict, plain.colour, plain.outcome], [right.headline, "pz-verdict ok", "solved_first_try"]);
      assert.deepEqual([plain.movable, plain.day, plain.status], [undefined, right.day.text, ""]);
      assert.deepEqual(plain.hidden, [true, true, true, false]);
      // After the step the same result has the engine's move on the board.
      game.load(fields.solve_fen);
      game.move(engineSan);
      const ended = { ...plain, fen: game.fen(), lastMove: [orig, dest], shapes: [{ orig, dest, brush: "green" }] };

      // The move gets one line on top of the same result. Show it waits while the move is judged.
      await open();
      await ctx.onPuzzleMove(side === "white" ? "a7" : "a2", side === "white" ? "a6" : "a3");
      click("pz-scan-no");
      await tick();
      assert.deepEqual(posts, []);
      asking();
      let release;
      await play(new Promise(resolve => { release = resolve; }));
      assert.equal(status.textContent, "Checking…");
      assert.equal(board.movable.color, undefined);
      click("pz-solution");
      await tick();
      assert.deepEqual(posts, []);
      assert.equal($("pz-result").hidden, true);
      release(noted(bad));
      await tick();
      assert.deepEqual(shown(), ended);
      assert.equal(result.innerHTML, `<p class="pz-scan-reveal">${bad}</p>` + plainHtml);
      await ctx.onPuzzleMove(from, to);
      assert.deepEqual(posts, []);

      // ‹ Previous brings the line back too. The step has no way back to the card before.
      const html = result.innerHTML, next = async () => { click("pz-next"); await tick(); paint(); };
      await next();
      assert.equal($("pz-prompt-line").textContent, "Do you have a tactic?");
      assert.equal(result.hidden, true);
      assert.equal($("pz-prev").hidden, false);
      click("pz-prev");
      assert.equal(result.innerHTML, html);
      assert.equal(result.hidden, false);
      await open(next);

      // The step opens after a call that did not get through at first.
      await call(offline);
      assert.equal(status.textContent, "Couldn't send your call. Try again.");
      await open(noop);

      // Show it ends the step.
      await open();
      response = { solution_uci: [], solution_san: [], result: noted(best + "<") };
      await pressShowIt();
      assert.deepEqual(posts.splice(0), [showIt]);
      assert.deepEqual(shown(), ended);
      assert.equal(result.innerHTML, `<p class="pz-scan-reveal">${best}&lt;</p>` + plainHtml);

      // An engine that fails to judge the move leaves no line.
      await open();
      await play(right);
      assert.deepEqual(shown(), plain);
      assert.equal(result.innerHTML, plainHtml);

      // A move that does not get through can be played again, and Show it still works.
      await open();
      for (const [failure, text] of [
        [offline, "Move check failed — try again."], [{}, "Move check failed — try again."],
        [{ error: "Illegal or unparseable move." }, "Illegal or unparseable move."],
      ]) {
        await play(failure);
        asking(text);
      }
      response = offline;
      await pressShowIt();
      assert.deepEqual(posts.splice(0), [showIt]);
      assert.equal($("pz-result").hidden, true);
      assert.notEqual(status.textContent, "");
      response = { result: noted(best) };
      await pressShowIt();
      assert.deepEqual(posts.splice(0), [showIt]);
      assert.deepEqual(shown(), ended);

      // The card can be left in the middle of the step, also while the move is judged: nothing of it reaches the next one.
      for (const judging of [false, true]) {
        for (const leave of [
          () => ctx.loadNextPuzzle(),
          async () => { await ctx.setPuzzleMode(false); await ctx.setPuzzleMode(true, ctx.route); },
        ]) {
          await open();
          let release = noop;
          if (judging) await play(new Promise(resolve => { release = resolve; }));
          const left = leave();
          release(noted(bad));
          await left;
          paint();
          assert.equal($("pz-prompt-line").textContent, "Do you have a tactic?");
          assert.deepEqual(["pz-scan-call", "pz-solution", "pz-result"].map(id => $(id).hidden), [false, true, true]);
          assert.equal(board.movable.color, undefined);
          assert.equal(status.textContent, "");
          await open(noop);
          await play(noted(bad));
          assert.deepEqual(shown(), ended);
        }
      }
      await open();
      await enter("lichess", { fen: start, side_to_move: "white" });
      assert.deepEqual(["pz-scan", "pz-hint", "pz-solution"].map(id => $(id).hidden), [true, false, false]);
      assert.equal($("pz-solution").textContent, "Show solution");
    }

    // On touch a tap elsewhere drops the waiting move or Show it and the step goes on. Show it takes the place of a waiting move.
    await open();
    for (const elsewhere of [() => touch("e5"), () => click("task-title")]) {
      for (const [tap, label] of [[() => ctx.onPuzzleMove(from, to), san], [() => click("pz-solution"), "Show it"]]) {
        tap();
        await pending(label);
        elsewhere();
        await pending();
        asking();
      }
    }
    ctx.onPuzzleMove(from, to);
    await pending(san);
    response = { result: noted(best) };
    await pressShowIt();
    assert.deepEqual(posts.splice(0), [showIt]);
    assert.equal(confirm.disabled, true);
    assert.match(result.innerHTML, new RegExp(`^<p class="pz-scan-reveal">${best}</p>`));
  }
  ctx.escapeHtml = escapeHtml;
}

// A tap on a row of the result plays the line of that row.
{
  const one = (uci, san) => ({ ucis: [uci], sans: [san], words: [] });
  await enter("scan", { solve_fen: start });
  click("pz-scan-no");
  await submit({
    ok: true, tries: [one("e2e4", "e4"), one("d2d4", "d4")], chips: [], odds: "",
    your_move: one("g1f3", "Nf3"), best: one("c2c4", "c4"), proof_note: "The engine plays c4.",
  }, [answer, "POST", { id: "scan", call: "no_tactic" }]);
  for (const [scanPlay, orig, dest] of [["yours", "g1", "f3"], ["best", "c2", "c4"], ["1", "d2", "d4"], ["0", "e2", "e4"]]) {
    click("pz-quiz-result", { closest: selector => selector === "[data-scan-play]" ? { dataset: { scanPlay } } : null });
    assert.deepEqual([[...board.lastMove], board.shapes], [[orig, dest], [{ orig, dest, brush: "green" }]]);
  }
}

// What was played in the game stands after your own move and before the list of what else fails.
const gameNote = "In the game you played Nxe5, and your win chance fell from 70% to 12%.";
for (const [ok, note] of [[false, gameNote], [true, gameNote], [false, null]]) {
  await enter("scan", { solve_fen: start });
  click("pz-scan-no");
  await submit({
    ok, chips: [], odds: "", note,
    your_move: { ucis: ["g1f3"], sans: ["Nf3"], words: [], san: "Nf3", why: "wins nothing" },
    tries: [{ ucis: ["e2e4"], sans: ["e4"], words: [], text: "e4: wins nothing" }], tries_shown: 3,
  }, [answer, "POST", { id: "scan", call: "no_tactic" }]);
  const said = note ? `<p>${note}</p>` : "";
  assert.match($("pz-quiz-result").innerHTML, new RegExp(`Your move Nf3: wins nothing\\.</b></button>${said}<div class="pz-scan-h">Why nothing works`));
}

// Unsafe only changes the prompt. The pick and the promoting proof are separate answers.
await enter("safety", safety);
ctx.onPuzzleSquare("e2");
assert.equal($("pz-status").textContent, "Tap Safe or Unsafe first.");
click("pz-safety-unsafe");
await pending();
assert.equal($("pz-status").textContent, "");
ctx.onPuzzleSquare("a2");
await pending("a2");
const proof = new Chess(safety.fen);
proof.move("Ra1");
await submit({ phase: "prove", fen: proof.fen(), prompt: "Prove it", legal_moves: ["b2a1q"] },
  [answer, "POST", { id: "safety", call: "unsafe", square: "a2" }]);
ctx.onPuzzleMove("b2", "a1");
await pending("bxa1=Q");
assert.equal(chess.get("a1").type, "q");
await submit({ ...done, found: true }, [move, "POST", { id: "safety", uci: "b2a1q" }]);

// After a wrong answer their reply and Show it wait for Confirm too, and a tap elsewhere only drops them. Show it takes the place of a waiting reply.
for (const waiting of [false, true]) {
  await enter("safety", { ...safety, solve_fen: safety.fen });
  assert.deepEqual(["pz-safety-safe", "pz-safety-unsafe"].map(id => $(id).disabled), [false, false]);
  response = { phase: "prove", fen: proof.fen(), prompt: "Punish it", legal_moves: ["b2a1q"] };
  click("pz-safety-safe");
  await tick();
  assert.deepEqual(posts.splice(0), [[answer, "POST", { id: "safety", call: "safe", square: null }]]);
  for (const [tap, label] of [[() => ctx.onPuzzleMove("b2", "a1"), "bxa1=Q"], [() => click("pz-solution"), "Show it"]]) {
    tap();
    await pending(label);
    touch("e5");
    await pending();
    assert.equal(board.fen, proof.fen());
    assert.equal(board.movable.color, "black");
    assert.equal($("pz-prompt-line").textContent, "Punish it");
  }
  if (waiting) {
    ctx.onPuzzleMove("b2", "a1");
    await pending("bxa1=Q");
  }
  response = { ...done, ok: false, outcome: "missed" };
  await pressShowIt();
  assert.deepEqual(posts.splice(0), [["/api/puzzle/giveup", "POST", { id: "safety" }]]);
  assert.equal(confirm.disabled, true);
  assert.equal(board.fen, safety.fen);
  assert.equal($("pz-verdict").className, "pz-verdict bad");
  assert.equal(ctx.trainingSnapshot().result.data._outcome, "failed");
}

// A waiting move tells nothing about itself: no + or # in the label and no red king. Dropped, the player's own check is back. Confirmed, theirs shows.
const inCheck = "5QR1/5ppk/5K2/2r5/8/8/8/5b2 w - - 0 1";
for (const ready of [
  () => enter("lichess", { fen: inCheck }),
  () => enter("endgame", { fen: inCheck, goal: "win", move_index: 1, move_limit: 10 }),
  async () => {
    await enter("safety", safety);
    response = { phase: "prove", fen: inCheck, prompt: "Punish it", legal_moves: ["f8g7", "g8g7", "f6e7"] };
    click("pz-safety-safe");
    await tick();
    posts.length = 0;
  },
]) {
  for (const [from, to, label, theirs] of [["f8", "g7", "Qxg7", true], ["g8", "g7", "Rxg7", true], ["f6", "e7", "Ke7", false]]) {
    await ready();
    assert.equal(board.check, true);
    ctx.onPuzzleMove(from, to);
    await pending(label);
    assert.equal(board.check, false);
    click("task-title");
    await pending();
    assert.equal(board.check, true);
    ctx.onPuzzleMove(from, to);
    await pending(label);
    let release;
    response = new Promise(resolve => { release = resolve; });
    click("pz-confirm");
    await tick();
    assert.equal(posts.splice(0)[0][2].uci, from + to);
    assert.equal(board.check, theirs);
    release({ error: "Busy" });
    await tick();
    assert.equal(board.check, true);
  }
}

// From your games: after the first wrong try the player answers for the opponent, then goes on with the card.
{
  const question = $("pz-prompt-sub"), status = $("pz-status"), flashed = [], game = new Chess();
  const blinkSquare = ctx.blinkSquare;
  ctx.blinkSquare = (...flash) => flashed.push(flash);
  for (const san of ["f3", "e5"]) game.move(san);
  const own = { id: "own", source: "your_games", fen: game.fen(), solve_fen: game.fen(), played_uci: "b1c3" };
  game.move("g4");
  const miss = { correct: false, can_retry: true, source: "your_games", repeat: null, refutation_uci: ["d8h4"] };
  const ask = {
    ...miss, repeat: "You tried this on 9 Dec too.", phase: "prove", fen: game.fen(),
    legal_moves: game.moves({ verbose: true }).map(m => m.lan), prompt: "You are the opponent now: punish it.",
  };
  const again = " Try another move.", offline = { then: (_, reject) => reject(new Error("offline")) };
  const buttons = () => ["pz-hint", "pz-solution", "pz-skip"].filter(id => !$(id).hidden);

  function fresh(text, shapes) {
    assert.equal(board.fen, own.fen);
    assert.equal(board.lastMove, undefined);
    assert.equal(board.movable.color, "white");
    assert.deepEqual(board.shapes, shapes);
    assert.equal(question.textContent, "Find a better move than you played");
    assert.equal(status.textContent, text);
    assert.equal($("pz-side").textContent, "White to move");
    assert.deepEqual(buttons(), ["pz-hint", "pz-solution", "pz-skip"]);
    assert.equal($("pz-solution").textContent, "Show solution");
  }
  const unplayed = (text = "") => fresh(text, [{ orig: "b1", dest: "c3", brush: "grey" }]);
  const takenBack = text => fresh(text, [{ orig: "d8", dest: "h4", brush: "red" }]);
  function asking(text) {
    assert.equal(board.fen, ask.fen);
    assert.deepEqual([...board.lastMove], ["g2", "g4"]);
    assert.equal(board.movable.color, "black");
    assert.deepEqual(board.shapes, []);
    assert.equal(question.textContent, ask.prompt);
    assert.equal(status.textContent, text);
    assert.equal($("pz-side").textContent, "Black to move");
    assert.equal($("pz-last").textContent, "g4");
    assert.deepEqual(buttons(), ["pz-solution"]);
    assert.equal($("pz-solution").textContent, "Show it");
  }
  async function play(from, to, label, result, more) {
    const expected = [move, "POST", { id: "own", uci: from + to, ...more }];
    ctx.onPuzzleMove(from, to);
    if (coarse.matches) {
      await pending(label);
      return submit(result, expected);
    }
    response = result;
    await tick();
    assert.deepEqual(posts.splice(0), [expected]);
  }
  const punish = result => play("d8", "h4", "Qh4", result, { reply: true });
  async function wrongTry(result = ask, source = "your_games") {
    await enter(source, own);
    unplayed();
    await play("g2", "g4", "g4", result);
    assert.deepEqual(flashed.splice(0), [["g4", "bad"]]);
    asking(result.repeat || "Still drops too much.");
  }

  for (const touching of [false, true]) {
    coarse.change(touching);

    // Nothing of an open Safety step is left on a card of another drill.
    await enter("safety", safety);
    response = { phase: "prove", fen: proof.fen(), prompt: "Punish it", legal_moves: ["b2a1q"] };
    click("pz-safety-safe");
    await tick();
    assert.equal($("pz-solution").textContent, "Show it");
    assert.equal(posts.splice(0).length, 1);
    await enter("your_games", own);
    unplayed();
    assert.equal($("pz-safety").hidden, true);

    // Any reply brings the card back with the arrows of the wrong try. Another miss is taken back at once, and the solve is amber.
    for (const [source, to, label, found, headline] of [
      ["your_games", "h4", "Qh4", true, "Found it."], ["your_games", "f6", "Qf6", false, "Their reply was Qh4#."],
      ["lichess", "h4", "Qh4", true, "Found it."],
    ]) {
      await wrongTry(ask, source);
      await ctx.onPuzzleMove("a2", "a3");
      assert.deepEqual(posts, []);
      asking(ask.repeat);
      let release;
      await play("d8", to, label, new Promise(resolve => { release = resolve; }), { reply: true });
      assert.equal(status.textContent, "Checking…");
      click("pz-solution");
      assert.equal(status.textContent, "Checking…");
      release({ found, headline });
      await tick();
      takenBack(headline + again);
      assert.deepEqual(flashed, []);
      if (!found) {
        await play("g2", "g4", "g4", miss);
        assert.deepEqual(flashed.splice(0), [["g4", "bad"]]);
        takenBack("Still drops too much — try another move.");
      }
      await play("e2", "e4", "e4", { ...solved, source: "your_games" });
      assert.deepEqual(flashed.splice(0), [["e4", "part"]]);
      assert.equal($("pz-verdict").className, "pz-verdict part");
      assert.equal(ctx.trainingSnapshot().result.data._outcome, "solved_with_hints");
    }

    // Show it goes back to the card without a request. After it the button is Show solution again.
    for (const [repeat, text] of [
      [ask.repeat, ask.repeat + again], [null, "Still drops too much — try another move."],
    ]) {
      await wrongTry({ ...ask, repeat });
      await pressShowIt();
      assert.deepEqual(posts, []);
      assert.equal(confirm.disabled, true);
      takenBack(text);
    }
    click("pz-solution");
    if (touching) {
      await pending("Show solution");
      click("pz-confirm");
    }
    await tick();
    assert.deepEqual(posts.splice(0), [["/api/puzzle/giveup", "POST", { id: "own" }]]);

    // A reply that does not get through can be played again, and Show it still works.
    await wrongTry();
    for (const [failure, text] of [
      [offline, "Move check failed — try again."], [{}, "Move check failed — try again."],
      [{ error: "This card is not waiting for a reply." }, "This card is not waiting for a reply."],
    ]) {
      await punish(failure);
      asking(text);
    }
    await pressShowIt();
    takenBack(ask.repeat + again);

    // The card can be left in the middle of the step, also while a reply is judged: nothing of it reaches the next one.
    for (const judging of [false, true]) {
      for (const [leave, text] of [
        [() => ctx.loadNextPuzzle(), ""],
        [async () => { await ctx.setPuzzleMode(false); await ctx.setPuzzleMode(true, ctx.route); }, ""],
        [() => ctx.setPuzzleMode(true, { ...ctx.route, resume: true }), "Resumed — keep trying, or press Show solution."],
      ]) {
        await wrongTry();
        let release = noop;
        if (judging) await punish(new Promise(resolve => { release = resolve; }));
        card = { ...card, active: true, failed: true };
        const left = leave();
        release({ found: true, headline: "Found it." });
        await left;
        paint();
        unplayed(text);
        await play("g2", "g4", "g4", miss);
        takenBack("Still drops too much — try another move.");
        flashed.length = 0;
      }

      // ‹ Previous shows the finished card before it, and Next a fresh one.
      await enter("your_games", own);
      await play("e2", "e4", "e4", { ...solved, source: "your_games" });
      click("pz-next");
      await tick();
      paint();
      await play("g2", "g4", "g4", ask);
      asking(ask.repeat);
      let release = noop;
      if (judging) await punish(new Promise(resolve => { release = resolve; }));
      click("pz-prev");
      release({ found: true, headline: "Found it." });
      await tick();
      assert.equal($("pz-prompt").hidden, true);
      assert.match(status.textContent, /^Reviewing your previous puzzle/);
      click("pz-next");
      await tick();
      paint();
      unplayed();
      flashed.length = 0;
    }
  }

  // On touch a tap elsewhere drops the waiting reply or Show it and the step goes on. Show it takes the place of a waiting reply.
  await wrongTry();
  for (const elsewhere of [() => touch("e5"), () => click("task-title")]) {
    for (const [tap, label] of [[() => ctx.onPuzzleMove("d8", "h4"), "Qh4"], [() => click("pz-solution"), "Show it"]]) {
      tap();
      await pending(label);
      assert.equal(status.textContent, ask.repeat);
      elsewhere();
      await pending();
      asking(ask.repeat);
    }
  }
  ctx.onPuzzleMove("d8", "h4");
  await pending("Qh4");
  await pressShowIt();
  await pending();
  takenBack(ask.repeat + again);
  ctx.blinkSquare = blinkSquare;
}

// Line vision keeps the starting position visible even for an imagined reply.
const vision = { kind: "reply", words: ["e4", "d5", "Nc3"], question: "Which square?" };
await enter("lines", vision);
ctx.onPuzzleSquare("e4");
await pending();
ctx.onPuzzleSquare("d5");
await pending("e4 → d5");
click("board");
ctx.onPuzzleSquare("e4");
await pending();
ctx.onPuzzleSquare("d5");
await pending("e4 → d5");
assert.equal(board.fen, start);
await submit({ ...done, line: { base: start, ucis: ["e2e4", "d7d5"] } },
  [answer, "POST", { id: "lines", call: "reply", uci: "e4d5" }]);

// Cards of three drills one after the other: each one shows its own buttons only.
for (const [source, fields, buttons] of [
  ["lines", vision], ["safety", safety, "pz-safety"], ["scan", {}, "pz-scan"], ["lines", vision],
]) {
  await enter(source, fields);
  for (const id of ["pz-safety", "pz-scan"]) assert.equal($(id).hidden, id !== buttons, `${source}: ${id}`);
}

// While a square waits the board is out of reach, so a swipe on it scrolls the page and the square stays. A tap on it is a click
// on the wrapper: another square takes the place of the waiting one.
function touch(square) {
  const at = surface.getBoundingClientRect(), side = surface.offsetWidth / 8, reachable = !surface.inert;
  click("board", reachable ? surface : wrap, {
    clientX: at.left + (square.charCodeAt(0) - 96.5) * side, clientY: at.top + (8.5 - square[1]) * side,
  });
  if (reachable) ctx.onPuzzleSquare(square);
}
const rings = () => board.shapes.filter(shape => !shape.dest);
const answered = { ...done, line: { base: start, ucis: ["e2e4", "d7d5"] } };
for (const [source, call, fields] of [["safety", "unsafe", safety], ["lines", "reply", vision]]) {
  const from = call === "reply" ? ["e4"] : [];
  const expected = [answer, "POST", { id: source, call, ...(from.length ? { uci: "e4c6" } : { square: "c6" }) }];
  const open = async () => {
    await enter(source, fields);
    if (source === "safety") click("pz-safety-unsafe");
    from.forEach(touch);
  };
  const change = async () => {
    for (const square of ["d5", "b7", "c6"]) {
      touch(square);
      ctx.window.scrollY += 40;
      await pending([...from, square].join(" → "));
      assert.equal(surface.inert, true);
      assert.deepEqual([...board.lastMove], [...from, square]);
      assert.deepEqual(rings(), from.map(orig => ({ orig, brush: "blue" })));
    }
  };
  await open();
  await change();
  await submit(answered, expected);

  // The waiting square clears the pick, on a reply card the start square too. So does a tap beside the squares or the board.
  for (const drop of [
    () => touch("c6"), ...from.map(square => () => touch(square)),
    () => click("board", wrap, { clientX: 0, clientY: 0 }), () => click("task-title"),
  ]) {
    await open();
    await change();
    drop();
    await pending();
    assert.equal(surface.inert, false);
    assert.equal(board.lastMove, undefined);
    assert.deepEqual(rings(), []);
    click("pz-confirm");
    await pending();
  }

  // Leaving the drill sends nothing, and neither does leaving the card. Safety has no Previous while it asks for a square.
  await open();
  await change();
  await ctx.setPuzzleMode(false);
  assert.equal(confirm.disabled, true);
  click("pz-confirm");
  await tick();
  assert.deepEqual(posts, []);
  if (source !== "safety") {
    await open();
    touch("c6");
    await submit(answered, expected);
    card = { ...card, id: "next" };
    click("pz-next");
    await tick();
    paint();
    from.forEach(touch);
    await change();
    click("pz-prev");
    click("pz-confirm");
    await tick();
    assert.deepEqual(posts, []);
    assert.equal(ctx.trainingSnapshot().id, source);
  }

  // A mouse still answers with one click.
  coarse.change(false);
  await open();
  touch("c6");
  await tick();
  assert.deepEqual(posts.splice(0), [expected]);
  coarse.change(true);
}
ctx.window.scrollY = 0;

// A tap on the board cancels a waiting move or button and picks nothing.
for (const [source, wait, label] of [
  ["lichess", () => ctx.onPuzzleMove("e2", "e4"), "e4"], ["lichess", () => click("pz-hint"), "Hint"],
  ["lichess", () => click("pz-solution"), "Show solution"], ["scan", () => click("pz-scan-yes"), "Tactic"],
]) {
  await enter(source);
  wait();
  await pending(label);
  assert.equal(surface.inert, true);
  touch("d4");
  await pending();
  assert.equal(surface.inert, false);
  assert.equal(board.fen, start);
  assert.equal(board.lastMove, undefined);
}

// Cancelling keeps the turn clock running, but waiting to confirm adds no move time.
await enter("endgame", { goal: "win", tip: "pawns", move_index: 1, move_limit: 10 });
now = 1000;
ctx.onPuzzleMove("e2", "e4");
click("board");
now = 3200;
ctx.onPuzzleMove("d2", "d4");
await pending("d4");
now = 5200;
await submit({ error: "Try again" }, [move, "POST", { id: "endgame", uci: "d2d4", secs: 3.2 }]);
assert.equal(board.fen, start);

// Outside actions still work, and leaving without a click drops the choice too.
await enter("lichess");
ctx.onPuzzleMove("e2", "e4");
click("pz-hint");
await pending("Hint");
assert.equal(board.fen, start);
await submit({ from_square: "d2" }, hint);
assert.deepEqual(board.shapes, [{ orig: "d2", brush: "blue" }]);
ctx.onPuzzleMove("d2", "d4");
click("pz-skip");
await tick();
paint();
await pending();
assert.equal(board.fen, start);
await enter("lines", vision);
ctx.onPuzzleSquare("e4");
ctx.onPuzzleSquare("d5");
await pending("e4 → d5");
await ctx.setPuzzleMode(false);
click("pz-confirm");
await tick();
assert.deepEqual(posts, []);
assert.equal(confirm.disabled, true);
assert.equal($("pz-ghosts").hidden, true);

// A late Tactic or not? frame and a failed Safety load must both leave the board blank.
card = { source: "scan", id: "old", fen: start };
await ctx.setPuzzleMode(true, ctx.trainingChoice("scan"));
card = { error: "Try again" };
const failed = ctx.setPuzzleMode(true, ctx.trainingChoice("safety"));
paint();
assert.equal(surface.style.visibility, "hidden");
await failed;
paint();
assert.equal(surface.style.visibility, "hidden");
assert.equal($("pz-status").textContent, "Try again");
await ctx.setPuzzleMode(false);
assert.equal(surface.style.visibility, "");

for (const [source, fields, hidden] of [
  ["your_games", { empty: "No mistake puzzles yet - analyse some of your games first.", deck: { cards: 0, due: 0, new: 0 } }, false],
  ["your_games", { empty: "Nothing is due today. The next card comes back on 2026-12-11.", deck: { cards: 1, due: 0, new: 0 } }, true],
  ["scan", { empty: "No Tactic or not? cards yet - analyse some of your rapid games first.", day: { total: 0, text: "Today 0/0" } }, false],
  ["scan", {
    empty: "Today's 3 cards are done. Today 3/3 · right first try 1/3. New cards come tomorrow.",
    day: { total: 3, text: "Today 3/3 · right first try 1/3" },
  }, true],
  ["safety", { empty: "No Safety cards yet - analyse some of your rapid games first.", day: { goal: 0, text: "Today 0/0" } }, false],
  ["endgame", { empty: "No endgames due. Analyse more rapid games or try again later." }, true],
  ["lines", { empty: "No Line vision cards are ready. Try again later." }, true],
]) {
  // The new page can still get a 404 from the old server until it restarts.
  for (card of [fields, { error: fields.empty, deck: fields.deck, day: fields.day }]) {
    await ctx.setPuzzleMode(true, ctx.trainingChoice(source));
    paint();
    assert.notEqual($("pz-status").textContent, "Couldn't load a puzzle.");
    assert.equal($("pz-status").textContent, fields.empty);
    // Asking again helps after an error. With no card left, the way out is Today.
    assert.equal($("pz-retry").hidden, !card.error);
    assert.equal($("pz-retry").onclick, ctx.loadNextPuzzle);
    assert.equal($("pz-home").hidden, !card.empty);
    assert.equal($("pz-import").hidden, hidden);
    assert.equal($("pz-source").hidden, !card.deck);
    assert.equal($("pz-deck").hidden, true);
    assert.equal($("pz-quiz-day").hidden, !card.day);
    if (card.day) assert.equal($("pz-quiz-day").textContent, card.day.text);
    assert.equal(surface.style.visibility, "hidden");
    assert.equal(surface.inert, false);
    assert.equal($("pz-solve").inert, false);
  }
}

// "Back to Today" goes away with the next card.
card = { empty: "Nothing is due today." };
await ctx.setPuzzleMode(true, ctx.trainingChoice("your_games"));
assert.equal($("pz-home").hidden, false);
await enter("your_games");
assert.equal($("pz-home").hidden, true);

// The line of due and new cards shows while one of the two is left.
for (const [deck, line] of [[{ due: 2, new: 0 }, "2 due · 0 new"], [{ due: 0, new: 1 }, "0 due · 1 new"]]) {
  await enter("your_games", { deck });
  assert.equal($("pz-deck").hidden, false, line);
  assert.equal($("pz-deck").textContent, line);
}

coarse.change(false);
const day = $("pz-quiz-day");
const tactics = { text: "Today 3/10 · right first try 2/3" };
const played = { ok: true, json: () => ({ tactics }) };

// Quiz drills hide the day line while the next card loads.
for (const [source, fields] of [
  ["scan", {}],
  ["safety", safety],
  ["lines", vision],
]) {
  await enter(source, { ...fields, day: { text: "Today 3/10 · right first try 2/3" } });
  assert.equal(day.hidden, false, source);
  card = { ...card, id: "next" };
  const loading = ctx.loadNextPuzzle();
  assert.equal(day.hidden, true, source);
  await loading;
  paint();
}

// Before the first answer only From your games has a day entry.
for (const [source, fields, text] of [
  ["lichess", { goals: { tactics: 10 } }, "Today 0/10"],
  ["defense", { goals: { defense: 10 } }, "Today 0/10"],
  ["your_games", { your_games: { text: "Today 0/45" } }, "Today 0/45"],
]) {
  days.push({ ok: true, json: () => fields });
  await enter(source, source === "defense" ? { source: "lichess", trained_themes: ["defensiveMove"] } : {});
  await tick();
  assert.equal(day.hidden, false, source);
  assert.equal(day.textContent, text, source);
}

// Both ways of finishing update the count on the result, before Next.
for (const [result, text] of [
  [solved, "Today 4/10 · right first try 3/4"],
  [{ solution_uci: ["e2e4"] }, "Today 4/10 · right first try 2/4"],
]) {
  days.push(played);
  await enter("lichess");
  await tick();
  assert.equal(day.textContent, tactics.text);
  days.push({ ok: true, json: () => ({ tactics: { text } }) });
  response = result;
  if (result === solved) await ctx.onPuzzleMove("e2", "e4");
  else click("pz-solution");
  await tick();
  assert.deepEqual(posts.splice(0), [result === solved ? desktopMove : giveup]);
  assert.equal($("pz-result").hidden, false);
  assert.equal(day.hidden, false);
  assert.equal(day.textContent, text);
}

// Even the first move and reply can finish before the day request.
{
  let release;
  days.push(new Promise(resolve => { release = resolve; }));
  await enter("lichess");
  await tick();
  assert.equal(days.length, 0);
  assert.equal(day.hidden, true);
  assert.equal(board.movable.color, "white");
  response = reply;
  ctx.onPuzzleMove("e2", "e4");
  await tick();
  assert.deepEqual(posts.splice(0), [desktopMove]);
  assert.equal(board.lastMove.join(""), "e7e5");
  release(played);
  await tick();
  assert.equal(day.hidden, false);
  assert.equal(day.textContent, tactics.text);
}

// Keep the line while the next card is loading.
days.push({ ok: true, json: () => ({ defense: { text: "Today 4/10 · right first try 3/4" } }) });
await enter("defense", { source: "lichess", trained_themes: ["defensiveMove"] });
await tick();
card = { ...card, id: "next" };
click("pz-skip");
assert.equal(surface.style.visibility, "hidden");
assert.equal(day.hidden, false);
assert.equal(day.textContent, "Today 4/10 · right first try 3/4");
await tick();
paint();

// The count read before a solve can arrive after the result on the very same card.
{
  let release;
  days.push({ ok: true, json: () => new Promise(resolve => { release = resolve; }) });
  await enter("defense", { source: "lichess", trained_themes: ["defensiveMove"] });
  const defense = { text: "Today 1/10 · right first try 1/1" };
  days.push({ ok: true, json: () => ({ defense }) });
  response = solved;
  await ctx.onPuzzleMove("e2", "e4");
  await tick();
  assert.deepEqual(posts.splice(0), [[move, "POST", { id: "defense", uci: "e2e4" }]]);
  assert.equal(day.textContent, defense.text);
  release({ goals: { defense: 10 } });
  await tick();
  assert.equal(day.hidden, false);
  assert.equal(day.textContent, defense.text);
}

// Neither Tactic or not? nor Storm can inherit a pending Tactics count.
for (const source of ["scan", "storm"]) {
  days.push(played);
  await enter("lichess");
  await tick();
  assert.equal(day.textContent, tactics.text);
  let release;
  days.push({ ok: true, json: () => new Promise(resolve => { release = resolve; }) });
  click("pz-skip");
  await tick();
  paint();
  assert.equal(days.length, 0);
  const text = source === "storm" ? "" : "Today 0/5";
  if (source === "storm") await ctx.setPuzzleMode(true, { kind: "storm" });
  else await enter(source, { day: { text } });
  assert.equal(day.hidden, source === "storm");
  assert.equal(day.textContent, text);
  release({ tactics });
  await tick();
  assert.equal(day.hidden, source === "storm");
  assert.equal(day.textContent, text);
}

// A failed refresh leaves the last count and the new puzzle playable.
for (const error of [false, true]) {
  days.push(played);
  await enter("lichess");
  await tick();
  assert.equal(day.textContent, tactics.text);
  days.push(error ? Promise.reject(new Error("offline")) : { ok: false, json: () => ({ goals: { tactics: 10 } }) });
  click("pz-skip");
  await tick();
  paint();
  assert.equal(days.length, 0);
  assert.equal(day.hidden, false);
  assert.equal(day.textContent, tactics.text);
  response = reply;
  await ctx.onPuzzleMove("e2", "e4");
  assert.deepEqual(posts.splice(0), [desktopMove]);
}

// A personal mistake mixed into Tactics keeps the Tactics line.
days.push({ ok: true, json: () => ({ tactics, your_games: { text: "Today 0/45" } }) });
await enter("lichess", { source: "your_games", solve_fen: start });
await tick();
assert.equal(day.hidden, false);
assert.equal(day.textContent, tactics.text);

// The empty deck and its daily total are visible together.
card = { empty: "Nothing is due today.", deck: { cards: 45, due: 0, new: 0 } };
days.push({ ok: true, json: () => ({ your_games: { text: "Today 45/45 done · right first try 40/45" } }) });
await ctx.setPuzzleMode(true, ctx.trainingChoice("your_games"));
await tick();
assert.equal($("pz-status").textContent, card.empty);
assert.equal(day.hidden, false);
assert.equal(day.textContent, "Today 45/45 done · right first try 40/45");

// Resume uses the open Defense puzzle, without loading a new card.
async function reload(source, fields) {
  card = { active: true, id: "open", fen: start, side_to_move: "white", ...fields };
  ctx.route = ctx.trainingChoice(source);
  await ctx.setPuzzleMode(true, { ...ctx.route, resume: true });
  await tick();
  paint();
}
days.push({ ok: true, json: () => ({ tactics, defense: { text: "Today 2/10 · right first try 2/2" } }) });
await reload("defense", { trained_themes: ["defensiveMove"] });
assert.equal($("pz-status").textContent, "Resumed your puzzle.");
assert.equal(day.hidden, false);
assert.equal(day.textContent, "Today 2/10 · right first try 2/2");

// Defense takes a puzzle for what it trains, not for its tags, as a new card and after a reload.
for (const [source, themes, trained_themes, taken] of [
  ["defense", ["fork"], ["defensiveMove"], true],
  ["defense", ["defensiveMove"], [], false],
  ["defense", ["fork", "defensiveMove"], ["fork", "defensiveMove"], false],
  ["defense", ["defensiveMove"], undefined, false],
  ["lichess", ["defensiveMove"], [], true],
  ["lichess", ["fork"], ["defensiveMove"], true],
]) {
  card = { id: "new", fen: start, side_to_move: "white", themes, trained_themes };
  ctx.route = ctx.trainingChoice(source);
  await ctx.setPuzzleMode(true, ctx.route);
  paint();
  assert.equal($("pz-status").textContent, taken ? "" : "No puzzles available.");
  assert.equal(ctx.trainingSnapshot().id, taken ? "new" : undefined);
  await reload(source, { themes, trained_themes });
  assert.equal($("pz-status").textContent, taken ? "Resumed your puzzle." : "No puzzles available.");
  assert.equal(ctx.trainingSnapshot().id, taken ? "open" : undefined);
}

// The page decides what to ask for, not the puzzle.
const mine = "Find a better move than you played", best = "Find the best move";
const defense = "Find the best answer to their last move";
for (const [source, fields, sentence] of [
  ["lichess", { source: undefined, themes: ["defensiveMove"], trained_themes: ["defensiveMove"] }, best],
  ["defense", { source: undefined, themes: ["fork"], trained_themes: ["defensiveMove"] }, defense],
  ["lichess", { source: "your_games", solve_fen: start }, mine],
  ["your_games", { source: "your_games", solve_fen: start }, mine],
]) {
  $("pz-prompt-sub").textContent = "";
  await enter(source, fields);
  assert.equal($("pz-prompt-sub").textContent, sentence);
  $("pz-prompt-sub").textContent = "";
  await reload(source, fields);
  assert.equal($("pz-status").textContent, "Resumed your puzzle.");
  assert.equal($("pz-prompt-sub").textContent, sentence);
}
for (const [source, fields, ...texts] of [
  ["endgame", { goal: "win", move_index: 1, move_limit: 5 }, "Win it", "Move 1 of 5"],
  ["scan", {}, "Do you have a tactic?", ""],
  ["safety", safety, "Is Ra1 safe?", ""],
]) {
  await enter(source, fields);
  assert.deepEqual(["pz-prompt-line", "pz-prompt-sub"].map(id => $(id).textContent), texts);
}

// A reload shows their last move again, in the text and on the board. A card without one shows none.
const replied = new Chess();
for (const san of ["e4", "e5"]) replied.move(san);
for (const [source, fields] of [["lichess", {}], ["defense", { trained_themes: ["defensiveMove"] }]]) {
  await reload(source, { fen: replied.fen(), setup_move: "e7e5", setup_san: "e5", ...fields });
  assert.equal(board.fen, replied.fen());
  assert.equal($("pz-last").textContent, "e5");
  assert.equal($("pz-last").parentElement.hidden, false);
  assert.deepEqual([...board.lastMove], ["e7", "e5"]);
  response = { correct: false, can_retry: true };
  await ctx.onPuzzleMove("g1", "h3");
  assert.deepEqual(posts.splice(0), [[move, "POST", { id: "open", uci: "g1h3" }]]);
  assert.equal($("pz-last").textContent, "e5");
  await reload(source, { ...fields, setup_move: null, setup_san: null });
  assert.equal($("pz-last").textContent, "");
  assert.equal($("pz-last").parentElement.hidden, true);
  assert.equal(board.lastMove, undefined);
}
await reload("your_games", { source: "your_games" });
assert.equal($("pz-last").parentElement.hidden, true);
assert.equal(board.lastMove, undefined);

// Previous can restore a snapshot taken before its count arrived.
await enter("lichess");
response = solved;
await ctx.onPuzzleMove("e2", "e4");
assert.deepEqual(posts.splice(0), [desktopMove]);
card = { ...card, id: "next" };
click("pz-next");
await tick();
paint();
days.push(played);
click("pz-prev");
await tick();
assert.equal(ctx.trainingSnapshot().id, "lichess");
assert.equal(day.hidden, false);
assert.equal(day.textContent, tactics.text);
