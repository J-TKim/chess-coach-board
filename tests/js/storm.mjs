// A run of Storm, from its button on Today to one of its puzzles opened again. The whole page runs on the real index.html, in a
// small browser, with a board that records what is drawn, a server that says what a test tells it, and a clock that only moves
// when a test says so.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { load } from "./dom.mjs";

const read = name => readFileSync(new URL("../../frontend/" + name, import.meta.url), "utf8");
const html = read("index.html");
const script = name => read(name).replace(/^import [^;]+;/gm, "").replace(/^export /gm, "");
const app = [
  script("notes.js"), script("training.js"), script("insights.js").replaceAll("renderProgress(", "renderRatingProgress("),
  script("photos.js"), script("main.js"),
].join("\n");
const { Chess, validateFen } = await import("data:text/javascript;base64," + Buffer.from(read("vendor/chess.min.js")).toString("base64"));
const noop = () => {};
const text = el => el.textContent.replace(/\s+/g, " ").trim();

// --- made-up puzzles and what the server says about them ---
// The first move is the opponent's. The puzzle starts after it.
function puzzle(id, fen, moves, rating, ...themes) {
  const board = new Chess(fen);
  const [, ...line] = moves.split(" ").map(uci => board.move({ from: uci.slice(0, 2), to: uci.slice(2, 4), promotion: uci[4] }));
  return {
    sent: { id, fen: line[0].before, side_to_move: line[0].color === "w" ? "white" : "black", themes, rating },
    fens: [line[0].before, ...line.map(move => move.after)],
    solution: { solve_fen: line[0].before, solution_uci: line.map(move => move.lan), solution_san: line.map(move => move.san) },
  };
}
const mate = puzzle("mate", "7k/5ppp/8/8/8/8/5PPP/3R2K1 b - - 0 1", "h8g8 d1d8", 1120, "backRankMate", "mateIn1");
const fork = puzzle("fork", "r4k2/8/8/3N4/8/8/8/6K1 b - - 0 1", "f8e8 d5c7 e8d7 c7a8", 1180, "short", "fork", "hangingPiece", "pin");
const rank = puzzle("rank", "3r2k1/5ppp/8/8/8/8/5PPP/7K w - - 0 1", "h1g1 d8d1", 1190, "middlegame", "backRankMate");
const queen = puzzle("queen", "8/P5k1/8/8/8/8/8/6K1 b - - 0 1", "g7g6 a7a8q", 1200, "mateIn2");

// A run with its marks so far, "+" for solved and "-" for missed, and the seconds that are left.
function run(marks, remaining, more) {
  const streaks = marks.split("-").map(streak => streak.length);
  return {
    active: true, ended: false, score: marks.replaceAll("-", "").length, combo: streaks.at(-1), best_combo: Math.max(...streaks),
    misses: streaks.length - 1, remaining, duration: 180, results: Array.from(marks, mark => mark === "+"), ...more,
  };
}
const deal = (marks, remaining, { sent }) => run(marks, remaining, { puzzle: sent });
const right = (marks, remaining, time_bonus = 0) => run(marks, remaining, { correct: true, puzzle_done: true, solved: true, time_bonus });
const reply = (marks, remaining, uci) => run(marks, remaining, { correct: true, puzzle_done: false, solved: false, opponent_reply_uci: uci });
const wrong = (marks, remaining) => run(marks, remaining, { correct: false, puzzle_done: true, solved: false });
// The place of a move in the puzzle: 1 is the first move of the player, 3 the second.
const played = ({ sent, solution }, your_move, solved = true, ply_index = solved ? solution.solution_uci.length : 1) =>
  ({ ...sent, solved, your_move, ply_index });
// The end of a run. `before` is the best of the runs before it.
function over(marks, before, log) {
  const view = run(marks, 0, { active: false, ended: true, previous_high: before, log });
  return { ...view, high: Math.max(before, view.score), new_high: view.score > before };
}
const never = new Error("offline");

const answers = {
  "/api/puzzle/config": { enabled: true, has_engine: true, has_llm: true, daily_streak: 0, storm_high: 12, storm_best_combo: 7, storm_duration: 180 },
  "/api/puzzle/storm/end": { ended: true },
  "/api/puzzle/storm/state": { active: false, ended: true, high: 12, best_combo_ever: 7 },
  "/api/puzzle/solution": url => [mate, fork, rank, queen].find(({ sent }) => url.endsWith("?id=" + sent.id)).solution,
};

// --- one load of the page ---
// `storm` has the answers to start, move, next and end, each list in the order in which they are given.
async function start(storm = {}, changes = {}, options) {
  const board = {}, sent = [];
  const page = load(html, app, (url, body) => {
    const [, asked] = url.match(/^\/api\/puzzle\/storm\/(.+)/) ?? [];
    if (asked) sent.push(body?.uci ? `${asked} ${body.uci}` : asked);
    const answer = storm[asked] ?? { ...answers, ...changes }[url.split("?")[0]] ?? {};
    return Array.isArray(answer) ? answer.shift() : typeof answer === "function" ? answer(url, body) : answer;
  }, ({ now }) => ({
    Chess, validateFen, AbortSignal,
    Date: class extends Date { static now() { return now(); } },
    Chessground: (_, { events }) => {
      if (!events) return { state: { dom: { bounds: { clear: noop } } }, set: noop, setAutoShapes: noop };
      board.play = events.move;
      return {
        state: { dom: { bounds: { clear: noop }, redraw: noop }, drawable: { brushes: {} } },
        set(config) { Object.assign(board, config); },
        setAutoShapes(shapes) {
          board.arrows = Array.from(shapes, ({ orig, dest, customSvg }) => `${customSvg.html.match(/(?:arrow|ring) (?!edge)(\w+)"/)[1]} ${orig}${dest}`);
        },
        stop() { board.movable = { dests: new Map() }; },
        setShapes: noop, cancelMove: noop, redrawAll: noop,
      };
    },
  }), options);
  await page.pass(1000);
  return Object.assign(page, {
    board,
    // What was asked of Storm since the last look, in its order.
    sent: () => sent.splice(0),
    async enter() {
      await page.press("pz-mode-storm");
      await page.pass(100);
    },
    async begin() {
      await page.enter();
      await page.press("pz-storm-start");
    },
    async move(uci) {
      const [from, to] = [uci.slice(0, 2), uci.slice(2, 4)];
      assert.ok(board.movable.dests.get(from)?.includes(to), `${uci} can be played`);
      board.play(from, to);
      await page.pass(0);
    },
    async back() {
      page.history.back();
      await page.pass(100);
    },
  });
}

// --- what the player sees ---
const START = new Chess().fen();
const seen = el => el.shown ? text(el) : null;
const words = el => !el.shown ? "" : el.childNodes.map(node => node.childNodes ? words(node) : node.textContent).join(" ");
const screens = ({ $ }) => ["intro", "run", "result", "review", "summary"].filter(part => $("pz-storm-" + part).shown);
const bests = ({ $ }) => $("pz-storm-bests").shown ? $("pz-storm-bests").children.map(best => best.children.map(text).join(" ")) : null;
const back = ({ $ }) => [text($("task-back")), $("task-back").getAttribute("aria-label"), $("task-back").getAttribute("aria-haspopup")];
const TODAY = ["Today", "Back to Today", null], EXIT = ["Exit", "Exit", "dialog"], BACK = ["Back", "Back", null];
const mark = el => {
  const svg = el.querySelector("svg"), name = svg.getAttribute("aria-label");
  assert.deepEqual(["ok", "bad"].filter(kind => svg.classList.contains(kind)), [name === "Solved" ? "ok" : "bad"]);
  return name;
};
const marks = ({ document }) => document.querySelectorAll(".pz-storm-marks").map(list => {
  assert.equal(list.getAttribute("aria-label"), "Last results, oldest first");
  return list.children.map(mark).join();
});
const clock = ({ $ }) => [seen($("pz-storm-clock")), $("pz-storm-bar").style.width];
const score = page => [...["clock", "score", "combo"].map(name => seen(page.$("pz-storm-" + name))), marks(page)[0]];
const result = ({ $ }) => ["outcome", "record", "solved", "best-combo", "misses"].map(name => seen($("pz-storm-" + name)));
const board = ({ board }) => board.fen;
const locked = ({ board }) => !board.movable.color && !board.movable.dests.size;
const last = ({ board }) => board.lastMove ? Array.from(board.lastMove).join("") : null;
const row = el => [mark(el), ...el.querySelectorAll("span").map(text)].join(" ");
const list = ({ $ }) => $("pz-storm-review-list").children.filter(el => el.shown);
const rows = page => page.$("pz-storm-review").shown ? list(page).map(row) : null;
const pressed = page => list(page).filter(el => el.getAttribute("aria-pressed") === "true").map(row);
const focused = page => page.document.activeElement?.id || page.document.activeElement?.className;
const told = ({ $ }) => ["pz-verdict", "pz-theme", "pz-review-label"].map(id => seen($(id)));

// A puzzle of the run is on the board, and the player can move. Nothing tells what it is about.
function asks(page, { sent }, fen = sent.fen) {
  const { $, board } = page;
  const { side_to_move: side, themes, rating } = sent;
  assert.deepEqual([board.fen, board.orientation, board.movable.color], [fen, side, side]);
  assert.equal(seen($("pz-storm-side")), side === "white" ? "White to move" : "Black to move");
  assert.deepEqual(screens(page), ["run"]);
  assert.deepEqual([seen($("task-title")), ...back(page)], ["Storm", ...EXIT]);
  assert.deepEqual(board.arrows, []);
  const all = words(page.document.querySelector("main"));
  for (const hint of [...themes, String(rating)]) assert.ok(!all.split(/\W+/).includes(hint), `${hint} is told in "${all}"`);
  assert.doesNotMatch(all, /back rank|hanging|mate in/i);
  for (const id of ["pz-solve", "pz-quiz-day", "pz-position", "pz-storm-browse"]) assert.equal($(id).shown, false, id);
  assert.ok($("pz-result").hidden, "the space above the rail follows it");
}
// Before a run: no puzzle is on the board.
function starts(page, records, message = "") {
  const { $, board } = page;
  assert.deepEqual(screens(page), ["intro"]);
  assert.deepEqual([seen($("task-title")), ...back(page)], ["Storm", ...TODAY]);
  assert.deepEqual(bests(page), records);
  assert.deepEqual([seen($("pz-storm-start")), $("pz-storm-start").disabled], ["Start", false]);
  assert.deepEqual([text($("pz-status")), $("pz-retry").shown], [message, false]);
  assert.deepEqual([board.fen, locked(page), last(page), board.arrows], [START, true, null, []]);
  for (const id of ["pz-storm-side", "pz-storm-hint", "pz-storm-browse", "pz-solve", "storm-exit"]) assert.equal($(id).shown, false, id);
}
const RECORDS = ["Personal best 12 solved", "Best combo 7"];

// The words before a run: what it is about, and the bests once there are any.
for (const [config, goal, records] of [
  [{}, "Solve as many as you can in 3 minutes.", RECORDS],
  [{ storm_high: 0, storm_best_combo: 0, storm_duration: 90 }, "Solve as many as you can in 1:30.", null],
  [{ storm_high: 1, storm_best_combo: 1, storm_duration: 60 }, "Solve as many as you can in 1 minute.", ["Personal best 1 solved", "Best combo 1"]],
  [{ storm_best_combo: 0 }, "Solve as many as you can in 3 minutes.", ["Personal best 12 solved"]],
  [{ storm_high: undefined, storm_best_combo: undefined, storm_duration: undefined }, "Solve as many as you can.", null],
]) {
  const page = await start({}, { "/api/puzzle/config": { ...answers["/api/puzzle/config"], ...config } });
  await page.enter();
  starts(page, records);
  assert.equal(seen(page.$("pz-storm-goal")), goal);
  assert.deepEqual(page.$("pz-storm-intro").querySelectorAll("li").map(text), ["Combos earn extra time.", "A wrong move costs time."]);
  assert.deepEqual(page.sent(), []);
}

// The bar is full at the length that is set for a run. The clock is red as soon as ten seconds are left.
for (const [left, time, red] of [[45, "0:45", false], [10.1, "0:11", false], [10, "0:10", true]]) {
  const page = await start({ start: [deal("", left, mate)] }, { "/api/puzzle/config": { ...answers["/api/puzzle/config"], storm_duration: 90 } });
  await page.begin();
  assert.deepEqual([...clock(page), page.$("pz-storm-clock").classList.contains("low")], [time, left / 90 * 100 + "%", red]);
}

// One whole run, on the laptop and on the phone: right, right with a reply, wrong, and then the time is over.
for (const phone of [false, true]) {
  const page = await start({
    start: [deal("", 180, mate), deal("", 180, mate)],
    move: [right("+", 170), reply("+", 165, "e8d7"), right("++", 160), wrong("++-", 142)],
    next: [
      deal("+", 170, fork), deal("++", 160, rank), deal("++-", 142, queen),
      over("++-", 1, [played(mate, "d1d8"), played(fork, "c7a8"), { ...played(rank, "d8d2", false), last_move: "h1g1" }]),
      over("", 2, []),
    ],
  }, {
    "/api/puzzle/config": { ...answers["/api/puzzle/config"], storm_high: 1, storm_best_combo: 4 },
    "/api/puzzle/state": { daily_streak: 1, best_daily_streak: 6 },
    "/api/puzzle/explain": { answer: "The rook **leaves** the last rank.", session_id: "one", chat_fen: rank.sent.fen },
    "/api/chat": { answer: "Because of the pawns.", session_id: "two" },
    "/api/puzzle/storm/summary": { answer: "Look at the **last rank**.", session_id: "three" },
  }, { phone });
  const { $, board, document, window } = page;

  await page.enter();
  assert.equal(document.body.dataset.view, "storm");
  starts(page, ["Personal best 1 solved", "Best combo 4"]);
  assert.equal($("today-streak").hidden, true);

  window.scrollY = 90;
  await page.press("pz-storm-start");
  asks(page, mate);
  assert.deepEqual([score(page), clock(page)], [["3:00", "0", "0", ""], ["3:00", "100%"]]);
  assert.deepEqual([last(page), window.scrollY, focused(page)], [null, 0, "task-title"]);
  assert.equal(text($("today-streak").querySelector("strong")), "1-day streak", "a start is training");
  assert.equal(seen($("pz-storm-hint")), "A move counts as soon as you choose a destination.");
  await page.pass(1000);
  assert.deepEqual(score(page), ["2:59", "0", "0", ""]);
  await page.pass(250);
  assert.deepEqual(score(page), ["2:59", "0", "0", ""], "a second that has begun still counts");
  assert.equal(clock(page)[1], (180 - 1.25) / 180 * 100 + "%");

  // Right and done: the next puzzle is there at once, and the clock is the server's.
  await page.move("d1d8");
  asks(page, fork);
  assert.deepEqual(score(page), ["2:50", "1", "1", "Solved"]);
  assert.equal(text($("pz-storm-bonus")), "");
  assert.deepEqual(page.sent(), ["start", "move d1d8", "next"]);

  // Right and more to come: the reply is played after a moment, and the puzzle goes on. A move before that does not count.
  await page.move("d5c7");
  assert.deepEqual([board.fen, last(page)], [fork.fens[1], "d5c7"]);
  assert.ok(locked(page));
  assert.deepEqual(score(page), ["2:45", "1", "1", "Solved"]);
  board.play("c7", "a8");
  await page.pass(219);
  assert.equal(board.fen, fork.fens[1]);
  await page.pass(1);
  asks(page, fork, fork.fens[2]);
  assert.equal(last(page), "e8d7");
  await page.move("c7a8");
  asks(page, rank);
  assert.equal(last(page), null);
  assert.deepEqual(score(page), ["2:40", "2", "2", "Solved,Solved"]);
  assert.deepEqual(page.sent(), ["move d5c7", "move c7a8", "next"]);

  // Wrong: the square is red for a moment, then the next puzzle comes. Nothing is asked twice.
  await page.move("d8d2");
  assert.deepEqual($("board-overlay").children.map(el => el.className), ["sq-blink bad"]);
  assert.ok($("board").classList.contains("shake"));
  assert.ok(locked(page));
  assert.deepEqual(board.arrows, []);
  assert.deepEqual(score(page), ["2:22", "2", "0", "Solved,Solved,Missed"]);
  await page.pass(359);
  assert.equal(last(page), "d8d2");
  assert.deepEqual(page.sent(), ["move d8d2"]);
  await page.pass(1);
  asks(page, queen);
  assert.equal(last(page), null);
  assert.deepEqual($("board-overlay").children, []);
  assert.ok(!$("board").classList.contains("shake"));
  assert.deepEqual(page.sent(), ["next"]);
  assert.deepEqual(marks(page), Array(2).fill("Solved,Solved,Missed"), "the marks have a place on each size");

  // The last ten seconds are red. When the time is over the server is asked once, and the result comes.
  const times = [], red = [];
  window.scrollY = 30;
  let asked = [];
  while (!asked.length) {
    times.push(seen($("pz-storm-clock")));
    if ($("pz-storm-clock").classList.contains("low")) red.push(times.at(-1));
    await page.pass(250);
    asked = page.sent();
  }
  assert.deepEqual(asked, ["next"]);
  assert.deepEqual([times[0], times.at(-1)], ["2:22", "0:01"]);
  assert.deepEqual(red, times.slice(-40), "four looks a second");
  assert.equal(red[0], "0:10");
  const [missed, solvedFirst, solved] = ["Missed back rank mate 1190", "Solved back rank mate 1120", "Solved fork, hanging piece 1180"];
  const ended = () => {
    assert.deepEqual(screens(page), ["result", "review", "summary"]);
    assert.deepEqual(result(page), ["New best", "Previous best 1", "2", "2", "1"]);
    assert.ok($("pz-storm-outcome").classList.contains("best"));
    assert.deepEqual([seen($("pz-storm-again")), $("pz-storm-again").disabled], ["Play again", false]);
    assert.deepEqual([seen($("task-title")), ...back(page)], ["Storm", ...TODAY]);
    assert.deepEqual(rows(page), [missed, solvedFirst, solved], "the puzzle that was open is not in the list, and the misses come first");
    assert.equal(seen($("pz-storm-order")), "Misses first");
    assert.equal(document.body.dataset.view, "storm");
    for (const id of ["pz-storm-hint", "pz-storm-side", "pz-retry", "pz-storm-earlier", "pz-storm-later"]) assert.equal($(id).shown, false, id);
  };
  ended();
  assert.deepEqual([focused(page), window.scrollY], ["pz-storm-outcome", 0]);

  await page.press("pz-storm-summary-btn");
  assert.equal(seen($("pz-storm-summary-out")), "Look at the last rank.");
  assert.deepEqual(page.sent(), ["summary"]);

  // The missed puzzle: the move of the run as a hollow arrow, then the solution plays by itself. The laptop shows it at once
  // beside the list, on the phone it has the screen to itself.
  if (phone) {
    assert.deepEqual([board.fen, $("pz-solve").shown, pressed(page)], [START, false, []]);
    window.scrollY = 140;
    await page.press(list(page)[0]);
    await page.pass(550);
    assert.deepEqual([screens(page), window.scrollY, focused(page)], [[], 0, "pz-storm-next"]);
    assert.deepEqual([seen($("task-title")), ...back(page)], ["Storm", ...BACK]);
  } else {
    assert.deepEqual(pressed(page), [missed]);
    await page.pass(549);
  }
  assert.deepEqual(told(page), ["Missed You played Black", "Theme: back rank mate", "Before"]);
  assert.deepEqual([board.fen, board.orientation, last(page), board.arrows], [rank.sent.fen, "black", "h1g1", ["played d8d2"]]);
  assert.ok(locked(page));
  assert.deepEqual([$("pz-storm-prev").disabled, $("pz-storm-next").disabled], [true, false]);
  await page.pass(101);
  assert.deepEqual([board.fen, last(page), board.arrows], [rank.fens[1], "d8d1", ["green d8d1"]]);
  assert.deepEqual([told(page)[2], $("pz-review-next").disabled], ["Move 1 of 1", true]);
  assert.match(seen($("pz-quiz-result")), /Moves: Rd1#$/);
  await page.press("pz-review-prev");
  assert.deepEqual([board.fen, last(page), board.arrows], [rank.sent.fen, "h1g1", ["played d8d2"]]);
  assert.ok($("pz-review-prev").disabled);

  // The coach explains the move that was wrong, and answers questions about it.
  await page.press("pz-explain");
  assert.equal(seen($("pz-explain-out")), "The rook leaves the last rank.");
  assert.deepEqual(page.asked("/api/puzzle/explain"), [{ id: "rank", outcome: "failed", your_move: "d8d2", ply_index: 1 }]);
  $("pz-chat-input").value = "Why?";
  $("pz-chat-form").fire("submit");
  await page.pass(0);
  assert.deepEqual($("pz-chat-messages").children.map(text), ["Why?", "Because of the pawns."]);
  const [{ question, fen, last_move, session_id }] = page.asked("/api/chat");
  assert.deepEqual([question, fen, last_move, session_id], ["Why?", rank.sent.fen, "d8d2", "one"]);

  // On through the list. A solved one has no arrow at its start. A step by hand stops the line that plays by itself.
  await page.press("pz-storm-next");
  assert.deepEqual([told(page)[0], $("pz-storm-prev").disabled, focused(page)], ["Solved You played White", false, "pz-storm-next"]);
  assert.deepEqual([seen($("pz-explain-out")), $("pz-chat").shown], [null, false], "the words about the other puzzle are gone");
  const explained = page.hold("/api/puzzle/explain");
  await page.press("pz-explain");
  assert.deepEqual(page.asked("/api/puzzle/explain"), [{ id: "mate", outcome: "solved_first_try", your_move: null, ply_index: 1 }]);
  $("pz-storm-next").focus();
  await page.press("pz-storm-next");
  await page.pass(100);
  if (!phone) assert.deepEqual([pressed(page), focused(page)], [[solved], "pz-storm-review-row"]);
  else assert.equal(focused(page), "pz-storm-prev");
  assert.ok($("pz-storm-next").disabled);
  await explained();
  assert.deepEqual([seen($("pz-explain-out")), $("pz-explain").disabled], [null, false], "these words come too late");
  assert.deepEqual(told(page), ["Solved You played White", "Theme: fork, hanging piece, pin", "Before"]);
  assert.deepEqual([board.fen, board.orientation, last(page), board.arrows], [fork.sent.fen, "white", null, []]);
  await page.pass(550);
  assert.equal(told(page)[2], "Move 1 of 3");
  await page.key("ArrowRight");
  assert.equal(told(page)[2], "Move 2 of 3");
  await page.pass(5000);
  assert.deepEqual([board.fen, board.arrows], [fork.fens[2], ["green e8d7"]]);
  await page.key("ArrowLeft");
  await page.key("ArrowLeft");
  assert.equal(told(page)[2], "Before");
  await page.press("pz-storm-prev");
  await page.press("pz-storm-prev");
  assert.deepEqual([told(page)[0], focused(page)], ["Missed You played Black", phone ? "pz-storm-next" : "pz-storm-review-row"]);

  // On the phone every way back leads to the row of the puzzle that was open, at the height of the list.
  if (phone) {
    for (const [leave, open] of [["task-back", 0], ["back", 1], ["task-back", 2]]) {
      if (open) {
        window.scrollY = 140;
        await page.press(list(page)[open]);
        assert.equal(focused(page), ["pz-storm-next", "pz-storm-prev"][open - 1]);
      }
      if (leave === "back") await page.back();
      else await page.press(leave);
      ended();
      assert.deepEqual([document.activeElement === list(page)[open], window.scrollY], [true, 140]);
      assert.deepEqual([board.fen, board.arrows, $("pz-solve").shown, $("pz-storm-browse").shown, $("pz-position").hidden], [START, [], false, false, true]);
      assert.equal(page.history.state.kind, "storm");
      await page.pass(5000);
      ended();
      assert.equal(board.fen, START);
    }
  } else {
    window.scrollY = 60;
    await page.press(list(page)[1]);
    assert.deepEqual([pressed(page), window.scrollY], [[solvedFirst], 60]);
    ended();
  }
  assert.deepEqual(page.sent(), []);

  // Play again starts at once. A run without an answer has no list.
  await page.press("pz-storm-again");
  asks(page, mate);
  assert.deepEqual(score(page), ["3:00", "0", "0", ""]);
  await page.pass(180000);
  assert.deepEqual(result(page), ["Run complete", "Best 2", "0", "0", "0"]);
  assert.ok(!$("pz-storm-outcome").classList.contains("best"));
  assert.deepEqual([screens(page), board.fen, $("pz-solve").shown, $("pz-storm-browse").shown], [["result"], START, false, false]);
  assert.deepEqual(page.sent(), ["start", "next"]);

  // The result is gone when the player comes back, and the new best is on the button.
  await page.press("task-back");
  await page.pass(100);
  assert.deepEqual(page.sent(), [], "the run was over");
  assert.equal(text($("train-bests")), "Best 2 solved");
  await page.enter();
  starts(page, ["Personal best 2 solved", "Best combo 4"]);
}

// A pawn on the last rank is a queen. A streak earns time, and the clock says so for a moment, but its bar is never more than
// full. The last six marks stay.
for (const left of [false, true]) {
  const streak = n => "-" + "+".repeat(n);
  const page = await start({
    start: [deal(streak(4), 179, queen)], move: [right(streak(5), 184, 5), right(streak(6), 183)],
    next: [deal(streak(5), 184, mate), deal(streak(6), 183, fork)],
  });
  const bonus = () => text(page.$("pz-storm-bonus"));
  await page.begin();
  await page.move("a7a8");
  assert.deepEqual(page.sent(), ["start", "move a7a8q", "next"]);
  assert.deepEqual([score(page), clock(page)[1]], [["3:04", "5", "5", "Missed" + ",Solved".repeat(5)], "100%"]);
  assert.equal(bonus(), "+5 s");
  if (left) {
    await page.press("tab-games");
    await page.pass(100);
    await page.press("tab-today");
    await page.begin();
    assert.equal(bonus(), "");
    continue;
  }
  await page.pass(899);
  assert.equal(bonus(), "+5 s");
  await page.pass(1);
  assert.equal(bonus(), "");
  await page.move("d1d8");
  assert.deepEqual(marks(page), Array(2).fill(Array(6).fill("Solved").join()));
}

// Exit asks first. The clock goes on behind the question, and the run too when the player stays.
const question = ({ $, document }) => [seen($("storm-exit")), document.querySelector("main").inert];
const ASKED = ["End this run? Keep playing End run", true];
for (const phone of [false, true]) {
  const page = await start({
    start: [deal("", 180, mate)], move: [wrong("-", 160)], next: [deal("-", 160, fork)],
    end: [over("-", 12, [played(mate, "d1d2", false)])],
  }, {}, { phone });
  const { $ } = page;
  await page.begin();
  for (const stay of [() => page.press("storm-exit-keep"), () => page.key("Escape")]) {
    await page.press("task-back");
    assert.deepEqual([question(page), focused(page)], [ASKED, "storm-exit-keep"]);
    await page.pass(1000);
    await stay();
    assert.deepEqual([question(page), focused(page)], [[null, false], "task-back"]);
  }
  assert.deepEqual([clock(page)[0], page.sent()], ["2:58", ["start"]]);
  asks(page, mate);

  // The next puzzle comes behind the question, and the question stays.
  await page.move("d1d2");
  await page.press("task-back");
  await page.pass(360);
  assert.deepEqual([question(page), page.sent()], [ASKED, ["move d1d2", "next"]]);
  asks(page, fork);
  await page.press("storm-exit-end");
  const stopped = text($("pz-storm-clock"));
  assert.deepEqual([question(page), page.sent()], [[null, false], ["end"]]);
  assert.deepEqual([screens(page), result(page)], [["result", "review", "summary"], ["Run complete", "Best 12", "0", "0", "1"]]);
  assert.deepEqual([focused(page), rows(page)], ["pz-storm-outcome", ["Missed back rank mate 1120"]]);
  await page.pass(200000);
  assert.deepEqual([page.sent(), text($("pz-storm-clock"))], [[], stopped], "the clock stands still");
  await page.press("task-back");
  assert.ok($("today-view").shown, "after the run Exit is Back");
  assert.deepEqual(page.sent(), []);
}

// When the time is over the question closes and the result comes, with the focus. That is so while a move is on its way too.
for (const slow of [false, true]) {
  const page = await start({ start: [deal("", 2, mate)], move: [over("+", 0, [played(mate, "d1d8")])], next: [over("", 12, [])] });
  await page.begin();
  const arrive = slow && page.hold("/api/puzzle/storm/move");
  if (slow) await page.move("d1d8");
  await page.press("task-back");
  await page.pass(1999);
  assert.deepEqual([question(page), clock(page)[0]], [ASKED, "0:01"]);
  await page.pass(1);
  assert.deepEqual([question(page), page.sent()], [[null, false], ["start", slow ? "move d1d8" : "next"]]);
  if (slow) {
    await page.pass(3000);
    assert.deepEqual([screens(page), clock(page), page.sent()], [["run"], ["0:00", "0%"], []]);
    await arrive();
  }
  assert.deepEqual(result(page), slow ? ["New best", "", "1", "1", "0"] : ["Run complete", "Best 12", "0", "0", "0"]);
  assert.equal(focused(page), "pz-storm-outcome");
}

// From the end of the time on Exit does not ask any more. The best can be from another device.
{
  const page = await start({ start: [deal("", 1, mate)], next: [over("", 20, [])], end: [over("", 20, [])] });
  await page.begin();
  const arrive = page.hold("/api/puzzle/storm/next");
  await page.pass(1000);
  await page.press("task-back");
  assert.deepEqual([question(page), page.sent()], [[null, false], ["start", "next"]]);
  await arrive();
  assert.deepEqual([page.sent(), result(page).slice(0, 2)], [["end"], ["Run complete", "Best 20"]]);
}

// After End run nothing of the run goes on: no reply, no next puzzle, no answer that was still on its way.
for (const [uci, address, move, asked] of [
  ["d5c7", null, reply("", 170, "e8d7"), ["start", "move d5c7", "end"]],
  ["d5b6", null, wrong("-", 170), ["start", "move d5b6", "end"]],
  ["d5b6", "move", wrong("-", 170), ["start", "move d5b6", "end"]],
  ["d5c7", "next", right("+", 170), ["start", "move d5c7", "next", "end"]],
]) {
  const page = await start({
    start: [deal("", 180, fork)], move: [move], next: [deal("+", 170, mate)], end: [over("-", 12, [played(fork, uci, false)])],
  });
  const arrive = address && page.hold("/api/puzzle/storm/" + address);
  await page.begin();
  await page.move(uci);
  await page.press("task-back");
  const finish = page.hold("/api/puzzle/storm/end");
  await page.press("storm-exit-end");
  await page.pass(500);
  if (arrive) await arrive();
  assert.ok(locked(page), "nothing comes before the result");
  assert.equal(seen(page.$("pz-status")), "Ending the run…");
  await finish();
  assert.equal(seen(page.$("pz-status")) || "", "");
  assert.deepEqual([page.sent(), result(page)[0]], [asked, "Run complete"]);
  await page.pass(100);
  assert.deepEqual([board(page), told(page)[0]], [fork.sent.fen, "Missed You played White"]);
}

// The words of a run that is ending stay with it: neither another page nor the next run shows them.
{
  const page = await start({ start: [deal("", 180, mate), deal("", 180, fork)], end: [over("", 12, [])] });
  const { $ } = page;
  await page.begin();
  const arrive = page.hold("/api/puzzle/storm/end");
  await page.press("task-back");
  await page.press("storm-exit-end");
  assert.equal(seen($("pz-status")), "Ending the run…");
  await page.press("tab-games");
  await page.press("tab-today");
  await page.enter();
  assert.equal(text($("pz-status")), "");
  await arrive();
  await page.press("pz-storm-start");
  assert.equal(text($("pz-status")), "");
}

// A result that did not come can be asked for again: after End run, and when the answer to the last move was lost.
{
  const page = await start({
    start: [deal("", 180, mate)], end: [never, { error: "Puzzle mode is disabled." }, over("", 12, [])],
  });
  const { $ } = page;
  await page.begin();
  await page.press("task-back");
  await page.press("storm-exit-end");
  for (const message of ["Couldn't end the run. Retry to see the result.", "Puzzle mode is disabled."]) {
    assert.deepEqual([screens(page), seen($("pz-status")), $("pz-retry").shown, locked(page)], [["run"], message, true, true]);
    assert.deepEqual(question(page), [null, false]);
    await page.pass(100000);
    await page.press("pz-retry");
  }
  assert.deepEqual([result(page)[0], text($("pz-status")), $("pz-retry").shown], ["Run complete", "", false]);
  assert.deepEqual(page.sent(), ["start", "end", "end", "end"]);
}
for (const second of [{ error: "No active storm.", ended: true }, { error: "No active puzzle." }, { ended: true }, null]) {
  const page = await start({ start: [deal("", 180, mate)], move: [never, second], end: [over("+", 12, [played(mate, "d1d8")])] });
  await page.begin();
  await page.move("d1d8");
  await page.move("d1d8");
  assert.deepEqual([result(page), rows(page)], [["Run complete", "Best 12", "1", "1", "0"], ["Solved back rank mate 1120"]]);
  assert.equal(page.$("pz-storm-order").shown, false, "there is nothing to put first");
  assert.deepEqual(page.sent(), ["start", "move d1d8", "move d1d8", "end"]);
}

// An answer with an error, or without the time that is left, is no next puzzle.
for (const [answer, message] of [
  [{ ...deal("+", 170, fork), error: "Puzzle mode is disabled." }, "Puzzle mode is disabled."],
  [{ ...deal("+", 170, fork), remaining: null }, "Couldn't load Storm. Retry to continue."],
]) {
  const page = await start({ start: [deal("", 180, mate)], move: [right("+", 170)], next: [answer, deal("+", 170, fork)] });
  await page.begin();
  await page.move("d1d8");
  assert.deepEqual([seen(page.$("pz-status")), locked(page)], [message, true]);
  await page.press("pz-retry");
  asks(page, fork);
}

// At the end of the time that button is the only way to the result, and Exit does the same without a question.
for (const retry of ["pz-retry", "task-back"]) {
  const page = await start({
    start: [deal("", 20, mate)], move: [right("+", 18), right("++", 5)],
    next: [never, deal("+", 9, fork), run("++", 5), never, over("++", 12, [played(mate, "d1d8"), played(fork, "c7a8")])],
    end: [over("++", 12, [played(mate, "d1d8"), played(fork, "c7a8")])],
  });
  const { $ } = page;
  const trouble = "Couldn't load Storm. Retry to continue.";
  await page.begin();
  await page.move("d1d8");
  assert.equal(seen($("pz-status")), trouble);
  assert.ok(locked(page));
  await page.pass(3000);
  assert.equal(clock(page)[0], "0:15");
  await page.press("pz-retry");
  asks(page, fork);
  assert.deepEqual([clock(page)[0], text($("pz-status")), $("pz-retry").shown], ["0:09", "", false]);
  await page.move("d5c7");
  assert.equal(seen($("pz-status")), trouble, "an answer without a puzzle is none");
  page.sent();
  await page.pass(6000);
  assert.deepEqual([clock(page)[0], page.sent()], ["0:00", []]);
  await page.press("pz-retry");
  assert.deepEqual([screens(page), seen($("pz-status")), page.sent()], [["run"], trouble, ["next"]]);
  await page.press(retry);
  assert.deepEqual(page.sent(), [retry === "pz-retry" ? "next" : "end"]);
  assert.deepEqual(question(page), [null, false]);
  assert.deepEqual([result(page)[0], text($("pz-status")), $("pz-retry").shown], ["Run complete", "", false]);
}

// The first run of all: a best without one before it, and a run in which nothing was solved.
for (const [marksOfRun, words] of [["+", ["New best", "", "1", "1", "0"]], ["-", ["Run complete", "", "0", "0", "1"]]]) {
  const page = await start({
    start: [deal("", 1, mate)], next: [over(marksOfRun, 0, [played(mate, "d1d8", marksOfRun === "+")])],
  }, { "/api/puzzle/config": { ...answers["/api/puzzle/config"], storm_high: 0, storm_best_combo: 0 } });
  await page.begin();
  await page.pass(1000);
  assert.deepEqual(result(page), words);
}

// A long list has groups of six on the laptop, and the puzzle on the board is always in the group that shows. A miss can be
// without its move.
const many = n => Array.from({ length: n }, (_, i) => ({ ...played([mate, fork][i % 2], i ? null : "d1d2", i > 1), rating: 1000 + i }));
const numbers = page => rows(page).map(words => Number(words.slice(-4)) - 1000);
const range = (from, to) => Array.from({ length: to - from }, (_, i) => from + i);
{
  const page = await start({ start: [deal("", 1, mate)], next: [over("--" + "+".repeat(12), 5, many(14))] });
  const { $ } = page;
  const at = () => [numbers(page), pressed(page).map(words => Number(words.slice(-4)) - 1000), focused(page)];
  const ways = () => ["prev", "next", "earlier", "later"].filter(way => !$("pz-storm-" + way).disabled);
  await page.begin();
  await page.pass(1000);
  assert.deepEqual([at(), ways()], [[range(0, 6), [0], "pz-storm-outcome"], ["next", "later"]]);
  for (const [way, group, open, focus, left] of [
    ["later", [6, 12], 6, "pz-storm-later", ["prev", "next", "earlier", "later"]],
    ["prev", [0, 6], 5, "pz-storm-prev", ["prev", "next", "later"]],
    ["next", [6, 12], 6, "pz-storm-next", ["prev", "next", "earlier", "later"]],
    ["next", [6, 12], 7, "pz-storm-next", ["prev", "next", "earlier", "later"]],
    ["later", [12, 14], 12, "pz-storm-review-row", ["prev", "next", "earlier"]],
    ["next", [12, 14], 13, "pz-storm-review-row", ["prev", "earlier"]],
    ["earlier", [6, 12], 6, "pz-storm-earlier", ["prev", "next", "earlier", "later"]],
    ["earlier", [0, 6], 0, "pz-storm-review-row", ["next", "later"]],
  ]) {
    await page.press("pz-storm-" + way);
    assert.deepEqual([at(), ways()], [[range(...group), [open], focus], left], way);
    assert.equal(page.document.activeElement.disabled ?? false, false);
  }

  // The window gets narrow while a puzzle is open: it has the screen to itself, and the way back leads to the whole list.
  await page.press("pz-storm-next");
  await page.widen(false);
  assert.deepEqual([screens(page), back(page), told(page)[0]], [[], BACK, "Missed You played White"]);
  await page.press("task-back");
  assert.deepEqual([screens(page), numbers(page), pressed(page), back(page)], [["result", "review", "summary"], range(0, 14), [], TODAY]);
  assert.equal(page.document.activeElement, list(page)[1]);
  assert.ok(!$("pz-storm-earlier").shown && !$("pz-storm-later").shown);
  await page.press(list(page)[8]);
  await page.widen(true);
  assert.deepEqual([at().slice(0, 2), screens(page), back(page)], [[range(6, 12), [8]], ["result", "review", "summary"], TODAY]);
  await page.widen(false);
  await page.press("task-back");
  await page.widen(true);
  assert.deepEqual([at().slice(0, 2), $("pz-solve").shown], [[range(0, 6), [0]], true], "the laptop always has a puzzle beside the list");
}
for (const [count, grouped, left] of [[6, false], [7, true, 1], [12, true, 6]]) {
  const page = await start({ start: [deal("", 1, mate)], next: [over("--" + "+".repeat(count - 2), 5, many(count))] });
  const { $ } = page;
  await page.begin();
  await page.pass(1000);
  assert.deepEqual([$("pz-storm-earlier").shown, $("pz-storm-later").shown, numbers(page).length], [grouped, grouped, 6]);
  if (!grouped) continue;
  assert.equal($("pz-storm-later").disabled, false);
  await page.press("pz-storm-later");
  assert.deepEqual([numbers(page).length, $("pz-storm-later").disabled], [left, true]);
}

// A miss at the second move: its arrow stands on that step of the line, and the coach is told where it was played. About a
// solved puzzle no move is in question. A log that does not know the place shows no arrow.
for (const phone of [false, true]) {
  const place = "/api/puzzle/explain";
  const page = await start({
    start: [deal("", 1, fork)],
    next: [over("--+", 12, [played(fork, "c7b5", false, 3), { ...played(rank, "d8d2", false), ply_index: undefined }, played(fork, "c7a8")])],
  }, {
    [place]: { answer: "The knight leaves the rook alone.", session_id: "one", chat_fen: fork.fens[2] },
    "/api/chat": { answer: "It is not a check.", session_id: "one" },
  }, { phone });
  const { $, board } = page;
  await page.begin();
  const arrive = page.hold("/api/puzzle/solution?id=fork");
  await page.pass(1000);
  if (phone) await page.press(list(page)[0]);
  await page.pass(500);
  const opened = [["Missed You played White", "Theme: fork, hanging piece, pin"], fork.sent.fen, []];
  assert.deepEqual([told(page).slice(0, 2), board.fen, board.arrows], opened, "the solution is not there yet");
  await arrive();
  await page.pass(500);
  assert.deepEqual([told(page).slice(0, 2), board.fen, board.arrows], opened);
  await page.pass(5000);
  const step = async (button, label, fen, ...arrows) => {
    if (button) await page.press(button);
    assert.deepEqual([told(page)[2], board.fen, board.arrows], [label, fen, arrows]);
  };
  await step(null, "Move 3 of 3", fork.fens[3], "green c7a8");
  await step("pz-review-prev", "Move 2 of 3", fork.fens[2], "green e8d7", "played c7b5");
  await step("pz-review-prev", "Move 1 of 3", fork.fens[1], "green d5c7");
  await step("pz-review-prev", "Before", fork.sent.fen);

  const ask = async () => {
    await page.press("pz-explain");
    $("pz-chat-input").value = "Why?";
    $("pz-chat-form").fire("submit");
    await page.pass(0);
    const [{ fen, last_move }] = page.asked("/api/chat");
    return [page.asked(place), fen, last_move];
  };
  assert.deepEqual(await ask(), [[{ id: "fork", outcome: "failed", your_move: "c7b5", ply_index: 3 }], fork.fens[2], "c7b5"]);
  await page.press("pz-storm-next");
  await page.pass(500);
  await step(null, "Before", rank.sent.fen);
  await page.press("pz-storm-next");
  await page.pass(5000);
  await step("pz-review-prev", "Move 2 of 3", fork.fens[2], "green e8d7");
  assert.deepEqual(await ask(), [[{ id: "fork", outcome: "solved_first_try", your_move: null, ply_index: 3 }], fork.fens[2], null]);
}

// The solution of a puzzle that is not open any more changes nothing.
for (const phone of [false, true]) {
  const page = await start({
    start: [deal("", 1, mate)], next: [over("-+", 12, [played(mate, "d1d2", false), played(fork, "c7a8")])],
  }, {}, { phone });
  const { $ } = page;
  await page.begin();
  const arrive = page.hold("/api/puzzle/solution?id=mate");
  await page.pass(1000);
  if (phone) await page.press(list(page)[0]);
  assert.deepEqual([page.board.fen, $("pz-review-nav").shown], [mate.sent.fen, false]);
  await page.press(phone ? "task-back" : "pz-storm-next");
  await arrive();
  assert.deepEqual([page.board.fen, $("pz-review-nav").shown], [phone ? START : fork.sent.fen, !phone]);
}

// Without a result the width of the window changes nothing.
for (const running of [false, true]) {
  const page = await start({ start: [deal("", 180, mate)] });
  await page.enter();
  if (running) await page.press("pz-storm-start");
  for (const wide of [false, true]) {
    await page.widen(wide);
    if (running) asks(page, mate);
    else starts(page, RECORDS);
  }
}

// A list with one puzzle has no way on. On the phone the title is read then.
{
  const page = await start({ start: [deal("", 1, mate)], next: [over("-", 12, [played(mate, "d1d2", false)])] }, {}, { phone: true });
  await page.begin();
  await page.pass(1000);
  await page.press(list(page)[0]);
  assert.deepEqual([page.$("pz-storm-prev").disabled, page.$("pz-storm-next").disabled, focused(page)], [true, true, "task-title"]);
}

// A wrong move can take the last seconds. The run is over at once then, with the same result, and Exit is not asked any more.
for (const asking of [false, true]) {
  const page = await start({ start: [deal("", 6, mate)], move: [over("-", 12, [played(mate, "d1d2", false)])] });
  await page.begin();
  const arrive = page.hold("/api/puzzle/storm/move");
  await page.move("d1d2");
  if (asking) await page.press("task-back");
  await arrive();
  assert.deepEqual([question(page), focused(page)], [[null, false], "pz-storm-outcome"]);
  assert.deepEqual([result(page), rows(page)], [["Run complete", "Best 12", "0", "0", "1"], ["Missed back rank mate 1120"]]);
  assert.deepEqual(page.sent(), ["start", "move d1d2"]);
  await page.pass(10000);
  assert.deepEqual(page.sent(), []);
}

// A move that comes after the time is not sent.
{
  const page = await start({ start: [deal("", 1.1, mate)], next: [over("", 12, [])] });
  await page.begin();
  await page.pass(1099);
  assert.deepEqual([clock(page)[0], page.sent()], ["0:01", ["start"]]);
  await page.pass(1);
  await page.move("d1d8");
  assert.equal(page.board.fen, mate.sent.fen);
  assert.deepEqual(page.sent(), []);
  await page.pass(150);
  assert.deepEqual([page.sent(), result(page)[0]], [["next"], "Run complete"]);
}

// The board does not shake with reduced motion, nor when the setting is off. With reduced motion the solution stands at its end.
for (const still of [true, false]) {
  const page = await start({
    start: [deal("", 180, fork)], move: [wrong("-", 170)], next: [over("-", 12, [played(fork, "d5b6", false)])],
  }, { "/api/app-config": { puzzle_animations: still } }, { still });
  await page.begin();
  await page.move("d5b6");
  assert.deepEqual(page.$("board-overlay").children, []);
  assert.ok(!page.$("board").classList.contains("shake"));
  await page.pass(360);
  assert.equal(told(page)[2], still ? "Move 3 of 3" : "Before");
  assert.equal(page.board.fen, fork.fens[still ? 3 : 0]);
}

// A row names what a puzzle was about, in words: its motifs, or else the length of the mate, or else whatever is known.
{
  const names = [
    [["mate", "mateIn2", "discoveredAttack", "kingsideAttack", "fork"], "discovered attack, kingside attack"], [["xRayAttack", "crushing"], "x ray attack"],
    [["endgame", "mate", "mateIn3", "long"], "mate in 3"], [["superGM", "endgame", "long"], "super gm, endgame"], [["attackingF2F7"], "attacking f2 f7"], [[], "tactic"], [null, "tactic"],
  ];
  const page = await start({ start: [deal("", 1, mate)], next: [over("", 12, names.map(([themes]) => ({ ...played(fork, "c7a8"), themes })))] }, {}, { phone: true });
  await page.begin();
  await page.pass(1000);
  assert.deepEqual(rows(page), names.map(([, name]) => `Solved ${name} 1180`));
}

// Without an AI the buttons of the coach are not there. A solution that does not come says so. A puzzle can be without a rating.
for (const phone of [false, true]) {
  const plain = { ...played(queen, "a7a8q"), themes: [], rating: null, last_move: "g7g6" };
  const page = await start({
    start: [deal("+", 180, mate)], move: [wrong("+-", 170)],
    next: [over("+-", 12, [plain, played(mate, "d1d2", false)])],
  }, {
    "/api/puzzle/config": { ...answers["/api/puzzle/config"], has_llm: false }, "/api/puzzle/solution": never,
  }, { phone });
  const { $ } = page;
  await page.begin();
  await page.move("d1d2");
  await page.pass(360);
  assert.deepEqual(rows(page), ["Missed back rank mate 1120", "Solved tactic "]);
  assert.equal($("pz-storm-summary-btn").shown, false);
  for (const [i, theme, drawn, before] of [[0, "Theme: back rank mate", ["played d1d2"], null], [1, "", [], "g7g6"]]) {
    if (phone) await page.press(list(page)[i]);
    else if (i) await page.press("pz-storm-next");
    assert.equal(seen($("pz-status")), "Solution unavailable. Reopen this puzzle to try again.");
    assert.deepEqual([told(page)[1], page.board.fen, page.board.arrows, last(page)], [theme, [mate, queen][i].sent.fen, drawn, before]);
    assert.ok(!$("pz-explain").shown && !$("pz-review-nav").shown);
    assert.equal(seen($("pz-side")), "White to move");
    if (!phone) continue;
    await page.press("task-back");
    assert.equal(text($("pz-status")), "");
  }
}

// Today, the tabs and the Back of the browser end the run without a question. Its bests are saved, and its clock stops.
for (const leave of [
  page => page.press("tab-today"), page => page.press("tab-games"), page => page.press("tab-settings"),
  page => page.press(page.document.querySelector('[data-root="openings"]')), page => page.back(),
]) for (const asking of [false, true]) {
  const page = await start({
    start: [deal("", 180, mate)], move: [right("+", 170)], next: [deal("+", 170, fork)], state: { high: 14, best_combo_ever: 9 },
  });
  await page.begin();
  await page.move("d1d8");
  if (asking) await page.press("task-back");
  page.sent();
  await leave(page);
  await page.pass(100);
  assert.ok(!page.$("workspace").shown);
  const stopped = text(page.$("pz-storm-clock"));
  assert.deepEqual([question(page), page.sent()], [[null, false], ["end", "state"]]);
  await page.press("tab-today");
  assert.equal(text(page.$("train-bests")), "Best 14 solved");
  await page.press(page.document.querySelector('#today-train [data-source="lichess"]'));
  await page.pass(1000);
  assert.ok(page.$("workspace").shown);
  for (const id of ["pz-storm", "pz-storm-side", "pz-storm-hint"]) assert.equal(page.$(id).shown, false, id);
  await page.press("task-back");
  await page.pass(100);
  await page.enter();
  await page.pass(200000);
  assert.deepEqual([page.sent(), text(page.$("pz-storm-clock"))], [[], stopped]);
  starts(page, ["Personal best 14 solved", "Best combo 9"]);
}

// A reload in the middle of a run shows the start again. From a puzzle of the next run the way back leads to its list too.
{
  const entry = { version: 1, id: "run", parent: "gone", root: "home", kind: "storm" };
  const page = await start({
    start: [deal("", 1, mate)], next: [over("-", 12, [played(mate, "d1d2", false)])],
  }, {}, { entry, phone: true });
  starts(page, RECORDS);
  assert.deepEqual(page.sent(), []);
  await page.press("pz-storm-start");
  await page.pass(1000);
  await page.press(list(page)[0]);
  await page.press("task-back");
  assert.deepEqual(screens(page), ["result", "review", "summary"]);
}

// The end of a run is with the server before the next start is sent.
{
  const page = await start({ start: [deal("", 180, mate), deal("", 180, fork)] });
  await page.begin();
  const ended = page.hold("/api/puzzle/storm/end");
  await page.press("tab-today");
  await page.pass(100);
  await page.begin();
  await page.pass(5000);
  assert.deepEqual(page.sent(), ["start", "end"]);
  assert.deepEqual([seen(page.$("pz-storm-start")), page.$("pz-storm-start").disabled], ["Starting…", true]);
  assert.ok(locked(page));
  await ended();
  assert.deepEqual(page.sent(), ["start"]);
  asks(page, fork);
}

// A start that still waits is not sent any more when the player leaves.
{
  const page = await start({ start: [deal("", 180, mate)] });
  await page.begin();
  const ended = page.hold("/api/puzzle/storm/end");
  await page.press("tab-today");
  await page.pass(100);
  await page.begin();
  await page.press("task-back");
  await page.pass(100);
  await ended();
  await page.pass(100);
  assert.deepEqual(page.sent(), ["start", "end", "end", "state"]);
  await page.enter();
  starts(page, RECORDS);
}

// The next run waits for whatever an old one still asks, and none of its answers changes anything in the new one. A run that
// was left while it started is ended too.
for (const [address, play, asked] of [
  ["start", noop, ["start"]],
  ["move", page => page.move("d1d8"), ["start", "move d1d8"]],
  ["next", page => page.move("d1d8"), ["start", "move d1d8", "next"]],
]) for (const late of ["old", "lost"]) {
  const old = { start: deal("", 180, mate), move: right("+", 99, 5), next: deal("+", 99, rank) };
  if (late === "lost") old[address] = never;
  const page = await start({ start: [old.start, deal("", 180, fork)], move: [old.move], next: [old.next] });
  await page.enter();
  const arrive = page.hold("/api/puzzle/storm/" + address);
  await page.press("pz-storm-start");
  await play(page);
  await page.press("tab-today");
  await page.pass(100);
  await page.begin();
  await page.pass(5000);
  assert.deepEqual(page.sent(), asked);
  assert.equal(seen(page.$("pz-storm-start")), "Starting…");
  await arrive();
  assert.deepEqual(page.sent(), ["end", "start"], `the ${late} answer to ${address}`);
  asks(page, fork);
  assert.deepEqual(score(page), ["3:00", "0", "0", ""]);
  assert.deepEqual([text(page.$("pz-status")), text(page.$("pz-storm-bonus")), page.$("pz-retry").shown], ["", "", false]);
}

// Nor does what an old run still had to do after an answer.
for (const [uci, answer] of [["d5c7", reply("", 170, "e8d7")], ["d5b6", wrong("-", 170)]]) {
  const page = await start({ start: [deal("", 180, fork), deal("", 180, mate)], move: [answer] });
  await page.begin();
  await page.move(uci);
  await page.press("tab-today");
  await page.pass(0);
  await page.press("pz-mode-storm");
  await page.press("pz-storm-start");
  assert.deepEqual(page.sent(), ["start", "move " + uci, "end", "state", "start"]);
  await page.pass(400);
  asks(page, mate);
  assert.equal(last(page), null);
  assert.deepEqual(page.sent(), []);
  assert.deepEqual(score(page), ["3:00", "0", "0", ""]);
}

// Nor does its list, when that had to be read alone.
{
  const page = await start({
    start: [deal("", 1, mate), deal("", 180, fork)], next: [over("-", 12)], review: { log: [played(mate, "d1d2", false)] },
  });
  const arrive = page.hold("/api/puzzle/storm/review");
  await page.begin();
  await page.pass(1000);
  await page.press("pz-storm-again");
  assert.deepEqual(page.sent(), ["start", "next", "review", "start"]);
  await arrive();
  asks(page, fork);
  assert.equal(text(page.$("pz-status")), "");
}

// Play again takes everything of the old result away, the puzzle on the board of the laptop too.
{
  const page = await start({
    start: [deal("", 1, mate), deal("", 180, fork)], next: [over("-", 12, [played(rank, "d8d2", false)])],
  });
  const { $ } = page;
  await page.begin();
  await page.pass(1000);
  await page.press("pz-explain");
  const arrive = page.hold("/api/puzzle/storm/start");
  await page.press("pz-storm-again");
  assert.deepEqual([seen($("pz-storm-again")), $("pz-storm-again").disabled, rows(page), $("pz-solve").shown], ["Starting…", true, null, false]);
  assert.ok(!$("pz-storm-browse").shown && !$("pz-review-nav").shown);
  await page.pass(5000);
  await arrive();
  asks(page, fork);
  await page.pass(5000);
  asks(page, fork);
}

// The words about a run belong to its own result.
{
  const page = await start({
    start: [mate, fork, rank].map(puzzle => deal("", 1, puzzle)),
    next: [mate, fork, rank].map(puzzle => over("+", 12, [played(puzzle, puzzle.solution.solution_uci.at(-1))])),
    summary: ["First.", "Second.", "Third."].map(answer => ({ answer })),
  });
  const { $ } = page;
  const again = async row => {
    await page.press("pz-storm-again");
    await page.pass(1000);
    assert.deepEqual(rows(page), [row]);
    assert.equal(seen($("pz-storm-summary-out")), null);
  };
  await page.begin();
  await page.pass(1000);
  await page.press("pz-storm-summary-btn");
  assert.equal(seen($("pz-storm-summary-out")), "First.");
  await again("Solved fork, hanging piece 1180");
  const second = page.hold("/api/puzzle/storm/summary");
  await page.press("pz-storm-summary-btn");
  assert.ok($("pz-storm-summary-btn").disabled);
  await again("Solved back rank mate 1190");
  const third = page.hold("/api/puzzle/storm/summary");
  await page.press("pz-storm-summary-btn");
  await second();
  assert.equal(seen($("pz-storm-summary-out")), "Coach is reviewing your run (thinking)");
  await third();
  assert.equal(seen($("pz-storm-summary-out")), "Third.");
}
{
  const page = await start({
    start: [deal("", 1, mate)], next: [over("-", 12, [played(mate, "d1d2", false)])],
    summary: [never, {}, { error: "The AI coach is unavailable." }, { answer: "Better now." }],
  });
  await page.begin();
  await page.pass(1000);
  for (const words of ["Summary failed — try again.", "Summary failed. Try again.", "The AI coach is unavailable.", "Better now."]) {
    await page.press("pz-storm-summary-btn");
    assert.equal(seen(page.$("pz-storm-summary-out")), words);
  }
}

// A puzzle of Tactics and one of a run share their place on the page. Neither shows anything of the other.
for (const [phone, ...way] of [
  [false, "task-back"], [false, "tab-games", "tab-today"], [true, "task-back", "task-back"], [true, "tab-games", "tab-today"],
]) {
  const { id, ...position } = queen.sent;
  const page = await start({
    start: [deal("", 1, mate)], next: [over("-", 12, [played(mate, "d1d2", false)])],
  }, {
    "/api/puzzle/next": { ...position, id: "exercise", source: "lichess", your_rating: 1200 },
    "/api/puzzle/move": {
      correct: true, is_complete: true, rating: { rated: true, rating_before: 1200, rating_after: 1208, delta: 8, streak: 1 },
      repeat: "You missed this one on Jan 2.",
    },
    "/api/puzzle/solution": url => url.endsWith("=exercise") ? queen.solution : mate.solution,
    "/api/puzzle/explain": (_, { id }) => ({ answer: `About ${id}.`, session_id: id, chat_fen: position.fen }),
  }, { phone });
  const { $, document } = page;
  const shown = () => [
    "task-title", "pz-verdict", "pz-repeat", "pz-rating-change", "pz-answer", "pz-theme", "pz-explain-out", "pz-chat", "pz-next-label",
    "pz-storm", "pz-storm-review", "pz-storm-browse",
  ].map(id => $(id).shown && (/storm/.test(id) || text($(id))));
  const solve = async () => {
    await page.press(document.querySelector('#today-train [data-source="lichess"]'));
    await page.pass(1000);
    await page.move("a7a8");
    if (phone) await page.press("pz-confirm");
    await page.pass(1000);
  };
  const solution = ["Tactics", "Right First try", "You missed this one on Jan 2.", "1200 → 1208 (+8)", "The solution", "", false, false,
    "Next card", false, false, false];
  await solve();
  assert.deepEqual(shown(), solution);
  await page.press("pz-explain");
  assert.equal(seen($("pz-explain-out")), "About exercise.");
  assert.ok($("pz-chat").shown);
  await page.press("task-back");
  await page.pass(100);

  await page.begin();
  await page.pass(1000);
  if (phone) await page.press(list(page)[0]);
  await page.pass(5000);
  const { [8]: _, ...review } = shown();
  assert.deepEqual(Object.values(review), ["Storm", "Missed You played White", "", "", "", "Theme: back rank mate", false, false, !phone, !phone, true]);
  await page.press("pz-explain");
  assert.equal(seen($("pz-explain-out")), "About mate.");
  for (const button of way) await page.press(button);
  await page.pass(100);

  await solve();
  assert.deepEqual(shown(), solution);
  assert.ok($("pz-ask").contains($("pz-status")));
}

// A run that cannot start says why, and can be started again.
for (const again of [false, true]) for (const [answer, message] of [
  [{ error: "No puzzles available." }, "No puzzles available."], [run("", 180), "No puzzles available."],
  [{ ...deal("", 180, mate), remaining: null }, "No puzzles available."],
  [{ ...deal("", 180, mate), error: "Puzzle mode is disabled." }, "Puzzle mode is disabled."],
  [never, "Couldn't start Storm. Try again."],
]) {
  const first = again ? [deal("", 1, fork)] : [];
  const page = await start({
    start: [...first, answer, deal("", 180, mate)], next: [over("-", 12, [played(rank, "d8d2", false)])], state: { high: 14, best_combo_ever: 9 },
  });
  await page.begin();
  if (again) {
    await page.pass(1000);
    await page.press("pz-storm-again");
    page.sent();
  }
  starts(page, answer.active ? ["Personal best 14 solved", "Best combo 9"] : RECORDS, message);
  assert.equal(focused(page), "pz-storm-start");
  const ended = answer.active ? ["end", "state"] : [];
  assert.deepEqual(page.sent(), again ? [] : ["start", ...ended], "a run without a puzzle is ended");
  await page.press("pz-storm-start");
  assert.equal(text(page.$("pz-status")), "");
  asks(page, mate);
}

// A move that could not be sent is taken back and can be played again.
{
  const page = await start({
    start: [deal("", 180, fork)], move: [never, reply("", 175, "e8d7"), never, right("+", 160)], next: [deal("+", 160, mate)],
  });
  await page.begin();
  await page.move("d5c7");
  asks(page, fork);
  assert.equal(seen(page.$("pz-status")), "Couldn't check your move. Try again.");
  await page.move("d5c7");
  assert.equal(text(page.$("pz-status")), "");
  await page.pass(220);
  await page.move("c7a8");
  asks(page, fork, fork.fens[2]);
  assert.equal(last(page), "e8d7");
  assert.equal(seen(page.$("pz-status")), "Couldn't check your move. Try again.");
  await page.move("c7a8");
  assert.equal(text(page.$("pz-status")), "");
  asks(page, mate);
}

// A run that the server does not know any more is over without a result.
for (const storm of [
  { move: [{ error: "No active storm.", ended: true }], end: [{ ended: true }] },
  { move: [right("+", 170)], next: [{ ended: true, active: false }] },
]) {
  const page = await start({ start: [deal("", 180, mate)], ...storm });
  await page.begin();
  await page.move("d1d8");
  starts(page, RECORDS, "This run is no longer active. Start again.");
  assert.deepEqual(page.sent(), ["start", "move d1d8", storm.next ? "next" : "end"]);
}

// A list that has to be read alone says so while it is on its way, and can be asked for again, or left for the next run.
for (const next of ["pz-retry", "pz-storm-again"]) {
  const page = await start({
    start: [deal("", 1, mate), deal("", 180, fork)], next: [over("-", 12)], review: [never, { log: [played(mate, "d1d2", false)] }],
  });
  const { $ } = page;
  const arrive = page.hold("/api/puzzle/storm/review");
  await page.begin();
  await page.pass(1000);
  assert.deepEqual([screens(page), seen($("pz-status"))], [["result"], "Loading run review…"]);
  await arrive();
  assert.equal(seen($("pz-status")), "Couldn't load the run review.");
  assert.equal(rows(page), null);
  await page.press(next);
  if (next === "pz-retry") assert.deepEqual([rows(page), pressed(page)], [["Missed back rank mate 1120"], ["Missed back rank mate 1120"]]);
  else asks(page, fork);
  assert.deepEqual([text($("pz-status")), $("pz-retry").shown], ["", false]);
}
