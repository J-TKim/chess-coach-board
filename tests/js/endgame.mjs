import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

const read = name => readFileSync(new URL("../../frontend/" + name, import.meta.url), "utf8");
const html = read("index.html");
const training = read("training.js").split('from "/main.js";')[1].replace(/^export /gm, "");
const main = read("main.js");
const start = main.match(/function startSource\(e\) \{[\s\S]*?\n  \}/)[0];
const chat = main.match(/const escapeHtml = [^]*?;\r?\n\r?\n|(?:async )?function (?:renderMarkdown|addChatMsg|sendChat)\([^]*?\n\}/g).join("\n");
const autoload = main.match(/(?:async )?function (?:maybeAutoload|autoOpenLatest(?:Chesscom)?|sideForUser)\([^]*?\n\}/g).join("\n");
const helpers = main.match(/const resultClass = .+|function (?:historyRow|remoteResult|timeControl|formatTimeControl|shortGameDate|squareXY)\([^]*?\n\}/g).join("\n");
const { Chess } = await import("data:text/javascript;base64," + Buffer.from(read("vendor/chess.min.js")).toString("base64"));
const chess = new Chess();
const noop = () => {};
const nodes = new Map();
function element(id) {
  return {
    id, dataset: {}, style: {}, parentElement: { addEventListener: noop }, hidden: true, textContent: "",
    classList: { add: noop, remove: noop, toggle: noop },
    scrollIntoView: noop,
    addEventListener(event, fn) { this["on" + event] = fn; },
    setAttribute(key, value) { this[key] = value; },
    removeAttribute(key) { delete this[key]; },
    replaceChildren(child) { this.child = child; },
    querySelector: selector => selector === "strong" ? null : element(),
    querySelectorAll: () => [],
  };
}
function $(id) {
  assert.ok(html.includes('id="' + id + '"'), "missing selector " + id);
  if (!nodes.has(id)) nodes.set(id, element(id));
  return nodes.get(id);
}

const solve = html.split('id="train-solve"')[1].split("</section>")[0];
$("pz-src-lines").cloneNode = () => Object.assign(element("pz-src-lines"), { dataset: { source: "lines" } });
function picker(clone = false) {
  const buttons = [...solve.matchAll(/<button [^>]*id="([^"]+)" class="choice" data-source="([^"]+)"[^>]*>([^<]+)<\/button>/g)]
    .map(([, id, source, textContent]) => Object.assign(clone ? element(id) : $(id), { dataset: { source }, textContent }));
  const note = element("train-engine");
  note.textContent = solve.match(/<p id="train-engine"[^>]*>([^<]+)<\/p>/)[1];
  return {
    buttons, note, cloneNode: () => picker(true),
    querySelector: selector => selector === ".engine-note" ? note :
      selector === ".drills" ? { append: button => buttons.push(button) } : null,
    querySelectorAll: selector => selector === "[id]" ? [...buttons, note] :
      selector.includes("data-source") ? buttons.filter(b => selector.includes(b.dataset.source)) : [],
  };
}
const train = picker();
$("train-start").querySelector = () => train;
$("train-start").querySelectorAll = () => train.buttons;
const pickers = () => [train, $("today-train").child];
const help = $("pz-endgame-help"), retry = $("pz-endgame-retry");
const summary = element(), advice = element();
help.querySelector = selector => ({ summary, li: advice })[selector];
const card = {
  source: "endgame", id: "end-test", side_to_move: "black", reviewed_side: "black",
  fen: "r5k1/5ppp/8/8/8/8/PPP5/1R4K1 b - - 0 31", goal: "draw", tip: "rook",
  badge: { white: "test-white" }, move_number: 31, move_index: 1, move_limit: 5,
  day: { text: "Today 9/10 · right first try 7/9" },
};
const pending = [];
const json = data => ({ json: () => data });
let now = 1000, board, navigation;
const ctx = {
  $, Chess, chess, URLSearchParams, AbortSignal, performance: { now: () => now }, orient: "white",
  lsGet: noop, lsSet: noop, clearBoardShapes: noop, closeHistoryDrawer: noop, drawArrows: noop,
  chatGen: 0, chatSession: null, chatMove: null, chatFen: null, personalizeHistory: true,
  computeDests: () => new Map(), reducedMotion: { matches: false },
  COARSE_MQ: element(), isCoarsePointer: () => false,
  isPromotion: () => false, setOrient: color => { ctx.orient = color; },
  turnColor: () => chess.turn() === "w" ? "white" : "black",
  ground: { set(value) { board = value; }, stop: noop, cancelMove: noop, setShapes: noop, setAutoShapes: noop },
  document: {
    body: element(), createElement: element, addEventListener: noop, querySelector: () => element(),
    querySelectorAll: selector => selector === "[data-picker]" ? pickers() : pickers().flatMap(p => p.buttons),
  },
  setTimeout: fn => fn(), requestAnimationFrame: noop, sleep: async ms => { now += ms; },
  window: { scrollTo: noop }, trainingEnabled: true, route: { kind: "train" },
  navigate(kind, opts) { navigation = { kind, ...opts }; },
  fetch(url, options) {
    if (url === "/api/puzzle/state") return Promise.resolve(json({}));
    if (url === "/api/puzzle/next?source=endgame") return Promise.resolve(json({ ...card }));
    assert.equal(url, "/api/puzzle/move");
    assert.equal(options.method, "POST");
    return new Promise((resolve, reject) => pending.push({ body: JSON.parse(options.body), resolve, reject }));
  },
};
const app = runInNewContext([training, chat, start, autoload, helpers].join("\n") + `
  initTraining();
  sources.set("scan", {});
  sources.set("safety", {});
  ({ setPuzzleConfig, setPuzzleMode, onPuzzleMove, startSource, loadPuzzleStatCard, sendChat, shapes: () => puzzleShapes,
     maybeAutoload, historyRow, trainingChoice, setPuzzleSettings })
`, ctx);
const click = (button, currentTarget) => app.startSource({ currentTarget, target: { closest: () => button } });
for (const enabled of [false, true]) {
  app.setPuzzleConfig({ enabled: true, has_engine: enabled });
  for (const [i, picker] of pickers().entries()) {
    ctx.route.kind = i ? "home" : "train";
    assert.equal(picker.buttons.filter(b => b.dataset.source === "endgame").length, 1);
    const button = picker.buttons.find(b => b.dataset.source === "endgame");
    const mine = picker.buttons.find(b => b.dataset.source === "your_games");
    assert.equal(button.title, enabled ? "Play out endings from your own games against the engine" : picker.note.textContent);
    assert.equal(mine.title, enabled ? "Practice positions from your own analysed games" : picker.note.textContent);
    assert.equal(button.disabled, !enabled);
    assert.equal(mine.disabled, !enabled);
    assert.equal(picker.note.hidden, enabled);
    if (!enabled) assert.equal(button["aria-describedby"], picker.note.id);
    if (!enabled && i) assert.equal(button["aria-describedby"], "today-train-engine");
    navigation = undefined;
    click(button, $(i ? "today-train" : "train-start"));
    assert.equal(navigation?.kind, enabled ? "solve" : undefined);
  }
}
assert.equal(navigation.title, "Endgames");
assert.equal(navigation.source, "endgame");
app.setPuzzleSettings({ puzzle_auto_advance: true });
await app.setPuzzleMode(true, navigation);
assert.equal(board.orientation, "black");
assert.equal(board.movable.color, "black");
assert.equal($("pz-game-source").hidden, true);
assert.equal($("pz-source-badge").textContent, "From your game vs test-white · move 31");
assert.equal($("pz-quiz-day").hidden, false);
assert.equal($("pz-quiz-day").textContent, card.day.text);
assert.equal($("pz-prompt-line").textContent, "Hold the draw");
assert.equal($("pz-prompt-sub").textContent, "Move 1 of 5");
assert.equal(retry.hidden, true);
assert.equal($("pz-prev").hidden, true);
assert.equal(help.hidden, false);
assert.equal(help.open, true);
assert.equal(summary.textContent, "Tip: Rook endings");

const tick = () => new Promise(resolve => setImmediate(resolve));
async function submit(uci, secs, elapsed = secs) {
  now += elapsed * 1000 + 40;
  const done = app.onPuzzleMove(uci.slice(0, 2), uci.slice(2));
  await tick();
  assert.equal(board.movable.color, undefined);
  assert.equal($("pz-status").textContent, "Thinking…");
  const request = pending.shift();
  assert.deepEqual(request.body, { id: card.id, uci, secs });
  now += 5000;
  return { ...request, done };
}
const reply = { correct: true, is_complete: false, opponent_reply_uci: "a2a3", opponent_reply_san: "a3", move_index: 2 };
const first = await submit("h7h6", 4);
first.resolve(json(reply));
await first.done;
assert.equal(board.movable.color, "black");
assert.equal(board.lastMove.join(""), "a2a3");
assert.equal($("pz-last").textContent, "a3");
assert.equal($("pz-prompt-sub").textContent, "Move 2 of 5");
assert.equal($("pz-quiz-day").textContent, card.day.text);
assert.equal($("pz-status").textContent, "");
const before = board.fen;
const showMove = () => $("pz-quiz-result").onclick({ target: { closest: selector => selector === "[data-endgame-show]" ? {} : null } });
const game_slip = { move_number: 31, san: "g6" };
const day = { text: "Today 10/10 done · right first try 7/10" };
const second = await submit("g7g6", 12);
second.resolve(json({ correct: false, is_complete: true, can_retry: true, result: {
  ok: false, counted: true, goal: "draw", moves: [{ uci: "h7h6", secs: 4 }, { uci: "g7g6", secs: 12 }], median_secs: 8, game_slip, day,
  slip: { move_number: 32, san: "g6", better_san: "f6", better_uci: "f7f6" },
  line: { ucis: ["b2b3", "g8g7", "c2c3"], sans: ["b3", "Kg7", "c3"] },
} }));
await second.done;
await tick();
showMove();
assert.equal($("pz-quiz-day").hidden, false);
assert.equal($("pz-quiz-day").textContent, day.text);
assert.equal(board.fen, before);
assert.equal(board.movable.color, undefined);
assert.equal(app.shapes()[0].orig + app.shapes()[0].dest, "f7f6");
assert.equal(app.shapes()[0].brush, "green");
assert.equal($("pz-result").hidden, false);
assert.equal(help.hidden, true);
assert.equal($("pz-verdict").textContent, "Move 32: g6 lost the draw. Better was f6.");
assert.match($("pz-quiz-result").innerHTML, /This holds the draw\..*At the start of this card, your game went 31\.\.\. g6\..*Your moves: 4s · 12s \(median 8s\)/);
assert.equal($("pz-next").textContent, "Next →");
assert.equal(retry.hidden, false);

now += 10000;
retry.onclick();
assert.equal($("pz-result").hidden, true);
assert.equal(retry.hidden, true);
assert.equal($("pz-prompt").hidden, false);
assert.equal($("pz-ghosts").hidden, false);
assert.equal(help.hidden, false);
assert.equal(help.open, true);
assert.equal(board.fen, before);
assert.equal(board.movable.color, "black");
assert.equal(app.shapes()[0].orig + app.shapes()[0].dest, "f7f6");
assert.equal(app.shapes()[0].brush, "green");
assert.equal($("pz-prompt-sub").textContent, "Move 2 of 5");
assert.equal($("pz-status").textContent, "Try again from here. This try doesn't count.");
help.open = false;

// Cancel a touch move after one second, then play after another second.
ctx.isCoarsePointer = () => true;
ctx.COARSE_MQ.onchange({ matches: true });
now += 1000;
const canceled = app.onPuzzleMove("g7", "g6");
assert.equal($("pz-confirm").textContent, "Confirm g6");
assert.equal($("pz-status").textContent, "");
assert.equal(app.shapes().length, 0);
ctx.isCoarsePointer = () => false;
ctx.COARSE_MQ.onchange({ matches: false });
await canceled;
assert.equal(board.fen, before);
assert.equal(app.shapes()[0].orig + app.shapes()[0].dest, "f7f6");
assert.equal($("pz-status").textContent, "Try again from here. This try doesn't count.");
const corrected = await submit("f7f6", 2, 1);
assert.equal(app.shapes().length, 0);
corrected.resolve(json({ correct: true, is_complete: true, result: {
  ok: true, counted: false, goal: "draw", moves: [{ secs: 4 }, { secs: 2 }], median_secs: 3, game_slip, day,
} }));
await corrected.done;
assert.equal($("pz-quiz-day").textContent, day.text);
assert.equal($("pz-verdict").className, "pz-verdict part");
assert.equal($("pz-verdict").textContent, "Held the draw this time. Your first try still counts as a miss.");
assert.match($("pz-quiz-result").innerHTML, /^<p>At the start of this card, your game went 31\.\.\. g6\.<\/p>.*Your moves: 4s · 2s/);
assert.equal(retry.hidden, true);
assert.equal(help.hidden, true);
app.setPuzzleSettings({ puzzle_auto_advance: false });

card.goal = "win";
delete card.day;
// Endgames hide the finished card's day line before the next card arrives.
const loading = $("pz-next").onclick();
assert.equal($("pz-quiz-day").hidden, true);
await loading;
assert.equal($("pz-quiz-day").hidden, true);
assert.equal($("pz-quiz-day").textContent, "");
assert.equal($("pz-prompt-line").textContent, "Win it");
assert.equal($("pz-prev").hidden, false);
assert.equal(help.hidden, false);
assert.equal(help.open, true);
help.open = false;
for (const failure of [null, { error: "Busy" }, { ...reply, move_index: 4 }, { ...reply, opponent_reply_uci: "a1a8" }]) {
  const request = await submit("h7h6", 3);
  if (failure) request.resolve(json(failure));
  else request.reject(new Error("offline"));
  await request.done;
  assert.equal(board.fen, card.fen);
  assert.equal(board.movable.color, "black");
  assert.equal(help.open, false);
  assert.notEqual($("pz-status").textContent, "Thinking…");
}
const old = await submit("h7h6", 2.3);
const fresh = app.setPuzzleMode(true, navigation);
old.resolve(json(reply));
await Promise.all([old.done, fresh]);
assert.equal(board.fen, card.fen);
assert.equal(board.movable.color, "black");
assert.equal($("board").inert, false);
const last = await submit("h7h6", 5);
last.resolve(json({ correct: true, is_complete: true, result: {
  ok: true, counted: true, goal: "win", moves: [{ secs: 5 }], median_secs: 5, game_slip,
} }));
await last.done;
assert.equal($("pz-quiz-day").hidden, true);
assert.equal($("pz-verdict").textContent, "Kept the win for 1 move.");
assert.equal($("pz-verdict").className, "pz-verdict ok");
assert.match($("pz-quiz-result").innerHTML, /At the start of this card, your game went 31\.\.\. g6\..*Your moves: 5s \(median 5s\)/);

card.goal = "draw";
card.tip = null;
card.fen = card.fen.replace("r5k1", "6k1");
await $("pz-next").onclick();
assert.equal(help.hidden, true);
const users = "h7h6 g7g6 f7f6 h6h5 g6g5".split(" ");
const replies = "a2a3 b2b3 c2c3 a3a4".split(" ");
for (const [index, uci] of users.entries()) {
  assert.equal($("pz-prompt-sub").textContent, `Move ${index + 1} of 5`);
  const request = await submit(uci, index + 1);
  request.resolve(json(index === 4 ? {
    correct: true, is_complete: true,
    result: { ok: true, counted: true, goal: "draw", moves: users.map((_, i) => ({ secs: i + 1 })), median_secs: 3 },
  } : { ...reply, move_index: index + 2, opponent_reply_uci: replies[index], opponent_reply_san: replies[index].slice(2) }));
  await request.done;
}
assert.equal($("pz-verdict").textContent, "Held the draw for 5 moves.");
assert.match($("pz-quiz-result").innerHTML, /1s · 2s · 3s · 4s · 5s \(median 3s\)/);
assert.doesNotMatch($("pz-quiz-result").innerHTML, /At the start of this card/);

// A second stalemate still offers a retry, then White finds mate.
const black = { ...card };
Object.assign(card, {
  fen: "7k/8/5KQ1/8/8/8/8/8 w - - 0 41", side_to_move: "white", reviewed_side: "white",
  goal: "win", tip: "queen", move_number: 41,
});
await $("pz-next").onclick();
assert.equal(summary.textContent, "Tip: Queen endings");
help.open = false;
for (const counted of [true, false]) {
  const miss = await submit("g6f7", 1);
  miss.resolve(json({ correct: false, is_complete: true, can_retry: true, result: {
    ok: false, counted, goal: "win", moves: [{ uci: "g6f7", secs: 1 }], median_secs: 1,
    slip: { move_number: 41, san: "Qf7", better_san: "Qg7#", better_uci: "g6g7" },
    game_slip: { move_number: 41, san: "Qf7" }, line: { ucis: [], sans: [] },
  } }));
  await miss.done;
  if (counted) {
    assert.equal(board.fen, "7k/5Q2/5K2/8/8/8/8/8 b - - 1 41");
    assert.equal($("pz-verdict").textContent, "Move 41: Qf7 lost the win.");
    showMove();
  }
  assert.equal($("pz-verdict").textContent, "Move 41: Qf7 lost the win. Better was Qg7#.");
  assert.match($("pz-quiz-result").innerHTML, /This keeps the win\..*At the start of this card, your game went 41\. Qf7\./);
  assert.equal(retry.hidden, false);
  retry.onclick();
  assert.equal(help.hidden, false);
  assert.equal(help.open, false);
  assert.equal(board.fen, card.fen);
}
const mate = await submit("g6g7", 3);
mate.resolve(json({ correct: true, is_complete: true, result: {
  ok: true, counted: false, goal: "win", moves: [{ secs: 3 }], median_secs: 3,
  game_slip: { move_number: 41, san: "Qf7" },
} }));
await mate.done;
assert.equal($("pz-verdict").textContent, "Kept the win this time. Your first try still counts as a miss.");
assert.equal($("pz-verdict").className, "pz-verdict part");
assert.equal(retry.hidden, true);

for (const [tip, label, win, draw = win] of [
  ["rook_minor", "Rook vs minor piece",
    "Use your rook to cut off their king and go after loose pawns. Minor pieces are slow to defend both sides of the board.",
    "Keep your rook active and behind passed pawns, keep your king close to your own pawns, and trade pawns when you can: fewer pawns means more drawing chances."],
  ["pawns", "Pawns only",
    "Put your king in front of your pawn, and take the opposition: kings face each other with one square between, and the other side has to give way.",
    "Put your king in front of their passed pawn and keep it there. Take the opposition: kings face each other with one square between, and the other side has to give way."],
  ["rook", "Rook endings",
    "Rooks belong behind passed pawns, yours or theirs. Bring your king up, and use your rook to cut their king off along a rank or file. To hold a draw, keep your rook active and check from a distance."],
  ["queen", "Queen endings",
    "Centralize your queen, keep your king sheltered from checks, and look for perpetual check when you are worse."],
]) {
  for (const [goal, expected] of [["win", win], ["draw", draw]]) {
    Object.assign(card, { tip, goal });
    await $("pz-next").onclick();
    assert.equal(help.hidden, false);
    assert.equal(help.open, true);
    assert.equal(summary.textContent, "Tip: " + label);
    assert.equal(advice.textContent, expected);
  }
}
Object.assign(card, black);

// The first slip on a move stays on the board with the engine's line. The better move waits for a second slip or "Show the move".
const nav = $("pz-review-nav"), back = $("pz-review-prev"), forth = $("pz-review-next"), label = $("pz-review-label");
const button = '<button type="button" class="pz-ghost" data-endgame-show>Show the move</button>';
const view = () => {
  const done = !$("pz-result").hidden;
  return {
    fen: board.fen, move: board.lastMove?.join("") || "", movable: board.movable.color || "",
    arrows: app.shapes().map(({ brush, orig, dest }) => `${brush} ${orig}${dest}`).join(),
    bar: nav.hidden ? "" : $("pz-review-label").textContent,
    verdict: done ? $("pz-verdict").textContent : "", details: done ? $("pz-quiz-result").innerHTML : "", retry: !retry.hidden,
  };
};
const after = (...ucis) => {
  const game = new Chess(card.fen);
  for (const uci of ucis) game.move({ from: uci.slice(0, 2), to: uci.slice(2) });
  return game.fen();
};
const line = { ucis: ["a2a4", "h7h6", "a4a5"], sans: ["a4", "h6", "a5"] };
async function slip(moves, { line, ...answer }) {
  const request = await submit(moves.at(-1), 2);
  request.resolve(json({ correct: false, is_complete: true, can_retry: true, ...answer, result: {
    ok: false, counted: true, goal: "draw", moves: moves.map(uci => ({ uci, secs: 2 })), median_secs: 2, game_slip, day, line,
    slip: { move_number: 30 + moves.length, san: moves.at(-1).slice(2), better_san: "f6", better_uci: "f7f6" },
  } }));
  await request.done;
}
const asked = (fen, number, san, bar = "See why") => ({
  fen, move: "", movable: "", arrows: "red g7" + san, bar, verdict: `Move ${number}: ${san} lost the draw.`, details: button, retry: true,
});
const told = (fen, number, san, times) => ({
  fen, move: "", movable: "", arrows: "green f7f6", bar: "", verdict: `Move ${number}: ${san} lost the draw. Better was f6.`, retry: true,
  details: "<p>This holds the draw.</p><p>At the start of this card, your game went 31... g6.</p>" +
    `<p class="endgame-times">Your moves: ${times} (median 2s)</p>`,
});
const retried = (fen, arrows) => ({ fen, move: "", movable: "black", arrows, bar: "", verdict: "", details: "", retry: false });

await $("pz-next").onclick();
await slip(["g7g5"], { line });
const wrong = asked(after("g7g5"), 31, "g5");
assert.deepEqual(view(), wrong);
assert.equal($("pz-verdict").className, "pz-verdict bad");
assert.equal($("pz-next").textContent, "Next →");
assert.equal($("pz-status").textContent, "");
assert.equal(help.hidden, true);
const steps = [wrong, ...["a2a4", "h7h6", "a4a5"].map((move, i) => ({
  ...wrong, fen: after("g7g5", ...line.ucis.slice(0, i + 1)), move, arrows: "green " + move, bar: `Move ${i + 1} / 3: ${line.sans[i]}`,
}))];
for (const [button, index] of [
  [forth, 1], [forth, 2], [forth, 3], [back, 2], [back, 1], [back, 0], [forth, 1], [forth, 2],
  [back, 1], [back, 0], [label, 1], [label, 1], // "See why" itself steps like ›, but only from the start
]) {
  button.onclick();
  assert.deepEqual(view(), steps[index]);
  assert.equal(back.disabled, index === 0);
  assert.equal(forth.disabled, index === 3);
}
retry.onclick();
assert.deepEqual(view(), retried(card.fen, ""));
assert.equal($("pz-status").textContent, "Try again from here. This try doesn't count.");
assert.equal($("pz-quiz-result").innerHTML, ""); // the spacing of the first view hangs on its button

// The same position again: another wrong move brings the better one at once, and "Try again" keeps its arrow.
await slip(["g7g6"], { line });
assert.deepEqual(view(), told(card.fen, 31, "g6", "2s"));
retry.onclick();
assert.deepEqual(view(), retried(card.fen, "green f7f6"));

// A right retry, then a slip on the next move: a first slip again. "Show the move" and a slip after it both name the better move.
const right = await submit("h7h6", 2);
right.resolve(json(reply));
await right.done;
const later = after("h7h6", "a2a3");
await slip(["h7h6", "g7g5"], { line: { ucis: ["a3a4"], sans: ["a4"] } });
assert.deepEqual(view(), asked(after("h7h6", "a2a3", "g7g5"), 32, "g5"));
forth.onclick();
assert.equal($("pz-review-label").textContent, "Move 1 / 1: a4");
assert.equal(forth.disabled, true);
showMove();
assert.deepEqual(view(), told(later, 32, "g5", "2s · 2s"));
retry.onclick();
assert.deepEqual(view(), retried(later, "green f7f6"));
await slip(["h7h6", "g7g6"], { line });
assert.deepEqual(view(), told(later, 32, "g6", "2s · 2s"));

// Nothing to step through: the engine gave no line, or its reply ended the game, which the board then shows.
for (const [answer, move, end] of [
  [{}, "g7g5", after("g7g5")],
  [{ opponent_reply_uci: "a2a3", opponent_reply_san: "a3" }, "a2a3", after("g7g5", "a2a3")],
]) {
  await $("pz-next").onclick();
  await slip(["g7g5"], { ...answer, line: { ucis: [], sans: [] } });
  const still = { ...asked(end, 31, "g5", ""), move };
  assert.deepEqual(view(), still);
  label.onclick();
  assert.deepEqual(view(), still);
  retry.onclick();
  assert.deepEqual(view(), retried(card.fen, ""));
}

// "‹ Previous" brings both views back as they were left. The line and "Show the move" still work there.
await $("pz-next").onclick();
await slip(["g7g5"], { line });
forth.onclick();
await $("pz-next").onclick();
assert.equal(nav.hidden, true);
$("pz-prev").onclick();
for (const [button, index] of [[null, 1], [forth, 2], [back, 1], [back, 0]]) {
  button?.onclick();
  assert.deepEqual(view(), { ...steps[index], retry: false });
}
showMove();
const left = { ...told(card.fen, 31, "g5", "2s"), retry: false };
assert.deepEqual(view(), left);
await $("pz-next").onclick();
$("pz-prev").onclick();
assert.deepEqual(view(), left);

// A phone goes back to its top, so the board stays in its place, when "Try again" is in sight there. When it is not, the page
// scrolls until it is and keeps the board in sight while it can. A wide page stays where it was while the verdict is 8px and
// "Try again" 12px away from its edges.
// The places are those of the real page at 375x560, 393x696 and 1280x800: "Try again" after the slip and after "Show the move".
const { document: page, window: frame } = ctx;
let scroll, places, paint;
Object.assign(ctx, {
  isPhone: () => true, getComputedStyle: () => ({ scrollPaddingBottom: "56px" }), requestAnimationFrame: fn => { paint = fn; },
  document: { ...page, querySelector: () => null },
  window: {
    get scrollY() { return scroll; },
    scrollTo: (_, top) => { scroll = top; }, scrollBy: (_, by) => { scroll = Math.max(0, scroll + by); },
  },
});
$("board").getBoundingClientRect = () => ({ top: 92 - scroll });
$("pz-verdict").getBoundingClientRect = () => ({ top: places[nav.hidden ? 1 : 0] - 90 - scroll });
retry.getBoundingClientRect = () => ({ bottom: places[nav.hidden ? 1 : 0] - scroll });
retry.focus = noop;
for (const [height, slipped, shown, first, second, phone = true, starts = [0, 40, 250]] of [
  [560, 552, 622, 0, 92], [560, 562, 702, 58, 146], [696, 673, 719, 0, 79], [696, 692, 693, 0, 53],
  [800, 610, 634, 40, 0, false, [40]], [800, 610, 634, 512, 0, false, [516, 560]], [618, 610, 634, 4, 28, false, [0]],
]) {
  ctx.isPhone = () => phone;
  for (const scrolled of starts) {
    await $("pz-next").onclick();
    ctx.window.innerHeight = height;
    places = [slipped, shown];
    scroll = scrolled;
    await slip(["g7g5"], { line });
    paint();
    assert.equal(scroll, first);
    scroll = 250;
    showMove();
    paint();
    assert.equal(scroll, second);
  }
}
Object.assign(ctx, { document: page, window: frame, requestAnimationFrame: noop });

// Click through the rendered buttons and their stable parent cards.
const writes = [];
ctx.lsSet = (key, value) => writes.push([key, value]);
ctx.fetch = async () => json({ endgame: { n: 1, lines: ["One game"] }, weak_themes: [{ theme: "fork", rate: 0.5 }] });
for (const [id, bodyClass, key] of [
  ["pz-quiz-stats", "pz-scan-stats-body", "pzQuizStatsOpen"],
  ["pz-statcard", "pz-statcard-body", "pzWorkOnOpen"],
]) {
  const card = $(id), button = element(), caret = element(), body = element();
  card.querySelector = selector => ({
    ".pz-statcard-toggle": button, ".pz-statcard-caret": caret, ["." + bodyClass]: body,
  })[selector];
  button.querySelector = selector => selector === ".pz-statcard-caret" ? caret : null;
  button.nextElementSibling = body;
  button.closest = caret.closest = selector => selector === ".pz-statcard-toggle" ? button : null;
  body.closest = () => null;
  await app.loadPuzzleStatCard();
  assert.equal(card.hidden, false);
  assert.match(card.innerHTML, /aria-expanded="false".*▸/);
  assert.ok(card.innerHTML.includes(`<div class="${bodyClass}" hidden>`));
  for (const [target, open] of [[caret, true], [button, false]]) {
    button.onclick?.({ target });
    card.onclick?.({ target });
    card.onclick?.({ target: body });
    assert.equal(body.hidden, !open);
    assert.equal(button["aria-expanded"], String(open));
    assert.equal(caret.textContent, open ? "▾" : "▸");
    assert.deepEqual(writes.splice(0), [[key, open ? "1" : "0"]]);
  }
}

// Both submit handlers keep the user's text literal and replace the pending reply.
ctx.fetch = async () => json({ answer: "**Best** <move>" });
for (const [prefix, submit] of [["", app.sendChat], ["pz-", $("pz-chat-form").onsubmit]]) {
  const input = $(prefix + "chat-input"), box = $(prefix + "chat-messages");
  input.value = "**Why** <here>";
  input.focus = noop;
  const messages = [];
  box.scrollHeight = 120;
  box.appendChild = node => {
    messages.push(node);
    node.remove = () => messages.splice(messages.indexOf(node), 1);
  };
  const sent = submit({ preventDefault: noop });
  assert.equal(messages[1].className, "chat-msg bot pending");
  assert.ok(messages[1].textContent);
  await sent;
  assert.deepEqual(messages.map(m => m.className), ["chat-msg user", "chat-msg bot"]);
  assert.equal(messages[0].textContent, "**Why** <here>");
  assert.equal(messages[1].innerHTML, "<p><strong>Best</strong> &lt;move&gt;</p>");
  assert.equal(box.scrollTop, 120);
}

// Chess.com alone, then Lichess taking priority when both handles are set.
const game = { game_id: "game-one", white: "test-white", black: "test-black", pgn: "1. e4 e5 2. Nf3 *", result: "1-0" };
const opened = [], requests = [];
Object.assign(ctx, {
  navGen: 0, userActions: 0, modal: noop, chesscomSync: false, chesscomUsername: "Test-Black",
  openGame: (...args) => opened.push(args),
});
for (const [username, url, loading, offline, empty, side] of [
  ["", "/api/chesscom/games?username=Test-Black&max=1", "Loading Test-Black's most recent chess.com game…",
    "Could not reach Chess.com — pick a game from the Games panel.",
    "No chess.com games found for Test-Black — pick one from the Games panel.", "black"],
  ["Test-White", "/api/lichess/games?username=Test-White&max=1", "Loading Test-White's most recent Lichess game…",
    "Could not reach Lichess — pick a game from the Games panel.",
    "No Lichess games found for Test-White — pick one from the Games panel.", "white"],
]) {
  ctx.appUsername = username;
  for (const [data, message, calls] of [
    [null, offline, []],
    [{ games: [] }, empty, []],
    [{ error: "Busy" }, "Busy", []],
    [{ error: "Busy", games: [game] }, "Busy", []],
    [{ games: [game, { pgn: "1. d4 d5 *" }] }, null, [["1. e4 e5 2. Nf3 *", side]]],
    [{ games: [{ pgn: "1. d4 d5 *" }] }, null, [["1. d4 d5 *", "auto"]]],
  ]) {
    ctx.fetch = async path => {
      requests.push([path, $("route-message").textContent]);
      if (!data) throw new Error("offline");
      return json(data);
    };
    await app.maybeAutoload();
    assert.deepEqual(requests.splice(0), [[url, loading]]);
    if (message) assert.equal($("route-message").textContent, message);
    assert.deepEqual(opened.splice(0), calls);
  }
}

// The result follows the opponent and precedes the chevron. Reasons stay inside the opponent.
ctx.myPlayerId = null;
ctx.document.createElement = tag => ({
  ...element(), tag, children: [],
  append(child) { this.children.push(child); },
  querySelector(selector) {
    assert.equal(selector, ".opponent");
    assert.match(this.innerHTML, /<span class="opponent">/);
    const opponent = ctx.document.createElement("span");
    opponent.className = "opponent";
    this.append(opponent);
    return opponent;
  },
  insertAdjacentHTML(where, html) { assert.equal(where, "beforeend"); this.append(html); },
});
for (const [mode, g, result, reason] of [
  ["lichess", game, ["span", "result win", "Win"]],
  ["normal", { ...game, reviewed_side: "black", player_result: "loss", has_pgn: false },
    ["span", "result loss", "Loss"], "No PGN was saved. Import the game again to review it."],
  ["chesscom", { ...game, pgn: "", result: "1/2-1/2" },
    ["span", "result draw", "Draw"], "No PGN available for this game."],
]) {
  const [row] = app.historyRow(g, mode, "Test-White").children;
  const [opponent, badge, ...rest] = row.children;
  assert.equal(opponent.className, "opponent");
  assert.deepEqual([badge.tag, badge.className, badge.textContent], result);
  assert.deepEqual(rest, reason ? [] : ['<span class="chevron" aria-hidden="true">›</span>']);
  if (reason) {
    const span = opponent.children.at(-1);
    assert.deepEqual([span.tag, span.className, span.textContent], ["span", "reason", reason]);
  }
}

// Resume a puzzle, then check the server errors and the two kinds of drill calls.
ctx.fetch = async (url, options) => {
  if (url === "/api/puzzle/state") return json({});
  requests.push([url, options?.method || "GET", options?.body]);
  if (options?.method === "POST") assert.equal(options.headers["Content-Type"], "application/json");
  if (!url.startsWith("/api/puzzle/next?")) assert.equal(options?.signal, undefined);
  if (url === "/api/puzzle/current") return json({ ...card, source: "lichess", active: true });
  if (url === "/api/puzzle/next?source=safety") return json({ id: card.id, fen: card.fen, source: "safety" });
  if (url === "/api/puzzle/next?source=scan") return json({ id: card.id, fen: card.fen, source: "scan" });
  if (url === "/api/puzzle/hint") return { ok: false, status: 400, ...json({ error: "Nothing to hint." }) };
  return { ok: false, status: 409, ...json({ error: "No active puzzle." }) };
};
await app.setPuzzleMode(true, { ...app.trainingChoice("lichess"), resume: true });
await $("pz-hint").onclick();
assert.equal($("pz-status").textContent, "Nothing to hint.");
await $("pz-solution").onclick();
assert.equal($("pz-status").textContent, "No active puzzle.");
await app.setPuzzleMode(true, app.trainingChoice("safety"));
assert.equal(help.hidden, true);
assert.equal(retry.hidden, true);
await $("pz-safety-safe").onclick();
await app.setPuzzleMode(true, app.trainingChoice("scan"));
await $("pz-scan-yes").onclick();
assert.deepEqual(requests.splice(0), [
  ["/api/puzzle/current", "GET", undefined],
  ["/api/puzzle/day", "GET", undefined],
  ["/api/puzzle/hint", "POST", '{"id":"end-test"}'],
  ["/api/puzzle/giveup", "POST", '{"id":"end-test"}'],
  ["/api/puzzle/next?source=safety", "GET", undefined],
  ["/api/puzzle/answer", "POST", '{"id":"end-test","call":"safe","square":null}'],
  ["/api/puzzle/next?source=scan", "GET", undefined],
  ["/api/puzzle/answer", "POST", '{"id":"end-test","call":"tactic"}'],
]);

// Play a clean solve and a retry through both move handlers, then suppress animations independently.
const overlay = [];
$("board-overlay").appendChild = node => overlay.push(node);
ctx.document.createElement = tag => ({ ...element(tag), style: { setProperty: noop }, remove: noop });
for (const source of ["lichess", "scan"]) {
  let move;
  ctx.fetch = async url => {
    if (url.startsWith("/api/puzzle/next?")) return json({ id: card.id, fen: card.fen, side_to_move: card.side_to_move, source });
    if (url === "/api/puzzle/answer") return json({ phase: "line", odds: "" });
    if (url === "/api/puzzle/move") return json(move);
    return json({});
  };
  for (const [kind, animations, reduced, count, colors] of [
    ["ok", true, false, 18, ["var(--action)", "var(--wash)", "var(--surface)", "var(--ink)"]],
    ["part", true, false, 10, ["var(--ink)", "var(--wash)", "var(--surface)"]],
    ["ok", false, false, 0],
    ["ok", true, true, 0],
  ]) {
    app.setPuzzleSettings({ puzzle_animations: animations });
    ctx.reducedMotion.matches = reduced;
    await app.setPuzzleMode(true, app.trainingChoice(source));
    if (source === "scan") await $("pz-scan-yes").onclick();
    assert.equal(board.movable.color, "black");
    if (kind === "part") {
      move = { correct: false, can_retry: true, headline: "Not quite." };
      await app.onPuzzleMove("g7", "g6");
      assert.deepEqual(overlay.splice(0).map(p => p.className), ["sq-blink bad"]);
    }
    move = { correct: true, is_complete: true };
    if (source === "scan") move.result = {
      ok: kind === "ok", outcome: "hit", headline: "Right.", tries: [], chips: [], odds: "",
    };
    await app.onPuzzleMove("h7", "h6");
    assert.equal($("pz-verdict").className, "pz-verdict " + kind);
    if (source === "scan") assert.equal($("pz-verdict").textContent, "Right.");
    if (!count) {
      assert.deepEqual(overlay, []);
      continue;
    }
    const [cell, ring, ...pieces] = overlay.splice(0);
    assert.equal(cell.className, "sq-blink " + kind);
    assert.equal(ring.className, "sq-ring " + kind);
    assert.equal(pieces.length, count);
    for (const [i, piece] of pieces.entries()) {
      assert.equal(piece.className, "confetti");
      assert.equal(piece.style.background, colors[i % colors.length]);
      assert.equal(piece.style.left, "6.25%");
      assert.equal(piece.style.top, "68.75%");
    }
  }
}
