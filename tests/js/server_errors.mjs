// What the page shows while the server can't read or save the records. Such a request gets a 500 that has no JSON in it. Each time there
// is a sentence and a way to ask again, nothing counts as solved, and the next answer goes on as if nothing had been.
// The whole page runs on the real index.html with a made-up card and a made-up run of Storm.
import assert from "node:assert/strict";
import { Chess, Failure, html, load, validateFen, wholePage } from "./dom.mjs";

const breaking = `{
  const ask = fetch;
  fetch = async (...request) => {
    const answer = await ask(...request);
    return answer.status === 500 ? { ...answer, json: async () => JSON.parse("Internal Server Error") } : answer;
  };
}`;
const app = breaking + wholePage();
const noop = () => {};
const text = el => el.textContent.replace(/\s+/g, " ").trim();

// --- what the server answers while it works ---
const fork = "r3k2r/pp3ppp/8/3N4/8/8/PPP2PPP/R3K2R w KQ - 0 20", mate = "6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 1 2";
const card = { id: "tac-1", source: "lichess", side_to_move: "white", fen: fork, solve_fen: fork, rating: 900, your_rating: 1200, themes: ["fork"] };
const run = (remaining, more) => ({
  active: true, ended: false, score: 0, combo: 0, best_combo: 0, misses: 0, remaining, duration: 180, results: [], ...more,
});
const dealt = { puzzle: { id: "mate", fen: mate, side_to_move: "white", themes: [], rating: 1120 } };
const solved = { score: 1, combo: 1, best_combo: 1, results: [true] };
const answers = {
  config: { enabled: true, has_engine: true, your_rating: 1200, daily_streak: 3, best_daily_streak: 5, storm_high: 0, storm_best_combo: 0, storm_duration: 180 },
  day: { day: "2026-12-16", daily_streak: 3, best_daily_streak: 5, goals: { tactics: 10 } },
  state: { rating: 1200, daily_streak: 3, best_daily_streak: 5 },
  next: card,
  current: { ...card, active: true, finished: false, failed: false, hinted: false },
  hint: { from_square: "d5", rated: false },
  giveup: { solution_uci: ["d5c7", "e8d8", "c7a8"], solution_san: ["Nc7+", "Kd8", "Nxa8"] },
  "storm/start": run(180, dealt),
  "storm/move": run(179, { ...solved, correct: true, puzzle_done: true, solved: true }),
  "storm/next": run(178, { ...solved, ...dealt }),
  "storm/end": run(0, { ...solved, active: false, ended: true, high: 1, new_high: true, previous_high: 0, log: [] }),
};

// `down` has the requests that the server breaks on. With `opened` the server still has the card open.
async function start(down = [], { opened = false, ...options } = {}) {
  const board = {}, broken = new Set(down);
  const page = load(html, app, url => {
    const asked = url.split("?")[0].replace("/api/puzzle/", "");
    if (broken.has(asked)) return new Failure({}, 500);
    if (asked === "next") opened = true;
    return asked === "current" && !opened ? { active: false } : answers[asked] ?? {};
  }, ({ now }) => ({
    Chess, validateFen, AbortSignal,
    Date: class extends Date { static now() { return Date.parse("2026-12-16T21:00:00+09:00") + now(); } },
    Chessground: (_, { events }) => {
      if (events) board.play = events.move;
      return {
        state: { dom: { bounds: { clear: noop }, redraw: noop }, drawable: { brushes: {} } },
        set(config) { Object.assign(board, config); },
        setAutoShapes(shapes) { board.arrows = [...shapes].map(({ orig, dest = "" }) => orig + dest); },
        setShapes: noop, cancelMove: noop, stop: noop, redrawAll: noop,
      };
    },
  }), options);
  await page.pass(1000);
  const { press } = page;
  return Object.assign(page, {
    board,
    async press(id, ms = 1000) {
      await press(id);
      await page.pass(ms);
    },
    // Asks for something that the server breaks on, then once more when it works again.
    async twice(asked, ask, again, look) {
      broken.add(asked);
      await ask();
      look();
      broken.delete(asked);
      await again();
    },
  });
}
const said = ({ $ }) => [$("pz-status").shown && text($("pz-status")), $("pz-retry").shown];
const open = ({ $, board }, fen) => assert.ok(!$("pz-result").shown && board.fen === fen && board.movable.dests.size, "the card is still open");

// One failed read of the settings does not take the exercises away until the page is loaded again.
{
  const page = await start(["config"]);
  const { $ } = page;
  const exercises = () => [$("today-train").shown, $("pz-mode-storm").shown, $("today-continue").shown];
  const failed = () => assert.deepEqual([text($("today-training-status")), ...exercises()], ["Couldn't load today's exercises.", false, false, false]);
  failed();
  const again = () => page.press("today-training-retry");
  await page.twice("config", again, again, failed);
  assert.deepEqual([$("today-training-retry").shown, ...exercises()], [false, true, true, true]);
}

// A card, its hint and its solution.
{
  const page = await start();
  const { $, board } = page;
  await page.twice("next", () => page.press("today-continue"), () => page.press("pz-retry"), () => {
    assert.deepEqual(said(page), ["Couldn't load a puzzle.", true]);
  });
  open(page, fork);
  const hint = () => page.press("pz-hint"), solution = ms => page.press("pz-solution", ms);
  await page.twice("hint", hint, hint, () => {
    assert.deepEqual(said(page), ["Could not load a hint. Try again.", false]);
    assert.deepEqual(board.arrows, []);
    open(page, fork);
  });
  assert.deepEqual([said(page)[0], board.arrows], ["Move the piece on d5. This card is now unrated.", ["d5"]]);
  await page.twice("giveup", solution, () => solution(10000), () => {
    assert.deepEqual(said(page), ["Could not show the solution. Try again.", false]);
    open(page, fork);
  });
  assert.ok($("pz-result").shown);
}

// The open card after the page was loaded again.
{
  const session = { chessAppSession: "1" };
  const before = await start([], { session });
  await before.press("today-continue");
  const page = await start(["current"], { opened: true, session, entry: before.history.state });
  const failed = () => assert.deepEqual(said(page), ["Could not check your puzzle. Retry to resume.", true]);
  failed();
  const again = () => page.press("pz-retry");
  await page.twice("current", again, again, failed);
  assert.deepEqual(said(page), ["Resumed your puzzle.", false]);
  open(page, fork);
}

// The numbers of Progress.
{
  const page = await start(["state"]);
  const { $ } = page;
  const failed = () => assert.deepEqual([text($("train-stats-body")), $("train-stats-retry").shown], ["Could not load stats.", true]);
  await page.press("week-link");
  $("train-stats").open = true;
  failed();
  const again = () => page.press("train-stats-retry");
  await page.twice("state", again, again, failed);
  assert.deepEqual([text($("week-rating")), $("train-stats-retry").shown], ["Puzzle rating 1200", false]);
}

// A run of Storm from its start to its end.
{
  const page = await start();
  const { $, board } = page;
  const begin = () => page.press("pz-storm-start"), retry = () => page.press("pz-retry");
  const play = async () => {
    board.play("d1", "d8");
    await page.pass(1000);
  };
  const untold = () => assert.ok(!$("pz-storm-result").shown, "the run is not over");
  await page.press("pz-mode-storm");
  await page.twice("storm/start", begin, begin, () => {
    assert.deepEqual(said(page), ["Couldn't start Storm. Try again.", false]);
    assert.ok($("pz-storm-start").shown && !$("pz-storm-start").disabled && !$("pz-storm-run").shown);
  });
  assert.ok($("pz-storm-run").shown);
  await page.twice("storm/move", play, () => {}, () => {
    assert.deepEqual(said(page), ["Couldn't check your move. Try again.", false]);
    assert.deepEqual([text($("pz-storm-score")), board.fen, board.movable.dests.size > 0], ["0", mate, true]);
  });
  await page.twice("storm/next", play, retry, () => {
    assert.deepEqual(said(page), ["Couldn't load Storm. Retry to continue.", true]);
    assert.equal(text($("pz-storm-score")), "1");
    untold();
  });
  assert.deepEqual([said(page)[1], board.fen], [false, mate]);
  await page.press("task-back");
  await page.twice("storm/end", () => page.press("storm-exit-end"), retry, () => {
    assert.deepEqual(said(page), ["Couldn't end the run. Retry to see the result.", true]);
    untold();
  });
  assert.deepEqual([text($("pz-storm-outcome")), text($("pz-storm-solved"))], ["New best", "1"]);
}
