// Today and Progress: what comes next, the numbers of the day and the seven days. The whole page runs on the real index.html, in
// a small browser, with a server that has made-up numbers.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { Failure, load, settle } from "./dom.mjs";

const read = name => readFileSync(new URL("../../frontend/" + name, import.meta.url), "utf8");
const html = read("index.html");
const script = name => read(name).replace(/^import [^;]+;/gm, "").replace(/^export /gm, "");
const app = [
  script("notes.js"), script("training.js"), script("insights.js").replaceAll("renderProgress(", "renderRatingProgress("),
  script("photos.js"), script("main.js"), "({ navigate, nextExercise, exercises })",
].join("\n");
const { Chess, validateFen } = await import("data:text/javascript;base64," + Buffer.from(read("vendor/chess.min.js")).toString("base64"));
const noop = () => {};
const text = el => el.textContent.replace(/\s+/g, " ").trim();
const plain = value => JSON.parse(JSON.stringify(value));

// --- what the server answers ---
const position = new Chess();
for (const san of ["e4", "e5", "Bc4", "Nc6"]) position.move(san);
const fen = position.fen();
const score = (done, goal, clean = done) => ({ done, goal, clean, text: `Today ${done}/${goal}` });
const morning = {
  day: "2026-12-15", daily_streak: 4, best_daily_streak: 9,
  scan: { done: 0, total: 10, clean: 0, text: "Today 0/10" }, safety: score(0, 10), your_games: score(0, 32),
  goals: { endgame: 1, lines: 10, tactics: 10 },
};
const running = { ...morning, scan: { done: 3, total: 10, clean: 2, text: "Today 3/10" }, safety: score(10, 10, 6) };
const all = {
  ...morning, goals: {}, scan: { done: 10, total: 10, clean: 7, text: "" }, safety: score(12, 10, 6), lines: score(10, 10, 5),
  tactics: score(10, 10, 8), your_games: score(32, 32, 19), endgame: score(2, 2, 1),
};
const last = {
  game_id: "game-1", is_me: true, reviewed_side: "black", speed: "blitz", has_pgn: true, white: "Ann", black: "Ben", player_result: "loss",
  date: "2026.12.14", pgn: '[TimeControl "600"]\n\n1. e4 e5 2. Nf3 Nc6', rating: { before: 1232, after: 1223 },
};
const other = { ...last, game_id: "game-2", white: "Cat", pgn: "1. d4 d5 2. c4 e6" };
const preview = { fen, side_to_move: "black", last_move: "b8c6" };
const config = {
  enabled: true, has_engine: true, your_rating: 1200, daily_streak: 4, best_daily_streak: 9, storm_high: 19, storm_best_combo: 7,
  storm_duration: 180,
};
const answers = {
  "/api/puzzle/config": config,
  "/api/puzzle/day": morning,
  "/api/puzzle/preview": preview,
  "/api/puzzle/next": { id: "card", source: "scan", side_to_move: "black", fen, question: "Is there a tactic?", choices: [] },
  "/api/puzzle/state": { rating: 1500, best_streak: 6, best_daily_streak: 9, weak_themes: [{ theme: "hangingPiece", rate: 0.4 }], scan: { n: 4, lines: ["Four cards."] } },
  "/api/app-config": {},
  "/api/history": { games: [last, other], day: null },
  "/api/session": { empty: true },
  "/api/analyze": { status: "running" },
  "/api/connectivity": { online: true },
};
const offline = new Error("offline");
// A review that is open on the server.
function review({ pgn, white, black }, player) {
  const played = new Chess();
  played.loadPgn(pgn);
  const moves = played.history({ verbose: true });
  const nodes = moves.map(({ before, lan, san, color }, node) => ({
    node, ply: node + 1, fen: before, move_uci: lan, move_san: san, is_my_move: color === player[0], win_white: 50, mate_white: null,
    color: color === "w" ? "white" : "black", move_number: Math.floor(node / 2) + 1, classification: null, mistake_index: null,
    best_uci: lan, best_san: san,
  }));
  nodes.push({ node: moves.length, fen: played.fen(), win_white: 50, color: "white", move_number: 3 });
  return {
    "/api/session": {
      pgn, player, white, black, result: "*", speed: "rapid", num_mistakes: 0, mistakes: [], explain: [], current_index: 0, coach_summary: "",
    },
    "/api/timeline": { player, result: "*", nodes },
    "/api/notes": { notes: [], coach: [] },
  };
}

// `days` are the answers for one day of Progress, `changes` the ones for a whole address. Both can be changed while the page runs.
async function start(changes = {}, { days = {}, at = "2026-12-16T00:43:00+09:00", ...options } = {}) {
  const boards = [];
  let clock;
  const page = load(html, app, (url, body) => {
    const [path, query = ""] = url.split("?");
    const { day } = Object.fromEntries(new URLSearchParams(query));
    const answer = path === "/api/puzzle/day" && day ? days[day] ?? { ...morning, day } : { ...answers, ...changes }[path] ?? {};
    return typeof answer === "function" ? answer(url, body) : answer;
  }, given => {
    clock = given;
    class Time extends Date {
      constructor(...args) { super(...(args.length ? args : [Time.now()])); }
      static now() { return Date.parse(at) + clock.now(); }
    }
    return {
      Chess, validateFen, AbortSignal, Date: Time,
      Chessground(box, options) {
        const calls = [];
        if (options.viewOnly) boards.push({ box, options: plain(options), calls });
        const call = name => (...args) => { calls.push([name, ...args]); };
        return {
          state: { dom: { bounds: { clear: noop }, redraw: noop }, drawable: { brushes: {} } }, set: call("set"),
          setShapes: call("setShapes"), setAutoShapes: call("setAutoShapes"), cancelMove: noop, stop: noop, redrawAll: noop,
        };
      },
    };
  }, options);
  page.boards = boards;
  page.changes = changes;
  page.days = days;
  page.press = (press => async target => {
    await press(target);
    await page.pass(100);
  })(page.press);
  for (const way of ["back", "forward"]) page[way] = async () => {
    page.history[way]();
    await page.pass(100);
  };
  page.look = async () => {
    await page.press("tab-games");
    await page.press("tab-today");
  };
  page.hide = async hidden => {
    page.document.hidden = hidden;
    page.document.fire("visibilitychange");
    await page.pass(10);
  };
  await page.pass(1000);
  return page;
}

const daily = "/api/puzzle/day";
const picture = source => "/api/puzzle/preview?source=" + source;
const shown = ({ document }, selector) => document.querySelectorAll(selector).filter(el => el.shown);
const tile = ({ document }, source) => document.querySelector(`#today-train [data-source="${source}"]`);
const tiles = page => shown(page, "#today-train .tile").map(el => [text(el.querySelector(".name")), text(el.querySelector(".count"))].join(": "));
const chips = page => shown(page, "#today-train .finished button").map(text);
// What the green area says: the exercise, its numbers, the button with its full name, and the count in the header.
function next({ $ }) {
  assert.ok($("today-invitation").shown && $("today-next-board").shown && $("today-done-count").shown);
  assert.ok(!$("today-complete").shown && !$("today-training-retry").shown);
  const button = $("today-continue");
  assert.ok(button.shown && !button.disabled);
  assert.equal(button.getAttribute("aria-label"), `${text(button)} ${text($("today-next-title"))}`);
  return [text($("today-next-title")), text($("today-next-score")), text(button), text($("today-summary"))];
}
const drawn = ({ $ }) => $("today-next-board").childElementCount;
const date = ({ $ }) => [$("today-date").textContent, $("today-date").dateTime];
const tuesday = ["Tuesday, December 15", "2026-12-15"], wednesday = ["Wednesday, December 16", "2026-12-16"];
const focused = ({ document }) => document.activeElement;

// The exercise that was started today comes first, else the first one that is still open.
{
  const page = await start();
  const pick = (changes, empty) => page.api.nextExercise({ ...running, ...changes }, empty && new Set(empty))?.source ?? null;
  const finished = score(10, 10);
  assert.equal(pick(), "scan");
  assert.equal(pick({ scan: { done: 0, total: 10 } }), "scan", "nothing is started yet");
  assert.equal(pick({ scan: finished }), "lines");
  assert.equal(pick({ scan: finished, tactics: score(1, 9) }), "lichess", "the started one comes before the earlier one");
  assert.equal(pick({ scan: finished, tactics: score(0, 9) }), "lines", "a day without an answer is not started");
  assert.equal(pick({ tactics: score(1, 9) }), "scan", "of two started ones the first");
  assert.equal(pick({}, ["scan", "lines"]), "lichess", "an exercise without a card is left out");
  assert.equal(pick({ scan: score(12, 10), goals: { lines: 0, endgame: 6 } }), "your_games", "no goal, no exercise");
  assert.equal(pick({ scan: finished, goals: {}, your_games: finished }), null);
}

// Until the first answer the places are empty and nothing can be pressed. The streak and the count stand on Today only.
{
  const page = await start({}, { late: "/api/puzzle/config" });
  const { $ } = page;
  assert.ok($("today-view").hasAttribute("aria-busy") && $("week-link").disabled && $("pz-mode-storm").disabled);
  assert.ok(!$("today-continue").shown && !$("today-done-count").shown && !$("today-training-retry").shown);
  assert.equal(page.document.querySelectorAll("#today-train .tile").length, 5);
  await page.arrive();
  await page.pass(100);
  assert.deepEqual(next(page), ["Tactic or not?", "10 cards", "Start", "0 of 6 done"]);
  assert.ok(!$("today-view").hasAttribute("aria-busy") && $("week-link").shown);
  for (const tab of ["tab-games", "mode-openings", "tab-settings"]) {
    await page.press(tab);
    assert.ok(!$("week-link").shown, tab);
  }
}

// The first picture takes seconds after a start of the server. Everything else is there before it, and works.
{
  const page = await start({}, { days: {} });
  const { $ } = page;
  assert.deepEqual(next(page), ["Tactic or not?", "10 cards", "Start", "0 of 6 done"]);
  assert.equal(drawn(page), 1);
  assert.equal(page.document.querySelector(".shelf-head"), null, "nothing is finished yet");

  const slow = await start({ "/api/puzzle/config": offline, "/api/puzzle/day": running });
  const arrive = slow.hold(picture("scan"));
  slow.changes["/api/puzzle/config"] = config;
  await slow.press("today-training-retry");
  assert.deepEqual(next(slow), ["Tactic or not?", "3 of 10 · First try 2/3", "Continue", "1 of 6 done"]);
  assert.deepEqual(tiles(slow), ["Line vision: 10 cards", "Tactics: 10 cards", "From your games: 32 cards", "Endgames: 1 card"]);
  assert.deepEqual(chips(slow), ["Safety"]);
  assert.equal(drawn(slow), 0, "its place holds an empty board until then");
  await slow.press("today-continue");
  assert.deepEqual([slow.history.state.kind, slow.history.state.source], ["drill", "scan"]);
  assert.equal(slow.asked("/api/puzzle/next?source=scan").length, 1);
  await arrive();
  assert.equal(slow.boards.length, 0, "it comes too late for a Today that was left");
  await slow.press("task-back");
  assert.equal(drawn(slow), 1);
  assert.equal($("today-next-board").getAttribute("aria-hidden"), "true");
}

// Looking at Today never serves a card, and the picture shows only the position: turned to the side that moves, without a hint.
{
  const page = await start();
  assert.deepEqual(page.boards.map(({ options }) => options), [
    { fen, orientation: "black", viewOnly: true, coordinates: false, lastMove: ["b8", "c6"] },
  ]);
  assert.deepEqual(page.boards[0].calls, []);
  assert.deepEqual(page.$("today-next-board").querySelectorAll("button, a, [tabindex]"), []);
  await page.look();
  assert.equal(page.boards.length, 1, "the same position is not drawn twice");
  assert.equal(page.asked(picture("scan")).length, 2);
  page.changes["/api/puzzle/preview"] = { ...preview, side_to_move: "white", last_move: null };
  await page.look();
  assert.deepEqual(page.boards.at(-1).options, { fen, orientation: "white", viewOnly: true, coordinates: false });
  assert.equal(drawn(page), 1);
}

// Without a picture the place holds an empty board, and nothing else changes.
for (const answer of [{}, offline, { error: "broken" }, null]) {
  const page = await start({ "/api/puzzle/preview": answer });
  assert.deepEqual(next(page), ["Tactic or not?", "10 cards", "Start", "0 of 6 done"]);
  assert.equal(drawn(page), 0);
  assert.equal(text(page.$("today-training-status")), "");
  assert.deepEqual(page.asked(picture("safety")), []);
  await page.press("today-continue");
  assert.equal(page.history.state.source, "scan");
}

// A picture of an older look at Today does not replace the one of the exercise that is next now.
{
  const page = await start({ "/api/puzzle/day": running });
  const late = page.hold(picture("scan"));
  await page.look();
  page.changes["/api/puzzle/day"] = { ...running, scan: { done: 10, total: 10, clean: 8, text: "" } };
  page.changes["/api/puzzle/preview"] = {};
  await page.look();
  assert.deepEqual(next(page), ["Line vision", "10 cards", "Start", "2 of 6 done"]);
  assert.equal(drawn(page), 0);
  await late();
  await page.pass(100);
  assert.equal(drawn(page), 0);
}

// The picture of the card before goes at once, and a new card with the same position is drawn again.
{
  const page = await start({ "/api/puzzle/day": running });
  const fourth = { ...running, scan: { done: 4, total: 10, clean: 3, text: "" }, lines: score(4, 10, 2) };
  page.changes["/api/puzzle/day"] = fourth;
  let arrive = page.hold(picture("scan"));
  await page.look();
  assert.deepEqual([next(page)[1], drawn(page)], ["4 of 10 · First try 3/4", 0]);
  await arrive();
  assert.equal(drawn(page), 1);
  page.changes["/api/puzzle/preview"] = url => url === picture("scan") ? { empty: true } : preview;
  arrive = page.hold(picture("lines"));
  await page.look();
  assert.deepEqual([next(page).slice(0, 2), drawn(page)], [["Line vision", "4 of 10 · First try 2/4"], 0]);
  await arrive();
  assert.equal(drawn(page), 1);
}

// Tactics has a drawing in place of the position, and it comes first when it is the one that was started.
{
  const page = await start({ "/api/puzzle/day": { ...morning, tactics: score(4, 10, 3), goals: { lines: 10, endgame: 1 } } });
  assert.deepEqual(next(page), ["Tactics", "4 of 10 · First try 3/4", "Continue", "0 of 6 done"]);
  assert.equal(page.document.querySelector("#today-next-board use").getAttribute("href"), "#cover-lichess");
  assert.deepEqual([page.boards.length, page.asked(picture("lichess")).length], [0, 0]);
  assert.deepEqual(tiles(page).map(line => line.split(":")[0]), ["Tactic or not?", "Safety", "Line vision", "From your games", "Endgames"]);
  await page.press("today-continue");
  assert.deepEqual([page.history.state.kind, page.history.state.source], ["solve", "lichess"]);
}

// An exercise without a card is passed over. When none has one, the day is done.
{
  const blank = new Set(["scan"]);
  const page = await start({ "/api/puzzle/preview": url => blank.has(url.split("=")[1]) ? { empty: true } : preview });
  assert.deepEqual(next(page), ["Safety", "10 cards", "Start", "0 of 6 done"]);
  assert.deepEqual(tiles(page)[0], "Tactic or not?: No cards");
  for (const source of ["safety", "lines", "your_games", "endgame"]) blank.add(source);
  page.changes["/api/puzzle/day"] = { ...morning, tactics: score(10, 10), goals: { lines: 10, endgame: 1 } };
  page.asked(picture("scan"));
  await page.look();
  assert.ok(page.$("today-complete").shown && !page.$("today-invitation").shown && !page.$("today-next-board").shown);
  for (const source of blank) assert.equal(page.asked(picture(source)).length >= 1, true, source);
  assert.deepEqual(tiles(page), ["Tactic or not?: No cards", "Safety: No cards", "Line vision: No cards", "Tactics: 10/10",
    "From your games: No cards due", "Endgames: No cards due"]);
  blank.clear();
  await page.look();
  assert.deepEqual(next(page).slice(0, 1), ["Tactic or not?"], "every look asks again");
}

// When everything is done, the green area says so and leads to Progress, and the shelf shows the first tries.
{
  const page = await start({ "/api/puzzle/day": all });
  assert.match(text(page.$("today-complete")), /^All done View progress$/);
  assert.equal(text(page.$("today-summary")), "6 of 6 done");
  assert.match(text(page.document.querySelector("#today-train .shelf-head")), /^Practise moreFirst try$/);
  assert.deepEqual(tiles(page), ["Tactic or not?: 7/10", "Safety: 6/12", "Line vision: 5/10", "Tactics: 8/10", "From your games: 19/32", "Endgames: 1/2"]);
  assert.equal(tile(page, "safety").getAttribute("aria-label"), "Safety, done, first try 6/12");
  await page.press("today-to-progress");
  assert.ok(page.$("week-view").shown);
  await page.back();
  await page.press(tile(page, "endgame"));
  assert.equal(page.history.state.source, "endgame");
}

// With one exercise left the others stand there by name only.
{
  const page = await start({ "/api/puzzle/day": { ...all, endgame: score(0, 2) } });
  assert.deepEqual(next(page), ["Endgames", "2 cards", "Start", "5 of 6 done"]);
  assert.deepEqual(chips(page), ["Tactic or not?", "Safety", "Line vision", "Tactics", "From your games"]);
  assert.equal(page.document.querySelector("#today-train .shelf"), null);
}

// Exercises without cards, a server that still counts Threats and Defense, and one card.
{
  const page = await start({ "/api/puzzle/day": {
    ...running, your_games: score(0, 0), goals: { lines: 1, endgame: 0, tactics: 10, defense: 10 }, defense: score(10, 10), threats: null,
  } });
  assert.deepEqual(next(page).slice(3), ["1 of 4 done"]);
  assert.deepEqual(tiles(page), ["Line vision: 1 card", "Tactics: 10 cards", "From your games: No cards due", "Endgames: No cards due"]);
  page.changes["/api/puzzle/day"] = { day: "2026-12-15", goals: { lines: 0 }, scan: { done: 0, total: 0 } };
  await page.look();
  assert.equal(text(page.$("today-summary")), "No goals due");
  assert.equal(text(page.$("today-training-status")), "No goals due");
  assert.ok(!page.$("today-invitation").shown && !page.$("today-complete").shown && !page.$("today-training-retry").shown);
}

// Without Stockfish two exercises are off, say why and are not counted.
{
  const page = await start({ "/api/puzzle/config": { ...config, has_engine: false }, "/api/puzzle/day": { ...running, your_games: score(32, 32) } });
  assert.deepEqual(next(page).slice(3), ["1 of 4 done"]);
  assert.deepEqual(tiles(page).slice(2), ["From your games: No Stockfish", "Endgames: No Stockfish"]);
  for (const source of ["your_games", "endgame"]) {
    assert.ok(tile(page, source).disabled);
    assert.equal(tile(page, source).getAttribute("aria-describedby"), "train-engine");
  }
  assert.ok(page.$("train-engine").shown);

  page.changes["/api/puzzle/day"] = { ...morning, your_games: score(5, 32) };
  await page.look();
  assert.equal(next(page)[0], "Tactic or not?", "one that was started and is off now is not the next one");
}

// After an answer the exercise of a tile can be the next one. The focus goes along.
{
  const page = await start();
  tile(page, "safety").focus();
  page.changes["/api/puzzle/day"] = { ...morning, safety: score(1, 10) };
  page.api.navigate("home");
  await page.pass(100);
  assert.equal(focused(page), page.$("today-continue"));
  assert.equal(page.$("today-continue").dataset.source, "safety");
  tile(page, "lines").focus();
  page.api.navigate("home");
  await page.pass(100);
  assert.equal(focused(page), tile(page, "lines"));
  page.$("today-continue").focus();
  page.changes["/api/puzzle/day"] = all;
  page.api.navigate("home");
  await page.pass(100);
  assert.equal(focused(page), page.$("root-title"), "the button is gone");
  tile(page, "lines").focus();
  page.api.navigate("home");
  await page.pass(100);
  assert.equal(focused(page), tile(page, "lines"));
}

// While newer numbers are on their way the old ones stay, and an older answer never replaces a newer one.
{
  const page = await start({ "/api/puzzle/day": running });
  const older = page.hold(daily);
  await page.look();
  assert.deepEqual(next(page).slice(1), ["3 of 10 · First try 2/3", "Continue", "1 of 6 done"]);
  assert.deepEqual(date(page), tuesday);
  page.changes["/api/puzzle/day"] = { ...running, day: "2026-12-16", daily_streak: 5, scan: { done: 5, total: 10, clean: 4, text: "" } };
  await page.look();
  assert.deepEqual(next(page).slice(1, 2), ["5 of 10 · First try 4/5"]);
  await older();
  await page.pass(100);
  assert.deepEqual(next(page).slice(1, 2), ["5 of 10 · First try 4/5"]);
  assert.deepEqual(date(page), wednesday);
  assert.equal(text(page.$("today-streak")), "5-day streak");

  const lost = page.hold(daily);
  page.changes["/api/puzzle/day"] = { ...running, day: "2026-12-17" };
  await page.press("tab-games");
  await page.press("tab-today");
  await page.press("today-continue");
  await lost();
  await page.pass(100);
  assert.deepEqual(date(page), wednesday, "an answer for a Today that was left changes nothing");
}

// Numbers that cannot be read say so, in the words for the computer or for the phone, and are asked for again.
for (const [address, words] of [
  ["http://localhost/", "Couldn't load today's exercises."], ["http://192.0.2.7:8765/", "Can't reach the board on your Mac. Is it awake?"],
]) {
  for (const answer of [offline, { ...morning, day: undefined }, { ...morning, day: "2026-02-29" }, { ...morning, day: "2026-4-20" },
    { ...morning, day: "0000-01-01" }, { ...morning, day: ["2026-12-15"] }]) {
    const page = await start({ "/api/puzzle/day": answer }, { address });
    const { $ } = page;
    assert.equal(text($("today-training-status")), words);
    assert.ok($("today-training-retry").shown && !$("today-invitation").shown && !$("today-next-board").shown);
    assert.deepEqual(date(page), ["", ""]);
    assert.ok($("week-link").disabled && !$("today-done-count").shown);
    assert.deepEqual(tiles(page), ["Tactic or not?: ", "Safety: ", "Line vision: ", "Tactics: ", "From your games: ", "Endgames: "]);
    assert.equal(page.document.querySelector(".shelf-head"), null);
    assert.equal(text($("today-streak")), "4-day streak", "the streak of the first answer stays");
    page.changes["/api/puzzle/day"] = morning;
    await page.press("today-training-retry");
    assert.deepEqual(next(page), ["Tactic or not?", "10 cards", "Start", "0 of 6 done"]);
    assert.equal(text($("today-training-status")), "");
    assert.deepEqual(date(page), tuesday);
    assert.ok(!$("week-link").disabled);
    page.changes["/api/puzzle/day"] = answer;
    await page.look();
    assert.ok($("week-link").disabled && !$("today-done-count").shown, "the count from before does not stay");
  }
}

// The date is the one of the server, west of Greenwich too.
{
  const zone = process.env.TZ;
  process.env.TZ = "America/Los_Angeles";
  assert.deepEqual(date(await start()), tuesday);
  assert.deepEqual(date(await start({ "/api/puzzle/day": { ...morning, day: "2024-02-29" } })), ["Thursday, February 29", "2024-02-29"]);
  if (zone === undefined) delete process.env.TZ;
  else process.env.TZ = zone;
}

// Training that is off or cannot be read leaves nothing of itself on Today, and asks for no numbers.
for (const [answer, words, retry] of [
  [{ enabled: false }, "Training is disabled.", false], [offline, "Couldn't load today's exercises.", true], [{ error: "broken" }, "Couldn't load today's exercises.", true],
]) {
  const page = await start({ "/api/puzzle/config": answer });
  const { $ } = page;
  assert.equal(text($("today-training-status")), words);
  assert.equal($("today-training-retry").shown, retry);
  for (const id of ["today-train", "pz-mode-storm", "today-invitation", "today-complete", "train-engine", "today-streak", "today-done-count"]) {
    assert.equal($(id).shown, false, id);
  }
  await page.hide(true);
  await page.hide(false);
  await page.pass(3600000);
  assert.deepEqual([page.asked(daily).length, page.asked(picture("scan")).length], [0, 0]);
  assert.equal(text($("today-opponent")), "Ann", "the last game is there");
}

// A read that works while the way back to training is asked for does not hide that training is gone.
{
  const page = await start({ "/api/puzzle/day": offline });
  const { $ } = page;
  const finish = page.hold("/api/puzzle/config");
  page.changes["/api/puzzle/config"] = offline;
  await page.press("today-training-retry");
  page.changes["/api/puzzle/day"] = morning;
  await page.hide(true);
  await page.hide(false);
  assert.deepEqual(date(page), tuesday);
  await finish();
  assert.deepEqual(date(page), ["", ""]);
  assert.ok($("today-training-retry").shown && !$("today-train").shown);
  assert.ok($("week-link").disabled && !$("today-done-count").shown);
}

// The training day starts at 03:00 in Seoul. Five seconds later an open Today reads the new numbers, a hidden one when it is looked at.
{
  const at = "2026-12-16T02:59:50+09:00";
  const page = await start({ "/api/puzzle/day": running }, { at });
  assert.equal(page.asked(daily).length, 1);
  page.changes["/api/puzzle/day"] = { ...morning, day: "2026-12-16", daily_streak: 0 };
  await page.pass(13000);
  assert.deepEqual([page.asked(daily).length, date(page)], [0, tuesday]);
  await page.pass(1500);
  assert.deepEqual([page.asked(daily).length, date(page)], [1, wednesday]);
  assert.deepEqual(next(page), ["Tactic or not?", "10 cards", "Start", "0 of 6 done"]);
  assert.equal(page.$("today-streak").shown, false, "a streak of no day is not shown");

  await page.hide(true);
  await page.pass(3600000);
  assert.equal(page.asked(daily).length, 0);
  await page.hide(false);
  assert.equal(page.asked(daily).length, 1);
  await page.hide(true);
  await page.pass(60000);
  await page.hide(false);
  assert.equal(page.asked(daily).length, 0, "it is still the same hour");
  await page.press("mode-openings");
  await page.pass(3600000);
  assert.equal(page.asked(daily).length, 0, "nobody looks at Today");
}
{
  const page = await start({ "/api/puzzle/day": running }, { at: "2026-12-16T02:59:50+09:00" });
  const slow = page.hold(daily);
  await page.look();
  page.asked(daily);
  await page.hide(true);
  await page.pass(20000);
  await slow();
  page.changes["/api/puzzle/day"] = { ...morning, day: "2026-12-16" };
  await page.hide(false);
  assert.equal(page.asked(daily).length, 1, "an answer is as old as its question");
  assert.deepEqual(date(page), wednesday);
}

// Storm is one line: how long it takes and the best score.
for (const [changes, time, best] of [[{}, "3 min", "Best 19 solved"], [{ storm_high: 0, storm_duration: 90 }, "1:30", ""],
  [{ storm_high: undefined, storm_duration: undefined }, "", ""]]) {
  const page = await start({ "/api/puzzle/config": { ...config, ...changes } });
  assert.deepEqual([text(page.$("storm-time")), text(page.$("train-bests"))], [time, best]);
  await page.press("pz-mode-storm");
  assert.equal(page.history.state.kind, "storm");
}

// The last game, whatever its time control: who, how and what it did to the rating.
for (const [rating, words] of [
  [{ before: 1232, after: 1223 }, "1232 → 1223 (−9)"], [{ before: 900, after: 912 }, "900 → 912 (+12)"], [{ before: 900, after: 900 }, "900 → 900 (0)"],
  [{ before: null, after: 1223 }, "1223"], [undefined, ""], [null, ""], [{ before: 1232, after: null }, ""],
]) {
  const page = await start({ "/api/history": { games: [{ ...last, rating }, other] } });
  const { $ } = page;
  assert.deepEqual(["today-opponent", "today-game-meta", "today-game-rating"].map(id => text($(id))), ["Ann", "Black · 10+0 · Loss", words]);
  assert.ok($("today-review").shown && !$("today-return").shown && !$("today-import").shown && !$("today-retry").shown);
  assert.equal(text($("recent-status")), "");
}
{
  const { $ } = await start({ "/api/history": { games: [{ ...other, reviewed_side: "white", black: "", player_result: null }] } });
  assert.deepEqual([text($("today-opponent")), text($("today-game-meta"))], ["Opponent", "White · Blitz"], "what is not known is left out");
}

// Its review goes on when it is open here. The review of another game stays one press away.
{
  const page = await start(review(last, "black"));
  const { $ } = page;
  assert.deepEqual([text($("today-review")), $("today-return").shown], ["Return to review", false]);
  await page.press("today-review");
  assert.equal(page.history.state.kind, "review");
  assert.equal(page.asked("/api/analyze").length, 0, "the game is not analysed again");
  await page.press("task-back");
  assert.equal(text($("today-review")), "Return to review");
  Object.assign(page.changes, review(other, "black"));
  await page.press("today-review");
  assert.equal(page.history.state.kind, "games");
  assert.equal(text($("route-message")), "This review is no longer active. Reopen the game below.");
  await page.press("tab-today");
  assert.deepEqual([text($("today-review")), $("today-return").shown], ["Review game", true]);
}
{
  const page = await start({ "/api/session": { pgn: other.pgn, player: "white" } });
  const { $ } = page;
  assert.deepEqual([text($("today-review")), text($("today-return")), $("today-return").shown], ["Review game", "Return to review", true]);
  await page.press("today-review");
  assert.deepEqual(page.asked("/api/analyze"), [{ pgn: last.pgn, player: "black" }]);
  await page.press("task-back");
  assert.equal(focused(page), $("today-review"));
  assert.equal($("today-return").shown, false, "the other review has made room for this one");
}
{
  const page = await start({ "/api/analyze": { status: "ready" } });
  Object.assign(page.changes, review(last, "black"));
  const arrive = page.hold("/api/history");
  await page.press("today-review");
  await page.press("task-back");
  assert.equal(text(page.$("today-review")), "Return to review", "it does not wait for the list of games");
  await arrive();
}
{
  const page = await start({ "/api/session": offline });
  assert.deepEqual([text(page.$("today-review")), page.$("today-review-retry").shown], ["Review game", true]);
  page.changes["/api/session"] = { pgn: last.pgn, player: "black" };
  await page.press("today-review-retry");
  assert.deepEqual([text(page.$("today-review")), page.$("today-review-retry").shown], ["Return to review", false]);
}

// Until the games are read there is no way back to a review, so that nothing changes its place.
{
  const page = await start(review(last, "black"), { late: "/api/history" });
  assert.ok(!page.$("today-return").shown && !page.$("today-review").shown);
  await page.arrive();
  assert.deepEqual([text(page.$("today-review")), page.$("today-return").shown], ["Return to review", false]);
}

// A game without moves has no review. Without a game there is one to import, and an unread list is asked for again.
for (const missing of [{ has_pgn: false }, { pgn: "" }]) {
  const page = await start({ ...review(last, "black"), "/api/history": { games: [{ ...last, ...missing }] } });
  assert.deepEqual([text(page.$("today-opponent")), page.$("today-review").shown, page.$("today-return").shown], ["Ann", false, true]);
}
for (const answer of [offline, new Failure({ games: [last] })]) {
  const page = await start({ "/api/history": answer });
  const { $ } = page;
  assert.deepEqual([text($("recent-status")), $("today-game").shown, $("today-review").shown, $("today-import").shown], ["Could not load games.", false, false, false]);
  page.changes["/api/history"] = { games: [] };
  await page.press("today-retry");
  assert.deepEqual([text($("recent-status")), $("today-import").shown, $("today-retry").shown], ["No games to review yet.", true, false]);
}

// A laptop shows what cost the most, the phone does not ask for it.
{
  const cause = (key, share, few = false) => ({ key, share, moves: 9, games: 5, few, examples: [] });
  const url = "/api/insights/importance?days=30&time_class=all";
  const causes = [cause("missed_tactic", 34), cause("made_up", 20), cause("small_slips", 12, true), cause("hung_piece", 9), cause("other", 1)];
  const page = await start({ "/api/insights/importance": { games: 12, causes } });
  const rows = () => page.document.querySelectorAll("#today-causes > span").map(text);
  const period = () => text(page.$("today-insights").querySelector(".period"));
  assert.deepEqual(rows(), ["Missed tactics34%", "Small slipsFew games so far12%", "Hanging pieces9%"]);
  assert.deepEqual(page.document.querySelectorAll("#today-causes .bar > span").map(bar => bar.getAttribute("style")), ["width: 34%", "width: 12%", "width: 9%"]);
  assert.equal(page.asked(url).length, 1);
  assert.equal(period(), "Last 30 days");
  for (const [answer, words] of [[{ games: 12 }, "Could not load."], [offline, "Could not load."], [{ games: 0, causes: [] }, "No analyzed games in this period yet."]]) {
    page.changes["/api/insights/importance"] = answer;
    await page.look();
    assert.equal(text(page.$("today-causes")), words);
    assert.deepEqual(next(page).slice(0, 1), ["Tactic or not?"]);
  }
  const late = page.hold(url);
  page.changes["/api/insights/importance"] = { games: 12, causes };
  await page.look();
  page.changes["/api/insights/importance"] = { games: 12, causes: causes.slice(3) };
  await page.look();
  await late();
  assert.deepEqual(rows(), ["Hanging pieces9%", "Other1%"]);
  await page.press("today-insights");
  assert.ok(page.$("insights").shown);
  for (const [id, value] of [["insights-period", "7"], ["insights-class", "rapid"]]) {
    page.$(id).value = value;
    page.$(id).fire("change");
  }
  await page.pass(100);
  await page.back();
  assert.equal(page.asked("/api/insights/importance?days=30&time_class=rapid").length, 1, "the games that were chosen in Insights");
  assert.equal(period(), "Last 30 days · Rapid");

  const again = await start({ "/api/insights/importance": { games: 12, causes } }, { entry: plain(page.history.state) });
  assert.ok(again.$("today-view").shown);
  assert.deepEqual([daily, url].map(address => again.asked(address).length), [1, 1], "a reload asks once");

  const alone = await start({ "/api/history": offline, "/api/insights/importance": offline });
  assert.equal(text(alone.$("today-causes")), "Could not load.");
  const phone = await start({}, { phone: true });
  assert.equal(phone.asked(url).length, 0);
}

// --- Progress ---
const dates = ["2026-12-09", "2026-12-10", "2026-12-11", "2026-12-12", "2026-12-13", "2026-12-14", "2026-12-15"];
const dated = iso => daily + "?day=" + iso;
const button = ({ document }, iso) => document.querySelector(`#week-days [data-day="${iso}"]`);
const stack = (page, iso) => [text(button(page, iso).querySelector("strong")),
  button(page, iso).querySelectorAll(".stack i").filter(cell => !cell.hidden).map(cell => cell.classList.contains("filled") ? "x" : "-").join("")];
const column = ({ $ }, i) => $("week-table").tBodies[0].rows.map(row => text(row.cells[i + 1]));
const spoken = ({ $ }, i) => $("week-table").tBodies[0].rows.map(row => row.cells[i + 1].getAttribute("aria-label"));
const met = ({ document }) => document.querySelectorAll("#week-day-cards .met").map(row => text(row.children[0]));
const list = ({ document }, id) => document.querySelectorAll(`#${id} li`).map(row => [text(row.querySelector("span")), text(row.querySelector("b"))].join(" "));
const dayRows = ({ $ }) => $("week-day-cards").querySelectorAll("li > button");
const labels = page => dayRows(page).map(row => row.getAttribute("aria-label"));
const bars = ({ document }, id) => document.querySelectorAll(`#${id} .bar > span`).map(bar => bar.style.width);
const pressed = ({ document }) => document.querySelectorAll("#week-days [aria-pressed=true]").map(el => el.dataset.day);
const report = ({ $ }) => [text($($("week-day").getAttribute("aria-labelledby"))), text($("week-day-done"))];
async function progress(changes, options) {
  const page = await start(changes, options);
  await page.press("week-link");
  return page;
}

// A started exercise, a finished one and one without cards all open from today's list.
const today = { ...running, tactics: score(4, 10, 3), goals: { lines: 10, endgame: 0 } };
{
  const page = await progress({ [daily]: today }, { phone: true, days: { [today.day]: today, [dates[5]]: { ...all, day: dates[5] } } });
  const { $ } = page;
  assert.equal(dayRows(page).length, 6);
  assert.equal($("week-day-cards").querySelectorAll("li").length, 6);
  for (const [i, row] of dayRows(page).entries()) {
    const { source, title } = page.api.exercises[i];
    assert.equal(row.parentElement.childElementCount, 1);
    assert.deepEqual([row.type, row.dataset.source, row.dataset.key, row.disabled], ["button", source, "week-" + source, false]);
    assert.equal(text(row.firstElementChild), title);
    assert.equal(row.lastElementChild.outerHTML, $("pz-mode-storm").querySelector(".ahead").outerHTML);
  }
  assert.deepEqual(labels(page), ["Tactic or not?, 3 of 10 done", "Safety, 10 of 10 done", "Line vision, 0 of 10 done",
    "Tactics, 4 of 10 done", "From your games, 0 of 32 done", "Endgames, no cards due"]);
  assert.equal(list(page, "week-day-cards").at(-1), "Endgames —");
  assert.equal($("week-first-rows").querySelectorAll("button").length, 0);

  await page.press(button(page, dates[5]));
  assert.deepEqual(labels(page), ["Tactic or not?, 10 of 10 done", "Safety, 12 of 10 done", "Line vision, 10 of 10 done",
    "Tactics, 10 of 10 done", "From your games, 32 of 32 done", "Endgames, 2 of 2 done"]);
  assert.ok(dayRows(page).every(row => row.disabled));
  const entry = page.history.state;
  dayRows(page)[3].firstElementChild.click();
  await page.pass(100);
  assert.ok($("week-view").shown);
  assert.equal(page.history.state, entry);
  await page.press(button(page, today.day));
  assert.ok(dayRows(page).every(row => !row.disabled));
  assert.equal(labels(page)[3], "Tactics, 4 of 10 done");
}

// With no exercise left, all six have tiles, including Endgames with no cards due.
{
  const done = { ...all, endgame: score(0, 0) };
  const home = await start({ [daily]: done }, { phone: true });
  const week = await progress({ [daily]: done }, { phone: true, days: { [done.day]: done } });
  for (const [i, { kind, source }] of home.api.exercises.entries()) {
    const url = "/api/puzzle/next?" + (source === "lichess" ? "" : "source=" + source);
    for (const page of [home, week]) {
      await page.press(page === home ? tile(home, source) : dayRows(week)[i]);
      assert.deepEqual([page.history.state.kind, page.history.state.source], [kind, source]);
      assert.equal(page.asked(url).length, 1, url);
      await page.back();
    }
  }
}

// Only the two exercises that need Stockfish are off.
{
  const page = await progress({ "/api/puzzle/config": { ...config, has_engine: false } }, { phone: true });
  assert.deepEqual(dayRows(page).map(row => row.disabled), [false, false, false, false, true, true]);
}

// The numbers can be late or lost. The exercise is there either way.
for (const late of [true, false]) {
  const page = await progress({}, { phone: true, days: { [today.day]: offline }, late: late && dated(today.day) });
  assert.equal(report(page)[1], late ? "Loading…" : "Could not load this day.");
  assert.deepEqual(labels(page), ["Tactic or not?", "Safety", "Line vision", "Tactics", "From your games", "Endgames"]);
  assert.ok(dayRows(page).every(row => !row.disabled && !text(row.querySelector("b"))));
  await page.press(dayRows(page)[3]);
  assert.deepEqual([page.history.state.kind, page.history.state.source], ["solve", "lichess"]);
  if (late) await page.arrive();
}

// Back reads the day again and finds the same exercise in the new list.
{
  const page = await progress({ [daily]: today }, { phone: true, days: { [today.day]: today } });
  const { $, window } = page;
  assert.equal(page.asked(dated(today.day)).length, 1);
  window.scrollTo(0, 180);
  await page.press(dayRows(page)[3]);
  assert.equal(page.history.state.source, "lichess");
  page.days[today.day] = page.changes[daily] = { ...today, tactics: score(5, 10, 4) };
  await page.back();
  assert.ok($("week-view").shown);
  assert.equal(page.asked(dated(today.day)).length, 1);
  const row = dayRows(page)[3];
  assert.deepEqual([text(row.querySelector("b")), row.getAttribute("aria-label")], ["5/10", "Tactics, 5 of 10 done"]);
  assert.equal(window.scrollY, 180);
  assert.ok(focused(page) === row);
  await page.back();
  assert.ok($("today-view").shown && focused(page) === $("week-link"));
  await page.press("week-link");
  assert.ok($("week-view").shown && focused(page) === $("root-title"));
  assert.equal(window.scrollY, 0);
}

// The seven days end with the training day, newest first on the wire. Today is pressed.
{
  const page = await progress({}, { days: {
    "2026-12-15": running, "2026-12-14": { ...all, day: "2026-12-14" },
    "2026-12-13": { ...morning, day: "2026-12-13", goals: { lines: 0, tactics: 9 }, tactics: score(4, 9, 1) },
  } });
  const { $, document } = page;
  assert.equal(page.history.state.source, "progress");
  assert.equal(text($("week-streak")), "4-day streakBest 9 days");
  assert.deepEqual(document.querySelectorAll("#week-days button").map(el => el.dataset.day), dates);
  assert.deepEqual(dates.map(iso => page.asked(dated(iso)).length), [1, 1, 1, 1, 1, 1, 1]);
  assert.deepEqual([stack(page, dates[6]), stack(page, dates[5]), stack(page, dates[4])], [["1", "x-----"], ["6", "xxxxxx"], ["0", "----"]]);
  assert.equal(button(page, dates[6]).getAttribute("aria-label"), "Tuesday, December 15, 1 of 6 done");
  assert.deepEqual([pressed(page), report(page)], [[dates[6]], ["Today, Dec 15", "1 of 6 done"]]);
  assert.deepEqual(list(page, "week-day-cards"), ["Tactic or not? 3/10", "Safety 10/10", "Line vision 0/10", "Tactics 0/10", "From your games 0/32", "Endgames 0/1"]);
  assert.deepEqual(bars(page, "week-day-cards").slice(0, 3), ["30%", "100%", "0%"]);
  assert.deepEqual(met(page), ["Safety"]);
  assert.deepEqual(column(page, 6), ["3/10", "10/10", "0/10", "0/10", "0/32", "0/1"]);
  assert.deepEqual(column(page, 5), ["10/10", "12/10", "10/10", "10/10", "32/32", "2/2"]);
  assert.deepEqual(column(page, 4), ["0/10", "0/10", "—", "4/9", "0/32", "—"], "a goal of nothing is a line");
  assert.deepEqual(spoken(page, 6), ["3/10", "10/10 done", "0/10", "0/10", "0/32", "0/1"]);
  assert.deepEqual(spoken(page, 4), ["0/10", "0/10", "No cards due", "4/9", "0/32", "No cards due"]);
  assert.deepEqual($("week-table").tBodies[0].rows.map(row => row.cells[5].className), ["empty", "empty", "", "started", "empty", ""]);
  assert.deepEqual($("week-table").tHead.rows[0].cells.map(cell => cell.className ?? ""), ["", "", "", "", "", "", "", "pressed"]);
  assert.deepEqual($("week-table").tBodies[0].rows.map(row => row.cells[7].className), ["started pressed", "met pressed", "empty pressed", "empty pressed", "empty pressed", "empty pressed"]);

  // Right on the first try is the sum of the days, as numbers and not as a percentage.
  assert.deepEqual(list(page, "week-first-rows"), ["Tactic or not? 9/13", "Safety 12/22", "Line vision 5/10", "Tactics 9/14", "From your games 19/32", "Endgames 1/2"]);
  assert.equal(bars(page, "week-first-rows").at(-1), "50%");
  assert.equal(text($("week-range")), "Dec 9–15");
  assert.equal(text($("week-heading")), "Cards done · Dec 9–15");
  assert.deepEqual([text($("week-rating")), $("week-rating").shown], ["Puzzle rating 1500", true]);
  assert.match(text($("train-stats-body")), /Puzzle rating: 1500.*Best solve streak: 6.*Best score: 19.*Best combo: 7.*hanging piece · 40%.*Tactic or not\? ?Four cards\./);
  assert.equal($("train-stats").open, false);

  await page.press(button(page, dates[5]));
  assert.deepEqual([list(page, "week-day-cards")[1], bars(page, "week-day-cards")[1]], ["Safety 12/10", "100%"], "more than asked for");

  // The pressed day stays pressed over the way back, and over a reload.
  await page.press(button(page, dates[4]));
  assert.deepEqual([pressed(page), report(page)], [[dates[4]], ["Sunday, Dec 13", "0 of 4 done"]]);
  assert.deepEqual(list(page, "week-day-cards").slice(2, 4), ["Line vision —", "Tactics 4/9"]);
  assert.equal(bars(page, "week-day-cards")[2], "0%");
  assert.deepEqual(met(page), []);
  assert.deepEqual($("week-table").tHead.rows[0].cells.map(cell => cell.classList.contains("pressed")).indexOf(true), 5);
  assert.deepEqual($("week-table").tBodies[0].rows[3].cells.map(cell => cell.className).slice(5), ["started pressed", "met", "empty"]);
  assert.equal(focused(page), button(page, dates[4]));
  assert.equal(page.asked(dated(dates[4])).length, 0, "its numbers are there");
  await page.press("tab-games");
  await page.back();
  assert.deepEqual(pressed(page), [dates[4]]);
  const again = await start({}, { entry: plain(page.history.state), days: page.days });
  assert.ok(again.$("week-view").shown);
  assert.deepEqual([pressed(again), report(again)], [[dates[4]], ["Sunday, Dec 13", "0 of 4 done"]]);
  assert.equal(again.asked(daily).length, 1);
  await again.press("root-back");
  assert.deepEqual(next(again), ["Tactic or not?", "10 cards", "Start", "0 of 6 done"]);
  await again.press("week-link");
  assert.deepEqual(pressed(again), [dates[6]], "a new visit starts with today");
}

// A reload of Progress without its numbers leads to Today, which says why.
for (const [changes, words] of [[{ "/api/puzzle/day": offline }, "Couldn't load today's exercises."], [{ "/api/puzzle/config": { enabled: false } }, "Training is disabled."]]) {
  const page = await start(changes, { entry: { version: 1, id: "week", parent: null, root: "home", kind: "home", source: "progress" } });
  assert.ok(page.$("today-view").shown);
  assert.equal(text(page.$("today-training-status")), words);
  assert.equal(page.history.state.source, undefined);
}

// The numbers at the bottom that could not be read are asked for again.
{
  const page = await progress({ "/api/puzzle/state": offline });
  const { $ } = page;
  $("train-stats").open = true;
  assert.equal(text($("train-stats-body")), "Could not load stats.");
  page.changes["/api/puzzle/state"] = { rating: 1500 };
  await page.press("train-stats-retry");
  assert.deepEqual([text($("week-rating")), $("train-stats-retry").shown], ["Puzzle rating 1500", false]);
}

// A best streak has a unit. What there is no number for is not named.
for (const [best_daily_streak, words] of [[1, "4-day streakBest 1 day"], [0, "4-day streak"]]) {
  const page = await progress({
    "/api/puzzle/config": { ...config, best_daily_streak, storm_high: undefined, storm_best_combo: undefined },
    "/api/puzzle/day": { ...morning, best_daily_streak }, "/api/puzzle/state": {},
  });
  assert.equal(text(page.$("week-streak")), words);
  assert.equal(page.$("week-rating").shown, false);
  assert.doesNotMatch(text(page.$("train-stats-body")), /Storm|Best score|Best combo|undefined/);
}

// A reload of Progress does not wait for the numbers. They bring the week, and without them Today says why.
for (const [answer, view] of [[morning, "week-view"], [offline, "today-view"]]) {
  const entry = { version: 1, id: "week", parent: null, root: "home", kind: "home", source: "progress" };
  const page = await start({ "/api/puzzle/day": answer }, { entry, late: daily });
  assert.ok(page.$("week-view").shown);
  assert.equal(page.document.querySelectorAll("#week-days button").length, 0);
  await page.arrive();
  await page.pass(100);
  assert.ok(page.$(view).shown);
  assert.equal(page.document.querySelectorAll("#week-days button").length, answer === morning ? 7 : 0);
}

// The days are read one after another. One that fails says so in its own place only, and is asked for again alone.
{
  const page = await start({}, { days: { "2026-12-12": offline } });
  const second = page.hold(dated(dates[5]));
  await page.press("week-link");
  assert.deepEqual(dates.map(iso => page.asked(dated(iso)).length), [0, 0, 0, 0, 0, 1, 1]);
  assert.deepEqual([stack(page, dates[5]), stack(page, dates[6])], [["", "------"], ["0", "------"]]);
  assert.match(button(page, dates[5]).getAttribute("aria-label"), /loading$/);
  assert.equal(text(page.$("week-range")), "Dec 9–15");
  assert.ok(column(page, 5).every(cell => cell === "") && spoken(page, 5).every(label => label === "Loading…"));
  await second();
  await page.pass(100);
  assert.deepEqual(dates.map(iso => page.asked(dated(iso)).length), [1, 1, 1, 1, 1, 0, 0]);
  assert.deepEqual([stack(page, dates[3])[0], column(page, 3)], ["Retry", ["Retry", "", "", "", "", ""]]);
  assert.ok(spoken(page, 3).every(label => label === "Failed"));
  assert.match(button(page, dates[3]).getAttribute("aria-label"), /could not be loaded, retry$/);
  for (const i of [0, 1, 2, 4, 5, 6]) assert.equal(stack(page, dates[i])[0], "0", "the others are there");
  assert.equal(text(page.$("week-range")), "Dec 9–15 · 6 of 7 days");

  for (const answer of [
    { ...morning, day: "2026-12-11" }, { ...morning, scan: undefined }, { ...morning, goals: [] }, { ...morning, goals: { lines: -1 } },
    { ...morning, safety: { ...morning.safety, goal: "10" } }, { ...morning, tactics: score(1.5, 10) },
  ]) {
    page.days["2026-12-12"] = { day: "2026-12-12", ...answer, ...(answer.day === "2026-12-15" && { day: "2026-12-12" }) };
    await page.press(button(page, dates[3]));
    assert.equal(stack(page, dates[3])[0], "Retry", JSON.stringify(answer));
    assert.deepEqual(report(page), ["Saturday, Dec 12", "Could not load this day."]);
    assert.ok(page.document.querySelectorAll("#week-day-cards b").every(number => text(number) === ""));
  }
  assert.deepEqual(dates.map(iso => page.asked(dated(iso)).length), [0, 0, 0, 6, 0, 0, 0]);
  page.days["2026-12-12"] = { ...running, day: "2026-12-12" };
  const older = page.hold(dated(dates[3]));
  await page.press(page.$("week-table").tBodies[0].rows[0].cells[4].querySelector("button"));
  assert.deepEqual([stack(page, dates[3])[0], report(page)[1], column(page, 3)[0]], ["", "Loading…", ""]);
  await page.press(button(page, dates[3]));
  assert.equal(page.asked(dated(dates[3])).length, 1, "a day on its way is not asked for twice");
  await older();
  await page.pass(100);
  assert.deepEqual([stack(page, dates[3]), text(page.$("week-range"))], [["1", "x-----"], "Dec 9–15"]);
}

// Leaving closes the window with the full week and stops the reading, and an answer for the week that was left does not enter
// the next one.
{
  const page = await start();
  let closed = 0;
  page.$("week-full").hidePopover = () => { closed++; };
  const held = page.hold(dated(dates[5]));
  await page.press("week-link");
  await page.press("root-back");
  await held();
  await page.pass(100);
  assert.equal(page.asked(dated(dates[4])).length, 0);
  assert.equal(focused(page), page.$("week-link"));
  assert.equal(closed, 1);
  page.days["2026-12-15"] = running;
  const older = page.hold(dated(dates[6]));
  await page.press("week-link");
  await page.press("root-back");
  page.days["2026-12-15"] = { ...all, day: "2026-12-15" };
  await page.press("week-link");
  await older();
  await page.pass(100);
  assert.deepEqual(stack(page, dates[6]), ["6", "xxxxxx"]);
}

// A new training day replaces the week, the same day leaves it alone, and a week that lost its day cannot be opened.
{
  const page = await progress({}, { at: "2026-12-16T02:59:30+09:00" });
  for (const iso of dates) page.asked(dated(iso));
  page.changes["/api/puzzle/day"] = { ...morning, day: "2026-12-16" };
  page.document.activeElement.blur();
  await page.pass(40000);
  assert.deepEqual(page.document.querySelectorAll("#week-days button").map(el => el.dataset.day), [...dates.slice(1), "2026-12-16"]);
  assert.deepEqual(report(page)[0], "Today, Dec 16");
  assert.ok(list(page, "week-first-rows").every(row => row.endsWith(" —")), "no answer, no share");
  assert.equal(page.asked(dated(dates[6])).length, 1);
  await page.pass(3600000);
  assert.equal(page.asked(dated(dates[6])).length, 0);
  page.changes["/api/puzzle/day"] = offline;
  await page.pass(3600000);
  assert.ok(page.$("week-view").shown);
  await page.press("root-back");
  assert.equal(focused(page), page.$("week-link"), "the way back leads to the button, although it is off");
  page.$("week-link").click();
  await page.pass(100);
  assert.ok(page.$("today-view").shown);
  await page.forward();
  assert.ok(page.$("today-view").shown);
  page.changes["/api/puzzle/day"] = { ...morning, day: "2026-12-16" };
  await page.press("today-training-retry");
  await page.press("week-link");
  assert.ok(page.$("week-view").shown);
}

// The dates of the week are the ones of the server in every time zone, also over the New Year and a change of the clocks.
{
  const zone = process.env.TZ;
  for (const name of ["UTC", "Asia/Seoul", "America/St_Johns", "Asia/Kathmandu", "Pacific/Chatham", "America/Los_Angeles"]) {
    process.env.TZ = name;
    for (const [iso, first, names, range] of [
      ["2027-01-03", "2026-12-28", "Mon28 Tue29 Wed30 Thu31 Fri1 Sat2 Sun3", "Dec 28–Jan 3"],
      ["2026-03-11", "2026-03-05", "Thu5 Fri6 Sat7 Sun8 Mon9 Tue10 Wed11", "Mar 5–11"],
      ["2026-04-08", "2026-04-02", "Thu2 Fri3 Sat4 Sun5 Mon6 Tue7 Wed8", "Apr 2–8"],
    ]) {
      const page = await progress({ "/api/puzzle/day": { ...morning, day: iso } });
      const buttons = page.document.querySelectorAll("#week-days button");
      assert.deepEqual([buttons[0].dataset.day, buttons[6].dataset.day], [first, iso]);
      assert.equal(buttons.map(el => text(el.querySelector(".weekday")) + text(el.querySelector(".number"))).join(" "), names, name);
      assert.equal(page.document.querySelectorAll("#week-table thead time").map(text).join(" "), names);
      assert.equal(text(page.$("week-range")), range);
    }
  }
  if (zone === undefined) delete process.env.TZ;
  else process.env.TZ = zone;
}

// --- the notices ---
const notice = ({ document }, id) => {
  const box = document.querySelector("#" + id);
  if (!box.shown) return null;
  return [text(box.querySelector("summary")), box.querySelector("details").open, box.classList.contains("err"), ...box.querySelectorAll(".sb-btn").filter(el => el.shown).map(text)];
};
const update = { update_available: true, latest: "9.9.9", can_self_update: true, severity: "minor" };

// On the phone each is one line. Its sentence opens the rest. On a laptop the rest is open.
for (const [address, answer, id, lead, more, ...action] of [
  ["/api/connectivity", { online: false }, "offline-banner", "You're offline.", /Lichess game fetch.*endgame tablebase.*AI chat & coach summary.*Paste or upload a PGN/],
  ["/api/connectivity", { online: false, local_llm: true }, "offline-banner", "You're offline.", /tablebase need internet and won't be available\. Paste or upload/],
  ["/api/doctor", { checks: { stockfish: { ok: false, hint: "Run <brew>." } } }, "setup-banner", "Stockfish engine not found.", /^Run <brew>\.$/],
  ["/api/doctor", { checks: { stockfish: { ok: true, arch: { suboptimal: true } } } }, "setup-banner", "Stockfish is the Intel build.", /Rosetta.*noticeably faster/, "Download"],
  ["/api/doctor", { checks: { claude: { ok: false } } }, "setup-banner", "AI chat & AI coach summary are off", /claude CLI isn't installed.*Everything else works.*claude auth login/],
  ["/api/update-check", update, "update-banner", "v9.9.9 is available.", /Click Update now, then restart the server/, "Update now"],
  ["/api/update-check", { ...update, severity: "major", can_self_update: false }, "update-banner", "Major update v9.9.9.", /^A new version is ready\.$/, "How to update"],
]) {
  const red = id !== "offline-banner" && /not found|Major/.test(lead);
  for (const phone of [true, false]) {
    const page = await start({ [address]: answer }, { phone });
    assert.deepEqual(notice(page, id), [lead, !phone, red, ...action]);
    assert.match(text(page.document.querySelector(`#${id} .sb-more`)), more);
    await page.press(page.document.querySelector(`#${id} .sb-x`));
    assert.equal(notice(page, id), null);
  }
}

// A missing Stockfish is said again at every start. What was closed for good is not.
{
  const doctor = checks => ({ "/api/doctor": { checks } });
  for (const [changes, id, again] of [
    [doctor({ stockfish: { ok: false } }), "setup-banner", true], [doctor({ claude: { ok: false } }), "setup-banner", false],
    [doctor({ stockfish: { ok: true, arch: { suboptimal: true } } }), "setup-banner", false], [{ "/api/update-check": update }, "update-banner", false],
  ]) {
    const saved = {};
    const page = await start(changes, { saved });
    await page.press(page.document.querySelector(`#${id} .sb-x`));
    assert.equal(!!notice(await start(changes, { saved }), id), again);
  }
}

// An update that runs says so in its line and cannot be closed. Then it says what to do, or what went wrong.
{
  const page = await start({ "/api/update-check": update, "/api/apply-update": { ok: false, error: "No room." } }, { phone: true });
  const { $, document } = page;
  const run = async () => {
    const arrive = page.hold("/api/apply-update");
    await page.press(document.querySelector("#update-now"));
    assert.deepEqual(notice(page, "update-banner").slice(3), ["Updating…"]);
    assert.ok(document.querySelector("#update-now").disabled && !document.querySelector("#update-banner .sb-x").shown);
    await page.look();
    assert.deepEqual(notice(page, "update-banner").slice(3), ["Updating…"]);
    await arrive();
    assert.ok(document.querySelector("#update-banner .sb-x").shown);
  };
  await run();
  assert.deepEqual(notice(page, "update-banner"), ["Couldn't update.", true, false, "Update now"]);
  assert.equal(text(document.querySelector("#update-banner .sb-more")), "No room.");
  page.changes["/api/apply-update"] = { ok: true };
  await run();
  assert.deepEqual(notice(page, "update-banner"), ["Updated. Restart the app.", false, false]);
  assert.match(text(document.querySelector("#update-banner .sb-more")), /re-run it to load the new version/);
}
for (const severity of ["minor", "major"]) {
  const page = await start({ "/api/update-check": { ...update, severity, can_self_update: false, release_url: "https://example.test/new" } }, { phone: true });
  await page.press(page.document.querySelector("#update-guide"));
  assert.deepEqual(notice(page, "update-banner"), ["Update to v9.9.9", true, severity === "major"]);
  assert.equal(page.document.querySelectorAll("#update-banner .sb-steps li").length, 6);
}

// The faster Stockfish: it says while it is loaded, what went wrong, and that it is there.
{
  const page = await start({
    "/api/doctor": { checks: { stockfish: { ok: true, arch: { suboptimal: true } } } }, "/api/fix-stockfish-arch": offline,
  }, { phone: true });
  const fix = () => page.document.querySelector("#setup-banner .sb-btn");
  assert.equal(fix().getAttribute("aria-label"), "Download arm64 build");
  await page.press(fix());
  assert.deepEqual(notice(page, "setup-banner"), ["Stockfish is the Intel build.", true, false, "Retry"]);
  await page.press(fix());
  assert.deepEqual(page.document.querySelectorAll("#setup-banner .sb-err").map(text), ["Download failed — check your internet connection."]);
  page.changes["/api/fix-stockfish-arch"] = { ok: true };
  const arrive = page.hold("/api/fix-stockfish-arch");
  await page.press(fix());
  assert.equal(text(fix()), "Downloading…");
  await arrive();
  assert.deepEqual(notice(page, "setup-banner"), ["Now using the native arm64 Stockfish.", false, false]);
}
await settle();
