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
    querySelector() { return this; }, setAttribute() {}, removeAttribute() {}, replaceChildren() {}, children: [],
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
const lead = "You are the opponent now: play the move that punishes it.";
const verdicts = { safe: "Not safe.", unsafe: "Not that piece." };
let prove = {
  phase: "prove", fen: position.fen(), prompt: "",
  legal_moves: position.moves({ verbose: true }).map(m => m.lan),
};
const reveal = {
  phase: "done", ok: false, outcome: "wrong_piece", found: false, headline: "Their reply was Qxf7#.",
  expected_san: "Qxf7#", expected_uci: "h5f7", title: "Unsafe move: Nf6", tags: ["allowed mate"],
  explain: "They mate in 1.", steps_lead: "What follows", steps: ["Qxf7#"], why: [], note: "",
  marks: { move: "g8f6", threat: "h5f7", squares: ["e8"] },
  line: { base: card.solve_fen, ucis: ["g8f6", "h5f7"], sans: ["Nf6", "Qxf7#"] },
};
const told = () => ["pz-verdict-word", "pz-verdict-line", "pz-answer"].map(id => $(id).textContent).join(" / ");
const replayed = async () => { for (let i = 0; i < 9; i++) await tick(); };
let board, reply;
const posts = [];
const context = {
  $, Chess, chess: new Chess(), URLSearchParams, AbortSignal, lsGet: () => "safety", escapeHtml: String,
  isCoarsePointer: () => false,
  setOrient(side) { context.orient = side; }, reducedMotion: { matches: false },
  ground: { set(value) { board = value; }, stop() {}, cancelMove() {}, setShapes() {}, setAutoShapes() {} },
  setTimeout: callback => callback(), sleep: tick, requestAnimationFrame() {}, drawArrows() {},
  arrowShape: (uci, brush) => ({ orig: uci.slice(0, 2), dest: uci.slice(2, 4), brush }),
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
  ({ loadNextPuzzle, safetyUnsafe, onPuzzleSquare, onPuzzleMove, puzzleShowSolution, solutionStep, shapes: () => puzzleShapes })
`, context);

async function startProof(call = "unsafe") {
  prove.prompt = `${verdicts[call]} ${lead}`;
  await api.loadNextPuzzle();
  assert.equal(board.fen, card.solve_fen);
  assert.equal(board.movable.color, undefined);
  assert.equal($("pz-solution").hidden, true);
  assert.equal($("pz-safety").hidden, false);
  if (call === "unsafe") {
    api.safetyUnsafe();
    assert.equal($("pz-safety").hidden, true);
    api.onPuzzleSquare("c6");
  } else context.sendAnswer("safe");
  await tick();
  assert.deepEqual(posts.pop(), ["/api/puzzle/answer", "POST", { id: card.id, call, square: call === "unsafe" ? "c6" : null }]);
  assert.equal($("pz-safety").hidden, true);
  assert.deepEqual(["pz-prompt-line", "pz-prompt-sub"].map(id => $(id).textContent), [verdicts[call], lead]);
  assert.equal($("pz-side").textContent, "White to move");
  assert.equal($("pz-last").textContent, "3…Nf6");
  assert.equal($("pz-result").hidden, true);
  assert.equal($("pz-skip").hidden, true);
  assert.equal($("pz-hint").hidden, true);
  assert.equal($("pz-prev").hidden, true);
  assert.equal($("pz-solution").hidden, false);
  assert.equal($("pz-solution-label").textContent, "Show it");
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

await startProof("safe");
await startProof();
await api.onPuzzleMove("f6", "g8");
assert.equal(posts.length, 0);
for (reply of [
  () => { throw new Error("offline"); }, () => ({ error: "Stale card" }), () => ({}), () => ({ found: true }), () => ({ phase: "done" }),
]) {
  await api.onPuzzleMove("h5", "f3");
  assert.equal(board.fen, prove.fen);
  assert.deepEqual([...board.lastMove], ["g8", "f6"]);
  assert.equal(board.movable.color, "white");
  assert.equal($("pz-result").hidden, true);
  assert.equal($("pz-solution").hidden, false);
  assert.notEqual($("pz-status").textContent, "Checking…");
  assert.deepEqual(posts.pop(), ["/api/puzzle/move", "POST", { id: card.id, uci: "h5f3" }]);
}
reply = () => reveal;
await api.onPuzzleMove("h5", "f3");
assert.equal(board.movable.color, undefined);
assert.equal(board.fen, prove.fen);
assert.equal(told(), "Wrong / You played Qf3 / Unsafe: Nf6");
assert.equal($("pz-verdict").className, "pz-verdict bad");
assert.equal($("pz-result").hidden, false);
assert.equal($("pz-sentences").innerHTML, "<span>They mate in 1.</span>");
assert.match($("pz-quiz-result").innerHTML, /What follows[\s\S]*Play line/);
// The board goes on from where it stands to the punishing move.
await replayed();
assert.equal(context.chess.isCheckmate(), true);
const [arrow] = api.shapes();
assert.deepEqual({ ...arrow }, { orig: "h5", dest: "f7", brush: "red" });
await api.onPuzzleMove("h5", "f7");
assert.deepEqual(posts.splice(0), [["/api/puzzle/move", "POST", { id: card.id, uci: "h5f3" }]]);

await startProof();
let release;
reply = () => new Promise(resolve => { release = resolve; });
const stale = api.onPuzzleMove("h5", "f3");
await tick();
assert.equal($("pz-status").textContent, "Checking…");
const next = startProof("safe");
release(reveal);
await Promise.all([stale, next]);
assert.equal(posts.pop()[2].uci, "h5f3");
reply = () => ({ ...reveal, outcome: "missed", found: true, headline: "Found it." });
await api.onPuzzleMove("h5", "f7");
assert.deepEqual(posts.pop(), ["/api/puzzle/move", "POST", { id: card.id, uci: "h5f7" }]);
assert.equal(told(), "Right / after a miss / Unsafe: Nf6");
assert.equal($("pz-verdict").className, "pz-verdict part");
assert.match($("pz-quiz-result").innerHTML, /Found it\./);
assert.equal($("pz-prompt").hidden, true);
assert.equal($("pz-status").textContent, "");
assert.equal(board.orientation, "black");
assert.equal(board.movable.color, undefined);
assert.equal(context.chess.isCheckmate(), true);

// "Show it" ends the step with the whole explanation and the colour of the first answer. The marks stand on the position of the card.
const { found, expected_san, expected_uci, ...shown } = reveal;
for (const [call, outcome, colour] of [["safe", "missed", "bad"], ["unsafe", "wrong_piece", "part"]]) {
  await startProof(call);
  for (reply of [() => { throw new Error("offline"); }, () => ({ error: "Stale card" })]) {
    await api.puzzleShowSolution();
    assert.equal(board.fen, prove.fen);
    assert.equal(board.movable.color, "white");
    assert.equal($("pz-solution").hidden, false);
    assert.equal($("pz-result").hidden, true);
    assert.deepEqual(posts.pop(), ["/api/puzzle/giveup", "POST", { id: card.id }]);
  }
  reply = () => ({ ...shown, outcome, headline: "This move was unsafe." });
  await api.puzzleShowSolution();
  assert.deepEqual(posts.splice(0), [["/api/puzzle/giveup", "POST", { id: card.id }]]);
  await replayed();
  assert.equal(context.chess.isCheckmate(), true);
  api.solutionStep(-1);
  api.solutionStep(-1);
  assert.equal(board.fen, card.solve_fen);
  assert.deepEqual([...board.lastMove], ["d1", "h5"]);
  assert.equal(board.movable.color, undefined);
  assert.equal($("pz-side").textContent, "Black to move");
  assert.equal($("pz-last").textContent, "3.Qh5");
  assert.equal($("pz-status").textContent, "");
  assert.equal($("pz-result").hidden, false);
  assert.equal(told(), (colour === "bad" ? "Wrong / Solution shown" : "Right / after a miss") + " / Unsafe: Nf6");
  assert.equal($("pz-verdict").className, "pz-verdict " + colour);
  assert.equal($("pz-quiz-result").innerHTML.includes("This move was unsafe."), colour === "part");
  assert.deepEqual(structuredClone([...api.shapes()]), [
    { orig: "g8", dest: "f6", brush: "blue" }, { orig: "h5", dest: "f7", brush: "red" }, { orig: "e8", brush: "red" },
  ]);
}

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
assert.equal($("pz-last").textContent, "1.Ra1");
const promoted = {
  title: "Unsafe move: Ra1", tags: ["hung a piece"],
  explain: "You lose a rook.", steps: ["bxa1=Q+"], marks: { move: "a2a1", threat: "b2a1q", squares: ["a1"] },
  line: { base: card.fen, ucis: ["a2a1", "b2a1q"], sans: ["Ra1", "bxa1=Q+"] },
};
reply = () => ({ ...reveal, ...promoted, found: true, headline: "Found it." });
await api.onPuzzleMove("b2", "a1");
assert.deepEqual(posts.pop(), ["/api/puzzle/move", "POST", { id: card.id, uci: "b2a1q" }]);
await replayed();
assert.equal(context.chess.get("a1").type, "q");

// A card without a move before it has none to go back to.
await api.loadNextPuzzle();
await context.sendAnswer("safe");
reply = () => ({ ...shown, ...promoted, outcome: "missed" });
await api.puzzleShowSolution();
await replayed();
api.solutionStep(-1);
api.solutionStep(-1);
assert.equal(board.fen, card.solve_fen);
assert.equal(board.lastMove, undefined);

// Without the step the first answer ends the card, and only a right one is green.
for (const [ok, outcome, colour] of [[true, "trusted", "ok"], [false, "missed", "bad"]]) {
  prove = { ...shown, ok, outcome };
  await api.loadNextPuzzle();
  await context.sendAnswer("safe");
  assert.equal($("pz-result").hidden, false);
  assert.equal($("pz-ghosts").hidden, true);
  assert.equal($("pz-verdict").className, "pz-verdict " + colour);
}

// Nothing of an unanswered card stays when the deck has no next one.
await api.loadNextPuzzle();
assert.equal($("pz-safety").hidden, false);
card = { empty: "No Safety cards yet." };
await api.loadNextPuzzle();
assert.equal($("pz-safety").hidden, true);
assert.equal($("pz-status").textContent, "No Safety cards yet.");
