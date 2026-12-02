// Runs the shared golden vectors against server/data/phone/srs.js. pytest runs this file with node
// (tests/test_deck_golden.py), so no JS test runner or dependency is needed.
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const srs = require(path.join(__dirname, "../../server/data/phone/srs.js"));
const vectors = JSON.parse(fs.readFileSync(path.join(__dirname, "../golden/deck_vectors.json"), "utf8"));

assert.deepEqual(srs.DECK_GAPS, vectors.constants.review_gaps);
assert.equal(srs.DECK_RETIRE_STREAK, vectors.constants.retire_streak);
assert.equal(srs.DECK_NEW_PER_DAY, vectors.constants.new_per_day);
assert.equal(srs.DAY_START_HOUR, vectors.constants.day_start_hour);

let checked = 0;
for (const v of vectors.srs_state) {
  assert.deepEqual(srs.deckState(v.history), v.expect, v.name);
  checked++;
}
for (const v of vectors.merge) {
  assert.deepEqual(srs.mergeCards(v.cards), v.expect, v.name);
  checked++;
}
for (const v of vectors.merged_state) {
  const { canonical } = srs.mergeCards(v.cards);
  const merged = srs.mergeHistories(v.histories, canonical);
  for (const id of Object.keys(v.expect)) assert.deepEqual(srs.deckState(merged[id] || []), v.expect[id], `${v.name}: ${id}`);
  checked++;
}
for (const v of vectors.plan) {
  assert.deepEqual(srs.deckPlan(v.ids, v.histories, v.today, v.cap), v.expect, v.name);
  checked++;
}
console.log(`golden vectors passed: ${checked}`);
