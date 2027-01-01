// The six exercises up to the answer: what the header and the question say, the second tap of a touch screen, the ways back, the
// two keys, and the page without a card. The whole page runs on the real index.html, with made-up cards.
import assert from "node:assert/strict";
import { Chess, Failure, html, load, unnumbered, validateFen, wholePage } from "./dom.mjs";

const app = wholePage("({ navigate, onUserMove, onPuzzleSquare })");
const noop = () => {};
const text = el => el.textContent.replace(/\s+/g, " ").trim();
const plain = value => JSON.parse(JSON.stringify(value));
const after = (...sans) => {
  const board = new Chess();
  for (const san of sans) board.move(san);
  return board.fen();
};

// --- what the server answers ---
const opening = ["e4", "e5", "Bc4", "Nc6"];
const attacked = after(...opening, "Qh5"), blundered = after(...opening, "Qh5", "Nf6"), punished = after(...opening, "Qh5", "Nf6", "Qxf7#");
const badge = { white: "Ann", black: "Ben", speed: "rapid", date: "2026.01.04" };
const game = { game_id: "game-1", reviewed_side: "white", badge };
const quizDay = { done: 3, total: 10, clean: 2, text: "Today 3/10 · right first try 2/3" };
const cards = {
  scan: {
    ...game, id: "scan-1", source: "scan", side_to_move: "white", fen: attacked, setup_move: "g8f6", setup_san: "Nf6", solve_fen: blundered,
    ply: 7, day: quizDay,
  },
  safety: {
    ...game, id: "safety-1", source: "safety", reviewed_side: "black", side_to_move: "black", fen: after(...opening), setup_move: "d1h5",
    setup_san: "Qh5", solve_fen: attacked, ply: 6, move: "g8f6", move_san: "Nf6", question: "Safe to play your knight to f6 (Nf6)?",
    day: { ...quizDay, done: 10, text: "Today 10/10 done · right first try 2/10" },
  },
  lines: {
    ...game, id: "lines-1", source: "lines", kind: "reply", side_to_move: "white", fen: after("e4", "e5", "Nf3"), setup_move: "b8c6",
    setup_san: "Nc6", solve_fen: after("e4", "e5", "Nf3", "Nc6", "Bb5", "a6"), ply: 7, words: ["They: Nc6", "You: Bb5", "They: a6"],
    question: "Your move. Where does the best move go?", day: { ...quizDay, done: 0, clean: 0, text: "Today 0/10" },
  },
  lichess: { id: "tactics-1", source: "lichess", side_to_move: "white", fen: attacked, setup_move: "g8f6", solve_fen: blundered, rating: 1375,
    your_rating: 1200, themes: [] },
  your_games: {
    ...game, id: "own-1", source: "your_games", side_to_move: "white", fen: attacked, setup_move: "g8f6", setup_san: "Nf6", solve_fen: blundered,
    ply: 7, played_uci: "b1c3", played_san: "Nc3", win_drop: 36.4, games: 1, dates: [], deck: { due: 2, new: 3, cards: 9 }, your_rating: 1200,
  },
  endgame: {
    ...game, id: "endgame-1", source: "endgame", side_to_move: "white", fen: "8/8/8/8/8/4k3/8/R3K3 w - - 0 31",
    solve_fen: "8/8/8/8/8/4k3/8/R3K3 w - - 0 31", setup_san: "Ke3", goal: "win", move_index: 1, move_limit: 5, move_number: 31, tip: "rook",
    day: { done: 0, goal: 3, clean: 0, text: "Today 0/3" },
  },
};
const answers = {
  "/api/puzzle/config": { enabled: true, has_engine: true, your_rating: 1200, streak: 0, daily_streak: 3, best_daily_streak: 5,
    storm_high: 12, storm_best_combo: 7 },
  "/api/puzzle/day": {
    day: "2026-01-05", daily_streak: 3, best_daily_streak: 5, goals: { scan: 10, safety: 10, lines: 10, tactics: 10, your_games: 30, endgame: 3 },
    scan: quizDay, tactics: { done: 4, goal: 10, clean: 3, text: "Today 4/10 · right first try 3/4" },
    your_games: { done: 7, goal: 30, clean: 5, text: "Today 7/30 · right first try 5/7" },
  },
  "/api/puzzle/next": url => cards[new URL(url, "http://localhost").searchParams.get("source") ?? "lichess"],
  "/api/puzzle/current": { active: false },
  "/api/puzzle/state": { rating: 1200 },
  "/api/history": { games: [] },
  "/api/insights/progress": { weeks: [] },
  "/api/settings": { settings: { username: "ann", web_host: "127.0.0.1" }, web_port: 8765 },
};

async function start(changes = {}, options) {
  const ground = { state: { dom: { bounds: { clear: noop }, redraw: noop }, drawable: { brushes: {} } } };
  const page = load(html, app, (url, body) => {
    const answer = { ...answers, ...changes }[url.split("?")[0]] ?? {};
    return typeof answer === "function" ? answer(url, body) : answer;
  }, () => ({
    Chess, validateFen, AbortSignal,
    Chessground: () => Object.assign(ground, {
      set(changed) { Object.assign(ground.state, changed); },
      setShapes: noop, setAutoShapes: noop, cancelMove: noop, stop: noop, redrawAll: noop,
    }),
  }), options);
  page.window.scrollBy = noop;
  await page.pass(1000);
  return Object.assign(page, {
    ground,
    shows: id => page.$(id).shown ? text(page.$(id)) : null,
    async open(source) {
      await page.press(page.document.querySelector(`#today-train [data-source="${source}"]`) ?? "today-continue");
      await page.pass(1000);
      page.asked("/api/puzzle/next?");
    },
    async tap(square) {
      page.api.onPuzzleSquare(square);
      await page.pass(0);
    },
    async play(uci) {
      page.api.onUserMove(uci.slice(0, 2), uci.slice(2, 4));
      await page.pass(500);
    },
  });
}
async function opened(source, changes, options) {
  const page = await start(changes, options);
  await page.open(source);
  return page;
}
const touch = { phone: true };
const question = page => [page.shows("pz-prompt-line"), page.shows("pz-prompt-sub")];
const helps = page => ["pz-hint", "pz-solution", "pz-skip"].map(page.shows).filter(Boolean);
const count = (page, id) => {
  const cells = page.$(id).shown ? page.$(id).children : [];
  return [cells.filter(cell => cell.className === "done").length, cells.length];
};

// Each exercise says where the user is and what to do. The side to move and the last move stand above the board.
for (const [source, title, card, below, place, asked, help, buttons] of [
  ["scan", "Tactic or not?", "Card 4/10", null, ["White to move", "Last move 3…Nf6"], ["Do you have a tactic?", ""], [], ["Tactic", "No tactic"]],
  ["safety", "Safety", "Card 11", null, ["Black to move", "Last move 3.Qh5"], ["Safe to play your knight to f6 (Nf6)?", ""], [], ["Safe", "Unsafe"]],
  ["lines", "Line vision", "Card 1/10", null, ["Black to move", "Play these in your head."],
    ["Your move.", "Where does the best move go?"], [], []],
  ["lichess", "Tactics", "Card 5/10", null, ["White to move", "Last move 3…Nf6"], ["Find the best move", ""],
    ["Hint", "Show solution", "Skip"], []],
  ["your_games", "From your games", "Card 8/30", "vs Ben · Jan 4", ["White to move", "Last move 3…Nf6"],
    ["Find a better move than you played", "You played Nc3. It cost 36% win chance."], ["Hint", "Show solution", "Skip"], []],
  ["endgame", "Endgames", "Card 1/3", null, ["White to move"], ["Win it", "From your game vs Ben · move 31"], [], []],
]) {
  const page = await opened(source);
  assert.equal(page.shows("task-title"), title);
  assert.equal(page.shows("pz-quiz-day"), card);
  assert.equal(page.shows("pz-source-badge"), below);
  assert.deepEqual(["pz-side", "pz-last-line"].map(page.shows).filter(Boolean), place);
  assert.equal(page.document.querySelector("#pz-position .disk").classList.contains("white"), place[0] === "White to move");
  assert.deepEqual(question(page), asked);
  assert.deepEqual(helps(page), help);
  assert.deepEqual(page.document.querySelectorAll("#pz-ask .pz-call button").filter(button => button.shown).map(text), buttons);
  for (const id of ["pz-confirm", "pz-sure", "pz-undo", "pz-change", "pz-retry", "pz-home", "pz-import", "pz-result", "pz-prev"]) {
    assert.equal(page.shows(id), null, source + " " + id);
  }
}

// What an older server leaves out is left out here too.
for (const [missing, place] of [
  [{ solve_fen: undefined }, ["White to move", "Last move Nf6"]],
  [{ side_to_move: undefined }, ["Last move 3…Nf6"]],
  [{ side_to_move: undefined, setup_move: undefined }, []],
]) {
  const page = await opened("lichess", { "/api/puzzle/next": { ...cards.lichess, ...missing } });
  assert.deepEqual(["pz-side", "pz-last-line"].map(page.shows).filter(Boolean), place);
  assert.equal(page.$("pz-position").shown, place.length > 0);
}

// The track has as many cells as the goal, up to 20, and the first tries stand beside it once there is one.
for (const [source, tries, cells, changes] of [
  ["scan", "First try 2/3", [3, 10]], ["your_games", "First try 5/7", [4, 20]], ["safety", "First try 2/10", [10, 10]], ["lines", "", [0, 10]],
  ["scan", "First try 0/3", [3, 10], { "/api/puzzle/next": { ...cards.scan, day: { ...quizDay, clean: 0 } } }],
]) {
  const page = await opened(source, changes);
  assert.equal(page.shows("pz-first-try"), tries);
  assert.deepEqual(count(page, "pz-track"), cells);
}

// A card from the user's own games that is mixed into Tactics looks like one of From your games and has no number.
{
  const page = await opened("lichess", { "/api/puzzle/next": cards.your_games });
  assert.equal(page.shows("task-title"), "Tactics");
  assert.equal(page.shows("pz-quiz-day"), "From your games");
  assert.equal(page.shows("pz-source-badge"), "vs Ben · Jan 4");
  assert.equal(page.shows("pz-deck"), "2 due · 3 new");
  assert.equal(page.shows("pz-first-try"), "");
  assert.deepEqual(count(page, "pz-track"), [0, 0]);
  assert.equal(page.shows("solve-difficulty"), null);
  assert.deepEqual(question(page), ["Find a better move than you played", "You played Nc3. It cost 36% win chance."]);
}
// Without the move or with a cost below one percent there is nothing to say about it.
for (const [win_drop, sub] of [[0.9, "You played Nc3."], [1, "You played Nc3. It cost 1% win chance."]]) {
  const page = await opened("your_games", { "/api/puzzle/next": { ...cards.your_games, win_drop } });
  assert.equal(page.shows("pz-prompt-sub"), sub);
}
for (const [change, below, repeats] of [
  [{ games: 3, dates: ["2026-01-02", "2026-01-04"] }, "vs Ben · Jan 4", "Same mistake in 3 games: 2026-01-02, 2026-01-04"],
  [{ games: 2, dates: [] }, "vs Ben · Jan 4", "Same mistake in 2 games"], [{ games: 1 }, "vs Ben · Jan 4", null],
  [{ reviewed_side: undefined }, "Jan 4", null],
]) {
  const page = await opened("your_games", { "/api/puzzle/next": { ...cards.your_games, played_san: null, ...change } });
  assert.equal(page.shows("pz-prompt-sub"), "");
  assert.equal(page.shows("pz-source-badge"), below);
  assert.equal(page.shows("pz-game-source"), repeats);
}
// The list of games can arrive after the card, and the line about the same mistake stays.
{
  const page = await opened("your_games", { "/api/puzzle/next": { ...cards.your_games, games: 2 } }, { late: "/api/history" });
  await page.arrive();
  assert.equal(page.shows("pz-game-source"), "Same mistake in 2 games");
}

// The menu under the title of Tactics holds the level and the weak themes.
{
  const page = await opened("lichess");
  assert.match(page.shows("solve-difficulty"), /^Difficulty 1375/);
  assert.ok(page.$("solve-difficulty").contains(page.$("pz-weakness")));
}
// It and the Tip of Endgames stay open while the user is in them, and close with a tap elsewhere or Escape.
for (const [source, id] of [["lichess", "solve-difficulty"], ["endgame", "pz-endgame-help"]]) {
  const page = await opened(source);
  const panel = page.$(id), summary = panel.querySelector("summary");
  for (const event of ["pointerdown", "focusin"]) {
    panel.open = true;
    summary.fire(event);
    assert.ok(panel.open);
    page.$("task-title").fire(event);
    assert.ok(!panel.open);
  }
  panel.open = true;
  summary.fire("keydown", { key: "Tab" });
  assert.ok(panel.open);
  assert.ok(panel.querySelector(".group").fire("keydown", { key: "Escape" }).defaultPrevented);
  assert.ok(!panel.open);
  assert.equal(page.document.activeElement, summary);
  assert.ok(!summary.fire("keydown", { key: "Escape" }).defaultPrevented);
}
// Easier and Harder fetch a card of that level and stay marked. Another press on the marked one switches it off.
{
  const page = await opened("lichess");
  for (const [id, query, pressed] of [
    ["pz-easier", "difficulty=easier", ["true", "false"]], ["pz-harder", "difficulty=harder", ["false", "true"]], ["pz-harder", "", ["false", "false"]],
  ]) {
    page.$("solve-difficulty").open = true;
    await page.press(id);
    await page.pass(1000);
    assert.equal(page.asked("/api/puzzle/next?" + query).length, 1);
    assert.deepEqual(["pz-easier", "pz-harder"].map(level => page.$(level).getAttribute("aria-pressed")), pressed);
  }
}
// The weak themes ask for another card as well, and the menu is closed before that card comes.
{
  const page = await opened("lichess");
  const through = page.hold("/api/puzzle/next?weakness=1");
  page.$("solve-difficulty").open = true;
  page.$("pz-weakness").checked = true;
  page.$("pz-weakness").fire("change");
  await page.pass(100);
  assert.equal(page.shows("pz-status"), "Loading…");
  assert.equal(page.$("solve-difficulty").open, false);
  await through();
  await page.pass(1000);
  assert.match(page.shows("solve-difficulty"), /^Difficulty 1375/);
}

// With a mouse one click sends the answer.
for (const [source, id, sent] of [
  ["scan", "pz-scan-yes", { id: "scan-1", call: "tactic" }], ["scan", "pz-scan-no", { id: "scan-1", call: "no_tactic" }],
  ["safety", "pz-safety-safe", { id: "safety-1", call: "safe", square: null }],
]) {
  const page = await opened(source, { "/api/puzzle/answer": { error: "Made up." } });
  await page.press(id);
  assert.deepEqual(plain(page.asked("/api/puzzle/answer").map(unnumbered)), [sent]);
  assert.equal(page.shows("pz-status"), "Made up.");
}
for (const [id, url] of [["pz-hint", "/api/puzzle/hint"], ["pz-solution", "/api/puzzle/giveup"], ["pz-skip", "/api/puzzle/next?"]]) {
  const page = await opened("lichess", { "/api/puzzle/hint": { from_square: "h5" }, "/api/puzzle/giveup": { error: "Made up." } });
  await page.press(id);
  assert.equal(page.shows("pz-sure"), null);
  assert.equal(page.asked(url).length, 1);
}

// On a touch screen every answer waits for Confirm, and a tap elsewhere takes it back.
for (const [source, id, sent] of [
  ["scan", "pz-scan-yes", { id: "scan-1", call: "tactic" }], ["scan", "pz-scan-no", { id: "scan-1", call: "no_tactic" }],
  ["safety", "pz-safety-safe", { id: "safety-1", call: "safe", square: null }],
]) {
  const page = await opened(source, { "/api/puzzle/answer": { error: "Made up." } }, touch);
  const confirm = page.$("pz-confirm"), label = text(page.$(id));
  assert.ok(confirm.shown && confirm.disabled);
  await page.press(id);
  assert.equal(text(confirm), "Confirm " + label);
  assert.equal(page.$(id).getAttribute("aria-pressed"), "true");
  assert.equal(page.shows("pz-undo"), null);
  await page.press("task-title");
  assert.ok(confirm.disabled);
  assert.equal(text(confirm), "Confirm");
  assert.equal(page.$(id).getAttribute("aria-pressed"), null);
  assert.deepEqual(page.asked("/api/puzzle/answer"), []);
  await page.press(id);
  await page.press("pz-confirm");
  assert.deepEqual(plain(page.asked("/api/puzzle/answer").map(unnumbered)), [sent]);
}

// Hint, Show solution and Skip ask in their own place, away from Confirm. The second sentence is only there when it is true.
const helpless = { "/api/puzzle/hint": { from_square: "h5" }, "/api/puzzle/giveup": { error: "Made up." }, "/api/puzzle/move": { correct: false, clue: "a check that mates" } };
for (const [source, id, url, sentence, missed] of [
  ["lichess", "pz-hint", "/api/puzzle/hint", "Show a hint? This card will be unrated.", "Show a hint?"],
  ["lichess", "pz-solution", "/api/puzzle/giveup", "Show solution? This card will count as a miss.", "Show solution?"],
  ["lichess", "pz-skip", "/api/puzzle/next", "Skip this card?", "Skip this card?"],
  ["your_games", "pz-hint", "/api/puzzle/hint", "Show a hint? This card will count as a miss.", "Show a hint?"],
  ["your_games", "pz-solution", "/api/puzzle/giveup", "Show solution? This will reveal a better move than Nc3.",
    "Show solution? This will reveal a better move than Nc3."],
  ["your_games", "pz-skip", "/api/puzzle/next?source=your_games", "Skip this card?", "Skip this card?"],
]) {
  const page = await opened(source, helpless, touch);
  const label = text(page.$(id)), nexts = url.includes("next") ? page.asked(url + (source === "lichess" ? "?" : "")) : [];
  assert.ok(nexts.length <= 1);
  await page.press(id);
  assert.equal(page.shows("pz-sure-text"), sentence);
  assert.equal(page.shows("pz-ghosts"), null);
  assert.ok(page.$("pz-confirm").disabled);
  await page.press("pz-keep");
  assert.equal(page.shows("pz-sure"), null);
  assert.equal(text(page.$(id)), label);
  await page.press(id);
  await page.press("board");
  assert.equal(page.shows("pz-sure"), null);
  const address = id === "pz-skip" && source === "lichess" ? "/api/puzzle/next?" : url;
  assert.deepEqual(page.asked(address), []);
  await page.press(id);
  assert.equal(page.shows("pz-sure-yes"), label);
  await page.press("pz-sure-yes");
  assert.equal(page.asked(address).length, 1);
  assert.equal(page.shows("pz-sure"), null);
  await page.pass(1000);
  if (id === "pz-skip") continue;
  const again = await opened(source, helpless, touch);
  await again.play("c4f7");
  await again.press("pz-confirm");
  await again.pass(1000);
  await again.press(id);
  assert.equal(again.shows("pz-sure-text"), missed);
}

// The hint names the square and says what it cost.
{
  const page = await opened("lichess", helpless);
  await page.press("pz-hint");
  assert.equal(page.shows("pz-status"), "Move the piece on h5. This card is now unrated.");
  await page.press("pz-hint");
  assert.equal(page.shows("pz-status"), "Move the piece on h5.");
}
{
  const page = await opened("your_games", helpless);
  await page.press("pz-hint");
  assert.equal(page.shows("pz-status"), "Move the piece on h5.");
}

// A move waits without a sign of what it is worth, and Undo move stands above the board only while it waits.
{
  const page = await opened("lichess", { "/api/puzzle/move": { correct: false, clue: "a check that mates" } }, touch);
  assert.equal(page.shows("pz-undo"), null);
  await page.play("h5f7");
  assert.equal(text(page.$("pz-confirm")), "Confirm Qxf7");
  assert.equal(page.ground.state.check, false);
  assert.equal(page.shows("pz-undo"), "Undo move");
  assert.doesNotMatch(text(page.$("workspace")), /[+#]/);
  await page.press("pz-undo");
  assert.equal(page.shows("pz-undo"), null);
  assert.ok(page.$("pz-confirm").disabled);
  assert.equal(page.ground.state.fen, blundered);
  assert.deepEqual(page.asked("/api/puzzle/move"), []);
  await page.play("h5f7");
  await page.press("pz-confirm");
  assert.equal(page.shows("pz-undo"), null);
  assert.deepEqual(plain(page.asked("/api/puzzle/move").map(unnumbered)), [{ id: "tactics-1", uci: "h5f7" }]);
}

// After a miss the clue stands below the question and the number of the try beside it. Both go when the line goes on.
{
  let moves = 0;
  const page = await opened("lichess", {
    "/api/puzzle/move": () => ++moves < 3 ? { correct: false, clue: "a check that mates" } : { correct: true, opponent_reply_uci: "e8e7" },
  });
  assert.equal(page.shows("pz-step"), "");
  await page.play("b1c3");
  assert.equal(page.shows("pz-status"), "Not quite. Clue: a check that mates.");
  assert.equal(page.shows("pz-step"), "Try 2");
  assert.equal(page.shows("pz-quiz-day"), "Card 5/10");
  await page.play("b1c3");
  assert.equal(page.shows("pz-step"), "Try 3");
  await page.play("c4f7");
  assert.equal(page.shows("pz-step"), "");
  assert.equal(page.shows("pz-status"), "");
  assert.equal(page.shows("pz-last-line"), "Last move 4…Ke7");
  await page.press("pz-skip");
  await page.pass(1000);
  moves = 0;
  await page.play("b1c3");
  assert.equal(page.shows("pz-step"), "Try 2");
  await page.press("pz-skip");
  await page.pass(1000);
  assert.equal(page.shows("pz-step"), "");
}

// The server counts a card with its first miss. A card that comes back after a reload keeps its number, in a run as well.
for (const [failed, branch, card] of [
  [false, null, "Card 5/10"], [true, null, "Card 4/10"], [true, { side: "white", moves: "e4 e5", label: "1. e4 e5", done: 1, total: 3 }, "Card 2/3"],
]) {
  const own = branch ? cards.your_games : cards.lichess;
  const entry = { version: 1, id: "back", parent: null, root: "home", kind: "solve", source: own.source, branch };
  const page = await start({ "/api/puzzle/current": { ...own, active: true, failed, fen: blundered } }, { entry });
  await page.pass(1000);
  assert.equal(page.shows("pz-status"), failed ? "Resumed — keep trying, or press Show solution." : "Resumed your puzzle.");
  assert.equal(page.shows("pz-quiz-day"), card);
}
// When the server does not say which card is open, Retry can be pressed. The board has no position yet and stays out of sight.
{
  const entry = { version: 1, id: "back", parent: null, root: "home", kind: "solve", source: "lichess" };
  let current = new Error("offline");
  const page = await start({ "/api/puzzle/current": () => current }, { entry });
  assert.deepEqual([page.shows("pz-status"), page.shows("pz-retry")], ["Could not check your puzzle. Retry to resume.", "Retry"]);
  assert.ok(!page.$("pz-retry").closest("[inert]"));
  assert.equal(page.$("board").style.visibility, "hidden");
  current = { ...cards.lichess, active: true, fen: blundered };
  await page.press("pz-retry");
  await page.pass(1000);
  assert.deepEqual([page.shows("pz-status"), page.shows("pz-retry")], ["Resumed your puzzle.", null]);
  assert.deepEqual([page.$("board").style.visibility, page.ground.state.fen], ["", blundered]);
}
// After a reload the page knows which card was open. When the server does not say whether it still is, the next one comes.
{
  const entry = { version: 1, id: "back", parent: null, root: "home", kind: "solve", source: "lichess" };
  const session = { chessAppSession: "1", pzResult: JSON.stringify({ source: "lichess", id: cards.lichess.id }) };
  const page = await start({ "/api/puzzle/current": new Error("offline") }, { entry, session });
  assert.deepEqual([page.asked("/api/puzzle/next?").length, page.shows("pz-status"), page.shows("pz-retry")], [1, "", null]);
}
// A card from the user's own games comes back with its opponent and its repeats.
{
  const entry = { version: 1, id: "back", parent: null, root: "home", kind: "solve", source: "your_games" };
  const page = await start({ "/api/puzzle/current": { ...cards.your_games, active: true, fen: blundered, games: 2 } }, { entry });
  await page.pass(1000);
  assert.deepEqual(["pz-status", "pz-source-badge", "pz-game-source"].map(page.shows), ["Resumed your puzzle.", "vs Ben · Jan 4", "Same mistake in 2 games"]);
}
// Who leaves a card open and starts the exercise again on Today gets that card, at the move it had come to. One that is answered or
// gone makes room for the next.
for (const [source, now, next] of [
  ["lichess", { ...cards.lichess, active: true, fen: punished }, 0], ["lichess", { ...cards.your_games, active: true, fen: blundered }, 0],
  ["your_games", { ...cards.your_games, active: true, fen: blundered }, 0], ["your_games", { ...cards.lichess, active: true }, 1],
  ["lichess", { ...cards.lichess, active: true, finished: true }, 1], ["lichess", { active: false }, 1], ["lichess", new Error("offline"), 1],
]) {
  let current = { active: false };
  const page = await opened(source, { "/api/puzzle/current": () => current }), served = "/api/puzzle/next?" + (source === "lichess" ? "" : "source=" + source);
  page.history.back();
  await page.pass(1000);
  current = now;
  for (const url of ["/api/puzzle/current", served]) page.asked(url);
  await page.press(page.document.querySelector(`#today-train [data-source="${source}"]`) ?? "today-continue");
  await page.pass(1000);
  assert.deepEqual([page.asked("/api/puzzle/current").length, page.asked(served).length, page.shows("pz-status")], [1, next, next ? "" : "Resumed your puzzle."]);
  assert.equal(page.ground.state.fen, next ? blundered : now.fen);
}
// The other exercises get their open card from the server anyway, and nobody asks for it.
for (const source of ["scan", "safety", "lines", "endgame"]) {
  const page = await opened(source);
  assert.deepEqual(page.asked("/api/puzzle/current"), [], source);
}
// The one that was mixed into Tactics comes back inside Tactics, after a reload and with Back and Forward, and Tactics goes on after it.
for (const reload of [true, false]) {
  const mixed = { "/api/puzzle/next": cards.your_games, "/api/puzzle/current": { ...cards.your_games, active: true, fen: blundered } };
  let page = await opened("lichess", mixed);
  if (reload) page = await start(mixed, { entry: page.history.state });
  else {
    page.history.back();
    await page.pass(1000);
    page.history.forward();
  }
  await page.pass(1000);
  assert.deepEqual(["pz-status", "task-title", "pz-quiz-day", "pz-source-badge"].map(page.shows), ["Resumed your puzzle.", "Tactics", "From your games", "vs Ben · Jan 4"]);
  assert.equal(page.document.body.dataset.source, "lichess");
  await page.press("pz-skip");
  await page.pass(1000);
  assert.equal(page.asked("/api/puzzle/next?").length, 1);
}

// Unsafe asks for the piece and can be taken back. Only the piece that was confirmed is sent.
for (const [options, change, before] of [
  [touch, {}, "Last move 3.Qh5"], [{}, {}, "Last move 3.Qh5"], [{}, { setup_move: undefined, setup_san: undefined }, null],
]) {
  const page = await opened("safety", { "/api/puzzle/next": { ...cards.safety, ...change }, "/api/puzzle/answer": {
    phase: "prove", fen: blundered, legal_moves: ["h5f7", "b1c3"], prompt: "Not that piece. You are the opponent now: play the move that punishes it.",
  } }, options);
  const answers = () => ["pz-safety-safe", "pz-safety-unsafe"].map(page.shows);
  await page.tap("e8");
  assert.equal(page.shows("pz-status"), "Tap Safe or Unsafe first.");
  await page.press("pz-safety-unsafe");
  assert.deepEqual(question(page), ["What do you lose?", "Tap that piece, or your king if it's mate."]);
  assert.equal(page.shows("pz-status"), "");
  assert.deepEqual(answers(), [null, null]);
  assert.deepEqual(["pz-side", "pz-last-line"].map(page.shows), [null, "Proposed move Nf6"]);
  await page.press("pz-change");
  assert.deepEqual(question(page), ["Safe to play your knight to f6 (Nf6)?", ""]);
  assert.deepEqual(answers(), ["Safe", "Unsafe"]);
  assert.deepEqual(["pz-side", "pz-last-line"].map(page.shows), ["Black to move", before]);
  assert.equal(page.shows("pz-change"), null);
  await page.press("pz-safety-unsafe");
  if (options.phone) {
    await page.tap("d8");
    assert.equal(text(page.$("pz-confirm")), "Confirm d8");
    assert.equal(page.shows("pz-undo"), null);
    await page.press("pz-change");
    assert.ok(page.$("pz-confirm").disabled);
    await page.press("pz-safety-unsafe");
  }
  assert.deepEqual(page.asked("/api/puzzle/answer"), []);
  await page.tap("f6");
  if (options.phone) await page.press("pz-confirm");
  assert.deepEqual(plain(page.asked("/api/puzzle/answer").map(unnumbered)), [{ id: "safety-1", call: "unsafe", square: "f6" }]);
  // Now the user is the opponent and plays the punishing move.
  assert.deepEqual(question(page), ["Not that piece.", "You are the opponent now: play the move that punishes it."]);
  assert.deepEqual(answers(), [null, null]);
  assert.equal(page.shows("pz-change"), null);
  assert.deepEqual(["pz-side", "pz-last-line"].map(page.shows), ["White to move", "Last move 3…Nf6"]);
  assert.deepEqual(helps(page), ["Show it"]);
  if (!options.phone) continue;
  await page.press("pz-solution");
  assert.equal(page.shows("pz-sure-text"), "Show it? This ends the card.");
  await page.press("pz-keep");
  assert.deepEqual(helps(page), ["Show it"]);
}

// A message about an answer that was not sent goes with Change answer. With the result the last move stands above the board again.
{
  const result = { phase: "done", ok: true, headline: "Right.", explain: "Nf6 leaves f7 to the queen.", marks: { squares: [] }, line: { ucis: [], sans: [] } };
  let answer = { error: "Made up." };
  const page = await opened("safety", { "/api/puzzle/answer": () => answer, "/api/puzzle/move": { ...result, found: true } });
  const above = () => ["pz-side", "pz-last-line", "pz-change"].map(page.shows);
  await page.press("pz-safety-unsafe");
  await page.tap("d8");
  assert.equal(page.shows("pz-status"), "Made up.");
  await page.press("pz-change");
  assert.equal(page.shows("pz-status"), "");
  answer = result;
  await page.press("pz-safety-unsafe");
  await page.tap("d8");
  assert.equal(page.shows("pz-verdict"), "Right First try");
  assert.deepEqual(above(), ["Black to move", "Last move 3.Qh5", null]);
  answer = { phase: "prove", fen: blundered, legal_moves: ["h5f7"], prompt: "Not safe. Punish it." };
  await page.press("pz-next");
  await page.pass(1000);
  await page.press("pz-safety-safe");
  await page.pass(1000);
  assert.deepEqual(above(), ["White to move", "Last move 3…Nf6", null]);
  await page.play("h5f7");
  assert.equal(page.shows("pz-verdict"), "Right after a miss");
  assert.deepEqual(above(), ["Black to move", "Last move 4.Qxf7#", null]);
}
// Without its question or its moves the reply cannot be played: the card stays, and the user can answer again.
for (const missing of [{ prompt: "" }, { legal_moves: undefined }, { legal_moves: [] }]) {
  const page = await opened("safety", { "/api/puzzle/answer": {
    phase: "prove", fen: blundered, legal_moves: ["h5f7"], prompt: "Not safe. Punish it.", ...missing,
  } });
  await page.press("pz-safety-safe");
  assert.equal(page.shows("pz-status"), "Couldn't send your answer. Try again.");
  assert.deepEqual([page.shows("pz-prompt-line"), page.shows("pz-safety-safe")], ["Safe to play your knight to f6 (Nf6)?", "Safe"]);
}
// The proposed move is answered with the buttons. Played on the board it goes back and is not sent.
{
  const page = await opened("safety", { "/api/puzzle/move": { error: "Made up." } });
  await page.play("g8f6");
  assert.deepEqual(page.asked("/api/puzzle/move"), []);
  assert.deepEqual([page.ground.state.fen, page.shows("pz-safety-safe")], [attacked, "Safe"]);
}

// After Tactic the user plays, and nothing tells whether there is one. A wrong try says why and gives one more.
{
  const misses = [
    { correct: false, can_retry: true, headline: "Not the tactic.", refutation_uci: ["f6h5"],
      refutation: { san: "Bxf7+", why: "loses the bishop for a pawn", words: ["You: Bxf7+", "They: Kxf7"] } },
    { correct: false, can_retry: false, headline: "Not the tactic either.", refutation: { san: "Nc3", why: null, words: [] }, solution_uci: ["h5f7"] },
  ];
  const page = await opened("scan", {
    "/api/puzzle/answer": { phase: "line", odds: "With these signs there is a tactic 7 times out of 10." },
    "/api/puzzle/move": () => misses.shift(),
  });
  await page.press("pz-scan-yes");
  await page.pass(100);
  assert.deepEqual(question(page), ["Play it.", "Every move until it wins."]);
  assert.deepEqual(helps(page), ["Show line"]);
  assert.equal(page.shows("pz-scan-yes"), null);
  assert.equal(page.shows("pz-result"), null);
  assert.doesNotMatch(text(page.$("workspace")), /7 times/);
  await page.play("c4f7");
  assert.equal(page.shows("pz-status"), "Not the tactic. Bxf7+: loses the bishop for a pawn. One more try.");
  assert.deepEqual(helps(page), ["Show line"]);
  await page.play("b1c3");
  assert.equal(page.shows("pz-status"), "Not the tactic either.");
}
// Their reply inside the line is the last move, in the header too.
{
  const page = await opened("scan", {
    "/api/puzzle/answer": { phase: "line" }, "/api/puzzle/move": { correct: true, verdict: "keeps", opponent_reply_uci: "e8e7" },
  });
  await page.press("pz-scan-yes");
  assert.equal(page.shows("pz-last-line"), "Last move 3…Nf6");
  await page.play("c4f7");
  assert.deepEqual(["pz-status", "pz-side", "pz-last-line"].map(page.shows), ["That works too. Keep going.", "White to move", "Last move 4…Ke7"]);
  assert.deepEqual(plain(page.ground.state.lastMove), ["e8", "e7"]);
}
{
  const page = await opened("scan", { "/api/puzzle/answer": { phase: "line", odds: "" } }, touch);
  await page.press("pz-scan-yes");
  await page.press("pz-confirm");
  await page.press("pz-solution");
  assert.equal(page.shows("pz-sure-text"), "Show line? This ends the card.");
}
// No tactic was right, but one move is better than the rest.
{
  const page = await opened("scan", { "/api/puzzle/answer": { phase: "prove", fen: blundered, legal_moves: ["b1c3"], prompt: "Right, no tactic. So what do you play?" } });
  await page.press("pz-scan-no");
  assert.deepEqual(question(page), ["Right, no tactic.", "So what do you play?"]);
  assert.deepEqual(helps(page), ["Show it"]);
}

// A big first miss in a game of the user's own: the user answers it as the opponent, then looks for the move again.
{
  const page = await opened("your_games", { "/api/puzzle/move": {
    correct: false, source: "your_games", phase: "prove", fen: after(...opening, "Qh5", "Nf6", "Nc3"), legal_moves: ["f6h5"], repeat: null,
    refutation_uci: ["f6h5"], prompt: "You are the opponent now: punish it.",
  } }, touch);
  await page.play("b1c3");
  await page.press("pz-confirm");
  await page.pass(1000);
  assert.deepEqual([page.shows("pz-prompt-line"), page.shows("pz-status")], ["You are the opponent now: punish it.", "Still drops too much."]);
  assert.deepEqual(helps(page), ["Show it"]);
  assert.equal(page.shows("pz-last-line"), "Last move 4.Nc3");
  await page.press("pz-solution");
  assert.equal(page.shows("pz-sure-text"), "Show it?");
  await page.press("pz-sure-yes");
  assert.deepEqual(question(page), ["Find a better move than you played", "You played Nc3. It cost 36% win chance."]);
  assert.equal(page.shows("pz-step"), "Try 2");
  assert.equal(page.shows("pz-last-line"), "Last move 3…Nf6");
  assert.deepEqual(helps(page), ["Hint", "Show solution", "Skip"]);
}

// Line vision reads its moves in the head: the list, two squares, and a waiting move that can be taken back.
{
  const page = await opened("lines", {}, touch);
  const list = page.$("pz-lines").querySelectorAll("li");
  assert.deepEqual(list.map(text), ["They Nc6", "You Bb5", "They a6"]);
  assert.deepEqual(list.map(row => row.querySelector(".disk").classList.contains("white")), [false, true, false]);
  await page.tap("b5");
  assert.equal(page.shows("pz-prompt-sub"), "From b5. Tap b5 again to clear.");
  await page.tap("b5");
  assert.equal(page.shows("pz-prompt-sub"), "Where does the best move go?");
  await page.tap("b5");
  await page.tap("c6");
  assert.equal(text(page.$("pz-confirm")), "Confirm b5 → c6");
  assert.equal(page.shows("pz-undo"), "Undo move");
  await page.press("pz-undo");
  assert.equal(page.shows("pz-prompt-sub"), "Where does the best move go?");
}
// What the page has to say about the card before stands in the same line on every kind of card, and the question stays as it is. It is
// gone as soon as the user answers.
for (const options of [touch, {}]) {
  for (const [source, answer, words] of [
    ["scan", page => page.press("pz-scan-yes")], ["safety", page => page.press("pz-safety-safe")], ["safety", page => page.press("pz-safety-unsafe")],
    ["lines", async page => { await page.tap("b5"); await page.tap("c6"); }], ["lichess", page => page.play("c4f7"), "Checking…"],
    ["your_games", page => page.play("c4f7"), "Checking…"], ["endgame", page => page.play("a1a3"), "Thinking…"],
  ]) {
    const session = { chessAppSession: "1", pzMoves: JSON.stringify([{ id: "card-0", uci: "a2a4", sent: 1 }]) };
    const refuses = { "/api/puzzle/moves": new Failure({ error: "Made up." }, 409) };
    const page = await start(refuses, { ...options, session, late: "/api/puzzle/moves" });
    await page.open(source);
    await page.arrive();
    await page.pass(1000);
    assert.deepEqual([page.shows("pz-status"), text(page.$("route-message"))], ["Your last move may not be on record.", ""], source);
    assert.deepEqual(question(page), question(await opened(source, {}, options)));
    for (const url of ["/api/puzzle/answer", "/api/puzzle/move"]) page.hold(url);
    await answer(page);
    if (page.shows("pz-confirm") && !page.$("pz-confirm").disabled) await page.press("pz-confirm");
    assert.equal(page.shows("pz-status"), words ?? "", source);
  }
}

// An answer that the server does not take leaves the question, and Retry asks for the next card.
{
  const page = await opened("lines", { "/api/puzzle/answer": { error: "Made up." } });
  page.asked("/api/puzzle/next?source=lines");
  await page.tap("b5");
  await page.tap("c6");
  assert.deepEqual(["pz-status", "pz-retry", "pz-prompt-sub"].map(page.shows), ["Made up.", "Retry", "Where does the best move go?"]);
  await page.press("pz-retry");
  await page.pass(1000);
  assert.equal(page.asked("/api/puzzle/next?source=lines").length, 1);
  assert.deepEqual(["pz-status", "pz-retry", "pz-prompt-sub"].map(page.shows), ["", null, "Where does the best move go?"]);
}

// Endgames count their five moves. The advice waits behind Tip until it is asked for.
{
  const page = await opened("endgame", { "/api/puzzle/move": { is_complete: false, opponent_reply_uci: "e3e4", opponent_reply_san: "Ke4", move_index: 2 } });
  assert.equal(page.shows("pz-step"), "Move 1 of 5");
  assert.deepEqual(count(page, "pz-moves"), [0, 5]);
  const tip = page.$("pz-endgame-help");
  assert.ok(tip.shown && !tip.open);
  assert.equal(text(tip.querySelector("summary")), "Tip");
  assert.match(text(tip), /Rook endings.*Rooks belong behind passed pawns/);
  await page.play("a1a3");
  assert.equal(page.shows("pz-step"), "Move 2 of 5");
  assert.deepEqual(count(page, "pz-moves"), [1, 5]);
  assert.equal(page.shows("pz-last-line"), null);
}
{
  const page = await opened("endgame", { "/api/puzzle/next": url => url.endsWith("=endgame") ? { ...cards.endgame, goal: "draw", tip: null } : cards.scan });
  assert.equal(page.shows("pz-prompt-line"), "Hold the draw");
  assert.equal(page.shows("pz-endgame-help"), null);
  await page.press("task-back");
  await page.pass(1000);
  await page.open("scan");
  assert.equal(page.shows("pz-prompt-line"), "Do you have a tactic?");
  assert.equal(page.shows("pz-step"), "");
  assert.deepEqual(count(page, "pz-moves"), [0, 0]);
}

// The keys 1 and 2 press the two answers that are on the page, and nothing else.
for (const [source, key, sent] of [
  ["scan", "1", "tactic"], ["scan", "2", "no_tactic"], ["safety", "1", "safe"], ["safety", "2", null], ["scan", "3", null], ["lichess", "1", null],
]) {
  const page = await opened(source, { "/api/puzzle/answer": { error: "Made up." } });
  await page.key(key);
  assert.deepEqual(page.asked("/api/puzzle/answer").map(body => body.call), sent ? [sent] : []);
  if (source === "safety" && key === "2") {
    assert.equal(page.shows("pz-prompt-line"), "What do you lose?");
    await page.key("1");
    assert.deepEqual(page.asked("/api/puzzle/answer"), []);
  }
}

// Without a card the message and its button stand where the question was.
const alone = page => ["pz-prompt", "pz-ghosts", "pz-scan", "pz-safety", "pz-lines", "pz-confirm", "pz-position"].filter(id => page.$(id).shown);
{
  const page = await start({ "/api/puzzle/next": new Error("offline") }, touch);
  const through = page.hold("/api/puzzle/next?source=scan");
  await page.open("scan");
  assert.equal(page.shows("pz-status"), "Loading…");
  assert.deepEqual(alone(page), []);
  await through();
  await page.pass(100);
  assert.equal(page.shows("pz-status"), "Couldn't load a puzzle.");
  assert.equal(page.shows("pz-retry"), "Retry");
  assert.deepEqual(alone(page), []);
  assert.ok(page.$("board").shown);
}
{
  const page = await opened("safety", { "/api/puzzle/next": { empty: "This is all for today.", day: { ...quizDay, done: 10, text: "Today 10/10 done · right first try 7/10" } } });
  assert.equal(page.shows("pz-status"), "This is all for today.");
  assert.equal(page.shows("pz-home"), "Back to Today");
  assert.equal(page.shows("pz-quiz-day"), "Today 10/10");
  assert.equal(page.shows("pz-retry"), null);
  assert.ok(page.$("pz-ask").contains(page.$("pz-home")));
}
for (const [goals, day] of [[{ tactics: 10 }, "Today 0/10"], [undefined, null]]) {
  const page = await opened("lichess", { "/api/puzzle/next": { empty: "No puzzles available." }, "/api/puzzle/day": { goals } });
  assert.equal(page.shows("pz-quiz-day"), day);
}

// Storm keeps its own message and Retry, and gives both back.
{
  const page = await start({ "/api/puzzle/storm/start": { error: "No puzzles today." } });
  await page.press("pz-mode-storm");
  await page.pass(100);
  await page.press("pz-storm-start");
  await page.pass(100);
  assert.equal(page.shows("pz-status"), "No puzzles today.");
  assert.equal(page.shows("pz-ask"), null);
  await page.press("task-back");
  await page.pass(1000);
  await page.open("scan");
  assert.ok(page.$("pz-ask").contains(page.$("pz-status")));
  assert.deepEqual(question(page), ["Do you have a tactic?", ""]);
}

// A run from Openings: the name of the line, its own count, and the way back to the whole deck.
{
  const branch = { side: "white", moves: "e4 e5", label: "1. e4 e5", done: 1, total: 3 };
  const entry = { version: 1, id: "run", parent: null, root: "openings", kind: "solve", source: "your_games", branch, tab: "openings" };
  const page = await start({}, { entry });
  await page.pass(1000);
  if (page.document.body.dataset.view !== "solve") throw new Error("the run did not open: " + page.document.body.dataset.view);
  assert.equal(page.shows("pz-source-badge"), "1. e4 e5");
  assert.equal(page.shows("pz-quiz-day"), "Card 2/3");
  assert.deepEqual(count(page, "pz-track"), [1, 3]);
  assert.equal(page.shows("pz-first-try"), "");
  assert.equal(page.shows("pz-full-deck"), "Back to the full deck");
  await page.press("pz-full-deck");
  await page.pass(1000);
  assert.equal(page.shows("pz-source-badge"), "vs Ben · Jan 4");
  assert.equal(page.shows("pz-quiz-day"), "Card 8/30");
}
