// The places of the app and the way between them. The whole page runs on the real index.html, in a small browser, with a server
// that has made-up games, cards and settings.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { El, load, settle } from "./dom.mjs";

const read = name => readFileSync(new URL("../../frontend/" + name, import.meta.url), "utf8");
const html = read("index.html");
const script = name => read(name).replace(/^import [^;]+;/gm, "").replace(/^export /gm, "");
// Two of the files have a function of the same name.
const app = [
  script("notes.js"), script("training.js"), script("insights.js").replaceAll("renderProgress", "renderRatingProgress"),
  script("photos.js"), script("main.js"),
  "({ navigate, exercises, trainingChoice, live: () => ({ coachAiAuto, personalizeHistory, chesscomSync, puzzleAnimations, puzzleAutoAdvance }) })",
].join("\n");
const { Chess, validateFen } = await import("data:text/javascript;base64," + Buffer.from(read("vendor/chess.min.js")).toString("base64"));
const noop = () => {};
const text = el => el.textContent.replace(/\s+/g, " ").trim();
const plain = value => JSON.parse(JSON.stringify(value));

// --- what the server answers ---
const never = new Error("offline");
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
const kept = {
  username: "ann", chesscom_username: "ann_c", chesscom_sync: true, chesscom_sync_max: "5", aliases: "", lichess_token: "",
  profile_recent: "100", profile_lifetime: "all", player_elo: "", stockfish_path: "/made/up/stockfish", coach_ai_auto: false,
  coach_ai_persist: true, personalize_history: true, puzzle_animations: true, puzzle_auto_advance: false, puzzle_mistake_interleave: true,
  local_llm_base_url: "", local_llm_model: "", local_llm_api_key: "", local_llm_api_key_header: "", anthropic_api_key: "",
  anthropic_model: "claude-opus-5", web_host: "127.0.0.1",
};
// A server that keeps the settings it is sent. Another device only learns which keys it has. While it is not online, nothing is saved.
function keeper(changes = {}, away = false) {
  const has = { ...kept, ...changes };
  const server = { has, online: true, answer(_, body) {
    if (body && !server.online) return never;
    for (const [key, value] of Object.entries(body ?? {})) if (!away || value !== "" || !/key$|token/.test(key)) has[key] = value;
    const hidden = Object.keys(has).filter(key => away && /key$|token/.test(key) && has[key]);
    return {
      settings: { ...has, ...Object.fromEntries(hidden.map(key => [key, ""])) }, secrets_hidden: hidden, stockfish_ok: true,
      web_port: 8765, lan_ip: "192.0.2.7", current_version: "1.2.3", data_dir: "/made/up/data",
    };
  } };
  return server;
}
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
  "/api/settings": (url, body) => keeper().answer(url, body),
  "/api/phone-access": { active: true, enabled: true, address: "http://192.0.2.7:8765/", url: "http://192.0.2.7:8765/?key=made-up" },
};

async function start(changes = {}, options) {
  const page = load(html, app, (url, body) => {
    const answer = { ...answers, ...changes }[url.split("?")[0]] ?? {};
    return typeof answer === "function" ? answer(url, body) : answer;
  }, () => ({
    Chess, validateFen, AbortSignal,
    Option: function (label, value) { return Object.assign(new El("option"), { textContent: label, value }); },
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
  const buttons = document.querySelectorAll("#today-view [data-source]").filter(button => button.shown);
  assert.deepEqual(buttons.map(button => button.dataset.source), ["safety", "scan", "lichess", "lines", "your_games", "endgame"]);
  assert.ok(buttons.every(button => !button.disabled));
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
    ["books", { known: true, available: false, title: "Books", kind: "solve" }],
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
  const page = await start({ "/api/puzzle/current": { active: false } }), served = "/api/puzzle/next?";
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
  assert.equal(text(page.$("pz-storm-solved")), "14");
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
  assert.deepEqual([page.window.scrollY, focused(page)], [90, "root-back"]);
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

// Settings has six groups. It reads the values of the server each time it is opened, and says while it does.
const groups = ["Accounts", "Coaching", "Exercises", "Phone", "Engine and AI", "About"];
const group = name => ["settings-view", name, "Settings"];
const openGroup = ({ document }) => document.querySelectorAll(".set-panel").filter(panel => panel.shown).map(panel => panel.dataset.panel).join();
{
  const page = await start();
  const { $, document } = page;
  const arrive = page.hold("/api/settings");
  await page.press("tab-settings");
  assert.equal(text($("settings-status")), "Loading…");
  assert.equal($("settings-form").shown, false);
  assert.equal($("settings-retry").shown, false);
  assert.deepEqual(document.querySelectorAll("#settings-list strong").map(text), groups);
  await arrive();
  assert.equal(text($("settings-status")), "");
  assert.ok($("settings-form").shown);
  assert.equal($("set-username").value, "ann");
  assert.equal(text($("set-version")), "Chess Coach Board v1.2.3");
  assert.equal($("set-data-dir").value, "/made/up/data");
  assert.equal(text($("set-sf-status")), "Stockfish engine found ✓");
  assert.equal(focused(page), "root-title");
}

// On a laptop the list stays beside the open group. Going from group to group is no step of the way back.
{
  const page = await start();
  const { $, document } = page;
  const current = () => document.querySelectorAll("#settings-list [aria-current=true]").map(row => row.dataset.group).join();
  await page.press("tab-settings");
  assert.deepEqual([openGroup(page), current(), text($("settings-group"))], ["accounts", "accounts", "Accounts Usernames and game sync"]);
  await page.press("settings-engine");
  assert.deepEqual(place(page), settings);
  assert.equal(back(page), null);
  assert.deepEqual([openGroup(page), current(), text($("settings-group"))],
    ["engine", "engine", "Engine and AI Stockfish, AI model and API key"]);
  assert.equal(focused(page), "settings-engine");
  assert.equal(page.history.state.source, "engine");
  await page.press("tab-settings");
  assert.equal(openGroup(page), "engine");
  page.api.navigate("settings", { source: "coaching" });
  await page.pass(100);
  assert.equal(openGroup(page), "coaching");
  assert.equal(page.asked("/api/settings").length, 1, "the values are read once a visit");
  await page.back();
  assert.deepEqual(place(page), today);
  await page.forward();
  assert.deepEqual([...place(page), openGroup(page)], [...settings, "coaching"]);
}

// On a phone the list comes first, and each group is a page behind it.
{
  const page = await start({}, { phone: true });
  const { $, window } = page;
  await page.press("tab-settings");
  assert.deepEqual(place(page), settings);
  assert.deepEqual([$("settings-list").shown, openGroup(page), back(page)], [true, "", null]);
  scroll(page, 90);
  await page.press("settings-engine");
  assert.deepEqual(place(page), group("Engine and AI"));
  assert.deepEqual([$("settings-list").shown, openGroup(page), back(page)], [false, "engine", ["Settings", "Back to Settings"]]);
  assert.deepEqual([window.scrollY, focused(page)], [0, "root-title"]);
  await page.press("root-back");
  assert.deepEqual(place(page), settings);
  assert.deepEqual([window.scrollY, focused(page)], [90, "settings-engine"]);
  await page.forward();
  assert.deepEqual([...place(page), openGroup(page)], [...group("Engine and AI"), "engine"]);
  await page.press("tab-settings");
  assert.deepEqual(place(page), settings);
  await page.press("settings-about");
  page.api.navigate("settings", { source: "phone" });
  await page.pass(100);
  assert.deepEqual([...place(page), openGroup(page)], [...group("Phone"), "phone"]);
  assert.equal(page.asked("/api/settings").length, 1);
  await page.press("tab-games");
  page.api.navigate("settings", { source: "accounts" });
  await page.pass(100);
  assert.deepEqual([...place(page), openGroup(page)], [...group("Accounts"), "accounts"]);
  assert.deepEqual(back(page), ["Games", "Back to Games"]);
  await page.press("root-back");
  assert.deepEqual(place(page), games);
}

// A list that could not be read yet can already be used. The reason stands in the group.
{
  const page = await start({ "/api/settings": never }, { phone: true });
  const { $ } = page;
  await page.press("tab-settings");
  assert.equal($("settings-status").shown, false);
  await page.press("settings-about");
  assert.equal(text($("settings-status")), "Could not load settings.");
  assert.ok($("settings-status").shown && $("settings-retry").shown);
}

// A group can be opened while the values are still on their way.
{
  const page = await start({}, { phone: true });
  const { $ } = page;
  const arrive = page.hold("/api/settings");
  await page.press("tab-settings");
  await page.press("settings-accounts");
  assert.equal(text($("settings-status")), "Loading…");
  await arrive();
  assert.ok($("settings-form").shown);
  assert.equal($("set-username").value, "ann");
}

// The window gets wide or narrow while a group is open.
{
  const page = await start({}, { phone: true });
  await page.press("tab-settings");
  await page.press("settings-phone");
  await page.press("pp-new-key");
  await page.widen(true);
  assert.ok(page.$("pp-replace").shown);
  assert.equal(page.asked("/api/phone-access").length, 1, "the page stays as it was");
  await page.widen(false);
  await page.press("root-back");
  await page.press("settings-exercises");
  await page.widen(true);
  assert.deepEqual([...place(page), openGroup(page), page.$("settings-list").shown], [...settings, "exercises", true]);
  await page.widen(false);
  assert.deepEqual([...place(page), openGroup(page), page.$("settings-list").shown], [...group("Exercises"), "exercises", false]);
}

// Places that an older version saved still open, under the names of today. Settings opened from an exercise starts at Exercises.
for (const [source, name, open] of [
  ["account", "Accounts", "accounts"], ["puzzles", "Exercises", "exercises"], ["system", "Engine and AI", "engine"],
  ["coaching", "Coaching", "coaching"], ["phone", "Phone", "phone"], ["about", "About", "about"],
]) {
  const entry = () => old("now", { root: "settings", kind: "settings", source, parent: "gone" });
  const phone = await start({}, { phone: true, entry: entry() });
  assert.deepEqual([...place(phone), openGroup(phone)], [...group(name), open]);
  assert.deepEqual(back(phone), ["Settings", "Back to Settings"]);
  const laptop = await start({}, { entry: entry() });
  assert.deepEqual([...place(laptop), openGroup(laptop)], [...settings, open]);
}
for (const [phone, open] of [[true, ""], [false, "accounts"]]) {
  const page = await start({}, { phone, entry: old("now", { root: "settings", kind: "settings", source: "progress" }) });
  assert.deepEqual([...place(page), openGroup(page)], [...settings, open]);
}
{
  const page = await start();
  await page.press(pick(page, "safety"));
  await page.press("tab-settings");
  assert.deepEqual([...place(page), openGroup(page)], [...settings, "exercises"]);
  await page.press("tab-games");
  await page.press("tab-settings");
  assert.equal(openGroup(page), "accounts");
  await page.press("tab-today");
  await page.press(pick(page, "safety"));
  page.api.navigate("settings", { source: "engine" });
  await page.pass(100);
  assert.equal(openGroup(page), "engine", "a link that names a group opens that one");
}

// --- what is saved, and when ---
const reasonLine = control => control.closest(".setting").querySelector(".set-reason");
const reason = control => text(reasonLine(control));
const wrong = control => reasonLine(control).classList.contains("error");
const button = input => input.closest("form").querySelector("button");
function word(input) {
  const { classList, disabled } = button(input), shown = text(button(input));
  assert.equal(classList.contains("saved"), ["Saved", "Removed"].includes(shown));
  return [shown, !disabled];
}
const sent = page => plain(page.asked("/api/settings").filter(Boolean));
// The browser reports the text while it is typed, and once more when the field is left.
function write(input, value) {
  input.focus();
  input.value = value;
  input.fire("input");
  input.fire("change");
}
async function enter(page, input) {
  assert.ok(input.closest("form").fire("submit").defaultPrevented, "the browser does not load a new page");
  await page.pass(100);
}
function turn(control, value) {
  if (typeof value === "boolean") control.checked = value;
  else control.value = value;
  control.fire("change");
}
async function choose(page, control, value) {
  turn(control, value);
  await page.pass(100);
}
async function openSettings(server, options) {
  const page = await start({ "/api/settings": server.answer }, options);
  await page.press("tab-settings");
  assert.deepEqual(sent(page), []);
  return page;
}
const elsewhere = { address: "http://192.0.2.7:8765/" };

// Every setting is sent alone, as soon as its switch or choice changes, and a text when its own Save is pressed. When that
// fails, a switch or choice goes back to what the server has, a text stays, and the reason stands beside it.
{
  const server = keeper({ player_elo: "1500", local_llm_api_key: "made-up" });
  const page = await openSettings(server);
  const { $ } = page;
  const saved = new Set();
  const shows = control => control.type === "checkbox" ? control.checked : control.value;
  for (const [id, value, patch] of [
    ["set-chesscom-sync", false, { chesscom_sync: false }],
    ["set-coach-ai-auto", true, { coach_ai_auto: true }],
    ["set-coach-ai-persist", false, { coach_ai_persist: false }],
    ["set-personalize", false, { personalize_history: false }],
    ["set-puzzle-animations", false, { puzzle_animations: false }],
    ["set-puzzle-auto-advance", true, { puzzle_auto_advance: true }],
    ["set-puzzle-interleave", false, { puzzle_mistake_interleave: false }],
    ["set-lan-access", true, { web_host: "0.0.0.0" }],
    ["set-lan-access", false, { web_host: "127.0.0.1" }],
    ["set-elo", "1800", { player_elo: "1800" }],
    ["set-profile-mode", "recent", { profile_recent: "100", profile_lifetime: "0" }],
    ["set-profile-mode", "all", { profile_recent: "0", profile_lifetime: "all" }],
    ["set-local-llm-key-header", "bearer", { local_llm_api_key_header: "bearer" }],
    ["set-anthropic-model", "claude-haiku-4-5", { anthropic_model: "claude-haiku-4-5" }],
  ]) {
    const control = $(id), before = shows(control);
    assert.notEqual(before, value, id);
    server.online = false;
    await choose(page, control, value);
    assert.deepEqual([shows(control), reason(control), wrong(control)], [before, "Could not save settings.", true], id);
    server.online = true;
    await choose(page, control, value);
    assert.deepEqual([shows(control), wrong(control)], [value, false], id);
    if (id !== "set-lan-access") assert.equal(reason(control), "", id);
    assert.deepEqual(sent(page), [patch, patch], id);
    Object.keys(patch).forEach(key => saved.add(key));
  }
  for (const [id, key, value] of [
    ["set-username", "username", "bea"], ["set-chesscom", "chesscom_username", "bea_c"], ["set-chesscom-sync-max", "chesscom_sync_max", "7"],
    ["set-aliases", "aliases", "other, chesscom:third"], ["set-token", "lichess_token", "made-up-token"],
    ["set-recent", "profile_recent", "60"], ["set-lifetime", "profile_lifetime", "300"], ["set-stockfish", "stockfish_path", "/made/up/other"],
    ["set-local-llm-url", "local_llm_base_url", "http://192.0.2.9:1"], ["set-local-llm-model", "local_llm_model", "made-up-model"],
    ["set-local-llm-key", "local_llm_api_key", "made-up-key"], ["set-anthropic-key", "anthropic_api_key", "made-up-claude"],
  ]) {
    const input = $(id), secret = input.type === "password";
    await enter(page, input);
    assert.deepEqual(sent(page), [], id + " has nothing to save yet");
    write(input, `  ${value} `);
    assert.deepEqual(word(input), ["Save", true], id);
    server.online = false;
    await enter(page, input);
    assert.deepEqual([input.value.trim(), ...word(input), reason(input)], [value, "Save", true, "Could not save settings."], id);
    server.online = true;
    await enter(page, input);
    assert.deepEqual([input.value, ...word(input), reason(input)], [secret ? "" : value, "Saved", false, ""], id);
    assert.deepEqual(sent(page), [{ [key]: value }, { [key]: value }], id);
    assert.equal(server.has[key], value);
    saved.add(key);
  }
  assert.deepEqual([...saved].sort(), Object.keys(kept).sort(), "every setting can be saved here");
}

// A refusal shows the words of the server.
for (const [id, value, refused] of [
  ["set-stockfish", "/made/up/wrong", "Stockfish not found or not executable at '/made/up/wrong'."],
  ["set-lan-access", true, "These settings can only be changed on the computer running the app: web_host"],
]) {
  const server = keeper();
  const page = await start({ "/api/settings": (url, body) => body ? { error: refused } : server.answer(url) });
  const { $ } = page;
  await page.press("tab-settings");
  if (value === true) await choose(page, $(id), value);
  else {
    write($(id), value);
    await enter(page, $(id));
    assert.deepEqual([$(id).value, ...word($(id))], [value, "Save", true]);
    assert.equal(text($("set-sf-status")), "Stockfish engine found ✓", "the engine that is in use");
  }
  assert.equal(reason($(id)), refused);
  assert.equal($("set-lan-access").checked, false);
  if (value === true) continue;
  write($(id), "/made/up");
  assert.equal(reason($(id)), "", "it was about the text before");
  await enter(page, $(id));
  assert.equal(reason($(id)), refused);
  await page.press("tab-games");
  await page.press("tab-settings");
  assert.deepEqual([$(id).value, ...word($(id)), reason($(id))], ["/made/up", "Save", true, ""], "a new visit starts without it");
}

// An answer that says nothing, or that the page cannot use, does not hold up the next change.
{
  let answer = keeper().answer;
  const page = await start({ "/api/settings": (url, body) => answer(url, body) });
  const { $ } = page;
  const box = $("set-puzzle-animations");
  await page.press("tab-settings");
  answer = () => ({ detail: "made up" });
  await choose(page, box, false);
  assert.deepEqual([box.checked, reason(box)], [true, "Could not save settings."]);
  answer = () => ({ settings: {} });
  await choose(page, $("set-puzzle-interleave"), false);
  answer = keeper().answer;
  await choose(page, box, false);
  assert.deepEqual([box.checked, reason(box)], [false, ""]);
}

// The field shows what the server made of the text. An emptied path is found again by the server.
{
  const server = keeper({ stockfish_path: "" });
  const page = await start({ "/api/settings"(url, body) {
    const answer = server.answer(url, body);
    if (body?.stockfish_path === "") answer.settings.stockfish_path = "/found/stockfish";
    return { ...answer, stockfish_ok: !!body };
  } });
  const { $ } = page;
  const path = $("set-stockfish");
  await page.press("tab-settings");
  assert.match(text($("set-sf-status")), /^Stockfish not found — analysis won't run/);
  server.has.stockfish_path = "/made/up/old";
  await page.press("tab-today");
  await page.press("tab-settings");
  write(path, "");
  assert.deepEqual(word(path), ["Save", true]);
  await enter(page, path);
  assert.deepEqual([path.value, ...word(path)], ["/found/stockfish", "Saved", false]);
  assert.equal(text($("set-sf-status")), "Stockfish engine found ✓");
}

// Changes are sent one after the other. The last one of a control counts, and an older answer does not turn it back.
{
  const server = keeper();
  const page = await openSettings(server);
  const { $ } = page;
  const box = $("set-puzzle-animations");
  let first = page.hold("/api/settings");
  turn(box, false);
  turn(box, true);
  turn($("set-personalize"), false);
  await settle();
  assert.deepEqual(sent(page), [{ puzzle_animations: false }]);
  let second = page.hold("/api/settings");
  await first();
  assert.equal(box.checked, true);
  assert.deepEqual(sent(page), [{ puzzle_animations: true }]);
  await second();
  await page.pass(100);
  assert.deepEqual(sent(page), [{ personalize_history: false }]);
  assert.deepEqual([box.checked, server.has.puzzle_animations, $("set-personalize").checked], [true, true, false]);

  first = page.hold("/api/settings");
  turn(box, false);
  await settle();
  turn(box, true);
  server.online = false;
  await first();
  await page.pass(100);
  assert.deepEqual([box.checked, server.has.puzzle_animations], [false, false], "what the first change left on the server");
  assert.equal(reason(box), "Could not save settings.");
  server.online = true;
  await choose(page, box, true);
  assert.equal(reason(box), "");

  const name = $("set-chesscom");
  write(name, "bea");
  first = page.hold("/api/settings");
  name.closest("form").fire("submit");
  await settle();
  assert.deepEqual(word(name), ["Saving…", false]);
  write(name, "beatrix");
  await first();
  await page.pass(100);
  assert.deepEqual([name.value, ...word(name), server.has.chesscom_username], ["beatrix", "Save", true, "bea"]);
  first = page.hold("/api/settings");
  name.closest("form").fire("submit");
  write(name, "cleo");
  name.closest("form").fire("submit");
  await settle();
  second = page.hold("/api/settings");
  await first();
  assert.deepEqual([name.value, ...word(name)], ["cleo", "Saving…", false]);
  await second();
  assert.deepEqual([name.value, ...word(name), server.has.chesscom_username], ["cleo", "Saved", false, "cleo"]);
  write(name, "beatrix");
  await enter(page, name);
  assert.deepEqual([server.has.chesscom_username, ...word(name)], ["beatrix", "Saved", false]);
  write(name, "bea");
  assert.deepEqual(word(name), ["Save", true]);
  write(name, " beatrix ");
  assert.deepEqual(word(name), ["Save", false], "the name that is stored");
}

// Text that was typed and not saved waits in its field through other groups and tabs, a typed key in the field alone.
// Everything else shows what the server has now.
{
  const server = keeper(), saved = {};
  const page = await openSettings(server, { saved });
  const { $, document, history } = page;
  const name = $("set-username"), key = $("set-anthropic-key");
  write(name, "typed");
  await page.press("settings-engine");
  write(key, "typed-key");
  await page.press("settings-accounts");
  assert.deepEqual([name.value, ...word(name)], ["typed", "Save", true]);
  await page.press("tab-today");
  Object.assign(server.has, { username: "bea", aliases: "other", puzzle_animations: false });
  await page.press("tab-settings");
  assert.deepEqual([name.value, ...word(name)], ["typed", "Save", true]);
  assert.deepEqual([key.value, ...word(key)], ["typed-key", "Save", true]);
  assert.deepEqual([$("set-aliases").value, $("set-puzzle-animations").checked], ["other", false]);
  assert.doesNotMatch(JSON.stringify([saved, history.state, document.inside.map(el => el.attributes)]), /typed-key/);
  server.has.username = "typed";
  await page.press("tab-games");
  await page.press("tab-settings");
  assert.deepEqual([name.value, ...word(name)], ["typed", "Save", false], "it was saved somewhere else");
  assert.deepEqual(sent(page), []);
}

// Save is switched off while it saves. The field beside it then takes the focus from it, whether the text is saved in the end or
// not. On a touch screen that would open the keyboard, so there it does not. A line that is only heard repeats the word of the
// button after each save.
const said = ({ $ }) => text($("set-saved"));
for (const [touch, wide] of [[false, true], [false, false], [true, false], [true, true]]) {
  const server = keeper();
  const page = await openSettings(server, { phone: touch });
  const { $, document } = page;
  await page.widen(wide);
  await page.press("settings-accounts");
  const name = $("set-chesscom"), left = touch ? "BODY" : "set-chesscom";
  const holder = () => focused(page) || document.activeElement.tagName;
  let how;
  name.focus = function (options) {
    how = options && plain(options);
    El.prototype.focus.call(this, options);
  };
  assert.ok($("set-saved").shown);
  assert.equal(said(page), "");
  const byMouse = () => page.press(button(name));
  const byKey = async () => {
    button(name).focus();
    await page.key(" ");
    await page.pass(100);
  };
  for (const [press, value] of [[byMouse, "bea"], [byKey, "cleo"], [byMouse, "dora"]]) {
    write(name, value);
    for (const [online, ...outcome] of [[false, "Save", true, "Could not save settings.", ""], [true, "Saved", false, "", "Saved"]]) {
      server.online = online;
      const arrive = page.hold("/api/settings");
      await press();
      assert.deepEqual([...word(name), reason(name), said(page), holder()], ["Saving…", false, "", "", left], "the word before is gone");
      await arrive();
      assert.deepEqual([...word(name), reason(name), said(page), holder()], [...outcome, left]);
      assert.deepEqual(how, touch ? undefined : { preventScroll: true });
    }
  }
  write(name, "emma");
  await enter(page, name);
  assert.deepEqual([...word(name), holder(), said(page)], ["Saved", false, "set-chesscom", "Saved"], "Enter leaves it in the field");
  $("set-chesscom-sync").focus();
  await choose(page, $("set-chesscom-sync"), false);
  assert.deepEqual([server.has.chesscom_sync, said(page), holder()], [false, "", "set-chesscom-sync"], "a switch is heard by itself");
}
{
  const server = keeper({ lichess_token: "made-up-secret" });
  const page = await openSettings(server);
  const { $ } = page;
  const token = $("set-token"), name = $("set-username");
  token.focus();
  await page.key("Backspace");
  server.online = false;
  await page.press(button(token));
  assert.deepEqual([...word(token), reason(token), said(page)], ["Saved", false, "Could not save settings.", ""], "the key is still there");
  server.online = true;
  assert.equal(focused(page), "set-token");
  await page.key("Backspace");
  await page.press(button(token));
  assert.deepEqual([...word(token), focused(page), said(page)], ["Removed", false, "set-token", "Removed"]);

  write(name, "bea");
  let arrive = page.hold("/api/settings");
  await page.press(button(name));
  turn($("set-chesscom-sync"), false);
  await arrive();
  await page.pass(100);
  assert.deepEqual([server.has.chesscom_sync, said(page)], [false, "Saved"], "a switch does not cut the word off");
  write(name, "cleo");
  arrive = page.hold("/api/settings");
  await page.press(button(name));
  write(name, "dora");
  button(name).focus();
  await arrive();
  assert.deepEqual([server.has.username, ...word(name), said(page)], ["cleo", "Save", true, ""], "there is something new to save");
  assert.equal(page.document.activeElement === button(name), true, "it can be pressed at once");
  write(token, "made-up");
  arrive = page.hold("/api/settings");
  await page.press(button(token));
  write(token, "");
  await arrive();
  assert.deepEqual([...word(token), said(page)], ["Saved", false, "Saved"]);
  for (const id of ["set-elo", "set-profile-mode", "set-anthropic-model"]) {
    const control = $(id);
    await choose(page, control, { "set-elo": "1800", "set-profile-mode": "all", "set-anthropic-model": "claude-haiku-4-5" }[id]);
    assert.deepEqual([sent(page).length > 0, said(page)], [true, ""], id);
  }

  await page.press(button(name));
  assert.equal(said(page), "Saved");
  await page.press("tab-games");
  await page.press("tab-settings");
  assert.equal(said(page), "", "it is not said again on the next visit");
  write(name, "emma");
  arrive = page.hold("/api/settings");
  await page.press(button(name));
  await page.press("tab-games");
  await page.press("tab-settings");
  await arrive();
  await page.pass(100);
  assert.deepEqual([server.has.username, $("settings-form").shown, said(page)], ["emma", true, ""]);
}
{
  const page = await openSettings(keeper(), { phone: true });
  const name = page.$("set-username");
  await page.press("settings-accounts");
  write(name, "bea");
  await page.press(button(name));
  assert.equal(said(page), "Saved");
  await page.press("root-back");
  await page.press("settings-engine");
  assert.equal(said(page), "", "the next group does not bring it back");
}

// A stored key never comes to the page. An empty field removes it only on the computer itself, and only after the field was changed.
// There the field says how.
for (const [id, key] of [["set-token", "lichess_token"], ["set-local-llm-key", "local_llm_api_key"], ["set-anthropic-key", "anthropic_api_key"]]) {
  for (const away of [false, true]) {
    const server = keeper({ [key]: "made-up-secret" }, away);
    const page = await openSettings(server, away ? elsewhere : {});
    const { $, document } = page;
    const field = $(id), empty = ["", away ? "Saved" : "Saved (Backspace removes it)", "Saved", false];
    const shows = () => [field.value, field.placeholder, ...word(field)];
    const everything = () => JSON.stringify(document.inside.map(el => [el.attributes, el.typed])) + text(document);
    assert.deepEqual(shows(), empty);
    assert.doesNotMatch(everything(), /made-up-secret/);
    await enter(page, field);
    assert.deepEqual(sent(page), []);
    write(field, "x");
    write(field, "");
    assert.deepEqual(word(field), away ? ["Saved", false] : ["Remove", true]);
    await page.press("tab-games");
    await page.press("tab-settings");
    assert.deepEqual(shows(), empty, "it is not left ready to be removed");
    await enter(page, field);
    assert.deepEqual([sent(page), server.has[key]], [[], "made-up-secret"]);

    field.fire("keydown", { key: "Backspace" });
    await enter(page, field);
    assert.deepEqual(sent(page), away ? [] : [{ [key]: "" }]);
    assert.deepEqual(shows(), away ? empty : ["", "", "Removed", false]);
    write(field, "another-secret");
    assert.deepEqual(word(field), ["Save", true]);
    await enter(page, field);
    assert.equal(server.has[key], "another-secret");
    assert.deepEqual(shows(), empty);
    assert.doesNotMatch(everything(), /another-secret/);
  }
}
{
  const page = await openSettings(keeper());
  const { $ } = page;
  const field = $("set-token");
  assert.deepEqual([field.value, field.placeholder, ...word(field)], ["", "", "Save", false]);
  field.fire("keydown", { key: "Delete" });
  assert.deepEqual(word(field), ["Save", false], "there is no key to remove");
  write($("set-username"), "");
  await enter(page, $("set-username"));
  assert.deepEqual([$("set-username").value, ...word($("set-username"))], ["", "Saved", false], "an empty text is a value like any other");
}
{
  const page = await openSettings(keeper({ lichess_token: "made-up-secret" }));
  const field = page.$("set-token");
  field.fire("keydown", { key: "Tab" });
  assert.deepEqual(word(field), ["Saved", false], "going through the fields offers nothing");
}

// How strict: by the rating of the game, or by the slider, which is sent when it is let go.
{
  const server = keeper();
  const page = await openSettings(server);
  const { $ } = page;
  const pressed = () => ["set-skill-own", "set-skill-auto"].filter(id => $(id).getAttribute("aria-pressed") === "true").join();
  await page.press("settings-coaching");
  assert.deepEqual([pressed(), $("skill-manual").shown, $("skill-auto").shown], ["set-skill-auto", false, true]);
  const arrive = page.hold("/api/settings");
  await page.press("set-skill-own");
  assert.deepEqual([pressed(), $("skill-manual").shown, $("skill-auto").shown], ["set-skill-own", true, false], "at once");
  await arrive();
  assert.deepEqual([pressed(), $("skill-manual").shown, $("skill-auto").shown], ["set-skill-own", true, false]);
  assert.deepEqual(sent(page), [{ player_elo: "1200" }]);
  $("set-elo").value = "1800";
  $("set-elo").fire("input");
  assert.equal(text($("set-elo-label")), "Advanced · ~1800 Elo");
  assert.deepEqual(sent(page), []);
  await choose(page, $("set-elo"), "1850");
  assert.deepEqual(sent(page), [{ player_elo: "1850" }]);
  await page.press("set-skill-auto");
  await page.press("set-skill-own");
  assert.deepEqual(sent(page), [{ player_elo: "" }, { player_elo: "1850" }], "the slider stays where it was");
  server.online = false;
  await page.press("set-skill-auto");
  assert.deepEqual([pressed(), $("skill-manual").shown, reason($("set-elo"))], ["set-skill-own", true, "Could not save settings."]);
  await choose(page, $("set-elo"), "2400");
  assert.deepEqual([$("set-elo").value, text($("set-elo-label"))], ["1850", "Advanced · ~1850 Elo"]);
  sent(page);
  await page.press("set-skill-own");
  assert.deepEqual(sent(page), [], "it is the open one already");
}

// Coaching memory: each choice saves its two windows. Custom opens the fields for them and saves nothing by itself.
{
  const server = keeper();
  const page = await openSettings(server);
  const { $ } = page;
  const mode = $("set-profile-mode"), recent = $("set-recent");
  await page.press("settings-coaching");
  assert.deepEqual([mode.value, recent.shown], ["balanced", false]);
  assert.match(text($("set-profile-hint")), /^Coaches on your last 100 games/);
  await choose(page, mode, "custom");
  assert.deepEqual([recent.shown, recent.value, $("set-lifetime").value], [true, "100", "all"]);
  assert.match(text($("set-profile-hint")), /^Using your own window sizes/);
  assert.deepEqual(sent(page), []);
  write(recent, "60");
  await page.press("tab-games");
  await page.press("tab-settings");
  assert.deepEqual([mode.value, recent.value, ...word(recent)], ["custom", "60", "Save", true]);
  await page.press("settings-coaching");
  await enter(page, recent);
  assert.deepEqual([sent(page), mode.value, recent.shown], [[{ profile_recent: "60" }], "custom", true]);
  write(recent, "100");
  await enter(page, recent);
  assert.deepEqual([mode.value, recent.shown, ...word(recent)], ["custom", true, "Saved", false], "the field does not vanish under the hand");
  write(recent, "60");
  await enter(page, recent);
  sent(page);
  server.online = false;
  await choose(page, mode, "all");
  assert.deepEqual([mode.value, recent.shown, recent.value], ["custom", true, "60"]);
  server.online = true;
  write(recent, "70");
  await choose(page, mode, "all");
  assert.deepEqual([mode.value, recent.shown, recent.value, server.has.profile_recent], ["all", false, "0", "0"]);
}

// The field for all-time games takes its value with spaces around it: a phone puts one after a word that it completes. They are
// not sent.
{
  const server = keeper({ profile_lifetime: "300" });
  const page = await openSettings(server);
  const field = page.$("set-lifetime");
  const taken = value => new RegExp(`^(?:${field.getAttribute("pattern")})$`, "v").test(value);
  for (const value of ["all", "ALL", "0", "300", "all ", " All", "  300 "]) assert.ok(taken(value), `"${value}"`);
  for (const value of [" ", "al l", "all 300", "3 0", "-1", "1.5", "none", "allx"]) assert.ok(!taken(value), `"${value}"`);
  write(field, "all ");
  await enter(page, field);
  assert.deepEqual([sent(page), field.value, ...word(field)], [[{ profile_lifetime: "all" }], "all", "Saved", false]);
}

// The number of games to check belongs to the switch above it, and the way to send a key to a key.
{
  const server = keeper();
  const page = await openSettings(server);
  const { $ } = page;
  assert.ok($("set-chesscom-sync-max").shown);
  await choose(page, $("set-chesscom-sync"), false);
  assert.equal($("set-chesscom-sync-max").shown, false);
  server.online = false;
  turn($("set-chesscom-sync"), true);
  assert.ok($("set-chesscom-sync-max").shown);
  await page.pass(100);
  assert.equal($("set-chesscom-sync-max").shown, false);
  server.online = true;

  await page.press("settings-engine");
  const header = $("set-local-llm-key-header"), key = $("set-local-llm-key");
  assert.equal(header.shown, false);
  key.value = "typed";
  key.fire("input");
  assert.ok(header.shown, "while it is typed");
  write(key, "");
  assert.equal(header.shown, false);
  server.has.local_llm_api_key = "made-up";
  server.has.local_llm_api_key_header = "x-made-up";
  server.has.anthropic_model = "claude-made-up";
  await page.press("tab-games");
  await page.press("tab-settings");
  await page.press("settings-engine");
  assert.ok(header.shown, "there is a key");
  assert.equal(header.value, "x-made-up");
  assert.deepEqual([header, $("set-anthropic-model")].map(list => text(list.options.at(-1))),
    ["x-made-up (custom)", "claude-made-up (custom)"], "a value that the page does not know stays");
}
{
  const page = await openSettings(keeper({ anthropic_model: "", web_host: " LocalHost " }));
  const model = page.$("set-anthropic-model");
  assert.equal(model.value, model.options[0].value);
  assert.doesNotMatch(text(model), /custom/);
  assert.equal(page.$("set-lan-access").checked, false);
}

// The line below says which AI answers now. It follows what is saved, not what is typed.
{
  const page = await openSettings(keeper());
  const { $ } = page;
  const now = () => text($("set-ai-backend"));
  assert.match(now(), /^Now using: your Claude subscription/);
  write($("set-anthropic-key"), "made-up");
  assert.match(now(), /^Now using: your Claude subscription/);
  await enter(page, $("set-anthropic-key"));
  assert.match(now(), /^Now using: the Anthropic API with your key/);
  write($("set-local-llm-url"), "http://192.0.2.9:1");
  await enter(page, $("set-local-llm-url"));
  assert.match(now(), /^Now using: your own model at the address above\. It takes precedence/);
}

// What hangs on a value happens after that value was saved, and only then.
{
  const server = keeper();
  const page = await openSettings(server);
  const { $ } = page;
  const live = () => plain(Object.values(page.api.live()));
  assert.deepEqual(live(), [false, true, true, true, false]);
  page.asked("/api/history");
  const expected = live();
  for (const [id, value, at] of [
    ["set-personalize", false, 1], ["set-chesscom-sync", false, 2], ["set-puzzle-animations", false, 3],
    ["set-coach-ai-auto", true, 0], ["set-puzzle-auto-advance", true, 4],
  ]) {
    await choose(page, $(id), value);
    expected[at] = value;
    assert.deepEqual(live(), expected, id);
  }
  assert.equal(page.asked("/api/history").length, 0);
  for (const [id, name, names] of [["set-chesscom", "cleo", ["", "cleo"]], ["set-username", "bea", ["bea", "cleo"]], ["set-aliases", "dora", ["bea", "cleo"]]]) {
    write($(id), name);
    await enter(page, $(id));
    assert.equal(page.asked("/api/history").length, 1, id);
    assert.deepEqual([$("lichess-user").placeholder, $("chesscom-user").placeholder], names, id);
  }
  server.online = false;
  write($("set-username"), "cleo");
  await enter(page, $("set-username"));
  assert.equal(page.asked("/api/history").length, 0);
  assert.equal($("lichess-user").placeholder, "bea");

  server.online = true;
  page.api.navigate("games", { source: "add" });
  await page.pass(100);
  $("lichess-user").value = "cleo";
  $("lichess-user").fire("input");
  assert.equal(text($("set-as-me")), "Set as my account");
  await page.press("tab-settings");
  const arrive = page.hold("/api/settings");
  await enter(page, $("set-username"));
  await page.press("tab-games");
  assert.equal(text($("set-as-me")), "Set as my account");
  await arrive();
  assert.equal(text($("set-as-me")), "✓ This is your account");
}

// It says when the values cannot be read, and tries again.
{
  const server = keeper();
  server.online = false;
  const page = await start({ "/api/settings": (url, body) => server.online ? server.answer(url, body) : never });
  const { $ } = page;
  await page.press("tab-settings");
  assert.equal(text($("settings-status")), "Could not load settings.");
  assert.equal($("settings-form").shown, false);
  server.online = true;
  const arrive = page.hold("/api/settings");
  await page.press("settings-retry");
  assert.equal($("settings-retry").shown, false);
  assert.equal(text($("settings-status")), "Loading…");
  await arrive();
  assert.ok($("settings-form").shown);
  assert.equal($("settings-retry").shown, false);
  assert.equal(text($("settings-status")), "");
  assert.equal(focused(page), "root-title");
}
{
  const page = await start({ "/api/settings": { error: "broken" } });
  await page.press("tab-settings");
  assert.equal(text(page.$("settings-status")), "Could not load settings.", "an answer without settings must not empty the fields");
  assert.equal(page.$("settings-form").shown, false);
}

// An answer that comes after the page was left changes nothing on the next visit. What was still being saved is read afterwards.
{
  const changes = {}, server = keeper();
  const page = await start(Object.assign(changes, { "/api/settings": server.answer }));
  const { $ } = page;
  const again = async () => {
    await page.press("tab-games");
    await page.press("tab-settings");
  };
  const late = page.hold("/api/settings");
  await page.press("tab-settings");
  await again();
  write($("set-username"), "typed");
  $("set-aliases").value = $("set-aliases").defaultValue = "made up here";
  await late();
  assert.deepEqual([$("set-username").value, $("set-aliases").value], ["typed", "made up here"]);
  await again();
  assert.equal($("set-aliases").value, "");

  const saved = page.hold("/api/settings");
  $("set-username").closest("form").fire("submit");
  turn($("set-lan-access"), true);
  await settle();
  await again();
  assert.equal(text($("settings-status")), "Loading…");
  await saved();
  await page.pass(100);
  assert.deepEqual([$("set-username").value, ...word($("set-username"))], ["typed", "Save", false]);
  assert.deepEqual([$("set-lan-access").checked, server.has.web_host], [true, "0.0.0.0"]);

  for (const [id, status, url, answer] of [
    ["set-check-update", "set-update-status", "/api/update-check?force=1", { latest: "9.9.9", update_available: true }],
    ["set-ollama-detect", "set-ollama-status", "/api/ollama/models", { ok: true, base_url: "http://192.0.2.9:1", models: ["made-up"] }],
    ["set-ollama-detect", "set-ollama-status", "/api/ollama/models", never],
  ]) {
    changes[url.split("?")[0]] = answer;
    const lost = page.hold(url);
    $(id).click();
    await again();
    await lost();
    assert.equal(text($(status)), "", url);
    assert.deepEqual([$("set-local-llm-url").value, $("set-local-llm-model").value], ["", ""]);
    assert.equal($(id).disabled, false);
  }
}

// Detect models fills in the address and a model. Each is then saved with its own button.
{
  const page = await start({ "/api/ollama/models": { ok: true, base_url: "http://192.0.2.9:1", models: ["made-up-a", "made-up-b"] } });
  const { $ } = page;
  await page.press("tab-settings");
  await page.press("settings-engine");
  assert.equal($("set-ollama-model-select").shown, false);
  await page.press("set-ollama-detect");
  assert.equal(text($("set-ollama-status")), "Found 2 models ✓ — pick one, then save the address and the model.");
  assert.deepEqual([$("set-local-llm-url").value, ...word($("set-local-llm-url"))], ["http://192.0.2.9:1", "Save", true]);
  assert.deepEqual([$("set-local-llm-model").value, ...word($("set-local-llm-model"))], ["made-up-a", "Save", true]);
  await choose(page, $("set-ollama-model-select"), "made-up-b");
  assert.deepEqual([$("set-local-llm-model").value, ...word($("set-local-llm-model"))], ["made-up-b", "Save", true]);
  write($("set-local-llm-url"), "http://192.0.2.9:2");
  await page.press("set-ollama-detect");
  assert.ok($("set-ollama-model-select").shown);
  assert.deepEqual(["set-ollama-model-select", "set-local-llm-model", "set-local-llm-url"].map(id => $(id).value),
    ["made-up-b", "made-up-b", "http://192.0.2.9:2"], "what was chosen and typed stays");
  assert.deepEqual(sent(page), []);
  await page.press("tab-games");
  await page.press("tab-settings");
  await page.press("settings-engine");
  assert.equal($("set-ollama-model-select").shown, false);
  assert.equal($("set-local-llm-model").value, "made-up-b");
}
// It asks for the address only while the field holds another one than the stored one. A model alone changes nothing.
{
  let models = ["made-up-a", "made-up-b"];
  const page = await start({
    "/api/settings": keeper({ local_llm_base_url: "http://192.0.2.9:1" }).answer,
    "/api/ollama/models": () => ({ ok: true, base_url: "http://192.0.2.9:1", models }),
  });
  const { $ } = page;
  const address = $("set-local-llm-url");
  const told = async () => {
    await page.press("set-ollama-detect");
    return text($("set-ollama-status"));
  };
  await page.press("tab-settings");
  await page.press("settings-engine");
  assert.equal(await told(), "Found 2 models ✓ — pick one and save it.");
  write(address, "");
  assert.equal(await told(), "Found 2 models ✓ — pick one and save it.", "it found the stored address again");
  write(address, "http://192.0.2.9:2");
  assert.equal(await told(), "Found 2 models ✓ — pick one, then save the address and the model.");
  models = ["made-up-a"];
  assert.equal(await told(), "Found 1 model ✓ — pick one, then save the address and the model.");
  await enter(page, address);
  write(address, " http://192.0.2.9:2 ");
  assert.equal(await told(), "Found 1 model ✓ — pick one and save it.");
}
{
  const page = await start({ "/api/ollama/models": { ok: true, base_url: "http://192.0.2.9:1", models: [] } });
  const { $ } = page;
  await page.press("tab-settings");
  await page.press("settings-engine");
  await page.press("set-ollama-detect");
  assert.equal($("set-ollama-model-select").shown, false);
  assert.match(text($("set-ollama-status")), /^The server is running but lists no models\./);
}

// The pairing code is read in the Phone group only, and gone from the page as soon as the group is left.
{
  const page = await start();
  const { $, document } = page;
  const secret = () => JSON.stringify([...$("phone-access").inside.map(el => el.attributes), text($("phone-access"))]);
  await page.press("tab-settings");
  assert.deepEqual(page.asked("/api/phone-access"), []);
  await page.press("settings-phone");
  assert.equal(page.asked("/api/phone-access").length, 1);
  assert.match(secret(), /made-up/);
  assert.match(text($("phone-access")), /http:\/\/192\.0\.2\.7:8765\//);
  assert.doesNotMatch(text($("phone-access")), /made-up/, "the key is in the code only");
  assert.equal(document.querySelector("#phone-access img").getAttribute("alt"), "QR code for http://192.0.2.7:8765/", "without the key");
  assert.equal(focused(page), "settings-phone");
  await page.press("settings-coaching");
  assert.equal(text($("phone-access")), "");
  assert.doesNotMatch(secret(), /made-up/);

  await page.press("settings-phone");
  await page.press("tab-games");
  assert.equal($("phone-access").childElementCount, 0);
  await page.press("tab-settings");
  assert.equal($("phone-access").childElementCount, 0);
  assert.equal(openGroup(page), "accounts");
  assert.equal(page.asked("/api/phone-access").length, 1, "opening Settings again does not ask for the code");

  await page.press("settings-phone");
  await page.press("tab-games");
  await page.back();
  assert.equal(openGroup(page), "phone");
  assert.match(secret(), /made-up/, "the way back to the group draws the code again");
}
{
  const page = await start({}, { phone: true });
  await page.press("tab-settings");
  assert.deepEqual(page.asked("/api/phone-access"), []);
  await page.press("settings-phone");
  assert.ok(page.document.querySelector("#phone-access img"));
  await page.press("root-back");
  assert.equal(page.$("phone-access").childElementCount, 0);
}

const noPhones = "Scan the code, or open the board again on a phone that is connected already. It will be remembered.";
for (const phone of [false, true]) {
  const path = "/api/phone-access/remember";
  let state = { remember: false, remembered: 0 }, failure;
  const page = await start({
    "/api/phone-access": () => ({ ...answers["/api/phone-access"], ...state }),
    [path](_, { on }) {
      if (failure) return failure;
      state = { remember: on, remembered: 0 };
      return { ok: true, ...state };
    },
  }, { phone });
  const { $, document, window } = page;
  await page.press("tab-settings");
  const box = $("set-remember");
  assert.ok(box && box.closest(".setting").hidden);
  const row = box.closest(".setting");
  const ready = page.hold("/api/phone-access");
  await page.press("settings-phone");
  assert.equal(row.shown, false);
  await ready();
  assert.deepEqual([box.shown, box.checked], [true, false]);
  const count = $("set-remember-count");
  assert.deepEqual([count.shown, text(count)], [true, ""]);
  const code = document.querySelector("#phone-access img");
  window.scrollY = 74;
  $("settings-body").scrollTop = 81;
  await page.press(box);
  assert.deepEqual(page.asked(path), [{ on: true }]);
  assert.ok(box.checked && text(row).includes(noPhones));
  assert.doesNotMatch(text(row), /No phone is remembered yet/);
  await page.press(box);
  assert.deepEqual(page.asked(path), [{ on: false }]);
  assert.ok(!box.checked && !text(row).includes(noPhones));
  assert.deepEqual([count.shown, text(count)], [true, ""]);
  for (const [answer, message] of [[never, "Could not save this."], [{ ok: false, error: "No router." }, "No router."]]) {
    failure = answer;
    await page.press(box);
    assert.deepEqual([box.checked, reason(box), reasonLine(box).classList.contains("error")], [false, message, true]);
    assert.deepEqual([focused(page), window.scrollY, $("settings-body").scrollTop], [box.id, 74, 81]);
    assert.ok(document.querySelector("#phone-access img") === code);
  }
  assert.deepEqual(sent(page), []);
  failure = null;
  const first = page.hold(path);
  await page.press(box);
  await page.press(box);
  await first();
  assert.deepEqual([box.checked, reason(box), focused(page)], [state.remember, "", box.id]);
  const late = page.hold(path);
  await page.press(box);
  await page.press(phone ? "root-back" : "settings-accounts");
  assert.equal(row.hidden, true);
  for (const [count, words] of [[1, "1 phone is remembered."], [2, "2 phones are remembered."]]) {
    state = { remember: true, remembered: count };
    await page.press("settings-phone");
    if (count === 1) await late();
    assert.ok(box.shown && box.checked && text(row).includes(words), words);
    await page.press(phone ? "root-back" : "settings-accounts");
  }
}

// Another press on the open Phone row reads it again, for example after the app has restarted. Only that press does: a new key
// that is being asked for stays when the page comes back to the group by itself.
{
  let access = { active: false, enabled: true, port: 8765, address: "http://192.0.2.7:8765", url: "http://192.0.2.7:8765" };
  const page = await start({ "/api/phone-access": () => access });
  const { $, document } = page;
  const asked = () => page.asked("/api/phone-access").length;
  await page.press("tab-settings");
  await page.press("settings-phone");
  assert.match(text($("phone-access")), /restart the app so your phone can connect/);
  assert.notEqual(text($("set-lan-connect")), "");
  assert.equal(asked(), 1);
  access = answers["/api/phone-access"];
  await page.press("settings-phone");
  assert.equal(asked(), 1);
  assert.ok(document.querySelector("#phone-access img"));
  assert.equal(text($("set-lan-connect")), "");
  assert.deepEqual([openGroup(page), focused(page)], ["phone", "settings-phone"]);

  await page.press("pp-new-key");
  for (const again of [
    () => page.api.navigate("settings", { source: "phone" }), () => page.press("tab-settings"),
    () => page.widen(false), () => page.widen(true),
  ]) {
    await again();
    await page.pass(100);
    assert.deepEqual([asked(), $("pp-replace").shown], [0, true]);
  }
  await page.press("settings-phone");
  assert.deepEqual([asked(), $("pp-replace").shown, focused(page)], [1, false, "settings-phone"]);

  page.asked("/api/settings");
  for (const row of document.querySelectorAll("#settings-list button")) {
    if (row.id === "settings-phone") continue;
    await page.press(row);
    const before = JSON.stringify(page.history.state);
    asked();
    await page.press(row);
    assert.deepEqual([asked(), page.asked("/api/settings").length, JSON.stringify(page.history.state)], [0, 0, before], row.id);
  }
}

// What it says when there is no code to show, or when it will stop.
for (const [access, words, broken] of [
  [never, /^Couldn't check right now\. Try again in a moment\.$/],
  [{ active: true, enabled: true }, /^This computer doesn't seem to be on a network right now\./],
  [{ ...answers["/api/phone-access"], enabled: false, restart_needed: true }, /Network access is switched off and stops after the next restart\./],
  [answers["/api/phone-access"], /http:\/\/192\.0\.2\.7:8765\//, true],
]) {
  const page = await start({ "/api/phone-access": access });
  if (broken) page.window.qrcode = () => { throw new Error("made up"); };
  await page.press("tab-settings");
  await page.press("settings-phone");
  assert.match(text(page.$("phone-access")), words);
  assert.equal(page.document.querySelectorAll("#phone-access img").length, access.restart_needed ? 1 : 0);
  assert.equal(page.$("set-remember").shown, !!(access.active && access.url));
}

// A code that arrives after the group was left is not drawn, whichever part of it is late.
{
  const page = await start({ "/api/phone-access/new-key": { ok: true } });
  const { $, document, window } = page;
  await page.press("tab-settings");
  let late = page.hold("/api/phone-access");
  await page.press("settings-phone");
  await page.press("settings-about");
  await late();
  assert.equal($("phone-access").childElementCount, 0);

  const { qrcode } = window;
  delete window.qrcode;
  await page.press("settings-phone");
  await page.press("tab-today");
  window.qrcode = qrcode;
  document.head.querySelector("script").onload();
  await settle();
  assert.equal($("phone-access").childElementCount, 0);

  await page.press("tab-settings");
  await page.press("settings-phone");
  await page.press("pp-new-key");
  late = page.hold("/api/phone-access/new-key");
  await page.press("pp-replace-key");
  await page.press("settings-about");
  page.asked("/api/phone-access");
  await late();
  assert.deepEqual(page.asked("/api/phone-access"), []);
  assert.equal($("phone-access").childElementCount, 0);

  await page.press("settings-phone");
  await page.press("pp-new-key");
  late = page.hold("/api/phone-access");
  await page.press("pp-replace-key");
  await page.press("settings-about");
  await page.press("settings-phone");
  await late();
  assert.equal(focused(page), "settings-phone", "a late answer does not take the focus");
}

// Letting other devices in is a setting: the page says that the app has to restart, and draws the code when it has.
{
  let access = { active: false, enabled: false, url: "http://192.0.2.7:8765", address: "http://192.0.2.7:8765" };
  const server = keeper();
  const page = await start({
    "/api/phone-access": () => access,
    "/api/settings"(url, body) {
      if (body && server.online) access = { ...access, enabled: body.web_host === "0.0.0.0" };
      return server.answer(url, body);
    },
  });
  const { $, document } = page;
  const box = $("set-lan-access");
  await page.press("tab-settings");
  await page.press("settings-phone");
  assert.equal(text($("phone-access")), "Phone access is off.");
  assert.equal($("set-remember").shown, false);
  assert.equal(text($("set-lan-connect")), "");
  server.online = false;
  await choose(page, box, true);
  assert.deepEqual([box.checked, reason(box)], [false, "Could not save settings."]);
  assert.equal(text($("phone-access")), "Phone access is off.");
  server.online = true;
  await choose(page, box, true);
  assert.deepEqual(sent(page), [{ web_host: "0.0.0.0" }, { web_host: "0.0.0.0" }]);
  assert.equal(reason(box), "Saved. Restart the app for the network-access change to take effect.");
  assert.match(text($("phone-access")), /restart the app so your phone can connect/);
  assert.equal($("set-remember").shown, false);
  assert.equal(text($("set-lan-connect")), "Once restarted, on a phone or tablet on the same Wi-Fi scan the QR code under Settings → Phone " +
    "(the board is at http://192.0.2.7:8765; a phone that is not remembered must scan the code first).");
  await choose(page, box, false);
  assert.equal(text($("phone-access")), "Phone access is off.");
  assert.equal(text($("set-lan-connect")), "");
  await page.press("settings-accounts");
  page.asked("/api/phone-access");
  await choose(page, box, true);
  assert.deepEqual(page.asked("/api/phone-access"), [], "the code is not read for a group that is not open");

  access = { ...access, active: true, url: "http://192.0.2.7:8765/?key=made-up" };
  await page.press("settings-phone");
  assert.ok(document.querySelector("#phone-access img"));
  assert.equal(text($("set-lan-connect")), "");
}

// A new key asks once more, because every phone has to scan again. Then it replaces the code.
{
  let access = { ...answers["/api/phone-access"], url: "http://192.0.2.7:8765/?key=first", remember: true, remembered: 2 };
  let answer = never;
  const page = await start({
    "/api/phone-access": () => access,
    "/api/phone-access/new-key"() {
      if (answer.ok) access = { ...access, url: access.url.replace("first", "second"), remembered: 0 };
      return answer;
    },
  });
  const { $, document } = page;
  const code = () => document.querySelector("#phone-access img").getAttribute("src");
  const asked = () => page.asked("/api/phone-access/new-key").length;
  await page.press("tab-settings");
  await page.press("settings-phone");
  assert.match(code(), /first/);
  assert.equal($("pp-replace").shown, false);
  await page.press("pp-new-key");
  assert.equal(asked(), 0);
  assert.match(text($("pp-replace")), /^Phones that are connected now have to scan again\./);
  assert.deepEqual([$("pp-new-key").shown, focused(page)], [false, "pp-cancel-key"]);
  await page.press("pp-cancel-key");
  assert.deepEqual([$("pp-replace").shown, focused(page), asked()], [false, "pp-new-key", 0]);

  for (const [given, words] of [[never, "Could not make a new key."], [{ ok: false, error: "Made-up reason." }, "Made-up reason."]]) {
    answer = given;
    await page.press("pp-new-key");
    await page.press("pp-replace-key");
    assert.equal(asked(), 1);
    assert.equal(text($("pp-key-state")), words);
    assert.deepEqual([text($("pp-replace-key")), $("pp-replace-key").disabled], ["New key", false]);
    assert.match(code(), /first/);
    const arrive = page.hold("/api/phone-access/new-key");
    await page.press("pp-replace-key");
    assert.equal(text($("pp-key-state")), "", "it tries again");
    await arrive();
    assert.equal(text($("pp-key-state")), words);
    asked();
    await page.press("pp-cancel-key");
    assert.equal(text($("pp-key-state")), "");
  }
  answer = { ok: true };
  await page.press("pp-new-key");
  const arrive = page.hold("/api/phone-access/new-key");
  await page.press("pp-replace-key");
  assert.deepEqual([text($("pp-replace-key")), $("pp-replace-key").disabled], ["Making a new key…", true]);
  await arrive();
  await page.pass(100);
  assert.match(code(), /second/);
  assert.ok($("set-remember").checked && text($("set-remember").closest(".setting")).includes(noPhones));
  assert.deepEqual([$("pp-replace").shown, focused(page)], [false, "pp-new-key"]);
}

// Another device can change everything but what only the computer may change. There it reads where to do that.
{
  const server = keeper({ local_llm_api_key: "made-up", web_host: "0.0.0.0" }, true);
  const page = await openSettings(server, { ...elsewhere, phone: true });
  const { $ } = page;
  const there = "Change this on your computer.";
  await page.press("settings-engine");
  for (const id of ["set-stockfish", "set-local-llm-url", "set-local-llm-key-header"]) {
    assert.equal($(id).shown, false, id);
    assert.deepEqual($(id).closest(".setting").querySelectorAll(".set-elsewhere").filter(note => note.shown).map(text), [there], id);
  }
  assert.equal($("set-ollama-detect").shown, false);
  assert.ok($("set-local-llm-model").shown && $("set-anthropic-key").shown && $("set-anthropic-model").shown);
  await page.press("root-back");
  await page.press("settings-phone");
  assert.equal($("set-lan-access").shown, false);
  assert.equal($("set-remember").closest(".setting").shown, false);
  assert.match(text($("set-lan-access").closest(".setting")), new RegExp(there));
  assert.equal(text($("phone-access")), "", "it says so once");
  assert.deepEqual(page.asked("/api/phone-access"), []);
  await page.press("root-back");
  await page.press("settings-exercises");
  await choose(page, $("set-puzzle-animations"), false);
  assert.deepEqual(sent(page), [{ puzzle_animations: false }]);
  assert.doesNotMatch(text($("settings-form").querySelector('[data-panel="accounts"]')), new RegExp(there));
}
{
  const page = await openSettings(keeper());
  assert.equal(page.document.querySelectorAll(".set-elsewhere").filter(note => !note.hidden).length, 0, "this is the computer");
}

// What is hidden there is switched off as well. The words of a hidden switch still stand there, and a tap on them does nothing.
for (const away of [true, false]) {
  const server = keeper({ local_llm_api_key: "made-up", stockfish_path: "/made/up/old" }, away);
  const page = await openSettings(server, away ? elsewhere : {});
  const { $, document } = page;
  const fields = ["set-stockfish", "set-local-llm-url"].map($), box = $("set-lan-access"), detect = $("set-ollama-detect");
  const controls = [box, ...fields.flatMap(field => [field, button(field)]), detect, $("set-local-llm-key-header")];
  const hidden = document.querySelectorAll("#settings-form input, #settings-form select, #settings-form button").filter(el => el.hidden);
  assert.equal(hidden.length, away ? controls.length : 0);
  assert.ok(hidden.every(el => controls.includes(el)));
  assert.deepEqual(controls.map(el => el.disabled), controls.map(el => away || fields.some(field => button(field) === el)));

  box.closest("label").click();
  await page.pass(100);
  assert.deepEqual([sent(page), box.checked, reason(box) !== ""], away ? [[], false, false] : [[{ web_host: "0.0.0.0" }], true, true]);
  for (const field of fields) {
    write(field, "/made/up/new");
    assert.deepEqual(word(field), ["Save", !away], "typing does not switch it on again");
    button(field).click();
    await enter(page, field);
    assert.deepEqual([sent(page).length, server.has[field.dataset.setting] === "/made/up/new"], [away ? 0 : 1, !away], field.id);
  }
  await page.press("tab-games");
  await page.press("tab-settings");
  assert.deepEqual(fields.map(field => word(field)[1]), [false, false]);
  detect.click();
  await page.pass(100);
  assert.equal(page.asked("/api/ollama/models?url=%2Fmade%2Fup%2Fnew").length, away ? 0 : 1);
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
