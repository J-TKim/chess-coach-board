import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("../../frontend/main.js", import.meta.url), "utf8");
const html = readFileSync(new URL("../../frontend/index.html", import.meta.url), "utf8");
const training = readFileSync(new URL("../../frontend/training.js", import.meta.url), "utf8");
const exercises = runInNewContext(training.match(/export const exercises = (\[[^]*?\n\]);/)[1]);
const refresh = source.match(/(?:async )?function (?:refreshDrillProgress|validWeekDay|renderWeek|paintWeekDay|setTodayDate|nextDayHint|refreshDayIfStale|scheduleDayHint)\([^]*?\n\}/g).join("\n");
const progress = training.match(/function (?:drillProgress|nextExercise)\([^]*?\n\}/g).join("\n");
const start = "const startSource = " + source.match(/\$\("today-train"\)\.addEventListener\("click", (e => \{[^]*?\n  \})\);/)[1];
const noop = () => {};
const originalZone = process.env.TZ;
process.env.TZ = "Asia/Seoul";
let now = Date.parse("2026-12-16T00:43:00+09:00");
class Clock extends Date {
  constructor(...args) { super(...(args.length ? args : [now])); }
  static now() { return now; }
}
assert.equal(new Clock().getTimezoneOffset(), -540);
function launcher({ source, title }) {
  const label = {
    textContent: title, children: [],
    append(node) {
      this.children.push(node);
      node.parentNode = this;
      node.remove = () => this.children.splice(this.children.indexOf(node), 1);
    },
  };
  return { dataset: { source }, disabled: false, label };
}
// Deliberately vary the order so that even the first drill must be found by source.
const rows = exercises.map(launcher).reverse();
const bySource = Object.fromEntries(rows.map(row => [row.dataset.source, row]));
const trainingChoice = source => {
  const { title, kind } = exercises.find(item => item.source === source);
  return { source, title, kind, available: !bySource[source].disabled };
};
const picker = {
  addEventListener: noop,
  querySelector(selector) {
    const [, source] = selector.match(/^\[data-source="(\w+)"\] strong$/);
    return bySource[source].label;
  },
  querySelectorAll(selector) {
    assert.equal(selector, ".drill-status, .drill-progress");
    return rows.flatMap(row => row.label.children).filter(node => selector.split(", ").includes("." + node.className));
  },
};
const element = tag => ({
  tag, style: {}, dataset: {}, hidden: true, dateTime: "", children: [], text: "",
  set textContent(value) { this.text = String(value); this.children = []; },
  get textContent() { return this.text + this.children.map(child => child.textContent).join(""); },
  append(child) { this.children.push(child); },
  replaceChildren(...nodes) { this.children = nodes; },
  setAttribute(name, value) { this[name] = value; },
  hasAttribute(name) { return Object.hasOwn(this, name); },
  removeAttribute(name) { delete this[name]; },
  getClientRects() { return this.hidden ? [] : [{}]; },
  addEventListener(type, fn) { this["on" + type] = fn; },
});
function controls(document = {}) {
  const nodes = { "today-train": picker };
  return id => {
    if (!nodes[id]) {
      const node = nodes[id] = element();
      node.focus = () => { if (!node.disabled) document.activeElement = node; };
      const tag = html.match(new RegExp('<[^>]* id="' + id + '"[^>]*>'))?.[0];
      node.hidden = !tag || /\shidden\b/.test(tag);
      node.disabled = /\sdisabled\b/.test(tag);
    }
    return nodes[id];
  };
}
const heading = $ => [$("today-date").textContent, $("today-date").dateTime];
const tuesday = ["Tuesday, December 15", "2026-12-15"];
const $ = controls();
const route = { kind: "home" };
const pending = [];
const opened = [];
const streaks = [];
const renderDailyStreak = (...args) => streaks.push(args);
const { refreshDrillProgress: refreshProgress, startSource, nextExercise } = runInNewContext(
  [refresh, progress, start, "({ refreshDrillProgress, startSource, nextExercise })"].join("\n"), {
  $, route, Date: Clock, trainingEnabled: true, drillProgressGen: 0, dayStaleAt: 0, renderDailyStreak, exercises, trainingChoice,
  navigate: (kind, choice) => opened.push([kind, choice.source]),
  document: { createElement: tag => { assert.equal(tag, "span"); return {}; } },
  fetch: url => {
    assert.equal(url, "/api/puzzle/day");
    return new Promise(resolve => pending.push(resolve));
  },
});
const days = {
  day: "2026-12-15",
  scan: { done: 4, total: 10, clean: 3, text: "Today 4/10 · right first try 3/4" },
  safety: { done: 10, goal: 10, clean: 8, text: "Today 10/10 done · right first try 8/10" },
  goals: { endgame: 6, lines: 10, tactics: 9 },
  your_games: { done: 0, goal: 32, clean: 0, text: "Today 0/32" },
};
const withStreak = { ...days, daily_streak: 4, best_daily_streak: 9 };
const summary = (get = $) => get("today-summary").textContent;
function labels() {
  assert.equal(rows.length, 6, "One launcher per source, even after play");
  return Object.fromEntries(rows.filter(row => row.label.children.length).map(row => {
    const children = row.label.children;
    assert.equal(children.at(-1).className, "drill-status");
    if (children.length > 1) assert.equal(children[0].className, "drill-progress");
    return [row.dataset.source, children.map(node => node.textContent)];
  }));
}
// What comes next: the exercise that was started today, else the first one that is still open.
const next = (changes, empty) => nextExercise({ ...days, ...changes }, empty && new Set(empty))?.source ?? null;
const finished = { done: 10, goal: 10 };
assert.equal(next(), "scan");
assert.equal(next({ scan: { done: 0, total: 10 } }), "scan", "Nothing is started yet");
assert.equal(next({ scan: finished }), "lines");
assert.equal(next({ scan: finished, tactics: { done: 1, goal: 9 } }), "lichess", "The started one comes before the earlier one");
assert.equal(next({ scan: finished, tactics: { done: 0, goal: 9 } }), "lines", "A day without an answer is not started");
assert.equal(next({ tactics: { done: 1, goal: 9 } }), "scan", "Of two started ones the first");
assert.equal(next({}, ["scan", "lines"]), "lichess", "An exercise without a card is left out");
assert.equal(next({ scan: { done: 12, total: 10 }, goals: { lines: 0, endgame: 6 } }), "your_games", "No goal, no exercise");
assert.equal(next({ scan: finished, goals: {}, your_games: finished }), null);
bySource.your_games.disabled = bySource.endgame.disabled = true;
assert.equal(next({ scan: finished }, ["lines", "lichess"]), null, "Without the engine two exercises are left out");
bySource.your_games.disabled = bySource.endgame.disabled = false;
const { source: lead, title, kind, day: today, target } = nextExercise(days);
assert.deepEqual([lead, title, kind, today, target], ["scan", "Tactic or not?", "drill", days.scan, 10]);

const initial = {
  scan: [days.scan.text], safety: ["✓ Done", days.safety.text],
  lines: ["Today 0/10"], lichess: ["Today 0/9"],
  your_games: ["Today 0/32"], endgame: ["Today 0/6"],
};
const old = refreshProgress();
const latest = refreshProgress();
pending[1]({ ok: true, json: () => withStreak });
await latest;
assert.equal(summary(), "1 of 6 done");
assert.deepEqual(streaks, [[4, 9]]);
assert.deepEqual(labels(), initial);
assert.deepEqual(heading($), tuesday, "Seoul at 00:43 still shows the server's training day");
pending[0]({ ok: true, json: () => ({
  day: "2026-12-14", safety: { done: 1, goal: 10 }, lines: { done: 1, goal: 2 }, daily_streak: 3, best_daily_streak: 9,
}) });
await old;
assert.equal(summary(), "1 of 6 done", "Older response cannot change the summary");
assert.deepEqual(streaks, [[4, 9]], "Older response cannot change the streak");
assert.deepEqual(labels(), initial);
assert.deepEqual(heading($), tuesday, "Older response cannot change the heading");

const played = {
  ...days,
  goals: {},
  tactics: { done: 11, goal: 10, clean: 7, text: "Today 11/10 done · right first try 7/11" },
  your_games: { done: 0, goal: 0, clean: 0, text: "Today 0/0" },
  endgame: { done: 2, goal: 2, clean: 1, text: "Today 2/2 done · right first try 1/2" },
  lines: { done: 9, goal: 10, clean: 6, text: "Today 9/10 · right first try 6/9" },
};
async function show(payload) {
  const request = refreshProgress();
  pending.at(-1)({ ok: true, json: () => payload });
  await request;
}
await show(played);
assert.deepEqual(labels(), {
  ...initial, lines: [played.lines.text], endgame: ["✓ Done", played.endgame.text],
  lichess: ["✓ Done", played.tactics.text], your_games: ["No cards due"],
});
assert.equal(summary(), "3 of 5 done");
assert.equal(bySource.endgame.label.textContent, "Endgames");
assert.equal(bySource.lines.label.textContent, "Line vision");
const tap = row => startSource({ currentTarget: picker, target: { closest: () => row } });
tap(bySource.endgame);
tap(bySource.lines);
assert.deepEqual(opened, [["solve", "endgame"], ["drill", "lines"]]);
await show({ ...days, goals: { ...days.goals, lines: 1 }, lines: played.lines });
assert.deepEqual(labels(), { ...initial, lines: [played.lines.text] });
const none = { done: 1, goal: 0 };
await show({ ...days, scan: { done: 0, total: 0 }, safety: none, endgame: none, lines: none });
assert.deepEqual(labels(), {
  ...initial, scan: ["No cards"], safety: ["No cards"], endgame: ["No cards due"], lines: ["No cards"],
});
await show({ day: days.day, goals: { lines: 0 }, endgame: { done: 1, goal: 0 }, your_games: played.your_games });
assert.deepEqual(labels(), { endgame: ["No cards due"], lines: ["No cards"], your_games: ["No cards due"] });
assert.equal(summary(), "No goals due");
await show(days);
assert.deepEqual(labels(), initial);

// The page can be newer than the server, whose day answer then still counts Defense, by its answers or by its goal, and
// Threats. Neither has a row. Today is the same with their fields and without them.
const answered = { done: 10, goal: 10, clean: 8, text: "Today 10/10 done · right first try 8/10" };
const uncounted = [
  { defense: answered }, { defense: null }, { goals: { ...days.goals, defense: 10 } },
  { threats: answered }, { threats: null }, {},
];
for (const field of uncounted) {
  await show({ ...days, ...field });
  assert.deepEqual(labels(), initial);
  assert.equal(summary(), "1 of 6 done", JSON.stringify(field));
}

bySource.endgame.disabled = bySource.your_games.disabled = true;
await show({ ...played, your_games: { done: 32, goal: 32, text: "Today 32/32 done · right first try 19/32" } });
assert.equal(summary(), "2 of 4 done");
assert.equal(labels().endgame, undefined);
assert.equal(labels().your_games, undefined);
tap(bySource.endgame);
tap(bySource.your_games);
assert.equal(opened.length, 2);
bySource.endgame.disabled = bySource.your_games.disabled = false;
streaks.length = 0;
const failed = refreshProgress();
assert.equal(summary(), "Loading…");
assert.deepEqual(heading($), tuesday, "Pending read keeps the previous date");
assert.deepEqual(labels(), {});
pending.at(-1)({ ok: false });
await failed;
assert.deepEqual(streaks, [], "Failed read cannot change the streak");
assert.deepEqual(labels(), {});

async function checkFailureAndRecovery(reason) {
  assert.equal(summary(), "", reason + " clears the summary");
  assert.deepEqual(labels(), {});
  assert.deepEqual(heading($), ["", ""], reason + " clears the date");
  assert.equal($("today-training-retry").hidden, false, reason + " shows Today retry");
  await show(days);
  assert.deepEqual(heading($), tuesday);
  assert.equal($("today-training-retry").hidden, true);
}
await checkFailureAndRecovery("Non-OK response");
streaks.length = 0;
const rejected = refreshProgress();
pending.at(-1)(Promise.reject(new Error("offline")));
await rejected;
assert.deepEqual(streaks, [], "Network error cannot change the streak");
await checkFailureAndRecovery("Network error");
for (const day of [undefined, "2026-02-29", "2026-4-20", "0000-01-01", ["2026-12-15"]]) {
  streaks.length = 0;
  await show({ ...withStreak, day });
  assert.deepEqual(streaks, [], "Invalid day cannot change the streak");
  assert.deepEqual(labels(), {});
  await checkFailureAndRecovery("Invalid day " + JSON.stringify(day));
}
await show({ day: "2024-02-29" });
assert.deepEqual(heading($), ["Thursday, February 29", "2024-02-29"]);
process.env.TZ = "America/Los_Angeles";
assert.ok(new Clock().getTimezoneOffset() > 0, "The browser must be west of UTC");
await show(days);
assert.deepEqual(heading($), tuesday, "West of UTC keeps the server's calendar date");
if (originalZone === undefined) delete process.env.TZ;
else process.env.TZ = originalZone;

const staleFailure = refreshProgress();
const failOlder = pending.at(-1);
await show(days);
failOlder({ ok: false });
await staleFailure;
assert.deepEqual(labels(), initial);
assert.equal(summary(), "1 of 6 done");
assert.deepEqual(heading($), tuesday);
assert.equal($("today-training-retry").hidden, true, "Older failure cannot show retry");
const departed = refreshProgress();
route.kind = "games";
pending.at(-1)({ ok: false });
await departed;
assert.deepEqual(heading($), tuesday);
assert.equal($("today-training-retry").hidden, true, "Failure after leaving Home cannot show retry");
route.kind = "home";
streaks.length = 0;
const leftHome = refreshProgress();
route.kind = "games";
pending.at(-1)({ ok: true, json: () => withStreak });
await leftHome;
assert.deepEqual(streaks, [], "Response after leaving Home cannot change the streak");
assert.deepEqual(labels(), {});
assert.equal(summary(), "Loading…", "A response after leaving Home cannot replace the pending summary");

const main = source.match(/const roots = [^]*?;\r?\n\r?\n|(?:async )?function (?:subPage|savedRoute|descriptor|validRoute|showRoute|labelBack|goBack|finishEntry|navigate|configureTraining|boot|initNavigation)\([^]*?\n\}/g).join("\n");
function makeApp(entry) {
  const window = Object.assign(element(), { scrollTo: noop });
  const document = Object.assign(element(), {
    body: element(), hidden: false, createElement: element, querySelector: element,
    querySelectorAll: selector => selector.startsWith(".tabs button") ? [$("tab-today")] : [],
  });
  const $ = controls(document);
  $("tab-today").dataset.root = "home";
  $("task-back").querySelector = element;
  $("root-back").querySelector = element;
  const table = $("week-table");
  const header = element("tr");
  table.tHead = { rows: [header] };
  table.tBodies = [{
    rows: [],
    insertRow() {
      const row = element("tr");
      row.cells = row.children;
      row.insertCell = () => row.append(element("td"));
      this.rows.push(row);
      return row;
    },
  }];
  table.querySelector = selector => {
    assert.equal(selector, "th:last-child time");
    return header.children.at(-1).children[0];
  };
  const stack = [entry];
  let index = 0;
  const history = {
    get state() { return stack[index]; },
    get length() { return stack.length; },
    replaceState(state) { stack[index] = state; },
    pushState(state) { stack.splice(++index, Infinity, state); },
    back() { assert.ok(index > 0); window.onpopstate({ state: stack[--index] }); },
    forward() { assert.ok(index + 1 < stack.length); window.onpopstate({ state: stack[++index] }); },
  };
  const requests = [];
  const dated = [];
  const activities = [];
  const replies = { config: { enabled: true }, day: days };
  const timers = [];
  const app = runInNewContext([main, refresh, progress, "initNavigation();", "({ boot, navigate })"].join("\n"), {
    $, document, window, history, Date: Clock, captureOffsets: noop,
    requestAnimationFrame: fn => fn(), closeStormReview: () => false, modal: noop,
    exercises, trainingChoice,
    setTimeout: (fn, delay) => timers.push({ fn, at: now + delay }),
    sessionStorage: { getItem: () => entry, setItem: noop },
    savedActivity: () => "analyze", lsGet: noop, ACTIVITY_KEY: "pzLastMode",
    setPuzzleSettings: noop, setPuzzleConfig: noop, renderDailyStreak, renderTrain: noop, refreshReturn: noop,
    checkSetup: noop, checkUpdates: noop, checkOnline: noop,
    refreshCatalogue: noop, chatGen: 0, coachAiToken: 0, searchGen: 0, remember: noop, closeModal: noop,
    invalidateNotes: noop, setActivity: async name => { activities.push(name); },
    ground: { cancelMove: () => activities.push("cancel"), stop: noop, setShapes: noop, setAutoShapes: noop },
    fetch(url, opts) {
      if (url === "/api/puzzle/config") return Promise.resolve({ ok: !!replies.config, json: () => replies.config });
      if (url === "/api/chat-reset" || url === "/api/app-config") return Promise.resolve({ json: () => ({}) });
      assert.equal(opts?.method ?? "GET", "GET");
      if (url.startsWith("/api/puzzle/day?day=")) {
        const day = url.split("=")[1];
        assert.equal(url, "/api/puzzle/day?day=" + day);
        return new Promise(resolve => dated.push({
          day, reply: (data = days) => resolve({ ok: true, json: () => ({ ...data, day }) }),
          respond: resolve,
        }));
      }
      assert.equal(url, "/api/puzzle/day", "Home must never request a card");
      requests.push(url);
      return Promise.resolve({ ok: true, json: () => replies.day });
    },
  });
  function fireHint(at) {
    assert.equal(timers.length, 1);
    const timer = timers.shift();
    now = at ?? timer.at;
    timer.fn();
    assert.equal(timers.length, 1, "Hint re-arms after firing");
    assert.equal(timers[0].at, now < timer.at ? timer.at : now + 3600000);
  }
  function setHidden(hidden) {
    document.hidden = hidden;
    document.onvisibilitychange();
  }
  return { $, app, requests, replies, timers, fireHint, setHidden, dated, activities, history, document };
}
async function bootPendingDay() {
  const home = makeApp(null);
  let finishRead;
  home.replies.day = new Promise(resolve => { finishRead = resolve; });
  await home.app.boot();
  await new Promise(setImmediate);
  assert.equal(home.requests.length, 1, "Home starts one day read");
  return { ...home, finishRead };
}
for (const entry of [null, { version: 1, id: "saved", kind: "home", root: "home" }, {}]) {
  const { app, requests } = makeApp(entry);
  await app.boot();
  await new Promise(setImmediate);
  assert.deepEqual(labels(), initial);
  assert.equal(requests.splice(0).length, 1, entry ? "Restored Today boot" : "Fresh Today boot");
  app.navigate("openings");
  assert.equal(requests.length, 0);
  app.navigate("home");
  await new Promise(setImmediate);
  assert.deepEqual(labels(), initial);
  assert.equal(requests.length, 1, "Openings → Today");
  app.navigate("home");
  await new Promise(setImmediate);
  assert.equal(requests.length, 2, "Today reselection makes one more default read");
}

// "Back to Today" on the finished screen of a drill: Today opens with fresh numbers, and Back returns to the drill.
for (const from of ["home", "openings"]) {
  const { $, app, history, requests } = makeApp({ version: 1, id: "start", kind: from, root: from });
  await app.boot();
  app.navigate("drill", { source: "scan" });
  await new Promise(setImmediate);
  requests.length = 0;
  $("pz-home").onclick();
  await new Promise(setImmediate);
  assert.equal(history.state.kind, "home");
  assert.deepEqual(requests, ["/api/puzzle/day"]);
  assert.deepEqual(labels(), initial);
  history.back();
  assert.equal(history.state.source, "scan");
}

// The training day starts at 03:00 in Seoul (18:00Z). Only the server supplies the day.
const beforeStart = Date.parse("2026-12-15T17:59:58Z");
const rolloverHint = Date.parse("2026-12-15T18:00:05Z");
const untouched = {
  ...days, day: "2026-12-16", daily_streak: 0, best_daily_streak: 10,
  scan: { done: 0, total: 10, clean: 0, text: "Today 0/10" },
  safety: { done: 0, goal: 10, clean: 0, text: "Today 0/10" },
};
function checkWednesday($, expectedStreaks) {
  assert.deepEqual(heading($), ["Wednesday, December 16", "2026-12-16"]);
  assert.equal(summary($), "0 of 6 done");
  assert.deepEqual(labels(), { ...initial, scan: ["Today 0/10"], safety: ["Today 0/10"] });
  assert.deepEqual(streaks, expectedStreaks);
  assert.equal($("today-training-retry").hidden, true);
}

// B paints first. A's late Tuesday answer must leave all of Wednesday intact.
now = beforeStart;
streaks.length = 0;
const late = await bootPendingDay();
assert.equal(late.timers[0].at, rolloverHint, "The rollover hint is at 18:00:05Z");
late.replies.day = untouched;
late.fireHint(rolloverHint);
assert.equal(late.requests.length, 2, "The hint reads again while Tuesday is pending");
await new Promise(setImmediate);
checkWednesday(late.$, [[0, 10]]);
late.finishRead(withStreak);
await new Promise(setImmediate);
checkWednesday(late.$, [[0, 10]]);

// In order, Tuesday's check stays until the hint and disappears on Wednesday.
now = beforeStart;
streaks.length = 0;
const ordered = makeApp(null);
ordered.replies.day = withStreak;
await ordered.app.boot();
await new Promise(setImmediate);
assert.equal(ordered.requests.length, 1);
assert.deepEqual(heading(ordered.$), tuesday);
assert.deepEqual(labels(), initial);
assert.equal(summary(ordered.$), "1 of 6 done");
ordered.replies.day = untouched;
ordered.fireHint(Date.parse("2026-12-15T18:00:04Z"));
assert.equal(ordered.requests.length, 1, "One second before the hint the read is still fresh");
assert.deepEqual(labels(), initial);
ordered.fireHint(rolloverHint);
assert.equal(ordered.requests.length, 2, "At 18:00:05Z Home reads exactly once");
await new Promise(setImmediate);
checkWednesday(ordered.$, [[4, 9], [0, 10]]);

// With Home hidden, A can finish at the hint before any newer read starts.
now = beforeStart;
streaks.length = 0;
const sleeping = await bootPendingDay();
sleeping.setHidden(true);
sleeping.fireHint(rolloverHint);
sleeping.finishRead(withStreak);
await new Promise(setImmediate);
assert.equal(sleeping.requests.length, 1);
assert.deepEqual(heading(sleeping.$), tuesday);
sleeping.replies.day = untouched;
sleeping.setHidden(false);
assert.equal(sleeping.requests.length, 2, "Unlock must refresh a pre-rollover read that arrived at the hint");
await new Promise(setImmediate);
checkWednesday(sleeping.$, [[4, 9], [0, 10]]);

now = Date.parse("2026-12-16T02:43:12.345+09:00");
const home = makeApp(null);
await home.app.boot();
await new Promise(setImmediate);
assert.equal(home.requests.splice(0).length, 1);
assert.deepEqual(heading(home.$), tuesday);
assert.deepEqual(labels(), initial);
assert.equal(home.timers[0].at, Date.parse("2026-12-15T18:00:05Z"), "Hint is five seconds past the next UTC hour");
home.replies.day = { day: "2026-12-16", safety: { done: 2, goal: 10, text: "Today 2/10 · right first try 1/2" } };
home.fireHint();
await new Promise(setImmediate);
assert.equal(home.requests.splice(0).length, 1, "Visible Home reads once on the hint");
assert.deepEqual(heading(home.$), ["Wednesday, December 16", "2026-12-16"]);
assert.deepEqual(labels(), { safety: [home.replies.day.safety.text] });
assert.equal(home.$("today-summary").textContent, "0 of 1 done");

home.setHidden(true);
home.fireHint();
assert.equal(home.requests.length, 0, "Hidden hint skips the read");
home.setHidden(false);
await new Promise(setImmediate);
assert.equal(home.requests.splice(0).length, 1, "Returning after the hint reads once");
home.setHidden(true);
now += 60000;
home.setHidden(false);
assert.equal(home.requests.length, 0, "Same-hour unlock skips the read");
home.setHidden(true);
now = home.timers[0].at;
home.setHidden(false);
await new Promise(setImmediate);
home.fireHint();
assert.equal(home.requests.splice(0).length, 1, "A hint after a successful unlock read skips the read");
home.app.navigate("openings");
home.fireHint();
assert.equal(home.requests.length, 0, "Hint off Home skips the read");
home.setHidden(true);
home.setHidden(false);
assert.equal(home.requests.length, 0, "Unlock off Home skips the read");

// A read started before the hint is already stale when it finishes after it.
now = Date.parse("2026-12-15T21:59:59Z");
const slow = await bootPendingDay();
slow.setHidden(true);
slow.fireHint();
slow.finishRead(days);
await new Promise(setImmediate);
assert.deepEqual(heading(slow.$), tuesday);
assert.equal(slow.requests.splice(0).length, 1);
slow.setHidden(false);
assert.equal(slow.requests.length, 1, "Staleness uses the read's start time");
await new Promise(setImmediate);

const retry = makeApp(null);
retry.replies.day = {};
await retry.app.boot();
await new Promise(setImmediate);
assert.equal(retry.$("today-training-retry").hidden, false);
retry.replies.day = days;
retry.setHidden(true);
assert.equal(retry.requests.length, 1);
retry.setHidden(false);
await new Promise(setImmediate);
assert.equal(retry.requests.length, 2, "Unlock retries when no read has succeeded");
assert.deepEqual(heading(retry.$), tuesday);
assert.equal(retry.$("today-training-retry").hidden, true);

// A visibility refresh succeeds while the Retry config read is still pending.
const race = makeApp(null);
const retryButton = race.$("today-training-retry");
race.replies.day = {};
await race.app.boot();
await new Promise(setImmediate);
assert.deepEqual(heading(race.$), ["", ""]);
assert.equal(retryButton.hidden, false);

let finishConfig;
race.replies.config = new Promise(resolve => { finishConfig = resolve; });
const configuring = retryButton.onclick();
race.replies.day = days;
race.setHidden(true);
race.setHidden(false);
await new Promise(setImmediate);
assert.equal(race.requests.length, 2);
assert.deepEqual(heading(race.$), tuesday);
assert.equal(retryButton.hidden, true);

finishConfig(null);
await configuring;
assert.deepEqual(heading(race.$), ["", ""], "Failed Retry config clears the date shown on unlock");
assert.equal(retryButton.hidden, false);
assert.equal(race.requests.length, 2);

for (const config of [{ enabled: false }, null]) {
  const disabled = makeApp(null);
  disabled.replies.config = config;
  await disabled.app.boot();
  disabled.fireHint();
  disabled.setHidden(true);
  disabled.setHidden(false);
  assert.equal(disabled.requests.length, 0, "Disabled or unavailable training skips day reads");
  assert.deepEqual(heading(disabled.$), ["", ""]);
  assert.equal(disabled.$("today-training-retry").hidden, !!config);
}

rows.reverse();
const tick = () => new Promise(setImmediate);
const dates = ["2026-12-09", "2026-12-10", "2026-12-11", "2026-12-12", "2026-12-13", "2026-12-14", "2026-12-15"];
const rowNames = ["Tactic or not?", "Safety", "Line vision", "Tactics", "From your games", "Endgames", "Done"];
const weekRows = env => env.$("week-table").tBodies[0].rows;
const column = (env, i) => weekRows(env).map(row => row.cells[i + 1]);
const scores = (env, i) => column(env, i).map(cell => cell.textContent);
const bold = cell => cell.children.some(child => child.tag === "strong");
const requested = reads => reads.map(read => read.day);
const link = env => env.$("week-link");
async function bootHome(data = days, entry = null) {
  const env = makeApp(entry);
  env.replies.day = data;
  await env.app.boot();
  await tick();
  assert.equal(env.dated.length, 0, "Boot must not fetch the week");
  return env;
}
function checkWeek(env, expected) {
  assert.equal(env.$("week-view").hidden, false);
  assert.equal(env.$("today-view").hidden, true);
  assert.equal(env.$("workspace").hidden, true);
  assert.equal(env.$("root-title").textContent, "Progress");
  assert.equal(env.history.state.kind, "home");
  const headers = env.$("week-table").tHead.rows[0].children.slice(1);
  assert.deepEqual(headers.map(th => th.children[0].dateTime), expected, "UTC dates in header order");
  assert.ok(headers.every(th => th.tag === "th" && th.scope === "col"));
  assert.equal(headers.at(-1).textContent, "Today");
  const labels = weekRows(env).map(row => row.cells[0]);
  assert.deepEqual(labels.map(th => th.textContent), rowNames);
  assert.ok(labels.every(th => th.tag === "th" && th.scope === "row"));
}
function openWeek(env, expected = dates) {
  const start = env.dated.length;
  const previous = env.history.state;
  const visits = env.requests.length;
  assert.equal(link(env).disabled, false);
  link(env).onclick();
  assert.equal(env.dated.length, start + 1, "Only one dated GET starts before the first reply");
  assert.equal(env.requests.length, visits, "Opening does not repeat the default read");
  assert.equal(env.history.state.parent, previous.id);
  checkWeek(env, expected);
  assert.equal(env.dated[start].day, expected.at(-1), "Today is the first date requested");
  return env.dated[start];
}
function checkLoading(env, i) {
  const cells = column(env, i);
  assert.equal(cells.at(-1).textContent, "", "Pending Done must stay empty");
  assert.ok(cells.slice(0, -1).every(cell => cell.textContent === "Loading…" && !bold(cell)), "Pending cells show only Loading…");
  assert.ok(cells.every(cell => cell["aria-label"] === "Loading…"));
}
function checkFailed(env, i) {
  const cells = column(env, i);
  assert.ok(cells.every(cell => cell["aria-label"] === "Failed"));
  assert.equal(cells.at(-1).textContent, "", "Failed Done must stay empty");
  assert.deepEqual(scores(env, i), ["Retry", "", "", "", "", "", ""]);
  const button = cells[0].children[0];
  assert.equal(button.tag, "button");
  return button;
}
function checkReturn(env) {
  assert.equal(env.$("week-view").hidden, true);
  assert.equal(env.$("today-view").hidden, false);
  assert.equal(env.document.activeElement, link(env), "Back restores focus to the summary button");
  assert.deepEqual(env.activities, [], "Sheet navigation cannot start, resume or cancel training");
}

assert.match(html, /<button [^>]*id="week-link" disabled>\s*<strong id="today-summary"><\/strong>\s*<span>7-day progress <span class="chevron" aria-hidden="true">›<\/span><\/span>\s*<\/button>\s*<span id="today-streak"/);
assert.match(html, /Last 7 training days<\/h2>\s*<p class="meta">Answered \/ goal · Bold means done\. — No cards due<\/p>\s*<div class="group progress-scroll">\s*<table /);
const waiting = await bootPendingDay();
assert.equal(link(waiting).disabled, true, "Disabled until the default read succeeds");
link(waiting).onclick();
waiting.finishRead({ ...days, day: "2026-02-29" });
await tick();
assert.equal(link(waiting).disabled, true, "Invalid default day cannot anchor a week");
link(waiting).onclick();
assert.equal(waiting.dated.length, 0);
const unopened = await bootHome();
unopened.$("tab-today").onclick();
await tick();
unopened.app.navigate("openings");
unopened.app.navigate("home");
await tick();
unopened.fireHint();
await tick();
assert.equal(unopened.requests.length, 4);
assert.equal(unopened.dated.length, 0, "No week reads on Today reselection, return or hint");
unopened.replies.day = null;
unopened.$("tab-today").onclick();
assert.equal(link(unopened).disabled, true);
await tick();
assert.equal(link(unopened).disabled, true, "A failed refresh disables a previously valid entry");

// Cross New Year and clock changes in both hemispheres.
for (const zone of ["UTC", "Asia/Seoul", "America/St_Johns", "Asia/Kolkata", "Asia/Kathmandu",
  "Pacific/Chatham", "Australia/Lord_Howe", "America/Los_Angeles"]) {
  process.env.TZ = zone;
  for (const expected of [
    ["2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31", "2027-01-01", "2027-01-02", "2027-01-03"],
    ["2026-03-05", "2026-03-06", "2026-03-07", "2026-03-08", "2026-03-09", "2026-03-10", "2026-03-11"],
    ["2026-04-02", "2026-04-03", "2026-04-04", "2026-04-05", "2026-04-06", "2026-04-07", "2026-04-08"],
  ]) {
    const env = await bootHome({ ...days, day: expected.at(-1) });
    openWeek(env, expected);
    const headers = env.$("week-table").tHead.rows[0].children.slice(1);
    assert.deepEqual(headers.map(th => th.textContent), expected.map((iso, i) => i === 6 ? "Today" :
      new Date(iso + "T00:00:00Z").toLocaleDateString("en-US", { weekday: "short", timeZone: "UTC" }) + Number(iso.slice(-2))), zone);
    for (let i = 6; i >= 0; i--) {
      assert.deepEqual(requested(env.dated), expected.slice(i).reverse(), zone);
      env.dated.at(-1).reply();
      await tick();
    }
    assert.equal(env.dated.length, 7);
  }
}
if (originalZone === undefined) delete process.env.TZ;
else process.env.TZ = originalZone;

// The week does not look at the uncounted fields either: a day is never Failed for one, and its column is the same.
const counted = ["4/10", "10/10", "0/10", "0/9", "0/32", "0/6", "1/6"];
const plain = await bootHome();
openWeek(plain);
for (const [i, field] of [uncounted[0], ...uncounted].entries()) {
  plain.dated.at(-1).reply({ ...days, ...field });
  await tick();
  assert.deepEqual(scores(plain, 6 - i), counted, JSON.stringify(field));
}

// D is fresh, and a slow earlier day must not borrow any of its numbers.
const sheet = await bootHome();
openWeek(sheet);
assert.equal(sheet.history.length, 2, "One push for Progress");
assert.deepEqual(sheet.activities, []);
for (let i = 0; i < 7; i++) checkLoading(sheet, i);
await tick();
assert.deepEqual(requested(sheet.dated), [dates[6]], "Today is the only GET in flight");
let finishRead;
sheet.dated[0].respond({ ok: true, json: () => new Promise(resolve => { finishRead = resolve; }) });
await tick();
assert.equal(sheet.dated.length, 1, "The next GET waits for Today's JSON");
checkLoading(sheet, 6);
finishRead(played);
await tick();
assert.deepEqual(scores(sheet, 6), ["4/10", "10/10", "9/10", "11/10", "—", "2/2", "3/5"], "Fresh Today column arrives first");
assert.equal(summary(sheet.$), "1 of 6 done");
const current = column(sheet, 6);
assert.ok(bold(current[1]), "Done at target");
assert.ok(bold(current[3]), "Done above target");
assert.ok(!bold(current[2]), "One short is not done");
assert.ok(!bold(current[4]), "Zero target is not done");
assert.equal(current[1]["aria-label"], "10/10 done");
assert.equal(current[4]["aria-label"], "No cards due");
for (let i = 0; i < 6; i++) checkLoading(sheet, i);
for (let i = 5; i >= 0; i--) {
  assert.deepEqual(requested(sheet.dated), dates.slice(i).reverse(), "Each reply starts just the next older date");
  sheet.dated.at(-1).reply({ ...days, scan: { ...days.scan, done: i + 1, clean: 0, text: "Today must never appear here" },
    goals: { lines: 0, tactics: 9 } });
  await tick();
  assert.deepEqual(scores(sheet, i), [(i + 1) + "/10", "10/10", "—", "0/9", "0/32", "—", "1/4"],
    "Past day uses only numbers, including goals-only, zero and missing modes");
}
assert.equal(sheet.dated.length, 7, "The sequence ends at D−6");
assert.deepEqual(dates.map((_, i) => scores(sheet, i)[0]), ["1/10", "2/10", "3/10", "4/10", "5/10", "6/10", "4/10"]);

// Browser history, on-page Back and Today all leave the task workspace alone.
const reloaded = await bootHome(days, sheet.history.state);
assert.equal(reloaded.history.state.kind, "home");
assert.equal(reloaded.history.state.source, undefined, "Reload removes the saved scoresheet entry");
assert.equal(reloaded.$("week-view").hidden, true);
assert.equal(reloaded.$("today-view").hidden, false);
sheet.$("root-back").onclick();
checkReturn(sheet);
sheet.history.forward();
assert.deepEqual(requested(sheet.dated.slice(7)), [dates[6]]);
checkWeek(sheet, dates);
for (let i = 0; i < 7; i++) checkLoading(sheet, i);
sheet.dated[7].reply();
await tick();
assert.equal(sheet.dated[8].day, dates[5]);
sheet.history.back();
checkReturn(sheet);
sheet.dated[8].reply(played);
await tick();
assert.equal(sheet.dated.length, 9, "Closing midweek stops the sequence after the pending reply");
checkLoading(sheet, 5);
sheet.history.forward();
sheet.history.back();
const latestWeek = openWeek(sheet);
latestWeek.reply();
await tick();
sheet.dated[9].reply(played);
await tick();
assert.equal(scores(sheet, 6).at(-1), "1/6", "An earlier open cannot overwrite the new answer for the same day");
assert.deepEqual(requested(sheet.dated.slice(9)), [dates[6], dates[6], dates[5]], "Only the reopened week continues");
sheet.$("tab-today").onclick();
checkReturn(sheet);

// Failure, echo mismatch and malformed counts are isolated to their own dates.
const partial = await bootHome();
openWeek(partial);
for (let i = 6; i >= 0; i--) {
  if (i === 3) partial.dated.at(-1).respond({ ok: false });
  else partial.dated.at(-1).reply();
  await tick();
  if (i === 3) {
    checkFailed(partial, 3);
    assert.equal(scores(partial, 6).at(-1), "1/6", "A failed read keeps Today's score");
    assert.deepEqual(requested(partial.dated), dates.slice(2).reverse(), "A failed read still starts the next date");
  }
  if (i === 2) assert.equal(scores(partial, 2).at(-1), "1/6", "The next date paints after the failure");
}
const known = scores(partial, 0);
assert.equal(known.at(-1), "1/6");
for (const i of [0, 1, 2, 4, 5, 6]) assert.deepEqual(scores(partial, i), known, "Other dates survive a failed read");
checkFailed(partial, 3).onclick();
assert.deepEqual(requested(partial.dated.slice(7)), [dates[3]], "Retry reads only the failed date");
checkLoading(partial, 3);
partial.dated.at(-1).respond({ ok: true, json: () => ({ ...played, day: dates[2] }) });
await tick();
checkFailed(partial, 3).onclick();
for (const malformed of [
  { ...days, scan: undefined }, { ...days, goals: [] }, { ...days, goals: { lines: -1 } },
  { ...days, safety: { ...days.safety, goal: "10" } }, { ...played, tactics: { ...played.tactics, done: 1.5 } },
]) {
  partial.dated.at(-1).reply(malformed);
  await tick();
  checkFailed(partial, 3).onclick();
}
partial.dated.at(-1).respond(Promise.reject(new Error("offline")));
await tick();
const retryDay = checkFailed(partial, 3);
retryDay.onclick();
const oldRetry = partial.dated.at(-1);
retryDay.onclick();
partial.dated.at(-1).reply(played);
await tick();
oldRetry.reply();
await tick();
assert.equal(scores(partial, 3).at(-1), "3/5", "Older retry cannot overwrite the newest retry");
for (const i of [0, 1, 2, 4, 5, 6]) assert.deepEqual(scores(partial, i), known);

// Retry while the next date is pending must not advance or restart the sequence.
const batch = await bootHome();
openWeek(batch).respond(Promise.reject(new Error("offline")));
await tick();
checkFailed(batch, 6);
assert.deepEqual(requested(batch.dated), dates.slice(5).reverse(), "A network error still starts the next date");
batch.dated[1].respond({ ok: true, json: () => days });
await tick();
checkFailed(batch, 5);
assert.deepEqual(requested(batch.dated), dates.slice(4).reverse(), "A wrong day echo still starts the next date");
batch.dated[2].reply({ ...days, goals: [] });
await tick();
checkFailed(batch, 4).onclick();
assert.deepEqual(requested(batch.dated), [dates[6], dates[5], dates[4], dates[3], dates[4]], "Retry starts immediately");
batch.dated[4].reply(played);
await tick();
assert.equal(scores(batch, 4).at(-1), "3/5");
assert.equal(batch.dated.length, 5, "Retry does not start another date");
batch.dated[3].reply();
await tick();
assert.equal(scores(batch, 3).at(-1), "1/6");
assert.deepEqual(requested(batch.dated.slice(5)), [dates[2]], "The original sequence continues");

bySource.your_games.disabled = bySource.endgame.disabled = true;
const engineOff = { ...played, your_games: { done: 32, goal: 32, clean: 19, text: "Today 32/32" } };
const noEngine = await bootHome(engineOff);
openWeek(noEngine).reply(engineOff);
await tick();
assert.equal(summary(noEngine.$), "2 of 4 done");
assert.deepEqual(scores(noEngine, 6).slice(4), ["32/32", "2/2", "2/4"], "Done excludes engine-disabled launchers");
assert.ok(column(noEngine, 6).slice(4).every(cell => !bold(cell)));
bySource.your_games.disabled = bySource.endgame.disabled = false;

// A same-day hint keeps the week. A new server date invalidates every old column.
now = beforeStart;
const rolling = await bootHome();
openWeek(rolling).reply(played);
await tick();
rolling.replies.day = untouched;
rolling.fireHint(rolloverHint);
await tick();
const nextDates = [...dates.slice(1), untouched.day];
assert.deepEqual(requested(rolling.dated), [dates[6], dates[5], untouched.day], "One fresh week on rollover");
checkWeek(rolling, nextDates);
for (let i = 0; i < 7; i++) checkLoading(rolling, i);
rolling.dated[1].reply();
await tick();
assert.equal(rolling.dated.length, 3, "The old week cannot continue after rollover");
checkLoading(rolling, 5);
rolling.dated[2].reply(played);
rolling.fireHint();
await tick();
assert.deepEqual(requested(rolling.dated.slice(2)), nextDates.slice(5).reverse(), "Same-day hint cannot restart the week");
assert.equal(scores(rolling, 6).at(-1), "3/5");
checkLoading(rolling, 5);
rolling.app.navigate("openings");
rolling.dated[3].reply(played);
await tick();
checkLoading(rolling, 5);
assert.equal(rolling.dated.length, 4, "Leaving Home stops the sequence");
assert.equal(rolling.$("week-view").hidden, true);

// A failed default read clears the anchor while the old sheet is in forward history.
const lostAnchor = await bootHome();
openWeek(lostAnchor);
lostAnchor.history.back();
lostAnchor.replies.day = null;
lostAnchor.fireHint();
await tick();
lostAnchor.history.forward();
await tick();
assert.equal(lostAnchor.$("week-view").hidden, true);
assert.equal(lostAnchor.dated.length, 1, "Forward after losing the anchor cannot request invalid dates");

// Back during the hourly refresh must still focus the inactive button.
const refreshing = await bootHome();
openWeek(refreshing);
let finishHint;
refreshing.replies.day = new Promise(resolve => { finishHint = resolve; });
refreshing.fireHint();
refreshing.history.back();
checkReturn(refreshing);
assert.equal(link(refreshing)["aria-disabled"], "true");
link(refreshing).onclick();
finishHint(null);
await tick();
link(refreshing).onclick();
assert.equal(refreshing.dated.length, 1, "Pending and failed refreshes keep the returned button inactive");
refreshing.replies.day = days;
refreshing.$("tab-today").onclick();
await tick();
openWeek(refreshing);
