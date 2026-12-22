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
const replayClicks = [];
$("pz-replay").addEventListener = (event, fn) => { if (event === "click") replayClicks.push(fn); };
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
assert.deepEqual(drills.map(b => b.dataset.source), ["threats", "scan", "safety", "lines"]);
assert.deepEqual(today.filter(b => b.dataset.source === "lines").map(b => b.id), ["today-pz-src-lines"]);
assert.equal($("pz-src-lines").id, "pz-src-lines");
const choice = context.trainingChoice("lines");
assert.equal(choice.title, "Line vision");
assert.equal(choice.kind, "drill");
assert.equal(choice.available, true);
assert.equal(context.trainingChoice("your_games").available, false);

const card = {
  id: "sample", source: "lines", kind: "reply", fen: start, ply: 1,
  side_to_move: "white", reviewed_side: "white", badge: { black: "Opponent" },
  words: ["You: e4", "They: d5"],
  question: "It's your move. Where does the best move go?",
};
const result = {
  phase: "done", ok: true, headline: "Right.", expected: "e4d5", answer: "e4d5",
  line: { base: start, ucis: ["e2e4", "d7d5", "e4d5"], sans: ["e4", "d5", "exd5"] },
  marks: { move: "e4d5", squares: [] },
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
assert.equal($("pz-source-badge").textContent, "From your game vs Opponent · move 1");
assert.match($("pz-lines").innerHTML, /<li>You: e4<\/li><li>They: d5<\/li>/);
assert.equal($("pz-prompt-line").textContent, card.question);
await context.onPuzzleMove("e2", "e4");
assert.equal(chess.fen(), start);
tap("e4"); // e4 is empty on the visible board.
assert.deepEqual(board.shapes, [{ orig: "e4", brush: "blue" }]);
assert.match($("pz-prompt-sub").textContent, /e4 again to clear/);
tap("e4");
assert.deepEqual(board.shapes, []);
assert.deepEqual(requests, ["next", "next"]);
tap("e4");
const sent = tap("d5");
tap("h8");
await tick();
assert.deepEqual(requests, ["next", "next", { id: card.id, call: "reply", uci: "e4d5" }]);
assert.ok(frames.every(fen => fen === start));
assert.equal($("pz-result").hidden, true);
frames.length = 0;
await respond({ ...result, day: { text: "Today 10/10 done · right first try 8/10" } });
await sent;
assert.equal($("pz-quiz-day").hidden, false);
assert.equal($("pz-quiz-day").textContent, "Today 10/10 done · right first try 8/10");
const replay = new Chess();
assert.deepEqual(frames, [start, ...result.line.sans.map(san => { replay.move(san); return replay.fen(); })]);
assert.deepEqual(board.shapes, [{ orig: "e4", dest: "d5", brush: "blue" }]);
assert.equal($("pz-verdict").textContent, "Right.");
assert.equal($("pz-result").hidden, false);
assert.equal($("pz-review-nav").hidden, false);
assert.equal(snapshot().done, true);
assert.equal($("pz-replay").hidden, true);

const hanging = { ...card, id: "second", game_id: "game-two", ply: 17, kind: "hanging", question: "Which piece is now hanging?",
  words: ["You: Nf3", "They: d6", "You: Ne5"] };
const next = $("pz-next").click();
await respond(hanging);
await next;
ready();
assert.equal($("pz-quiz-day").hidden, true);
assert.equal($("pz-quiz-day").textContent, "");
assert.equal(chess.fen(), start);
const pick = tap("g1");
await respond({ phase: "done", ok: false, headline: "Not quite: Ne5.",
  line: { base: start, ucis: ["g1f3", "d7d6", "f3e5"], sans: ["Nf3", "d6", "Ne5"] },
  marks: { squares: ["e5"] } });
await pick;
assert.equal($("pz-quiz-day").hidden, true);
assert.deepEqual(requests.at(-1), { id: hanging.id, call: "hanging", square: "g1" });
assert.deepEqual(board.shapes.map(s => s.orig), ["e5"]);
context.solutionStep(-1);
context.solutionStep(1);
assert.deepEqual(board.shapes.map(s => s.orig), ["e5"]);
context.solutionStep(-3);
assert.equal($("pz-review-label").textContent, "Start position");
context.solutionStep(3);
assert.equal($("pz-review-label").textContent, "Move 3 / 3: Ne5");
assert.equal($("pz-verdict").textContent, "Not quite: Ne5.");

// A single click after the second result must open only the current game.
const opened = [];
context.openGameAt = (...args) => { opened.push(args); return true; };
assert.equal($("pz-replay").hidden, false);
let prevented = false;
const event = { preventDefault() { prevented = true; } };
$("pz-replay").onclick?.(event);
for (const listener of replayClicks) listener(event);
assert.equal(prevented, true);
assert.deepEqual(opened, [["game-two", "white", 16]]);

for (const failure of [new Error("offline"), { ...card, fen: "invalid" }, { ...card, words: [] }, { ...card, kind: "guess" }]) {
  await enter(failure);
  assert.equal($("pz-retry").hidden, false);
}
const retry = $("pz-retry").onclick();
await respond(card);
await retry;
for (const failure of [new Error("offline"), { error: "Try again" }, null, { ...result, line: { base: "stale" } }]) {
  tap("e4");
  const failed = tap("d5");
  await respond(failure);
  await failed;
  ready();
  assert.ok($("pz-status").textContent && !snapshot().done);
  assert.equal(chess.fen(), start);
  assert.deepEqual(board.shapes, []);
}

// A response from the previous visit cannot take over the card or keep input locked.
tap("e4");
const stale = tap("d5");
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
tap("e4");
assert.equal(board.shapes[0].orig, "e4");
const playing = tap("d5");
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
tap("e4");
const failed = tap("d5");
await tick();
const request = context.cardRequest("/api/puzzle/answer", () => requests.push("stale"));
const load = $("pz-next").click();
await respond(new Error("offline"));
await failed;
assert.equal(await request, null);
await respond({ ...card, day: { text: "Today 0/10" } });
await load;
assert.deepEqual(requests.slice(-2), [{ id: "current", call: "reply", uci: "e4d5" }, "next"]);
ready();

motion.matches = true;
frames.length = 0;
tap("e4");
const reduced = tap("d5");
await respond(result);
await reduced;
assert.equal($("pz-quiz-day").hidden, true);
assert.equal($("pz-quiz-day").textContent, "");
assert.deepEqual(frames, [replay.fen()]);
assert.equal($("pz-verdict").textContent, "Right.");

motion.matches = false;

// Every kind of card loads with 2 to 5 written moves. Only a take card has the Nothing button.
const nothing = () => $("pz-take-none").click();
for (const [kind, hint] of [
  ["hanging", "Tap one square."], ["reply", "Tap the start square, then the destination."], ["take", "Tap it, or tap Nothing."],
]) {
  for (const n of [1, 2, 3, 4, 5, 6]) {
    await enter({ ...card, id: kind + n, kind, words: Array(n).fill("You: e4") });
    const loaded = n > 1 && n < 6;
    assert.equal($("pz-status").textContent, loaded ? "" : "Couldn't load a puzzle.", kind + n);
    assert.equal($("pz-retry").hidden, loaded);
    assert.equal($("pz-take").hidden, kind !== "take" || !loaded, kind + n);
    if (loaded) assert.equal($("pz-prompt-sub").textContent, hint);
    if (kind === "take") continue;
    nothing();
    await tick();
    assert.equal(pending.length, 0);
  }
}

// Their capture ends the line. The piece that takes back may stand on a square that is empty on the board.
function takeCard(id, before, sans, squares) {
  const game = new Chess();
  for (const san of before) game.move(san);
  const base = game.fen();
  const moves = sans.map(san => game.move(san));
  return {
    card: {
      ...card, id, kind: "take", fen: base, question: `They just took on ${moves.at(-1).to}. What can take back?`,
      words: moves.map(move => (move.color === "w" ? "You: " : "They: ") + move.san),
    },
    result: {
      phase: "done", ok: true, headline: "Right.", expected: squares[0] || "none",
      line: { base, ucis: moves.map(move => move.from + move.to), sans }, marks: { move: null, squares },
    },
    fens: [base, ...moves.map(move => move.after)],
  };
}
const two = takeCard("two", ["e4", "d5"], ["Nc3", "dxe4"], ["c3"]);
const five = takeCard("five", ["e4"], ["d5", "exd5", "Nf6", "Nc3", "Nxd5"], ["c3"]);
const queen = takeCard("queen", ["e4"], ["d5", "exd5", "Qxd5"], []);
for (const [take, square, ok, headline] of [
  [two, "c3", true, "Right."], [five, "c3", true, "Right."], [queen, "e4", false, "Not quite: nothing can take back."],
  [two, null, false, "Not quite: Nc3 takes back."], [five, null, false, "Not quite: Nc3 takes back."], [queen, null, true, "Right."],
]) {
  await enter(take.card);
  assert.equal($("pz-prompt-line").textContent, take.card.question);
  assert.equal($("pz-lines").innerHTML.match(/<li>[^<]+/g).join(), take.card.words.map(word => "<li>" + word).join());
  frames.length = 0;
  const before = requests.length;
  const answered = square ? tap(square) : nothing();
  nothing();
  tap("a1");
  await tick();
  const call = square ? { call: "take", square } : { call: "none" };
  assert.deepEqual(requests.slice(before), [{ id: take.card.id, ...call }]);
  assert.deepEqual(frames, []);
  await respond({ ...take.result, ok, headline });
  await answered;
  assert.deepEqual(frames, take.fens);
  assert.deepEqual(board.shapes, take.result.marks.squares.map(orig => ({ orig, brush: "red" })));
  assert.equal($("pz-verdict").textContent, headline);
  assert.equal($("pz-result").hidden, false);
  assert.equal($("pz-take").hidden, true);
  nothing();
  await tick();
  assert.equal(pending.length, 0);
}

// A failed answer leaves both ways to answer, and Retry goes away with the next try.
await enter(two.card);
for (const failure of [new Error("offline"), { error: "Try again" }, null, { ...two.result, line: { base: "stale" } }]) {
  for (const send of [nothing, () => tap("c3")]) {
    const failed = send();
    assert.equal($("pz-retry").hidden, true);
    await respond(failure);
    await failed;
    ready();
    assert.equal($("pz-status").textContent, failure?.error || "Couldn't send your answer. Try again.");
    assert.equal($("pz-prompt-sub").textContent, "Tap it, or tap Nothing.");
    assert.equal($("pz-retry").hidden, false);
    assert.equal($("pz-take").hidden, false);
    assert.equal(chess.fen(), two.card.fen);
  }
}
const recovered = nothing();
await respond(two.result);
await recovered;
assert.equal(snapshot().done, true);
assert.equal($("pz-retry").hidden, true);

// The answered card comes back without the button: with Previous from an open card, and after leaving the drill.
const follow = $("pz-next").click();
await respond(five.card);
await follow;
assert.equal($("pz-take").hidden, false);
$("pz-prev").click();
assert.equal(snapshot().id, "two");
assert.equal($("pz-take").hidden, true);
const saved = context.trainingSnapshot();
await context.setPuzzleMode(false);
await context.setPuzzleMode(true, { ...choice, resume: true, snapshot: saved });
assert.equal(snapshot().id, "two");
assert.equal($("pz-result").hidden, false);
assert.equal($("pz-take").hidden, true);

// Leaving in the middle takes the button away. Coming back and a reload bring the card and its button again.
await enter(two.card);
await context.setPuzzleMode(false);
assert.equal($("pz-take").hidden, true);
nothing();
await enter(two.card);
assert.equal($("pz-take").hidden, false);
for (const id of elements.keys()) if (/^(board|pz-(?!src-))/.test(id)) elements.delete(id);
context = { ...context };
runInNewContext(script, context);
await enter(two.card, { ...choice, resume: true });
assert.equal($("pz-take").hidden, false);
const reopened = nothing();
await respond(two.result);
await reopened;
assert.deepEqual(requests.at(-1), { id: "two", call: "none" });
assert.equal(snapshot().done, true);
