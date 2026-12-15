import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("../../frontend/main.js", import.meta.url), "utf8");
const html = readFileSync(new URL("../../frontend/index.html", import.meta.url), "utf8");
const refresh = source.match(/async function refreshDrillProgress\(\) \{[\s\S]*?\n\}/)[0];
const start = source.match(/function startSource\(e\) \{[\s\S]*?\n  \}/)[0];
const endgame = { textContent: html.match(/id="pz-src-endgame"[^>]*>([^<]+)</)[1], disabled: false };
const lines = {
  cloneNode(deep) {
    assert.ok(deep);
    const label = {
      textContent: html.match(/id="pz-src-lines"[^>]*>[\s\S]*?<strong>([^<]+)</)[1],
      append(progress) { this.progress = progress; },
    };
    return {
      dataset: { source: "lines" }, label,
      classList: { add: name => assert.equal(name, "played-drill") },
      querySelector: selector => selector === "strong" ? label : {},
      setAttribute(name, value) { this[name] = value; },
      remove() { rows.splice(rows.indexOf(this), 1); },
    };
  },
};
const rows = ["threats", "scan", "safety"].map(source => ({
  dataset: { source },
  querySelector(selector) {
    assert.equal(selector, ".chevron");
    return { before: badge => { this.badge = badge; } };
  },
}));
const picker = {
  querySelector(selector) {
    assert.equal(selector, ".drills");
    return { append: row => rows.push(row) };
  },
  querySelectorAll(selector) {
    if (selector === ".drill-progress, .played-drill") {
      const badges = rows.filter(row => row.badge).map(row => ({ remove() { delete row.badge; } }));
      return [...badges, ...rows.slice(3)];
    }
    assert.equal(selector, ".drill-row");
    return rows;
  },
};
const pending = [];
const opened = [];
const { refreshDrillProgress: refreshProgress, startSource } = runInNewContext(
  refresh + "\n" + start + "\n({ refreshDrillProgress, startSource })", {
  route: { kind: "home" }, trainingEnabled: true, drillProgressGen: 0,
  $: id => ({ "today-train": picker, "pz-src-lines": lines, "today-pz-src-endgame": endgame })[id],
  trainingChoice: source => ({ source, available: true, kind: source === "lines" ? "drill" : "solve" }),
  navigate: (kind, choice) => opened.push([kind, choice.source]),
  document: { createElement: tag => { assert.equal(tag, "span"); return {}; } },
  fetch: url => {
    assert.equal(url, "/api/puzzle/day");
    return new Promise(resolve => pending.push(resolve));
  },
});
const days = { threats: { done: 10, goal: 10 }, scan: { done: 4, total: 10 }, safety: { done: 0, goal: 10 } };
const labels = () => rows.map(row => row.badge?.textContent);
const old = refreshProgress();
const latest = refreshProgress();
pending[1]({ ok: true, json: () => days });
await latest;
assert.deepEqual(labels(), ["✓ Done", "4/10", undefined]);
pending[0]({ ok: true, json: () => ({ threats: { done: 1, goal: 10 }, lines: { done: 1, goal: 2 } }) });
await old;
assert.deepEqual(labels(), ["✓ Done", "4/10", undefined]);

const played = {
  ...days,
  endgame: { done: 2, goal: 2, clean: 1, text: "Today 2/2 done · right first try 1/2" },
  lines: { done: 1, goal: 10, clean: 0, text: "Today 1/10 · right first try 0/1" },
};
async function show(payload) {
  const request = refreshProgress();
  pending.at(-1)({ ok: true, json: () => payload });
  await request;
}
await show(played);
assert.deepEqual(rows.slice(3).map(row => [row.dataset.source, row.label.textContent, row.label.progress.textContent]), [
  ["endgame", "Endgames", played.endgame.text],
  ["lines", "Line vision", played.lines.text],
]);
const tap = row => startSource({ currentTarget: picker, target: { closest: () => row } });
rows.slice(3).forEach(tap);
assert.deepEqual(opened, [["solve", "endgame"], ["drill", "lines"]]);
await show({ ...days, lines: played.lines });
assert.deepEqual(rows.slice(3).map(row => row.dataset.source), ["lines"]);
await show({ ...days, endgame: { done: 1, goal: 0 }, lines: { done: 1, goal: 0 } });
assert.equal(rows.length, 3);
await show(days);
assert.deepEqual(labels(), ["✓ Done", "4/10", undefined]);
endgame.disabled = true;
await show({ ...days, endgame: played.endgame });
assert.equal(rows[3]["aria-describedby"], "today-train-engine");
tap(rows[3]);
assert.equal(opened.length, 2);
const failed = refreshProgress();
pending.at(-1)({ ok: false });
await failed;
assert.deepEqual(labels(), [undefined, undefined, undefined]);

const main = source.match(/const roots = [^]*?;\r?\n\r?\n|(?:async )?function (?:descriptor|validRoute|navigate|configureTraining|boot)\([^]*?\n\}/g).join("\n");
const noop = () => {};
for (const entry of [null, { version: 1, id: "saved", kind: "home", root: "home" }, {}]) {
  const requests = [];
  const app = runInNewContext([main, refresh, 'route = descriptor("home");', "({ boot, navigate })"].join("\n"), {
    history: { state: entry, replaceState: noop, pushState: noop },
    sessionStorage: { getItem: () => entry, setItem: noop },
    savedActivity: () => "analyze", lsGet: noop, ACTIVITY_KEY: "pzLastMode",
    setPuzzleSettings: noop, setPuzzleConfig: noop, renderTrain: noop, refreshReturn: noop,
    checkSetup: noop, checkUpdates: noop, checkOnline: noop,
    chatGen: 0, coachAiToken: 0, searchGen: 0, remember: noop, closePhonePop: noop, closeModal: noop,
    invalidateNotes: noop, showRoute: noop, refreshDate: noop, setActivity: async () => {},
    applyBoardSize: noop, finishEntry: noop, window: { scrollTo: noop },
    ground: { cancelMove: noop, stop: noop, setShapes: noop, setAutoShapes: noop },
    $: id => id === "today-train" ? picker : { style: {}, focus: noop },
    document: { createElement: () => ({}) },
    fetch(url, opts) {
      if (url === "/api/puzzle/config") return Promise.resolve({ ok: true, json: () => ({ enabled: true }) });
      if (url === "/api/chat-reset" || url === "/api/app-config") return Promise.resolve({ json: () => ({}) });
      assert.equal(url, "/api/puzzle/day");
      assert.equal(opts?.method ?? "GET", "GET");
      requests.push(url);
      return Promise.resolve({ ok: true, json: () => days });
    },
  });
  await app.boot();
  await new Promise(setImmediate);
  assert.deepEqual(labels(), ["✓ Done", "4/10", undefined]);
  assert.equal(requests.splice(0).length, 1, entry ? "Restored Today boot" : "Fresh Today boot");
  app.navigate("train");
  assert.equal(requests.length, 0);
  app.navigate("home");
  await new Promise(setImmediate);
  assert.deepEqual(labels(), ["✓ Done", "4/10", undefined]);
  assert.equal(requests.length, 1, "Train → Today");
}
