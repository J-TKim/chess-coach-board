import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

const read = file => readFileSync(new URL("../../frontend/" + file, import.meta.url), "utf8");
const html = read("index.html");
const insights = read("insights.js").split('from "/main.js";')[1].replace(/^export /gm, "");
const curve = read("training.js").match(/function ratingCurveSvg\([\s\S]*?\n\}/)[0];
const escape = read("main.js").match(/const escapeHtml = [\s\S]*?;\r?\n\r?\n/)[0];
const nodes = new Map();
const element = () => ({
  options: [], textContent: "", innerHTML: "", hidden: true,
  addEventListener(event, fn) { this["on" + event] = fn; },
  querySelectorAll: () => [],
  setAttribute(key, value) { this[key] = value; },
  removeAttribute(key) { delete this[key]; },
  replaceChildren() { this.innerHTML = ""; },
});
const $ = id => {
  assert.ok(html.includes('id="' + id + '"'), id);
  if (!nodes.has(id)) nodes.set(id, element());
  return nodes.get(id);
};
let navigation;
const pending = [];
const ui = runInNewContext([escape, curve, insights, "initInsights();", "({loadInsights, renderProgress, renderTodayProgress, ratingCurveSvg})"].join("\n"), {
  $, window: element(), document: { createElement: element }, lsGet: () => null, lsSet: () => {},
  navigate: (kind, opts) => { navigation = [kind, opts.anchor]; },
  fetch: url => {
    if (url.startsWith("/api/insights?")) return Promise.resolve({ json: () => ({ games: 1 }) });
    assert.ok(url.startsWith("/api/insights/progress?"), url);
    return new Promise(resolve => pending.push({ url, reply: data => resolve({ json: () => data }) }));
  },
});
const card = $("today-progress");
const desktop = element(), mobile = element();
const button = html.split('id="today-progress"')[1].split("</button>")[0];
card.querySelector = selector => {
  assert.ok(button.includes(`class="${selector.slice(1)}"`));
  return selector === ".desktop" ? desktop : mobile;
};
const body = $("insights-progress-body");
const section = $("insights-progress");
function toggle(open) {
  section.open = open;
  section.ontoggle({ target: section });
}
assert.match(ui.ratingCurveSvg([1200, 1201]), /M0\.0,44\.0 L260\.0,4\.0/);
assert.doesNotMatch(ui.ratingCurveSvg([1200, 1201]), /<circle/);
assert.match(ui.ratingCurveSvg([1200, 1201]), /d="M0,48 L0\.0,44\.0 L260\.0,4\.0 L260,48 Z"/);
assert.match(ui.ratingCurveSvg([1200, 1201], true), /d="M4,48 L4\.0,44\.0 L256\.0,4\.0 L256,48 Z"/);
const text = () => body.innerHTML.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim();
function checkWording() {
  assert.equal(card["aria-label"], desktop.textContent);
  assert.doesNotMatch([desktop.textContent, mobile.textContent, text(), $("insights-record").innerHTML].join(" "), /break|rest|should|keep going/i);
}
const day = {
  date: "2026-12-09", time_class: "rapid", games: 17, results: { win: 7, draw: 0, loss: 10 },
  start: 799, end: 775, change: -24, sigma: 8, changes: 100, band: 66, verdict: "Inside normal swing",
};
const empty = { n: 0, count: 0, rate: null, ci: null };
const week = {
  week: "2026-W49", rating: 799, games: 0, moves: 0, errors: empty, hung_mate: empty,
  adherence: empty, drills: { right: 0, answered: 0 },
};
const latest = {
  week: "2026-W50", rating: 775, games: 17, moves: 500,
  errors: { n: 500, count: 40, rate: 8, ci: [6, 10] },
  hung_mate: { n: 500, count: 5, rate: 1, ci: [0, 2.5] },
  adherence: { n: 520, count: 510, rate: 98.1, ci: [96, 99.9] },
  drills: { right: 7, answered: 9 },
};
toggle(true);
assert.equal(pending.length, 0, "The initial open attribute must not fetch Progress on Today");
toggle(false);
ui.renderTodayProgress(day);
assert.equal(card.hidden, false);
const rating = "799\u00a0→\u00a0775\u00a0(−24)";
assert.equal(desktop.textContent, `Last session · 17 rapid games · ${rating} · Inside normal swing (±66)`);
assert.equal(card["aria-label"], desktop.textContent);
assert.equal(mobile.textContent, rating);
card.onclick();
assert.deepEqual(navigation, ["games", "insights-progress-title"]);
assert.ok($("insights-progress").open);
checkWording();

const habits = [{ label: "Moves without a hung piece", kept: 495, n: 500, rate: 99 }];
$("history-col").hidden = false;
await ui.loadInsights();
toggle(true);
assert.equal(pending.length, 1, "Opening the section during navigation must not fetch twice");
assert.match($("insights-record").innerHTML, /1 game/);
assert.equal(text(), "Loading progress…");
pending.shift().reply({ day: { ...day, habits }, weeks: [week, latest] });
await new Promise(setImmediate);
assert.ok(body.innerHTML.includes(rating));
for (const phrase of [
  "17 rapid games", "7W–0D–10L", "799 → 775 (−24)", "Inside normal swing (±66)", "σ = 8.0 points per game", "100 rating changes",
  "Moves without a hung piece", "99% (n=500)", "95% confidence intervals", "2026-W50", "8 (6–10) n=500",
  "1 (0–2.5) n=500", "7/9 n=9", "98.1% (96–99.9) n=520", "2026-W49 799 — — — — —",
]) assert.ok(text().includes(phrase), phrase + " missing from " + text());
assert.equal(body.innerHTML.match(/<circle /g).length, 2);
assert.ok(body.innerHTML.indexOf('scope="row">2026-W50') < body.innerHTML.indexOf('scope="row">2026-W49'));
checkWording();

toggle(false);
await ui.loadInsights();
assert.equal(pending.length, 0, "A closed section must not fetch Progress");
toggle(true);
assert.equal(pending.length, 1, "Reopening must refresh Progress");
$("insights-class").onchange({ target: { value: "blitz" } });
assert.equal(pending.length, 2);
assert.match(pending[1].url, /time_class=blitz/);
pending[1].reply({ day: { ...day, time_class: "blitz", sigma: 7.726, band: 64 }, weeks: [latest] });
await new Promise(setImmediate);
pending[0].reply({ day: null, weeks: [] });
await new Promise(setImmediate);
assert.match(text(), /σ = 7\.7 points per game/);
assert.match(desktop.textContent, /17 blitz games/);
await ui.loadInsights();
toggle(false);
pending[2].reply({ day: null, weeks: [] });
await new Promise(setImmediate);
assert.match(desktop.textContent, /17 blitz games/);
checkWording();

ui.renderProgress({ day: {
  ...day, start: 764, change: 11, sigma: null, changes: 9, band: null, verdict: null,
}, weeks: [week] });
assert.match(text(), /Not enough games for a noise band/);
assert.match(desktop.textContent, /764\u00a0→\u00a0775\u00a0\(\+11\)/);
assert.equal(mobile.textContent, "764\u00a0→\u00a0775\u00a0(+11)");
assert.doesNotMatch(body.innerHTML, /Habits kept|NaN|undefined|null/);
assert.equal(body.innerHTML.match(/<circle /g).length, 1);
checkWording();

ui.renderProgress({ day: {
  ...day, games: 1, start: null, change: null, band: null, sigma: null, changes: 0, verdict: null,
}, weeks: [week] });
assert.match(desktop.textContent, /1 rapid game · —\u00a0→\u00a0775/);
assert.equal(mobile.textContent, "—\u00a0→\u00a0775");
assert.doesNotMatch(text(), /NaN|null|undefined|\(0\)/);
checkWording();

ui.renderTodayProgress(null);
assert.ok(card.hidden);
ui.renderProgress({ day: null, weeks: [] });
assert.equal(text(), "No rated games yet");
assert.match($("insights-record").innerHTML, /1 game/);
assert.ok(card.hidden);
assert.equal(desktop.textContent, "");
assert.equal(mobile.textContent, "");
checkWording();
console.log("Progress and Today fixtures passed");
