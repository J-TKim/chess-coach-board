import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

const read = name => readFileSync(new URL("../../frontend/" + name, import.meta.url), "utf8");
const index = read("index.html");
const training = read("training.js").split('from "/main.js";')[1].replace(/^export /gm, "");
const { Chess, validateFen } = await import("data:text/javascript;base64," + Buffer.from(read("vendor/chess.min.js")).toString("base64"));
const chess = new Chess();
const start = chess.fen();
const noop = () => {};

const elements = new Map();
function $(id) {
  if (!elements.has(id)) {
    assert.ok(index.includes(`id="${id}"`), "missing #" + id);
    elements.set(id, {
      id, hidden: true, style: {}, classList: { toggle: noop, remove: noop }, parentElement: { addEventListener: noop },
      addEventListener(event, fn) { this[event] = fn; },
      replaceChildren(...children) { this.children = children; },
      setAttribute: noop, querySelector: () => ({}),
    });
  }
  return elements.get(id);
}

const train = index.split('id="train-start"')[1].split('id="train-retry"')[0];
const picker = train.split(" data-picker>")[1].split('<div class="train-more">')[0];
const buttons = [...train.matchAll(/<button [^>]*id="([^"]+)"[^>]*data-source="([^"]+)"[^>]*>([\s\S]*?)<\/button>/g)]
  .map(([, id, source, content]) => Object.assign($(id), {
    dataset: { source }, textContent: content, querySelector: () => ({ textContent: content.match(/<strong>(.+?)<\/strong>/)?.[1] || content }),
    cloneNode(deep) { assert.ok(deep); return { ...this }; },
  }));
$("train-start").querySelectorAll = () => buttons;
$("train-start").querySelector = selector => {
  assert.equal(selector, "[data-picker]");
  return { cloneNode: deep => {
    assert.ok(deep);
    const cloned = buttons.filter(b => picker.includes(`id="${b.id}"`)).map(b => b.cloneNode(true));
    return {
      buttons: cloned,
      querySelector: selector => selector === ".drills" ? { append: button => cloned.push(button) } : null,
      querySelectorAll: selector => selector === "[id]" ? cloned : [],
    };
  } };
};

const frames = [];
const board = {};
const requests = [];
const pending = [];
const timers = [];
const motion = { matches: false };
const tick = () => new Promise(resolve => setImmediate(resolve));
let context = {
  $, Chess, chess, validateFen, URLSearchParams, reducedMotion: motion,
  COARSE_MQ: { addEventListener: noop }, isCoarsePointer: () => false,
  document: { body: { classList: { toggle: noop, remove: noop } }, addEventListener: noop,
    querySelector: () => ({}), querySelectorAll: () => [] },
  window: { scrollTo: noop }, requestAnimationFrame: noop,
  lsGet: noop, lsSet: noop, escapeHtml: s => s, addChatMsg: noop, clearBoardShapes: noop, closeHistoryDrawer: noop,
  setOrient: side => { context.orient = side; },
  ground: {
    set(settings) {
      Object.assign(board, settings);
      if (settings.fen) frames.push(settings.fen);
    },
    cancelMove: noop, stop: noop, setShapes: noop, setAutoShapes: noop,
  },
  turnColor: () => chess.turn() === "w" ? "white" : "black",
  drawArrows: () => { board.shapes = structuredClone(context.snapshot().shapes); },
  computeDests() { assert.fail("A Line vision card must never enable moves"); },
  sleep: tick,
  AbortSignal: {
    timeout(delay) {
      const controller = new AbortController();
      timers.push({ delay, fire: () => controller.abort() });
      return controller.signal;
    },
  },
  fetch(url, opts) {
    if (url === "/api/puzzle/state") return Promise.resolve({ json: () => ({}) });
    assert.ok(["/api/puzzle/next?source=lines", "/api/puzzle/answer"].includes(url), url);
    if (url === "/api/puzzle/answer") {
      assert.equal(opts.method, "POST");
      assert.equal(opts.signal, undefined);
    }
    requests.push(opts?.body ? JSON.parse(opts.body) : "next");
    if (requests.length === 1) {
      return new Promise((_, reject) => opts?.signal?.addEventListener("abort", () => reject(opts.signal.reason)));
    }
    return new Promise((resolve, reject) => pending.push({ resolve: body => resolve({ json: () => body }), reject }));
  },
};
const script = training + `
  initTraining();
  setPuzzleConfig({ enabled: true, has_engine: false });
  this.snapshot = () => ({ shapes: puzzleShapes, busy: puzzleBusy, done: puzzleDone, id: puzzleData?.id });
`;
runInNewContext(script, context);

assert.match(train, /class="drill-row" data-source="lines"/);
const today = $("today-train").children[0].buttons;
const drills = today.filter(b => b.textContent.includes("<strong>"));
assert.deepEqual(drills.map(b => b.dataset.source), ["scan", "safety", "lines"]);
assert.deepEqual(today.filter(b => b.dataset.source === "lines").map(b => b.id), ["today-pz-src-lines"]);
assert.equal($("pz-src-lines").id, "pz-src-lines");
const choice = context.trainingChoice("lines");
assert.equal(choice.title, "Line vision");
assert.equal(choice.kind, "drill");
assert.equal(choice.available, true);
assert.equal(context.trainingChoice("your_games").available, false);

const card = {
  id: "sample", source: "lines", kind: "reply", fen: start, side_to_move: "white",
  words: ["You: Nf3", "They: d5", "You: Ne5", "They: Bf5"],
  question: "Your move. Where does the best move go?",
};
// The line has the four half-moves of the card, the best move and two more.
const result = {
  phase: "done", ok: true, headline: "Right.", expected: "e5f7", answer: "e5f7",
  line: {
    base: start, ucis: ["g1f3", "d7d5", "f3e5", "c8f5", "e5f7", "e8f7", "g2g4"],
    sans: ["Nf3", "d5", "Ne5", "Bf5", "Nxf7", "Kxf7", "g4"],
  },
  marks: { move: "e5f7", squares: [] },
};
const positions = line => {
  const board = new Chess(line.base);
  return [line.base, ...line.sans.map(san => { board.move(san); return board.fen(); })];
};
// The board rests on this step of the line, with the arrow of the best move or of the move just played.
const rests = ({ line, marks }, step, brush) => {
  const uci = brush === "blue" ? marks.move : line.ucis[step - 1];
  assert.equal(chess.fen(), positions(line)[step]);
  assert.equal(board.fen, chess.fen());
  assert.deepEqual(board.shapes, [{ orig: uci.slice(0, 2), dest: uci.slice(2, 4), brush }]);
  assert.equal($("pz-review-label").textContent, `Move ${step} / ${line.sans.length}: ${line.sans[step - 1]}`);
};
const playButton = { closest: selector => selector === "[data-answer-play]" };
const playLine = () => $("pz-quiz-result").click({ target: playButton });
// The page doesn't say that the moves are from a game, and no button opens it.
const noGame = () => {
  for (const id of ["pz-source", "pz-source-badge", "pz-game-source", "pz-replay"]) assert.equal($(id).hidden, true, id);
};
const tap = square => context.onPuzzleSquare(square);
const snapshot = () => context.snapshot();
const ready = () => {
  assert.equal(snapshot().busy, false);
  assert.equal($("board").inert, false);
  assert.equal($("pz-solve").inert, false);
};
async function respond(body) {
  await tick();
  assert.equal(pending.length, 1);
  const request = pending.shift();
  if (body instanceof Error) request.reject(body);
  else request.resolve(body);
}
async function enter(payload, route = choice) {
  const load = context.setPuzzleMode(true, route);
  await respond(payload);
  await load;
  ready();
}

// A hung card request releases the queue and shows Retry.
const hung = context.setPuzzleMode(true, choice);
await tick();
assert.equal($("pz-status").textContent, "Loading…");
assert.equal($("pz-retry").hidden, true);
assert.equal(timers.length, 1);
assert.equal(timers[0].delay, 15000);
timers[0].fire();
await hung;
assert.equal($("pz-status").textContent, "Couldn't load a puzzle.");
assert.equal($("pz-retry").hidden, false);
const retried = $("pz-retry").onclick();
await respond({ ...card, day: { text: "Today 9/10 · right first try 7/9" } });
await retried;
ready();
assert.equal(snapshot().id, card.id);
assert.equal($("pz-retry").hidden, true);
assert.equal(board.fen, start);
assert.equal(board.movable.color, undefined);
assert.equal(board.movable.dests.size, 0);
assert.equal(board.drawable.enabled, false);
assert.equal(board.blockTouchScroll, true);
assert.equal(board.animation.enabled, false);
assert.equal($("pz-quiz-day").hidden, false);
assert.equal($("pz-quiz-day").textContent, "Today 9/10 · right first try 7/9");
noGame();
assert.match($("pz-lines").innerHTML, /<li>You: Nf3<\/li><li>They: d5<\/li><li>You: Ne5<\/li><li>They: Bf5<\/li>/);
assert.equal($("pz-prompt-line").textContent, card.question);
assert.equal($("pz-prompt-sub").textContent, "Tap the start square, then the destination.");
assert.equal(context.orient, "white");
await context.onPuzzleMove("e2", "e4");
assert.equal(chess.fen(), start);
tap("e5"); // e5 is empty on the visible board.
assert.deepEqual(board.shapes, [{ orig: "e5", brush: "blue" }]);
assert.match($("pz-prompt-sub").textContent, /e5 again to clear/);
tap("e5");
assert.deepEqual(board.shapes, []);
assert.equal($("pz-prompt-sub").textContent, "Tap the start square, then the destination.");
assert.deepEqual(requests, ["next", "next"]);
tap("e5");
const sent = tap("f7");
tap("h8");
await tick();
assert.deepEqual(requests, ["next", "next", { id: card.id, call: "reply", uci: "e5f7" }]);
assert.ok(frames.every(fen => fen === start));
assert.equal($("pz-result").hidden, true);
frames.length = 0;
await respond({ ...result, day: { text: "Today 10/10 done · right first try 8/10" } });
await sent;
assert.equal($("pz-quiz-day").hidden, false);
assert.equal($("pz-quiz-day").textContent, "Today 10/10 done · right first try 8/10");
// The replay stops at the best move. "Play line" goes on to the end.
assert.deepEqual(frames, positions(result.line).slice(0, 6));
rests(result, 5, "blue");
frames.length = 0;
await playLine();
assert.deepEqual(frames, positions(result.line));
rests(result, 7, "green");
assert.equal($("pz-verdict").textContent, "Right.");
assert.equal($("pz-result").hidden, false);
assert.equal($("pz-review-nav").hidden, false);
assert.equal(snapshot().done, true);
noGame();

// A card of seven half-moves for Black, missed. Four more follow the best move.
const black = {
  ...card, id: "second", side_to_move: "black",
  words: ["They: e4", "You: d5", "They: exd5", "You: Qxd5", "They: Nc3", "You: Qa5", "They: d4"],
};
const missed = {
  phase: "done", ok: false, headline: "Not quite: Nf6.",
  line: {
    base: start,
    ucis: ["e2e4", "d7d5", "e4d5", "d8d5", "b1c3", "d5a5", "d2d4", "g8f6", "g1f3", "c8f5", "f1c4", "e7e6"],
    sans: ["e4", "d5", "exd5", "Qxd5", "Nc3", "Qa5", "d4", "Nf6", "Nf3", "Bf5", "Bc4", "e6"],
  },
  marks: { move: "g8f6", squares: [] },
};
const next = $("pz-next").click();
await respond(black);
await next;
ready();
assert.equal(context.orient, "black");
assert.equal($("pz-quiz-day").hidden, true);
assert.equal($("pz-quiz-day").textContent, "");
assert.equal(chess.fen(), start);
tap("b8");
const pick = tap("c6");
frames.length = 0;
await respond(missed);
await pick;
assert.equal($("pz-quiz-day").hidden, true);
assert.deepEqual(requests.at(-1), { id: black.id, call: "reply", uci: "b8c6" });
assert.deepEqual(frames, positions(missed.line).slice(0, 9));
rests(missed, 8, "blue");
// The arrows step through the whole line, and only the best move is blue.
for (let step = 9; step <= 12; step++) {
  $("pz-review-next").click();
  rests(missed, step, "green");
}
assert.equal($("pz-review-next").disabled, true);
for (let step = 11; step > 0; step--) {
  $("pz-review-prev").click();
  rests(missed, step, step === 8 ? "blue" : "green");
}
$("pz-review-prev").click();
assert.equal($("pz-review-label").textContent, "Start position");
assert.equal(chess.fen(), start);
assert.equal($("pz-verdict").textContent, "Not quite: Nf6.");
noGame();

// Without a card the page says why, in the words of the server if it gave some, and Retry asks again.
for (const [answer, text] of [
  [new Error("offline"), "Couldn't load a puzzle."],
  [{ ...card, fen: "invalid" }, "Couldn't load a puzzle."],
  [{ ...card, words: [] }, "Couldn't load a puzzle."],
  [{ error: "Loading new cards. Try again in a moment." }, "Loading new cards. Try again in a moment."],
  [{ error: "No cards left. Lichess can't be reached." }, "No cards left. Lichess can't be reached."],
]) {
  await enter(answer);
  assert.equal($("pz-status").textContent, text);
  assert.equal($("pz-retry").hidden, false);
}
const retry = $("pz-retry").onclick();
await respond(card);
await retry;
for (const failure of [new Error("offline"), { error: "Try again" }, null, { ...result, line: { base: "stale" } }]) {
  tap("e5");
  const failed = tap("f7");
  await respond(failure);
  await failed;
  ready();
  assert.ok($("pz-status").textContent && !snapshot().done);
  assert.equal(chess.fen(), start);
  assert.deepEqual(board.shapes, []);
}

// A response from the previous visit cannot take over the card or keep input locked.
tap("e5");
const stale = tap("f7");
await tick();
await context.setPuzzleMode(false);
assert.equal(board.drawable.enabled, true);
assert.equal(board.blockTouchScroll, false);
const fresh = context.setPuzzleMode(true, choice);
await respond(result);
await stale;
await respond({ ...card, id: "fresh" });
await fresh;
ready();
assert.equal(snapshot().id, "fresh");
assert.equal(chess.fen(), start);
assert.equal($("pz-result").hidden, true);
tap("e5");
assert.equal(board.shapes[0].orig, "e5");
const playing = tap("f7");
await respond(result);
await tick();
await context.setPuzzleMode(false);
await playing;
await enter(card);
assert.equal(chess.fen(), start);
assert.equal(snapshot().done, false);

const previousLoad = context.setPuzzleMode(true, choice);
await tick();
const currentLoad = context.setPuzzleMode(true, choice);
await respond({ ...card, id: "stale" });
await previousLoad;
await respond({ ...card, id: "current" });
await currentLoad;
ready();
assert.equal(snapshot().id, "current");

// Next waits for the rejected answer and skips the stale request behind it.
tap("e5");
const failed = tap("f7");
await tick();
const request = context.cardRequest("/api/puzzle/answer", () => requests.push("stale"));
const load = $("pz-next").click();
await respond(new Error("offline"));
await failed;
assert.equal(await request, null);
await respond({ ...card, day: { text: "Today 0/10" } });
await load;
assert.deepEqual(requests.slice(-2), [{ id: "current", call: "reply", uci: "e5f7" }, "next"]);
ready();

motion.matches = true;
frames.length = 0;
tap("e5");
const reduced = tap("f7");
await respond(result);
await reduced;
assert.equal($("pz-quiz-day").hidden, true);
assert.equal($("pz-quiz-day").textContent, "");
// With reduced motion the board goes straight to the best move, and "Play line" straight to the end.
assert.deepEqual(frames, [positions(result.line)[5]]);
rests(result, 5, "blue");
assert.equal($("pz-verdict").textContent, "Right.");
frames.length = 0;
await playLine();
assert.deepEqual(frames, [positions(result.line)[7]]);
rests(result, 7, "green");

motion.matches = false;

// The answered card comes back at the best move: with Previous from an open card, and after leaving the drill.
const follow = $("pz-next").click();
await respond(black);
await follow;
$("pz-prev").click();
assert.equal(snapshot().id, card.id);
assert.equal($("pz-result").hidden, false);
rests(result, 5, "blue");
await playLine();
const saved = context.trainingSnapshot();
await context.setPuzzleMode(false);
await context.setPuzzleMode(true, { ...choice, resume: true, snapshot: saved });
assert.equal(snapshot().id, card.id);
assert.equal($("pz-verdict").textContent, "Right.");
assert.equal($("pz-result").hidden, false);
rests(result, 5, "blue");

// A line has 3 to 7 half-moves and one question. The other two kinds are gone.
const spoken = ["You: e4", "They: d5", "You: exd5", "They: Qxd5", "You: Nc3", "They: Qa5", "You: d4", "They: Nf6"];
for (const [kind, sizes] of [["reply", [1, 2, 3, 4, 5, 6, 7, 8]], ["hanging", [3]], ["take", [3, 4]]]) {
  for (const n of sizes) {
    const words = spoken.slice(0, n);
    await enter({ ...card, id: kind + n, kind, words });
    const loaded = kind === "reply" && n >= 3 && n <= 7;
    assert.equal($("pz-status").textContent, loaded ? "" : "Couldn't load a puzzle.", kind + n);
    assert.equal($("pz-retry").hidden, loaded);
    assert.equal($("pz-lines").hidden, !loaded);
    if (loaded) assert.equal($("pz-lines").innerHTML.match(/<li>[^<]+/g).join(), words.map(word => "<li>" + word).join());
  }
}
