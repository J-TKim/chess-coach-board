import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

const read = name => readFileSync(new URL("../../frontend/" + name, import.meta.url), "utf8");
const { Chess } = await import("data:text/javascript;base64," + Buffer.from(read("vendor/chess.min.js")).toString("base64"));
const helpers = read("main.js").match(/export function (?:computeDests|turnColor|isPromotion|addChatMsg)\([^]*?\n\}/g).join("\n");
const training = read("training.js").split('from "/main.js";')[1];
const tick = () => new Promise(resolve => setImmediate(resolve));
const elements = new Map();
function $(id) {
  if (!elements.has(id)) elements.set(id, {
    parentElement: {}, style: {}, classList: { toggle() {}, remove() {} },
    querySelector() { return this; }, setAttribute() {}, replaceChildren() {},
  });
  return elements.get(id);
}

const position = new Chess();
for (const san of ["e4", "e5", "Bc4", "Nc6"]) position.move(san);
let card = {
  id: "saf-g2-6", source: "safety", side_to_move: "black", ply: 6,
  fen: position.fen(), setup_move: "d1h5", setup_san: "Qh5",
  move: "g8f6", move_san: "Nf6", question: "Safe to play Nf6?",
};
position.move("Qh5");
card.solve_fen = position.fen();
position.move("Nf6");
const prompt = "Right, it's unsafe. Now play their reply that punishes it.";
let prove = {
  phase: "prove", fen: position.fen(), prompt,
  legal_moves: position.moves({ verbose: true }).map(m => m.lan),
};
const reveal = {
  phase: "done", ok: true, found: false, headline: "Their reply was Qxf7#.",
  expected_san: "Qxf7#", expected_uci: "h5f7", title: "Unsafe move: Nf6", tags: ["allowed mate"],
  explain: "They mate in 1.", steps_lead: "What follows", steps: ["Qxf7#"], why: [], note: "",
  marks: { move: "g8f6", threat: "h5f7", squares: ["e8"] },
  line: { base: card.solve_fen, ucis: ["g8f6", "h5f7"], sans: ["Nf6", "Qxf7#"] },
};
let board, reply;
const posts = [];
const context = {
  $, Chess, chess: new Chess(), URLSearchParams, AbortSignal, lsGet: () => "safety", escapeHtml: String,
  isCoarsePointer: () => false,
  setOrient(side) { context.orient = side; }, reducedMotion: { matches: false },
  ground: { set(value) { board = value; }, stop() {}, cancelMove() {}, setShapes() {}, setAutoShapes() {} },
  setTimeout: callback => callback(), sleep: tick, requestAnimationFrame() {}, drawArrows() {},
  window: { scrollTo() {} },
  async fetch(url, options) {
    if (url === "/api/puzzle/next?source=safety") return { json: () => ({ ...card }) };
    if (url === "/api/puzzle/state") return { json: () => null };
    posts.push([url, options.method, JSON.parse(options.body)]);
    return { json: url === "/api/puzzle/answer" ? () => prove : reply };
  },
};
const api = runInNewContext((helpers + "\n" + training).replace(/^export /gm, "") + `
  puzzleMode = true;
  sources.set("safety", {});
  ({ loadNextPuzzle, safetyUnsafe, onPuzzleSquare, onPuzzleMove, playAnswerLine, shapes: () => puzzleShapes })
`, context);

async function startProof() {
  await api.loadNextPuzzle();
  assert.equal(board.fen, card.solve_fen);
  assert.equal(board.movable.color, undefined);
  assert.equal($("pz-safety-safe").disabled, false);
  assert.equal($("pz-safety-unsafe").disabled, false);
  api.safetyUnsafe();
  api.onPuzzleSquare("e8");
  await tick();
  assert.deepEqual(posts.pop(), ["/api/puzzle/answer", "POST", { id: card.id, call: "unsafe", square: "e8" }]);
  assert.equal($("pz-safety-safe").disabled, true);
  assert.equal($("pz-safety-unsafe").disabled, true);
  assert.equal($("pz-prompt-line").textContent, prompt);
  assert.equal($("pz-result").hidden, true);
  assert.equal($("pz-skip").hidden, false);
  assert.equal(api.shapes().length, 0);
  assert.equal(board.orientation, "black");
  assert.equal(board.fen, prove.fen);
  assert.equal(board.animation.enabled, true);
  assert.deepEqual([...board.lastMove], ["g8", "f6"]);
  assert.equal(board.movable.color, "white");
  assert.equal(board.turnColor, "white");
  assert.equal(board.movable.free, false);
  const moves = [...board.movable.dests].flatMap(([from, tos]) => tos.map(to => from + to));
  assert.deepEqual(moves.sort(), [...prove.legal_moves].sort());
}

await api.loadNextPuzzle();
await context.sendAnswer("safe");
assert.deepEqual(posts.pop(), ["/api/puzzle/answer", "POST", { id: "saf-g2-6", call: "safe", square: null }]);

await startProof();
await api.onPuzzleMove("f6", "g8");
assert.equal(posts.length, 0);
for (reply of [() => { throw new Error("offline"); }, () => ({ error: "Stale card" }), () => ({})]) {
  await api.onPuzzleMove("h5", "f3");
  assert.equal(board.fen, prove.fen);
  assert.equal(board.movable.color, "white");
  assert.equal($("pz-result").hidden, true);
  assert.deepEqual(posts.pop(), ["/api/puzzle/move", "POST", { id: card.id, uci: "h5f3" }]);
}
reply = () => reveal;
await api.onPuzzleMove("h5", "f3");
assert.equal(board.movable.color, undefined);
assert.equal(board.fen, prove.fen);
assert.equal($("pz-verdict").textContent, reveal.headline);
assert.equal($("pz-result").hidden, false);
assert.match($("pz-quiz-result").innerHTML, /They mate in 1\.[\s\S]*Play line/);
const [arrow] = api.shapes();
assert.deepEqual({ ...arrow }, { orig: "h5", dest: "f7", brush: "red" });
await api.onPuzzleMove("h5", "f7");
assert.deepEqual(posts.splice(0), [["/api/puzzle/move", "POST", { id: card.id, uci: "h5f3" }]]);
api.playAnswerLine();
await tick();
await tick();
assert.equal(context.chess.isCheckmate(), true);

await startProof();
let release;
reply = () => new Promise(resolve => { release = resolve; });
const stale = api.onPuzzleMove("h5", "f3");
await tick();
const next = startProof();
release(reveal);
await Promise.all([stale, next]);
assert.equal(posts.pop()[2].uci, "h5f3");
reply = () => ({ ...reveal, found: true, headline: "Found it." });
await api.onPuzzleMove("h5", "f7");
assert.deepEqual(posts.pop(), ["/api/puzzle/move", "POST", { id: card.id, uci: "h5f7" }]);
assert.equal($("pz-verdict").textContent, "Found it.");
assert.equal($("pz-prompt").hidden, true);
assert.equal($("pz-status").textContent, "");
assert.equal(board.orientation, "black");
assert.equal(board.movable.color, undefined);
assert.equal(context.chess.isCheckmate(), true);

// Safety replies promote automatically to a queen.
position.load("7k/8/8/8/8/8/Rp6/7K w - - 0 1");
card = {
  id: "saf-g3-1", source: "safety", side_to_move: "white", ply: 1,
  fen: position.fen(), solve_fen: position.fen(), move: "a2a1", move_san: "Ra1", question: "Safe to play Ra1?",
};
position.move("Ra1");
prove = { ...prove, fen: position.fen(), legal_moves: position.moves({ verbose: true }).map(m => m.lan) };
await api.loadNextPuzzle();
api.safetyUnsafe();
api.onPuzzleSquare("a2");
await tick();
assert.equal(posts.pop()[2].square, "a2");
assert.equal(board.orientation, "white");
assert.equal(board.movable.color, "black");
reply = () => ({
  ...reveal, found: true, headline: "Found it.", title: "Unsafe move: Ra1", tags: ["hung a piece"],
  explain: "You lose a rook.", steps: ["bxa1=Q+"], marks: { move: "a2a1", threat: "b2a1q" },
  line: { base: card.fen, ucis: ["a2a1", "b2a1q"], sans: ["Ra1", "bxa1=Q+"] },
});
await api.onPuzzleMove("b2", "a1");
assert.deepEqual(posts.pop(), ["/api/puzzle/move", "POST", { id: card.id, uci: "b2a1q" }]);
assert.equal(context.chess.get("a1").type, "q");
