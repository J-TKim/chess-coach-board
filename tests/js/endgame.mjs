import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

const read = name => readFileSync(new URL("../../frontend/" + name, import.meta.url), "utf8");
const html = read("index.html");
const training = read("training.js").split('from "/main.js";')[1].replace(/^export /gm, "");
const main = read("main.js");
const start = main.match(/function startSource\(e\) \{[\s\S]*?\n  \}/)[0];
const chat = main.match(/const escapeHtml = [^]*?;\n\n|(?:async )?function (?:renderMarkdown|addChatMsg|sendChat)\([^]*?\n\}/g).join("\n");
const { Chess } = await import("data:text/javascript;base64," + Buffer.from(read("vendor/chess.min.js")).toString("base64"));
const chess = new Chess();
const noop = () => {};
const nodes = new Map();
function element(id) {
  return {
    id, dataset: {}, style: {}, parentElement: {}, hidden: true, textContent: "",
    classList: { add: noop, remove: noop, toggle: noop },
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
function picker(clone = false) {
  const buttons = [...solve.matchAll(/<button [^>]*id="([^"]+)" class="choice" data-source="([^"]+)"[^>]*>([^<]+)<\/button>/g)]
    .map(([, id, source, textContent]) => Object.assign(clone ? element(id) : $(id), { dataset: { source }, textContent }));
  const note = element("train-engine");
  note.textContent = solve.match(/<p id="train-engine"[^>]*>([^<]+)<\/p>/)[1];
  return {
    buttons, note, cloneNode: () => picker(true),
    querySelector: selector => selector === ".engine-note" ? note : null,
    querySelectorAll: selector => selector === "[id]" ? [...buttons, note] :
      selector.includes("data-source") ? buttons.filter(b => selector.includes(b.dataset.source)) : [],
  };
}
const train = picker();
$("train-start").querySelector = () => train;
$("train-start").querySelectorAll = () => train.buttons;
const pickers = () => [train, $("today-train").child];
const card = {
  source: "endgame", id: "end-test", side_to_move: "black", reviewed_side: "black",
  fen: "6k1/5ppp/8/8/8/8/PPP5/1R4K1 b - - 0 31", goal: "draw",
  badge: { white: "test-white" }, move_number: 31, move_index: 1, move_limit: 10,
};
const pending = [];
const json = data => ({ json: () => data });
let now = 1000, board, navigation;
const ctx = {
  $, chess, URLSearchParams, performance: { now: () => now }, orient: "white",
  lsGet: noop, lsSet: noop, clearBoardShapes: noop, closeHistoryDrawer: noop, drawArrows: noop,
  chatGen: 0, chatSession: null, chatMove: null, chatFen: null, personalizeHistory: true,
  computeDests: () => new Map(), reducedMotion: { matches: false },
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
    return new Promise((resolve, reject) => pending.push({ body: JSON.parse(options.body), resolve, reject }));
  },
};
const app = runInNewContext(training + "\n" + chat + "\n" + start + `
  initTraining();
  ({ setPuzzleConfig, setPuzzleMode, onPuzzleMove, startSource, loadPuzzleStatCard, sendChat, shapes: () => puzzleShapes })
`, ctx);
const click = (button, currentTarget) => app.startSource({ currentTarget, target: { closest: () => button } });
for (const enabled of [false, true]) {
  app.setPuzzleConfig({ enabled: true, has_engine: enabled });
  for (const [i, picker] of pickers().entries()) {
    ctx.route.kind = i ? "home" : "train";
    const button = picker.buttons.find(b => b.dataset.source === "endgame");
    const mine = picker.buttons.find(b => b.dataset.source === "your_games");
    assert.equal(button.title, enabled ? "Play out endings from your own games against the engine" : picker.note.textContent);
    assert.equal(mine.title, enabled ? "Practice positions from your own analysed games" : picker.note.textContent);
    assert.equal(button.disabled, !enabled);
    assert.equal(picker.note.hidden, enabled);
    if (!enabled) assert.equal(button["aria-describedby"], picker.note.id);
    click(button, $(i ? "today-train" : "train-start"));
    assert.equal(navigation?.kind, enabled ? "solve" : undefined);
  }
}
assert.equal(navigation.title, "Endgames");
assert.equal(navigation.source, "endgame");
await app.setPuzzleMode(true, navigation);
assert.equal(board.orientation, "black");
assert.equal(board.movable.color, "black");
assert.equal($("pz-game-source").hidden, true);
assert.equal($("pz-source-badge").textContent, "From your game vs test-white · move 31");
assert.equal($("pz-quiz-day").hidden, true);
assert.equal($("pz-prompt-line").textContent, "Hold the draw");
assert.equal($("pz-prompt-sub").textContent, "Move 1 of 10");

const tick = () => new Promise(resolve => setImmediate(resolve));
async function submit(uci, secs) {
  now += secs * 1000;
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
assert.equal($("pz-prompt-sub").textContent, "Move 2 of 10");
assert.equal($("pz-status").textContent, "");
const before = board.fen;
const second = await submit("g7g6", 12);
second.resolve(json({ correct: false, is_complete: true, result: {
  ok: false, goal: "draw", moves: [{ secs: 4 }, { secs: 12 }], median_secs: 8,
  slip: { move_number: 32, san: "g6", better_san: "f6", better_uci: "f7f6" },
} }));
await second.done;
assert.equal(board.fen, before);
assert.equal(board.movable.color, undefined);
assert.equal(app.shapes()[0].orig + app.shapes()[0].dest, "f7f6");
assert.equal($("pz-result").hidden, false);
assert.equal($("pz-verdict").textContent, "Move 32: g6 lost the draw. Better was f6.");
assert.match($("pz-quiz-result").innerHTML, /Your moves: 4s · 12s \(median 8s\)/);
assert.match($("pz-next").textContent, /^Next/);

card.goal = "win";
await $("pz-next").onclick();
assert.equal($("pz-prompt-line").textContent, "Win it");
for (const failure of [null, { error: "Busy" }, { ...reply, move_index: 4 }, { ...reply, opponent_reply_uci: "a1a8" }]) {
  const request = await submit("h7h6", 3);
  if (failure) request.resolve(json(failure));
  else request.reject(new Error("offline"));
  await request.done;
  assert.equal(board.fen, card.fen);
  assert.equal(board.movable.color, "black");
  assert.notEqual($("pz-status").textContent, "Thinking…");
}
const old = await submit("h7h6", 2);
const fresh = app.setPuzzleMode(true, navigation);
old.resolve(json(reply));
await Promise.all([old.done, fresh]);
assert.equal(board.fen, card.fen);
assert.equal(board.movable.color, "black");
assert.equal($("board").inert, false);
const last = await submit("h7h6", 5);
last.resolve(json({ correct: true, is_complete: true, result: {
  ok: true, goal: "win", moves: [{ secs: 5 }], median_secs: 5,
} }));
await last.done;
assert.equal($("pz-verdict").textContent, "Kept the win for 1 move.");
assert.match($("pz-quiz-result").innerHTML, /Your moves: 5s \(median 5s\)/);

card.goal = "draw";
await $("pz-next").onclick();
const users = "h7h6 g7g6 f7f6 h6h5 g6g5 f6f5 h5h4 g5g4 f5f4 h4h3".split(" ");
const replies = "a2a3 b2b3 c2c3 a3a4 b3b4 c3c4 a4a5 b4b5 c4c5".split(" ");
for (const [index, uci] of users.entries()) {
  assert.equal($("pz-prompt-sub").textContent, `Move ${index + 1} of 10`);
  const request = await submit(uci, index + 1);
  request.resolve(json(index === 9 ? {
    correct: true, is_complete: true,
    result: { ok: true, goal: "draw", moves: users.map((_, i) => ({ secs: i + 1 })), median_secs: 5.5 },
  } : { ...reply, move_index: index + 2, opponent_reply_uci: replies[index], opponent_reply_san: replies[index].slice(2) }));
  await request.done;
}
assert.equal($("pz-verdict").textContent, "Held the draw for 10 moves.");
assert.match($("pz-quiz-result").innerHTML, /1s · 2s · 3s · 4s · 5s · 6s · 7s · 8s · 9s · 10s \(median 5.5s\)/);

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
