const DECK_GAPS = [3, 7];
const DECK_RETIRE_STREAK = 3;
const DECK_NEW_PER_DAY = 10;
const DAY_START_HOUR = 3;

function ymdLocal(date) {
  const m = date.getMonth() + 1;
  const d = date.getDate();
  return `${date.getFullYear()}-${m < 10 ? "0" : ""}${m}-${d < 10 ? "0" : ""}${d}`;
}

function trainingDay(at) {
  const moment = new Date(at);
  moment.setHours(moment.getHours() - DAY_START_HOUR);
  return ymdLocal(moment);
}

function addDays(ymd, days) {
  const p = ymd.split("-").map(Number);
  return new Date(Date.UTC(p[0], p[1] - 1, p[2] + days)).toISOString().slice(0, 10);
}

function isoDate(value) {
  return String(value || "").replace(/\./g, "-");
}

function mergeKey(fen, played) {
  return `${fen.split(/\s+/).slice(0, 4).join(" ")}|${played}`;
}

function mergeCards(cards) {
  const before = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
  const ordered = cards.slice().sort((a, b) => {
    const byDate = before(isoDate(b.date), isoDate(a.date));
    if (byDate !== 0) return byDate;
    const byGame = before(String(b.game || ""), String(a.game || ""));
    if (byGame !== 0) return byGame;
    if ((a.ply || 0) !== (b.ply || 0)) return (a.ply || 0) - (b.ply || 0);
    return before(String(a.id), String(b.id));
  });
  const first = {};
  const found = {};
  const canonical = {};
  for (const card of ordered) {
    const key = mergeKey(card.fen, card.played);
    if (!(key in first)) first[key] = card.id;
    const head = first[key];
    canonical[card.id] = head;
    (found[head] = found[head] || new Set()).add(card.game);
  }
  const games = {};
  for (const head of Object.keys(found)) games[head] = found[head].size;
  return { canonical, games };
}

function mergeHistories(histories, canonical) {
  const merged = {};
  for (const id of Object.keys(histories)) {
    const head = id in canonical ? canonical[id] : id;
    merged[head] = (merged[head] || []).concat(histories[id]);
  }
  return merged;
}

function orderedHistory(history) {
  const seen = new Set();
  const unique = [];
  for (const attempt of history) {
    const identity = attempt.id ? `id:${attempt.id}` : `at:${attempt.at}|${!!attempt.ok}|${attempt.played == null ? "" : attempt.played}`;
    if (!seen.has(identity)) {
      seen.add(identity);
      unique.push(attempt);
    }
  }
  return unique
    .map((attempt, index) => ({ attempt, index, time: new Date(attempt.at).getTime() }))
    .sort((a, b) => a.time - b.time || a.index - b.index)
    .map(item => item.attempt);
}

function deckState(history) {
  const ordered = orderedHistory(history);
  let streak = 0;
  let due = null;
  let retired = false;
  for (const attempt of ordered) {
    const day = trainingDay(attempt.at);
    if (retired || (due !== null && day < due)) continue;
    if (!attempt.ok) {
      streak = 0;
      due = addDays(day, 1);
      continue;
    }
    streak += 1;
    if (streak >= DECK_RETIRE_STREAK) {
      retired = true;
      due = null;
    } else {
      due = addDays(day, DECK_GAPS[streak - 1]);
    }
  }
  return { streak, due, retired, n: ordered.length };
}

function isDue(state, today) {
  return !state.retired && (state.due === null || state.due <= today);
}

function deckPlan(ids, histories, today, cap) {
  const limit = typeof cap === "number" ? cap : DECK_NEW_PER_DAY;
  const due = [];
  const introduced = [];
  const unseen = [];
  let retired = 0;
  ids.forEach((id, index) => {
    const history = orderedHistory(histories[id] || []);
    if (!history.length) {
      unseen.push(id);
      return;
    }
    const state = deckState(history);
    if (state.retired) retired += 1;
    if (trainingDay(history[0].at) === today) introduced.push(id);
    else if (isDue(state, today)) due.push({ due: state.due || "", index, id });
  });
  due.sort((a, b) => (a.due < b.due ? -1 : a.due > b.due ? 1 : a.index - b.index));
  return {
    due: due.map(item => item.id),
    introduced,
    fresh: unseen.slice(0, Math.max(0, limit - introduced.length)),
    unseen: unseen.length,
    retired
  };
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { DECK_GAPS, DECK_RETIRE_STREAK, DECK_NEW_PER_DAY, DAY_START_HOUR, mergeKey, mergeCards, mergeHistories, deckState, isDue, deckPlan };
}
