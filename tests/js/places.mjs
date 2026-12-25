// The places of the app and the way between them. The whole page runs on the real index.html, in a small browser, with a server
// that has made-up games, cards and settings.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { load, settle } from "./dom.mjs";

const read = name => readFileSync(new URL("../../frontend/" + name, import.meta.url), "utf8");
const html = read("index.html");
const script = name => read(name).replace(/^import [^;]+;/gm, "").replace(/^export /gm, "");
// Two of the files have a function of the same name.
const app = [
  script("notes.js"), script("training.js"), script("insights.js").replaceAll("renderProgress", "renderRatingProgress"),
  script("main.js"), "({ navigate, exercises, trainingChoice })",
].join("\n");
const { Chess, validateFen } = await import("data:text/javascript;base64," + Buffer.from(read("vendor/chess.min.js")).toString("base64"));
const noop = () => {};
const text = el => el.textContent.replace(/\s+/g, " ").trim();
const plain = value => JSON.parse(JSON.stringify(value));

// --- what the server answers ---
const position = new Chess();
for (const san of ["e4", "e5", "Bc4", "Nc6"]) position.move(san);
const card = {
  id: "saf-1", source: "safety", side_to_move: "black", ply: 6, fen: position.fen(), setup_move: "d1h5", setup_san: "Qh5",
  move: "g8f6", move_san: "Nf6", question: "Safe to play Nf6?",
};
const puzzle = { id: "tac-1", source: "lichess", side_to_move: "white", fen: position.fen(), rating: 900, your_rating: 1200, themes: [] };
const done = (done, goal) => ({ done, goal, total: 40, clean: done, text: `Today ${done}/${goal}` });
const day = {
  day: "2026-01-05", daily_streak: 3, best_daily_streak: 5,
  goals: { scan: 10, safety: 10, lines: 10, tactics: 10, your_games: 0, endgame: 3 },
  scan: done(10, 10), safety: done(4, 10), your_games: done(0, 0), tactics: done(10, 10),
};
const session = {
  date: "2026-01-04", games: 2, time_class: "rapid", start: 900, end: 912, change: 12, band: 20, verdict: "Within the noise",
  results: { win: 2, draw: 0, loss: 0 }, sigma: 8, changes: 40,
};
const none = { n: 0 };
const week = { week: "Jan 5", rating: 912, games: 2, errors: none, hung_mate: none, adherence: none, drills: { answered: 0 } };
const game = {
  game_id: "game-1", reviewed_side: "white", speed: "rapid", has_pgn: true, white: "Ann", black: "Ben", player_result: "win",
  date: "2026.01.04", pgn: "1. e4 e5 2. Nf3 Nc6",
};
const kept = { username: "ann", chesscom_username: "ann_c", web_host: "127.0.0.1" };
const answers = {
  "/api/puzzle/config": { enabled: true, has_engine: true, your_rating: 1200, streak: 0, daily_streak: 3, best_daily_streak: 5,
    storm_high: 12, storm_best_combo: 7 },
  "/api/puzzle/day": url => ({ ...day, day: url.split("=")[1] ?? day.day }),
  "/api/puzzle/next": url => url.endsWith("=safety") ? card : puzzle,
  "/api/puzzle/current": { active: true, ...puzzle },
  "/api/puzzle/state": { rating: 1200, scan: { n: 4, lines: ["Four cards."] } },
  "/api/app-config": {},
  "/api/history": { games: [game], day: session },
  "/api/session": { empty: true },
  "/api/analyze": { status: "running" },
  "/api/insights/progress": { day: session, weeks: [week] },
  "/api/settings": (_, body) => ({ settings: { ...kept, ...body }, web_port: 8765, lan_ip: "192.0.2.7", current_version: "1.2.3" }),
  "/api/phone-access": { active: true, enabled: true, address: "http://192.0.2.7:8765/", url: "http://192.0.2.7:8765/?key=made-up" },
};
const never = new Error("offline");

async function start(changes = {}, options) {
  const page = load(html, app, (url, body) => {
    const answer = { ...answers, ...changes }[url.split("?")[0]] ?? {};
    return typeof answer === "function" ? answer(url, body) : answer;
  }, () => ({
    Chess, validateFen, AbortSignal,
    Chessground: () => ({
      state: { dom: { bounds: { clear: noop }, redraw: noop }, drawable: { brushes: {} } },
      set: noop, setShapes: noop, setAutoShapes: noop, cancelMove: noop, stop: noop, redrawAll: noop,
    }),
  }), options);
  page.window.qrcode = () => ({ addData(url) { this.url = url; }, make: noop, createDataURL() { return "data:" + this.url; } });
  // One look at the page after everything has come to rest.
  page.press = (press => async target => {
    await press(target);
    await page.pass(100);
  })(page.press);
  for (const way of ["back", "forward"]) page[way] = async () => {
    page.history[way]();
    await page.pass(100);
  };
  await page.pass(1000);
  return page;
}

const views = ["today-view", "week-view", "history-col", "insights", "add-games", "openings-view", "settings-view", "workspace"];
// The place that is open: its view, its name as heading and as title of the window, and the tabs that are lit. A window that was
// just opened on Today still has the name of the app alone.
function place({ $, document }) {
  const heading = text($($("root-header").hidden ? "task-title" : "root-title"));
  if (heading !== "Today" || document.title !== "Chess Coach Board") assert.equal(document.title, heading + " · Chess Coach Board");
  return [views.filter(id => $(id).shown).join(), heading, document.querySelectorAll(".tabs [aria-current=page]").map(text).join()];
}
const today = ["today-view", "Today", "Today"];
const progress = ["week-view", "Progress", "Today"];
const games = ["history-col", "Games", "Games"];
const insights = ["insights", "Insights", "Games"];
const pastePgn = ["add-games", "Paste PGN", "Games"];
const openings = ["openings-view", "Openings", "Openings"];
const settings = ["settings-view", "Settings", "Settings"];
const safety = ["workspace", "Safety", "Today"];
const tactics = ["workspace", "Tactics", "Today"];
const inactive = "This puzzle is no longer active. Start again below.";

const focused = page => page.document.activeElement?.id;
const back = ({ $ }) => $("root-back").shown ? [text($("root-back")), $("root-back").getAttribute("aria-label")] : null;
const pick = (page, source) => page.document.querySelector(`#today-view [data-source="${source}"]`);
const scroll = ({ window }, y) => {
  window.scrollY = y;
  window.document?.fire("scroll");
};
const old = (id, changes) => ({ version: 1, id, parent: null, root: "train", kind: "train", ...changes });

// Four tabs lead to four places. Each says where it is, takes the focus to its heading and serves no card.
{
  const page = await start();
  assert.deepEqual(place(page), today);
  assert.equal(page.document.body.dataset.view, "home");
  for (const [tab, open, kind] of [
    ["tab-games", games, "games"], ["mode-openings", openings, "openings"], ["tab-settings", settings, "settings"], ["tab-today", today, "home"],
  ]) {
    await page.press(tab);
    assert.deepEqual(place(page), open);
    assert.equal(page.document.body.dataset.view, kind);
    assert.equal(focused(page), "root-title");
    assert.equal(back(page), null);
    assert.equal(page.history.state.kind, kind);
  }
  await page.back();
  assert.deepEqual(place(page), settings);
  await page.back();
  assert.deepEqual(place(page), openings);
  await page.forward();
  assert.deepEqual(place(page), settings);
  await page.press(page.document.querySelector(".brand"));
  assert.deepEqual(place(page), today);
  assert.deepEqual(page.asked("/api/puzzle/next?source=safety"), []);
}

// The exercises are drawn from the one list, in its order, and Storm and the statistics have their new places.
{
  const page = await start();
  const { $, document } = page;
  const exercises = plain(page.api.exercises);
  assert.deepEqual(exercises, [
    { source: "scan", day: "scan", title: "Tactic or not?", kind: "drill", engine: false },
    { source: "safety", day: "safety", title: "Safety", kind: "drill", engine: false },
    { source: "lines", day: "lines", title: "Line vision", kind: "drill", engine: false },
    { source: "lichess", day: "tactics", title: "Tactics", kind: "solve", engine: false },
    { source: "your_games", day: "your_games", title: "From your games", kind: "solve", engine: true },
    { source: "endgame", day: "endgame", title: "Endgames", kind: "solve", engine: true },
  ]);
  const buttons = document.querySelectorAll("#today-view [data-source]");
  assert.deepEqual(buttons.map(button => button.dataset.source), ["safety", "scan", "lichess", "lines", "your_games", "endgame"]);
  assert.ok(buttons.every(button => button.shown && !button.disabled));
  assert.equal(text($("today-next-title")), "Safety");
  assert.deepEqual(document.querySelectorAll(".finished button").map(text), ["Tactic or not?", "Tactics"], "Tactics reads the day of `tactics`");
  assert.deepEqual(document.querySelectorAll(".tile .name").map(text), ["Line vision", "From your games", "Endgames"]);
  assert.equal(text($("today-summary")), "2 of 5 done");
  assert.equal($("train-engine").shown, false);
  assert.equal(text($("train-bests")), "Best 12 solved");
  assert.equal(document.querySelectorAll("#week-view #train-stats").length, 1);
  for (const [source, choice] of [
    ["lichess", { known: true, available: true, title: "Tactics", kind: "solve" }],
    ["lines", { known: true, available: true, title: "Line vision", kind: "drill" }],
    ["gone", { known: false, available: false, title: "Exercise", kind: "solve" }],
  ]) assert.deepEqual(plain(page.api.trainingChoice(source)), { source, ...choice });
}

// Without Stockfish the two exercises that need it are off and say why.
{
  const page = await start({ "/api/puzzle/config": { ...answers["/api/puzzle/config"], has_engine: false } });
  assert.deepEqual(page.document.querySelectorAll("#today-view [data-source]").filter(button => button.disabled).map(button => button.dataset.source),
    ["your_games", "endgame"]);
  assert.equal(text(page.$("train-engine")), "From your games and Endgames require Stockfish.");
  assert.ok(page.$("train-engine").shown);
  for (const source of ["your_games", "endgame"]) {
    assert.equal(pick(page, source).getAttribute("aria-describedby"), "train-engine");
    assert.equal(pick(page, source).title, text(page.$("train-engine")));
  }
}

// When training is gone at the second look, nothing of it stays on Today.
{
  let config = { ...answers["/api/puzzle/config"], has_engine: false }, days = never;
  const page = await start({ "/api/puzzle/config": () => config, "/api/puzzle/day": () => days });
  const { $ } = page;
  assert.ok($("train-engine").shown && $("today-streak").shown && $("today-train").shown);
  config = never;
  await page.press("today-training-retry");
  assert.ok(!$("train-engine").shown && !$("today-streak").shown && !$("today-train").shown && !$("pz-mode-storm").shown);
  assert.equal(text($("today-training-status")), "Couldn't load today's exercises.");
  [config, days] = [answers["/api/puzzle/config"], day];
  await page.press("today-training-retry");
  assert.ok(!$("train-engine").shown && $("today-train").shown);
  assert.equal(text($("today-training-status")), "");
}

// An exercise belongs to Today and leads back to its button, at the height where Today was left.
{
  const page = await start();
  scroll(page, 240);
  await page.press(pick(page, "safety"));
  assert.deepEqual(place(page), safety);
  assert.equal(page.window.scrollY, 0);
  assert.equal(page.history.state.root, "home");
  assert.deepEqual(page.asked("/api/puzzle/next?source=safety").length, 1);
  await page.press("task-back");
  assert.deepEqual(place(page), today);
  assert.equal(page.document.activeElement, pick(page, "safety"));
  assert.equal(page.window.scrollY, 240);

  await page.press(pick(page, "lichess"));
  assert.deepEqual(place(page), tactics);
  assert.equal(text(page.$("route-message")), "");
  await page.press("task-back");
  await page.forward();
  assert.deepEqual(place(page), tactics);
  await page.press("task-back");
  await page.press("pz-mode-storm");
  assert.deepEqual(place(page), ["workspace", "Storm", "Today"]);
  await page.press("task-back");
  assert.equal(focused(page), "pz-mode-storm");
}

// The server gives a card of a drill and an ending again until it is answered, so back and forward open the exercise again.
for (const [source, open, kind] of [["safety", safety, "drill"], ["endgame", ["workspace", "Endgames", "Today"], "solve"]]) {
  const served = "/api/puzzle/next?source=" + source;
  const page = await start();
  await page.press(pick(page, source));
  assert.deepEqual([place(page), page.asked(served).length], [open, 1]);
  for (const leave of ["tab-settings", "tab-games"]) {
    await page.press(leave);
    await page.back();
    assert.deepEqual([place(page), page.asked(served).length, text(page.$("route-message"))], [open, 1, ""], leave);
    assert.deepEqual([page.history.state.kind, page.history.state.source], [kind, source]);
  }
  await page.press("task-back");
  assert.deepEqual(place(page), today);
  await page.forward();
  assert.deepEqual([place(page), page.asked(served).length, text(page.$("route-message"))], [open, 1, ""]);
  assert.equal(page.asked("/api/puzzle/current").length, 0);
}

// A puzzle that the server no longer has is lost. The message about it stands at the top of Today, and not on the way back.
{
  const changes = {};
  const page = await start(changes);
  await page.press(pick(page, "lichess"));
  await page.press("task-back");
  changes["/api/puzzle/current"] = { active: false };
  await page.forward();
  assert.deepEqual([place(page), text(page.$("route-message"))], [today, inactive]);
  assert.deepEqual([page.window.scrollY, focused(page)], [0, "root-title"]);
  await page.back();
  assert.deepEqual([place(page), text(page.$("route-message"))], [today, ""]);
}

// Nor is there a way back to a puzzle that was left before it came: the one that the server has may be another one.
{
  const page = await start(), served = "/api/puzzle/next?";
  page.hold(served);
  await page.press(pick(page, "lichess"));
  assert.deepEqual([place(page), page.asked(served).length], [tactics, 1]);
  await page.press("task-back");
  await page.forward();
  assert.deepEqual([place(page), text(page.$("route-message"))], [today, inactive]);
}

// A new best of Storm is on its button when the player is back on Today.
{
  const page = await start({
    "/api/puzzle/storm/start": { active: true, remaining: 0, score: 0, combo: 0, puzzle },
    "/api/puzzle/storm/next": { ended: true, score: 14, high: 14, best_combo: 9, misses: 1, log: [] },
  });
  await page.press("pz-mode-storm");
  await page.press("pz-storm-start");
  await page.pass(1000);
  assert.match(text(page.$("pz-storm-msg")), /14 solved/);
  await page.press("task-back");
  assert.equal(text(page.$("train-bests")), "Best 14 solved");
}

// A review belongs to Games, wherever it was opened.
{
  const page = await start();
  await page.press("today-review");
  assert.deepEqual(place(page), ["workspace", "Game review", "Games"]);
  await page.press("task-back");
  assert.deepEqual(place(page), today);
}

// Progress is a page of Today. It reads its days and the statistics when it is open, and leads back to the button.
{
  const page = await start();
  const { $ } = page;
  scroll(page, 120);
  assert.equal(page.asked("/api/puzzle/state").length, 0);
  await page.press("week-link");
  assert.equal(page.asked("/api/puzzle/state").length, 1);
  await page.press("tab-games");
  await page.press("tab-today");
  assert.equal(page.asked("/api/puzzle/state").length, 0, "nobody sees the statistics on Today");
  await page.press("week-link");
  assert.deepEqual(place(page), progress);
  assert.deepEqual(back(page), ["Today", "Back to Today"]);
  assert.equal(focused(page), "root-title");
  assert.equal(page.window.scrollY, 0);
  assert.equal($("today-date").shown, false);
  assert.equal($("week-table").tBodies[0].rows.map(row => text(row.cells[0])).join(),
    "Tactic or not?,Safety,Line vision,Tactics,From your games,Endgames");
  assert.equal(page.asked("/api/puzzle/state").length, 1);
  assert.match(text($("train-stats-body")), /Puzzle rating: 1200.*Tactic or not\? ?Four cards\./);
  await page.press("root-back");
  assert.deepEqual(place(page), today);
  assert.equal(focused(page), "week-link");
  assert.equal(page.window.scrollY, 120);

  await page.press("week-link");
  await page.press("tab-today");
  assert.deepEqual(place(page), today, "the lit tab leads from its page to its place");
  await page.forward();
  assert.deepEqual(place(page), progress, "and that was the way back, not a new entry");
  scroll(page, 90);
  $("root-back").focus();
  await page.press("tab-games");
  scroll(page, 60);
  await page.back();
  assert.deepEqual(place(page), progress);
  assert.deepEqual([page.window.scrollY, focused(page)], [0, "root-title"], "its days are read again, so it starts at the top");
  await page.press("tab-games");
  await page.press("tab-today");
  assert.deepEqual([page.window.scrollY, focused(page)], [120, "week-link"], "Today is where it was left, whatever page was open");
}

// Insights is a page of Games. The line in Games asks for the numbers of 30 days alone, and the page for all of its parts.
{
  const page = await start();
  await page.press("tab-games");
  assert.equal(page.asked("/api/insights?days=30&time_class=all").length, 1);
  assert.deepEqual(page.asked("/api/insights/progress?days=30&time_class=all"), []);
  scroll(page, 300);
  await page.press("games-insights");
  assert.deepEqual(place(page), insights);
  assert.deepEqual(back(page), ["Games", "Back to Games"]);
  assert.equal(focused(page), "root-title");
  assert.equal(page.window.scrollY, 0);
  assert.equal(page.asked("/api/insights?days=30&time_class=all").length, 1);
  assert.equal(page.asked("/api/insights/progress?days=30&time_class=all").length, 1);
  await page.press("root-back");
  assert.deepEqual(place(page), games);
  assert.equal(focused(page), "games-insights");
  assert.equal(page.window.scrollY, 300);
  await page.press("games-insights");
  await page.press("tab-games");
  assert.deepEqual(place(page), games, "the lit tab leads from its page to its place");
  await page.forward();
  assert.deepEqual(place(page), insights);
}

// Insights goes to its height when its numbers are there. A visitor who scrolls while they are on their way is left alone.
{
  const page = await start();
  const url = "/api/insights?days=30&time_class=all";
  await page.press("tab-games");
  let arrive = page.hold(url);
  await page.press("games-insights");
  scroll(page, 180);
  await arrive();
  await page.pass(100);
  assert.equal(page.window.scrollY, 180);
  await page.press("mode-openings");
  arrive = page.hold(url);
  await page.back();
  assert.deepEqual(place(page), insights);
  assert.equal(page.window.scrollY, 0);
  await arrive();
  await page.pass(100);
  assert.equal(page.window.scrollY, 180);
}

// Today opens Insights too. Then the way back is Today, and the Games tab goes on to the list.
{
  const page = await start();
  await page.press("today-insights");
  assert.deepEqual(place(page), insights);
  assert.deepEqual(back(page), ["Today", "Back to Today"]);
  await page.press("tab-games");
  assert.deepEqual(place(page), games);
  await page.back();
  assert.deepEqual(place(page), insights);
  assert.deepEqual(back(page), ["Today", "Back to Today"]);
  await page.press("root-back");
  assert.deepEqual(place(page), today);
  assert.equal(focused(page), "today-insights");
  await page.press("today-insights");
  await page.press("tab-games");
  await page.press("games-insights");
  assert.deepEqual(place(page), insights);
  assert.deepEqual(back(page), ["Games", "Back to Games"]);
}

// Without games Today offers to import one, and opens the form for it whatever source was open in Games before. Back leads to
// Today, and the lit tab from the page of a source to Games.
{
  const page = await start({ "/api/history": { games: [], day: null } }, { phone: true });
  await page.press("tab-games");
  await page.press("games-add");
  await page.press("mode-lichess");
  assert.deepEqual(back(page), ["Add games", "Back to Add games"]);
  await page.press("tab-today");
  await page.press("tab-games");
  assert.deepEqual(place(page), games);
  await page.press("tab-today");
  await page.press("today-import");
  assert.deepEqual(place(page), pastePgn);
  assert.ok(page.$("paste-form").shown);
  assert.deepEqual(back(page), ["Today", "Back to Today"]);
  await page.press("tab-games");
  assert.deepEqual(place(page), games);
  await page.back();
  assert.deepEqual(place(page), pastePgn);
  await page.press("root-back");
  assert.deepEqual(place(page), today);
}

// The filters of Insights are the same after the way through another place.
{
  const page = await start();
  await page.press("tab-games");
  await page.press("games-insights");
  page.$("insights-period").value = "7";
  page.$("insights-period").fire("change");
  page.$("insights-costs").open = true;
  await page.pass(100);
  await page.press("mode-openings");
  page.$("insights-costs").open = false;
  await page.back();
  assert.deepEqual(place(page), insights);
  assert.equal(page.$("insights-period").value, "7");
  assert.ok(page.$("insights-costs").open);
}

// A reload keeps the place. A page of a tab then leads to its tab, because the way that led to it is gone.
for (const [state, open, label, tab] of [
  [{ root: "games", kind: "games", source: "insights" }, insights, "Games", games],
  [{ root: "home", kind: "home", source: "progress" }, progress, "Today", today],
  [{ root: "settings", kind: "settings" }, settings],
  [{ root: "openings", kind: "openings" }, openings],
  [{ root: "home", kind: "drill", source: "safety" }, safety],
  [{ root: "home", kind: "solve", source: "lichess" }, tactics],
  [{ root: "openings", kind: "openings", source: "insights" }, openings],
]) {
  const page = await start({}, { entry: old("now", { ...state, parent: "gone" }) });
  assert.deepEqual(place(page), open);
  assert.equal(text(page.$("route-message")), "");
  if (!label) continue;
  assert.deepEqual(back(page), [label, "Back to " + label]);
  await page.press("root-back");
  assert.deepEqual(place(page), tab);
}

// The Train page is gone. A phone that still has it open gets Today, without a word about it.
for (const [config, status] of [
  [answers["/api/puzzle/config"], ""], [{ enabled: false }, "Training is disabled."], [never, "Couldn't load today's exercises."],
]) {
  const page = await start({ "/api/puzzle/config": config }, { entry: old("train") });
  assert.deepEqual(place(page), today);
  assert.equal(text(page.$("route-message")), "");
  assert.equal(text(page.$("today-training-status")), status);
  assert.equal(page.$("today-training-retry").shown, config === never);
  assert.deepEqual([page.history.state.root, page.history.state.kind], ["home", "home"]);
}

// An exercise that was started there goes on, and back leads to Today, also over the old entry.
for (const [state, open] of [[{ kind: "drill", source: "safety" }, safety], [{ kind: "solve", source: "lichess" }, tactics]]) {
  const page = await start({}, { before: [old("train")], entry: old("card", { ...state, parent: "train" }), after: [old("later")] });
  assert.deepEqual(place(page), open);
  assert.equal(text(page.$("route-message")), "");
  assert.equal(page.history.state.root, "home");
  await page.back();
  assert.deepEqual(place(page), today);
  assert.equal(text(page.$("route-message")), "");
  await page.forward();
  assert.deepEqual(place(page), open);
  await page.forward();
  assert.deepEqual(place(page), today);
  assert.equal(text(page.$("route-message")), "");
  await page.back();
  await page.press("task-back");
  assert.deepEqual(place(page), today);
}

// One that cannot go on says so on Today.
for (const [changes, state, message] of [
  [{}, { source: "gone" }, inactive],
  [{}, { source: "threat" }, inactive],
  [{ "/api/puzzle/config": { enabled: false } }, { source: "safety" }, "Training is unavailable."],
]) {
  const page = await start(changes, { entry: old("card", { kind: "drill", ...state }) });
  assert.deepEqual(place(page), today);
  assert.equal(text(page.$("route-message")), message);
  await page.press("tab-today");
}

// A new window opens Today, whatever was open before. No card is served for it. An address with a view that cannot be read
// says so.
for (const saved of [{ pzLastMode: "1", pzSource: "safety" }, { pzLastMode: "1", pzSource: "gone" }, { pzLastMode: "openings" }, { pzLastMode: "analyze" }]) {
  const page = await start({}, { saved });
  assert.deepEqual(place(page), today);
  assert.equal(text(page.$("route-message")), "");
  assert.deepEqual([page.history.state.root, page.history.state.kind, page.history.state.source], ["home", "home", undefined]);
  assert.equal(page.asked("/api/puzzle/day").length, 1);
  assert.equal(page.asked("/api/puzzle/next?source=safety").length, 0);
}
{
  const page = await start({}, { entry: old("torn", { kind: "nowhere" }) });
  assert.deepEqual(place(page), today);
  assert.equal(text(page.$("route-message")), "Saved view unavailable. Choose a tab.");
}

// Settings reads the values of the server each time it is opened, and says while it does.
{
  const page = await start();
  const { $ } = page;
  const arrive = page.hold("/api/settings");
  await page.press("tab-settings");
  assert.equal(text($("settings-status")), "Loading…");
  assert.equal($("settings-form").shown, false);
  assert.equal($("settings-retry").shown, false);
  await arrive();
  assert.equal(text($("settings-status")), "");
  assert.ok($("settings-form").shown);
  assert.ok($("settings-save").shown);
  assert.equal($("set-username").value, "ann");
  assert.equal(focused(page), "root-title");
  assert.deepEqual(page.document.querySelectorAll(".set-tab-btn").map(text),
    ["Account", "Coaching", "Puzzles", "Phone", "Engine & AI", "About"]);

  $("set-username").value = "typed, never saved";
  $("set-username").focus();
  scroll(page, 200);
  await page.press("tab-today");
  const again = page.hold("/api/settings");
  await page.press("tab-settings");
  assert.ok(!$("settings-form").shown && !$("settings-save").shown);
  await again();
  assert.equal($("set-username").value, "ann", "what was not saved is gone");
  assert.deepEqual([page.window.scrollY, focused(page)], [0, "root-title"]);
  assert.equal(page.asked("/api/settings").length, 2);

  $("set-username").value = "Bea";
  $("settings-form").fire("submit");
  await page.pass(100);
  assert.equal(text($("settings-status")), "Saved");
  assert.deepEqual(place(page), settings);
  assert.equal(page.asked("/api/settings")[0].username, "Bea");
  $("set-username").fire("input");
  assert.equal(text($("settings-status")), "");

  $("set-lan-access").checked = true;
  $("settings-form").fire("submit");
  await page.pass(5000);
  assert.equal(text($("settings-status")), "Saved. Restart the app for the network-access change to take effect.");
  assert.deepEqual(place(page), settings);
  assert.equal(page.asked("/api/settings").at(-1).web_host, "0.0.0.0");
  $("settings-form").fire("submit");
  await page.pass(100);
  assert.equal(text($("settings-status")), "Saved");
  assert.ok(!("web_host" in page.asked("/api/settings")[0]), "the access is sent once");
}

// A laptop has the menu beside the board. Settings opened from an exercise starts at Puzzles.
{
  const page = await start();
  const open = () => page.document.querySelectorAll(".set-panel").filter(panel => panel.classList.contains("active"))
    .map(panel => panel.dataset.panel).join();
  await page.press(pick(page, "safety"));
  await page.press("tab-settings");
  assert.deepEqual(place(page), settings);
  assert.equal(open(), "puzzles");
  await page.press("tab-games");
  await page.press("tab-settings");
  assert.equal(open(), "account");
}

// It says when that fails, and tries again.
{
  let online = false;
  const page = await start({ "/api/settings": (url, body) => online ? answers["/api/settings"](url, body) : never });
  const { $ } = page;
  await page.press("tab-settings");
  assert.equal(text($("settings-status")), "Could not load settings.");
  assert.equal($("settings-form").shown, false);
  online = true;
  const arrive = page.hold("/api/settings");
  await page.press("settings-retry");
  assert.equal($("settings-retry").shown, false);
  assert.equal(text($("settings-status")), "Loading…");
  await arrive();
  assert.ok($("settings-form").shown);
  assert.equal($("settings-retry").shown, false);
  assert.equal(text($("settings-status")), "");
  assert.equal(focused(page), "root-title");
  online = false;
  $("settings-form").fire("submit");
  await page.pass(100);
  assert.equal(text($("settings-status")), "Could not save settings.");
  assert.ok($("settings-form").shown);
}
{
  const refused = "These settings can only be changed on the computer running the app: network access";
  const page = await start({ "/api/settings": (url, body) => body ? { error: refused } : answers["/api/settings"](url) });
  await page.press("tab-settings");
  page.$("settings-form").fire("submit");
  await page.pass(100);
  assert.equal(text(page.$("settings-status")), refused);
  assert.ok(page.$("settings-form").shown);
}
{
  const page = await start({ "/api/settings": { error: "broken" } });
  await page.press("tab-settings");
  assert.equal(text(page.$("settings-status")), "Could not load settings.", "an answer without settings must not empty the fields");
  assert.equal(page.$("settings-form").shown, false);
}

// An answer that comes after the page was left changes nothing on the next visit.
{
  const changes = {};
  const page = await start(changes);
  const { $ } = page;
  const late = page.hold("/api/settings");
  await page.press("tab-settings");
  await page.press("tab-games");
  await page.press("tab-settings");
  $("set-username").value = "typed";
  await late();
  assert.equal($("set-username").value, "typed");

  const saved = page.hold("/api/settings");
  $("settings-form").fire("submit");
  await page.pass(100);
  assert.equal(text($("settings-status")), "Saving…");
  await page.press("tab-games");
  await page.press("tab-settings");
  await saved();
  await page.pass(100);
  assert.equal(text($("settings-status")), "");

  const again = async () => {
    await page.press("tab-games");
    await page.press("tab-settings");
  };
  const access = page.hold("/api/settings");
  $("set-lan-access").checked = true;
  $("settings-form").fire("submit");
  await again();
  await access();
  page.asked("/api/settings");
  $("settings-form").fire("submit");
  await page.pass(100);
  assert.ok(!("web_host" in page.asked("/api/settings")[0]), "the access that was just turned on is not turned off");

  for (const [button, status, url, answer] of [
    ["set-check-update", "set-update-status", "/api/update-check?force=1", { latest: "9.9.9", update_available: true }],
    ["set-ollama-detect", "set-ollama-status", "/api/ollama/models", { ok: true, base_url: "http://192.0.2.9:1", models: ["made-up"] }],
    ["set-ollama-detect", "set-ollama-status", "/api/ollama/models", never],
  ]) {
    changes[url.split("?")[0]] = answer;
    const lost = page.hold(url);
    $(button).click();
    await again();
    await lost();
    assert.equal(text($(status)), "", url);
    assert.deepEqual([$("set-local-llm-url").value, $("set-local-llm-model").value], ["", ""]);
    assert.equal($(button).disabled, false);
  }
}

// The pairing code is read on the Phone tab only, and gone from the page as soon as the tab is left.
{
  const page = await start();
  const { $, document } = page;
  const tab = name => document.querySelector(`.set-tab-btn[data-tab="${name}"]`);
  const secret = () => JSON.stringify([...$("phone-access").inside.map(el => el.attributes), text($("phone-access"))]);
  await page.press("tab-settings");
  assert.deepEqual(page.asked("/api/phone-access"), []);
  assert.equal(tab("account").getAttribute("aria-selected"), "true");
  await page.press(tab("phone"));
  assert.equal(page.asked("/api/phone-access").length, 1);
  assert.match(secret(), /made-up/);
  assert.match(text($("phone-access")), /http:\/\/192\.0\.2\.7:8765\//);
  assert.equal(tab("phone").getAttribute("aria-selected"), "true");
  assert.equal(tab("account").getAttribute("aria-selected"), "false");
  assert.deepEqual(document.querySelectorAll(".set-tab-btn.active").map(text), ["Phone"]);
  assert.equal(document.querySelector("#phone-access img").getAttribute("alt"), "QR code for http://192.0.2.7:8765/", "without the key");
  assert.equal(document.querySelector(".set-actions").shown, false, "there is nothing to save here");
  assert.equal(document.activeElement, tab("phone"));
  await page.press(tab("coaching"));
  assert.equal(text($("phone-access")), "");
  assert.doesNotMatch(secret(), /made-up/);
  assert.ok(document.querySelector(".set-actions").shown);

  await page.press(tab("phone"));
  await page.press("tab-games");
  assert.equal($("phone-access").childElementCount, 0);
  await page.press("tab-settings");
  assert.equal($("phone-access").childElementCount, 0);
  assert.ok(document.querySelector('[data-panel="account"]').classList.contains("active"));
  assert.equal(page.asked("/api/phone-access").length, 1, "opening Settings again does not ask for the code");
}

// A code that arrives after the tab was left is not drawn, whichever part of it is late.
{
  const page = await start();
  const { $, document, window } = page;
  const tab = name => document.querySelector(`.set-tab-btn[data-tab="${name}"]`);
  await page.press("tab-settings");
  let late = page.hold("/api/phone-access");
  await page.press(tab("phone"));
  await page.press(tab("about"));
  await late();
  assert.equal($("phone-access").childElementCount, 0);

  const { qrcode } = window;
  delete window.qrcode;
  await page.press(tab("phone"));
  await page.press("tab-today");
  window.qrcode = qrcode;
  document.head.querySelector("script").onload();
  await settle();
  assert.equal($("phone-access").childElementCount, 0);

  await page.press("tab-settings");
  await page.press(tab("phone"));
  late = page.hold("/api/phone-access/new-key");
  await page.press("pp-new-key");
  await page.press(tab("about"));
  page.asked("/api/phone-access");
  await late();
  assert.deepEqual(page.asked("/api/phone-access"), []);
  assert.equal($("phone-access").childElementCount, 0);

  await page.press(tab("phone"));
  late = page.hold("/api/phone-access");
  await page.press("pp-new-key");
  await page.press(tab("about"));
  await page.press(tab("phone"));
  await late();
  assert.equal(document.activeElement, tab("phone"), "a late answer does not take the focus");
}

// A new key replaces the code. Turning the access on is a saved setting, so the box of that setting follows.
{
  let access = { active: false, enabled: false }, online = false;
  const page = await start({
    "/api/phone-access": () => access,
    "/api/phone-access/new-key": () => (access = { ...access, url: access.url.replace("first", "second") }, {}),
    "/api/settings"(url, body) {
      if (body && !online) return never;
      if (body) access = { active: false, enabled: true };
      return answers["/api/settings"](url, body);
    },
  });
  const { $, document } = page;
  const phone = () => page.press(document.querySelector('.set-tab-btn[data-tab="phone"]'));
  await page.press("tab-settings");
  await phone();
  await page.press("pp-settings");
  assert.ok(document.querySelector('[data-panel="system"]').classList.contains("active"));
  assert.equal(focused(page), "set-lan-access");
  await phone();
  await page.press("pp-turn-on");
  assert.equal(text($("pp-turn-on")), "Turn on");
  assert.equal($("pp-turn-on").disabled, false);
  assert.equal($("set-lan-access").checked, false, "it could not be saved");
  online = true;
  await page.press("pp-turn-on");
  assert.deepEqual(plain(page.asked("/api/settings").at(-1)), { web_host: "0.0.0.0" });
  assert.match(text($("phone-access")), /restart the app so your phone can connect/);
  assert.equal(focused(page), "phone-access");
  assert.ok($("set-lan-access").checked);
  assert.match(text($("set-lan-connect")), /^Once restarted, .*Settings → Phone/);
  await page.press(document.querySelector('.set-tab-btn[data-tab="account"]'));
  $("settings-form").fire("submit");
  await page.pass(100);
  assert.ok(!("web_host" in page.asked("/api/settings").at(-1)), "saving something else leaves the access as it is");

  access = { active: true, enabled: true, address: "http://192.0.2.7:8765/", url: "http://192.0.2.7:8765/?key=first" };
  await phone();
  assert.match(document.querySelector("#phone-access img").getAttribute("src"), /first/);
  await page.press("pp-new-key");
  assert.match(document.querySelector("#phone-access img").getAttribute("src"), /second/);
  assert.equal(focused(page), "pp-new-key");
}

// Another device sees where to do it and never asks for the code.
{
  const page = await start({}, { address: "http://192.0.2.7:8765/" });
  await page.press("tab-settings");
  await page.press(page.document.querySelector('.set-tab-btn[data-tab="phone"]'));
  assert.equal(text(page.$("phone-access")), "Change this on your computer.");
  assert.deepEqual(page.asked("/api/phone-access"), []);
}

// The first run asks for a name. Closing it leaves the focus on the page.
{
  const page = await start({ "/api/app-config": { app_mode: true } });
  const { $ } = page;
  assert.ok($("firstrun").shown);
  assert.equal(page.document.querySelector("nav").inert, true);
  $("firstrun-user").value = "ann";
  $("firstrun-form").fire("submit");
  await page.pass(100);
  assert.equal($("firstrun").shown, false);
  assert.equal(page.document.querySelector("nav").inert, false);
  assert.equal(focused(page), "root-title");

  const open = await start({ "/api/app-config": { app_mode: true }, "/api/session": { pgn: "1. e4 e5", player: "white" } });
  assert.equal(open.$("firstrun").shown, false, "a game that is open is a second run");
}
