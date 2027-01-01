// Opens Today, Games, Insights and Openings on a fresh page and prints which reports they ask the server for.
// `test_first_reports.py` holds the reports that the server counts before they are asked for against this list.
import { Chess, El, html, load, validateFen, wholePage } from "./dom.mjs";

const noop = () => {};
const asked = new Set();
const answers = {
  "/api/puzzle/config": { enabled: true, has_engine: true },
  "/api/puzzle/day": { day: "2026-01-05", goals: {} },
  "/api/history": { games: [] },
  "/api/session": { empty: true },
  "/api/insights": { games: 0 },
};
const page = load(html, wholePage("({ navigate })"), url => {
  if (url.startsWith("/api/insights")) asked.add(url);
  return answers[url.split("?")[0]] ?? {};
}, () => ({
  Chess, validateFen, AbortSignal,
  Option: function Option(label, value) {
    const el = new El("option");
    el.textContent = label;
    el.attributes.value = value;
    return el;
  },
  Chessground: () => ({
    state: { dom: { bounds: { clear: noop }, redraw: noop }, drawable: { brushes: {} } },
    set: noop, setShapes: noop, setAutoShapes: noop, cancelMove: noop, stop: noop, redrawAll: noop,
  }),
}));
await page.pass(1000);
for (const way of ["tab-games", "games-insights", "mode-openings"]) {
  await page.press(way);
  await page.pass(1000);
}
console.log(JSON.stringify([...asked]));
