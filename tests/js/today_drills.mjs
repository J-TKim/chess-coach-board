import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("../../frontend/main.js", import.meta.url), "utf8");
const refresh = source.match(/async function refreshDrillProgress\(\) \{[\s\S]*?\n\}/)[0];
const rows = ["threats", "scan", "safety"].map(source => ({
  dataset: { source },
  querySelector(selector) {
    assert.equal(selector, ".chevron");
    return { before: badge => { this.badge = badge; } };
  },
}));
const picker = {
  querySelectorAll(selector) {
    if (selector === ".drill-progress") {
      return rows.filter(row => row.badge).map(row => ({ remove() { delete row.badge; } }));
    }
    assert.equal(selector, ".drill-row");
    return rows;
  },
};
const pending = [];
const refreshProgress = runInNewContext(refresh + "\nrefreshDrillProgress", {
  route: { kind: "home" }, trainingEnabled: true, drillProgressGen: 0,
  $: id => { assert.equal(id, "today-train"); return picker; },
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
pending[0]({ ok: true, json: () => ({ threats: { done: 1, goal: 10 } }) });
await old;
assert.deepEqual(labels(), ["✓ Done", "4/10", undefined]);
const failed = refreshProgress();
pending[2]({ ok: false });
await failed;
assert.deepEqual(labels(), [undefined, undefined, undefined]);
