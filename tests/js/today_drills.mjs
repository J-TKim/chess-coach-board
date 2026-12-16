import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("../../frontend/main.js", import.meta.url), "utf8");
const html = readFileSync(new URL("../../frontend/index.html", import.meta.url), "utf8");
const refresh = source.match(/(?:async )?function (?:refreshDrillProgress|setTodayDate|nextDayHint|refreshDayIfStale|scheduleDayHint)\([^]*?\n\}/g).join("\n");
const start = source.match(/function startSource\(e\) \{[\s\S]*?\n  \}/)[0];
const noop = () => {};
const originalZone = process.env.TZ;
process.env.TZ = "Asia/Seoul";
let now = Date.parse("2026-12-16T00:43:00+09:00");
class Clock extends Date {
  constructor(...args) { super(...(args.length ? args : [now])); }
  static now() { return now; }
}
assert.equal(new Clock().getTimezoneOffset(), -540);
function launcher(source, content) {
  const title = content.match(/<strong>([^<]+)<\/strong>/)?.[1];
  const label = {
    textContent: title || content, children: [],
    append(node) {
      this.children.push(node);
      node.parentNode = this;
      node.remove = () => this.children.splice(this.children.indexOf(node), 1);
    },
  };
  return {
    dataset: { source }, disabled: false, label,
    querySelector(selector) {
      assert.equal(selector, "strong");
      return title ? label : null;
    },
    append: node => label.append(node),
    cloneNode: () => launcher(source, content),
  };
}
// Deliberately vary the order so that even the first drill must be found by source.
const rows = [...html.matchAll(/<button [^>]*data-source="([^"]+)"[^>]*>([\s\S]*?)<\/button>/g)]
  .map(([, source, content]) => launcher(source, content)).reverse();
const bySource = Object.fromEntries(rows.map(row => [row.dataset.source, row]));
const picker = {
  addEventListener: noop,
  querySelector(selector) {
    assert.equal(selector, ".drills");
    return { append: row => rows.push(row) };
  },
  querySelectorAll(selector) {
    if (selector === "button[data-source]") return rows;
    assert.equal(selector, ".drill-status, .drill-progress");
    return rows.flatMap(row => row.label.children).filter(node => selector.split(", ").includes("." + node.className));
  },
};
const element = () => ({
  style: {}, focus: noop, hidden: true, textContent: "", dateTime: "",
  addEventListener(type, fn) { this["on" + type] = fn; },
});
function controls() {
  const nodes = { "today-train": picker };
  return id => nodes[id] ??= element();
}
const heading = $ => [$("today-date").textContent, $("today-date").dateTime];
const tuesday = ["Tuesday, December 15", "2026-12-15"];
const $ = controls();
const route = { kind: "home" };
const pending = [];
const opened = [];
const streaks = [];
const renderDailyStreak = (...args) => streaks.push(args);
const { refreshDrillProgress: refreshProgress, startSource } = runInNewContext(
  refresh + "\n" + start + "\n({ refreshDrillProgress, startSource })", {
  $, route, Date: Clock, trainingEnabled: true, drillProgressGen: 0, dayStaleAt: 0, renderDailyStreak,
  trainingChoice: source => ({ source, available: true, kind: source === "lines" ? "drill" : "solve" }),
  navigate: (kind, choice) => opened.push([kind, choice.source]),
  document: { createElement: tag => { assert.equal(tag, "span"); return {}; } },
  fetch: url => {
    assert.equal(url, "/api/puzzle/day");
    return new Promise(resolve => pending.push(resolve));
  },
});
const days = {
  day: "2026-12-15",
  threats: { done: 10, goal: 10, clean: 8, text: "Today 10/10 done · right first try 8/10" },
  scan: { done: 4, total: 10, clean: 3, text: "Today 4/10 · right first try 3/4" },
  safety: { done: 0, goal: 10, clean: 0, text: "Today 0/10" },
  goals: { endgame: 6, lines: 10, tactics: 9, defense: 8 },
  your_games: { done: 0, goal: 32, clean: 0, text: "Today 0/32" },
};
const withStreak = { ...days, daily_streak: 4, best_daily_streak: 9 };
const summary = (get = $) => get("today-summary").textContent;
function labels() {
  assert.equal(rows.length, 8, "One launcher per source, even after play");
  return Object.fromEntries(rows.filter(row => row.label.children.length).map(row => {
    const children = row.label.children;
    assert.equal(children.at(-1).className, "drill-status");
    if (children.length > 1) assert.equal(children[0].className, "drill-progress");
    return [row.dataset.source, children.map(node => node.textContent)];
  }));
}
const initial = {
  threats: ["✓ Done", days.threats.text], scan: [days.scan.text], safety: ["Today 0/10"],
  lines: ["Today 0/10"], lichess: ["Today 0/9"], defense: ["Today 0/8"],
  your_games: ["Today 0/32"], endgame: ["Today 0/6"],
};
const old = refreshProgress();
const latest = refreshProgress();
pending[1]({ ok: true, json: () => withStreak });
await latest;
assert.equal(summary(), "1 of 8 done");
assert.deepEqual(streaks, [[4, 9]]);
assert.deepEqual(labels(), initial);
assert.deepEqual(heading($), tuesday, "Seoul at 00:43 still shows the server's training day");
pending[0]({ ok: true, json: () => ({
  day: "2026-12-14", threats: { done: 1, goal: 10 }, lines: { done: 1, goal: 2 }, daily_streak: 3, best_daily_streak: 9,
}) });
await old;
assert.equal(summary(), "1 of 8 done", "Older response cannot change the summary");
assert.deepEqual(streaks, [[4, 9]], "Older response cannot change the streak");
assert.deepEqual(labels(), initial);
assert.deepEqual(heading($), tuesday, "Older response cannot change the heading");

const played = {
  ...days,
  goals: {},
  tactics: { done: 11, goal: 10, clean: 7, text: "Today 11/10 done · right first try 7/11" },
  defense: { done: 9, goal: 10, clean: 6, text: "Today 9/10 · right first try 6/9" },
  your_games: { done: 0, goal: 0, clean: 0, text: "Today 0/0" },
  endgame: { done: 2, goal: 2, clean: 1, text: "Today 2/2 done · right first try 1/2" },
  lines: { done: 1, goal: 10, clean: 0, text: "Today 1/10 · right first try 0/1" },
};
async function show(payload) {
  const request = refreshProgress();
  pending.at(-1)({ ok: true, json: () => payload });
  await request;
}
await show(played);
assert.deepEqual(labels(), {
  ...initial, lines: [played.lines.text], endgame: ["✓ Done", played.endgame.text],
  lichess: ["✓ Done", played.tactics.text], defense: [played.defense.text], your_games: ["No cards due"],
});
assert.equal(summary(), "3 of 7 done");
assert.equal(bySource.endgame.label.textContent, "Endgames");
assert.equal(bySource.lines.label.textContent, "Line vision");
const tap = row => startSource({ currentTarget: picker, target: { closest: () => row } });
tap(bySource.endgame);
tap(bySource.lines);
assert.deepEqual(opened, [["solve", "endgame"], ["drill", "lines"]]);
await show({ ...days, goals: { ...days.goals, lines: 1 }, lines: played.lines });
assert.deepEqual(labels(), { ...initial, lines: [played.lines.text] });
await show({ ...days, endgame: { done: 1, goal: 0 }, lines: { done: 1, goal: 0 } });
assert.deepEqual(labels(), { ...initial, endgame: ["No cards"], lines: ["No cards"] });
await show({ day: days.day, goals: { lines: 0 }, endgame: { done: 1, goal: 0 }, your_games: played.your_games });
assert.deepEqual(labels(), { endgame: ["No cards"], lines: ["No cards"], your_games: ["No cards due"] });
assert.equal(summary(), "No goals due");
await show(days);
assert.deepEqual(labels(), initial);

bySource.endgame.disabled = bySource.your_games.disabled = true;
await show({ ...played, your_games: { done: 32, goal: 32, text: "Today 32/32 done · right first try 19/32" } });
assert.equal(summary(), "2 of 6 done");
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
  assert.equal($("train-retry").hidden, true);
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
assert.equal(summary(), "1 of 8 done");
assert.deepEqual(heading($), tuesday);
assert.equal($("today-training-retry").hidden, true, "Older failure cannot show retry");
const departed = refreshProgress();
route.kind = "train";
pending.at(-1)({ ok: false });
await departed;
assert.deepEqual(heading($), tuesday);
assert.equal($("today-training-retry").hidden, true, "Failure after leaving Home cannot show retry");
route.kind = "home";
streaks.length = 0;
const leftHome = refreshProgress();
route.kind = "train";
pending.at(-1)({ ok: true, json: () => withStreak });
await leftHome;
assert.deepEqual(streaks, [], "Response after leaving Home cannot change the streak");
assert.deepEqual(labels(), {});
assert.equal(summary(), "Loading…", "A response after leaving Home cannot replace the pending summary");

const main = source.match(/const roots = [^]*?;\r?\n\r?\n|(?:async )?function (?:descriptor|validRoute|navigate|configureTraining|boot|initNavigation)\([^]*?\n\}/g).join("\n");
function makeApp(entry) {
  const $ = controls();
  const document = { ...element(), hidden: false, createElement: element, querySelector: element, querySelectorAll: () => [] };
  const requests = [];
  const replies = { config: { enabled: true }, day: days };
  const timers = [];
  const app = runInNewContext([main, refresh, "initNavigation();", "({ boot, navigate })"].join("\n"), {
    $, document, Date: Clock, moveSettings: noop, captureOffsets: noop, goBack: noop,
    setTimeout: (fn, delay) => timers.push({ fn, at: now + delay }),
    history: { state: entry, replaceState: noop, pushState: noop },
    sessionStorage: { getItem: () => entry, setItem: noop },
    savedActivity: () => "analyze", lsGet: noop, ACTIVITY_KEY: "pzLastMode",
    setPuzzleSettings: noop, setPuzzleConfig: noop, renderDailyStreak, renderTrain: noop, refreshReturn: noop,
    checkSetup: noop, checkUpdates: noop, checkOnline: noop,
    chatGen: 0, coachAiToken: 0, searchGen: 0, remember: noop, closePhonePop: noop, closeModal: noop,
    invalidateNotes: noop, showRoute: noop, setActivity: async () => {},
    applyBoardSize: noop, finishEntry: noop, window: { scrollTo: noop, addEventListener: noop },
    ground: { cancelMove: noop, stop: noop, setShapes: noop, setAutoShapes: noop },
    fetch(url, opts) {
      if (url === "/api/puzzle/config") return Promise.resolve({ ok: !!replies.config, json: () => replies.config });
      if (url === "/api/chat-reset" || url === "/api/app-config") return Promise.resolve({ json: () => ({}) });
      assert.equal(url, "/api/puzzle/day");
      assert.equal(opts?.method ?? "GET", "GET");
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
  return { $, app, requests, replies, timers, fireHint, setHidden };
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
  app.navigate("train");
  assert.equal(requests.length, 0);
  app.navigate("home");
  await new Promise(setImmediate);
  assert.deepEqual(labels(), initial);
  assert.equal(requests.length, 1, "Train → Today");
  app.navigate("home");
  await new Promise(setImmediate);
  assert.equal(requests.length, 2, "Today reselection makes one more default read");
}

// The training day starts at 03:00 in Seoul (18:00Z). Only the server supplies the day.
const beforeStart = Date.parse("2026-12-15T17:59:58Z");
const rolloverHint = Date.parse("2026-12-15T18:00:05Z");
const untouched = {
  ...days, day: "2026-12-16", daily_streak: 0, best_daily_streak: 10,
  threats: { done: 0, goal: 10, clean: 0, text: "Today 0/10" },
  scan: { done: 0, total: 10, clean: 0, text: "Today 0/10" },
};
function checkWednesday($, expectedStreaks) {
  assert.deepEqual(heading($), ["Wednesday, December 16", "2026-12-16"]);
  assert.equal(summary($), "0 of 8 done");
  assert.deepEqual(labels(), { ...initial, threats: ["Today 0/10"], scan: ["Today 0/10"] });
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
assert.equal(summary(ordered.$), "1 of 8 done");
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
home.app.navigate("train");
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
