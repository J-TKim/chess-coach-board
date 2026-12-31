// Insights: what costs the most, one cause with its moves, the phases, the weeks and the clock. The whole page runs on the real
// index.html, in a small browser, with a server that has made-up games.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { El, load, settle } from "./dom.mjs";

const read = name => readFileSync(new URL("../../frontend/" + name, import.meta.url), "utf8");
const html = read("index.html");
const script = name => read(name).replace(/^import [^;]+;/gm, "").replace(/^export /gm, "");
// Two of the files have a function of the same name. What is asked of `openGameAt` is written down on the way.
const app = [
  script("notes.js"), script("training.js"), script("insights.js").replaceAll("renderProgress", "renderRatingProgress"),
  script("photos.js"), script("main.js"), "{ const open = openGameAt; openGameAt = (...args) => { opened.push(args); return open(...args); }; }", "({ navigate })",
].join("\n");
const { Chess, validateFen } = await import("data:text/javascript;base64," + Buffer.from(read("vendor/chess.min.js")).toString("base64"));
const noop = () => {};
const text = el => el.textContent.replace(/\s+/g, " ").trim();
const plain = value => JSON.parse(JSON.stringify(value));

// --- what the server answers ---
const line = "e4 e5 Nf3 Nc6 Bc4 Nd4 Nxe5 Qg5 Nxf7 Qxg2 Rf1 Qxe4+ Be2 Nf3#".split(" ");
const pgn = '[White "Ann"]\n[Black "Ben"]\n[Result "0-1"]\n\n1. e4 e5 2. Nf3 Nc6 3. Bc4 Nd4 4. Nxe5 Qg5 5. Nxf7 Qxg2 6. Rf1 Qxe4+ 7. Be2 Nf3# 0-1';
function example(node, loss, changes = {}) {
  const board = new Chess();
  const move = line.slice(0, node + 1).map(san => board.move(san)).at(-1);
  return {
    game_id: "game-1", side: node % 2 ? "black" : "white", node, fen: board.fen(), uci: move.lan, san: move.san,
    opponent: node % 2 ? "Ann" : "Ben", day: "2026-01-04", loss, ...changes,
  };
}
const cause = (key, share, moves, games, examples = [], few = false) => ({ key, share, moves, games, few, examples });
const hung = [example(8, 31), example(5, 23, { opponent: "Cy <b>", san: "Nd4 <i>", day: "2026-01-12", game_id: "game-2" })];
const causes = [
  cause("missed_tactic", 35, 44, 12, [example(6, 48)]),
  cause("small_slips", 18, null, null),
  cause("hung_piece", 15, 18, 9, hung, true),
  cause("positional", 14, 33, 11),
  cause("endgame_technique", 7, 11, 5, [], true),
  cause("allowed_mate", 4, 2, 2, [example(12, 90)], true),
  cause("from_the_future", 3, 9, 9, [example(6, 9)]),
  cause("opening_inaccuracy", 2, 14, 9),
  cause("allowed_fork", 1, 3, 1, [], true),
  cause("king_safety", 1, 6, 5),
  cause("delayed_material", 1, 2, 2),
  cause("other", 1, 1, 1),
];
const factor = (name, title, lines, unranked = null, note = null) => ({ factor: name, title, lines, unranked, note });
const factors = [
  factor("tag", "Mistake type", ["**missing tactics**: a sentence of the server (95% CI 1 to 2)"]),
  factor("sub", "Mistake sub-type", []),
  factor("time_bucket", "Time spent on the move", ["**5-10s**: a sentence"]),
  factor("phase", "Game phase", ["**middlegame**: a sentence"]),
  factor("color", "Your colour", ["**black**: 92.17 win%/game (95% CI 36.59 to 158.59)", "**white**: less"], "Not ranked: green.", "Only a note."),
];
const ranking = {
  filter: "every time class, last 30 days", games: 18, counted: null, summary: "18 games, 700 moves.", factors, causes,
  phases: [{ key: "opening", share: 21 }, { key: "middlegame", share: 54 }, { key: "endgame", share: 25 }],
  times: [{ key: "<5s", share: 25 }, { key: "5-10s", share: 40 }, { key: "10-30s", share: 29 }, { key: "30s+", share: 6 }],
};
const { causes: _c, phases: _p, times: _t, ...oldRanking } = ranking;
const nothing = { filter: "blitz only", games: 0, counted: null, summary: null, factors: [], causes: [], phases: [], times: [] };
const summary = {
  games: 18, avg_accuracy: 88.3, results: { win: 10, loss: 8, draw: 0 }, mistake_totals: { inaccuracy: 51, mistake: 22, blunder: 1 },
  top_motifs: [{ text: "**missing tactics**: a recurring theme", source: "engine" }], themes_window: "last 30 days",
  weakest_phase_text: "**middlegame**: the weakest phase",
};
const rating = {
  date: "2026-01-04", games: 2, time_class: "rapid", start: 900, end: 912, change: 12, band: 20, verdict: "Within the noise",
  results: { win: 2, draw: 0, loss: 0 }, sigma: 8, changes: 40, habits: [],
};
const none = { n: 0 };
const week = (name, loss_per_game) => ({
  week: name, rating: 912, games: 2, errors: none, hung_mate: none, adherence: none, drills: { answered: 0 }, loss_per_game,
});
const weeks = [week("2025-W50", 999), week("2025-W52", 171), week("2026-W01", null), week("2026-W53", 158), week("2027-W01", 80)];
const row = (game_id, reviewed_side) => ({
  game_id, is_me: true, reviewed_side, speed: "rapid", has_pgn: true, white: "Ann", black: "Ben", player_result: "win", date: "2026.01.04", pgn,
});
const answers = {
  "/api/puzzle/config": { enabled: true, has_engine: true, your_rating: 1200, streak: 0, daily_streak: 3, best_daily_streak: 5 },
  "/api/puzzle/day": { day: "2026-01-05", goals: {} },
  "/api/puzzle/next": {},
  "/api/history": { games: [row("game-1", "white"), row("game-2", "black")], day: rating },
  "/api/session": { empty: true },
  "/api/analyze": { status: "running" },
  "/api/insights": summary,
  "/api/insights/importance": ranking,
  "/api/insights/progress": { day: rating, weeks },
};
const never = new Error("offline");

async function start(changes = {}, options) {
  const boards = new Map(), opened = [];
  const page = load(html, app, (url, body) => {
    const answer = { ...answers, ...changes }[url.split("?")[0]] ?? {};
    return typeof answer === "function" ? answer(url, body) : answer;
  }, () => ({
    Chess, validateFen, AbortSignal, opened,
    Option: function Option(label, value, _, selected) {
      const el = new El("option");
      el.textContent = label;
      Object.assign(el.attributes, { value, ...(selected && { selected: "" }) });
      return el;
    },
    Chessground(el, config) {
      boards.set(el, config);
      return {
        state: { dom: { bounds: { clear: noop }, redraw: noop }, drawable: { brushes: {} } },
        set: noop, setShapes: noop, setAutoShapes: noop, cancelMove: noop, stop: noop, redrawAll: noop,
      };
    },
  }), options);
  page.press = (press => async target => {
    await press(target);
    await page.pass(100);
  })(page.press);
  for (const way of ["back", "forward"]) page[way] = async () => {
    page.history[way]();
    await page.pass(100);
  };
  await page.pass(1000);
  return { ...page, boards, opened };
}
async function open(changes, options) {
  const page = await start(changes, options);
  await page.press("tab-games");
  // Today and Games have asked for some of the numbers. What counts here is what Insights asks for.
  for (const kind of ["", "/importance"]) page.asked(url(kind));
  await page.press("games-insights");
  return page;
}

const place = ({ $, document, history }) => {
  const heading = text($($("root-header").hidden ? "task-title" : "root-title"));
  assert.equal(document.title, heading + " · Chess Coach Board");
  return [heading, document.querySelectorAll(".tabs [aria-current=page]").map(text).join(), history.state.kind];
};
const insights = ["Insights", "Games", "games"];
const focused = page => page.document.activeElement?.dataset.key ?? page.document.activeElement?.id;
const rows = ({ document }) => document.querySelectorAll("#insights-causes .cause");
const share = el => el.attributes.style?.match(/--share: (.+)/)?.[1];
const name = el => text(el.querySelector("h3"));
const practise = el => el.querySelector("[data-practise]");
// The two buttons of the list: in the rows for a phone, in a column with their pictures for a laptop.
const offers = page => rows(page).filter(practise).map(el => [name(el), text(practise(el)), practise(el).className]);
const column = ({ document }) => document.querySelectorAll(".cause-exercises[role] > li").map(el => [
  text(el.querySelector("b")), text(practise(el)), practise(el).className, el.querySelector(".cover[aria-hidden] use").getAttribute("href"),
]);
const ranked = (...keys) => ({ "/api/insights/importance": { ...ranking, causes: keys.map(key => causes.find(c => c.key === key)) } });
const opener = (page, key) => page.document.querySelector(`#insights-causes [data-cause="${key}"]`);
const moments = ({ $ }) => $("insights-cause").querySelectorAll("li > button");
const pick = async ({ $, pass }, id, value) => {
  $(id).value = value;
  $(id).fire("change", { target: $(id) });
  await pass(100);
};
const chosen = ({ $ }) => $("insights-factor").options.find(el => el.hasAttribute("selected")).value;
const url = (kind, days = 30, time = "all") => `/api/insights${kind}?days=${days}&time_class=${time}`;

// The games come first, then the causes by the share that they cost, with the words of the page and the numbers of the server.
{
  const page = await open();
  const { $, document } = page;
  assert.deepEqual(place(page), insights);
  assert.equal(text($("insights-record")), "18 games 10 won · 8 lost 88.3% Average accuracy".replace(/ (?=10|88|Av)/g, ""));
  assert.deepEqual(rows(page).map(name), [
    "Missed tactics", "Small slips", "Hanging pieces", "Positional", "Endgame technique", "Allowed mate", "Opening", "Walked into forks",
    "Exposed king", "Material lost later", "Other",
  ], "a cause that the page has no name for is left out");
  assert.deepEqual(rows(page).map(el => text(el.querySelector(".share"))),
    ["35%", "18%", "15%", "14%", "7%", "4%", "2%", "1%", "1%", "1%", "1%"]);
  assert.deepEqual(rows(page).map(share), ["35", "18", "15", "14", "7", "4", "2", "1", "1", "1", "1"]);
  assert.match(rows(page)[0].parentElement.attributes.style, /--most: 35\b/, "the longest bar of the laptop is the first");
  assert.deepEqual(rows(page).map(el => el.classList.contains("cause-first")), [true, ...Array(10).fill(false)]);
  assert.match(text(rows(page)[0]), /44 moves in 12 games/);
  assert.match(text(rows(page)[7]), /3 moves in 1 game(?!s)/);
  assert.doesNotMatch(text(rows(page)[1]), /moves|games|Practise/, "small slips have no count and no exercise");
  assert.deepEqual(rows(page).filter(el => /Few games so far/.test(text(el))).map(name),
    ["Hanging pieces", "Endgame technique", "Allowed mate", "Walked into forks"]);
  assert.match(text($("insights-causes")), /With fewer than 5 games or 30 moves, the share is only a hint\./);
  assert.doesNotMatch(text($("insights-causes")), /Stockfish/);
  assert.deepEqual(document.querySelectorAll("#insights-causes [data-cause]").map(el => el.dataset.cause),
    ["missed_tactic", "hung_piece", "allowed_mate"], "a cause without examples is not a button");
  assert.deepEqual(offers(page), [
    ["Missed tactics", "Practise Tactics", "primary mobile"], ["Hanging pieces", "Practise Safety", "secondary mobile"],
  ], "only two causes have a button in the list");
  assert.deepEqual(column(page), [
    ["Missed tactics", "Practise Tactics", "primary", "#cover-lichess"], ["Hanging pieces", "Practise Safety", "secondary", "#cover-safety"],
  ]);
  assert.match(text(document.querySelector(".cause-practise")), /^What to practise.*Few games so far ?With fewer than 5 games/);
  assert.ok($("insights-themes").hidden && !$("insights-causes-title").hidden);
  assert.equal(text($("insights-cause-body")), "");
}

// Draws are told when there are some, an accuracy only when there is one, and a cause of nothing is no cause.
{
  const page = await open({
    "/api/insights": { ...summary, games: 1, avg_accuracy: null, results: { win: 0, loss: 0, draw: 1 } },
    "/api/insights/importance": { ...ranking, causes: [cause("small_slips", 60, null, null), cause("positional", 40, 31, 5), cause("other", 0, 1, 1)] },
  });
  assert.equal(text(page.$("insights-record")), "1 game0 won · 0 lost · 1 drawn");
  assert.deepEqual(rows(page).map(name), ["Small slips", "Positional"]);
  assert.doesNotMatch(text(page.$("insights-causes")), /Few games|only a hint/);
}

// The buttons belong to the first two causes with an exercise of their own. Openings is a page, not an exercise.
for (const [keys, two] of [
  [["hung_piece", "allowed_mate", "positional", "missed_tactic"], [["Hanging pieces", "safety"], ["Positional", "your_games"]]],
  [["small_slips", "opening_inaccuracy", "allowed_fork", "king_safety", "delayed_material"], [["Walked into forks", "lichess"], ["Material lost later", "your_games"]]],
  [["small_slips", "allowed_mate", "hung_piece"], [["Allowed mate", "safety"]]],
  [["endgame_technique"], [["Endgame technique", "endgame"]]],
  [["opening_inaccuracy", "small_slips"], []],
]) {
  const page = await open(ranked(...keys));
  assert.equal(rows(page).length, keys.length);
  assert.deepEqual(offers(page).map(([of, , look]) => [of, look]), two.map(([of], i) => [of, ["primary mobile", "secondary mobile"][i]]), keys.join());
  assert.deepEqual(column(page).map(([of, , look, cover]) => [of, look, cover]),
    two.map(([of, source], i) => [of, ["primary", "secondary"][i], "#cover-" + source]), keys.join());
  assert.equal(page.document.querySelectorAll(".cause-practise h2.desktop").map(text).join(), two.length ? "What to practise" : "", "no heading over nothing");
}

// Each of the two leads to its exercise, and back leads to it again.
for (const [twin, title, kind, source, key] of [
  [0, "Tactics", "solve", "lichess", "practise-missed_tactic"], [1, "Safety", "drill", "safety", "practise-hung_piece"],
  [2, "Tactics", "solve", "lichess", "practise-missed_tactic"], [3, "Safety", "drill", "safety", "practise-hung_piece"],
]) {
  const page = await open();
  page.window.scrollY = 140;
  await page.press(page.document.querySelectorAll("#insights-causes [data-practise]")[twin]);
  assert.deepEqual([place(page), page.history.state.source], [[title, "Today", kind], source]);
  await page.back();
  assert.deepEqual([place(page), page.window.scrollY, focused(page)], [insights, 140, key]);
}

// On its own page every cause but the small slips has a button. It leads to what trains the cause, and back leads to the button.
for (const [key, label, title, kind, source] of [
  ["missed_tactic", "Practise Tactics", "Tactics", "solve", "lichess"],
  ["hung_piece", "Practise Safety", "Safety", "drill", "safety"],
  ["positional", "Practise From your games", "From your games", "solve", "your_games"],
  ["endgame_technique", "Practise Endgames", "Endgames", "solve", "endgame"],
  ["allowed_mate", "Practise Safety", "Safety", "drill", "safety"],
  ["opening_inaccuracy", "Practise Openings", "Openings", "openings", undefined],
  ["allowed_fork", "Practise Tactics", "Tactics", "solve", "lichess"],
  ["king_safety", "Practise Tactics", "Tactics", "solve", "lichess"],
  ["delayed_material", "Practise From your games", "From your games", "solve", "your_games"],
  ["other", "Practise From your games", "From your games", "solve", "your_games"],
]) {
  const page = await open({ "/api/insights/importance": { ...ranking, causes: causes.map(c => c.key === key ? { ...c, examples: hung } : c) } });
  await page.press(opener(page, key));
  const [cause] = place(page), button = practise(page.$("insights-cause"));
  assert.deepEqual([text(button), button.className], [label, "butter"]);
  assert.ok(!button.disabled && !button.title);
  page.window.scrollY = 140;
  await page.press(button);
  assert.deepEqual(place(page), [title, kind === "openings" ? "Openings" : "Today", kind], key);
  assert.equal(page.history.state.source, source);
  await page.back();
  assert.deepEqual(place(page), [cause, "Games", "games"]);
  assert.deepEqual([page.window.scrollY, focused(page)], [140, "practise-" + key]);
}

// Without Stockfish the exercises that need it are off, and the page says why.
{
  const page = await open({
    "/api/puzzle/config": { ...answers["/api/puzzle/config"], has_engine: false },
    "/api/insights/importance": { ...ranking, causes: [cause("positional", 60, 33, 11, hung), cause("missed_tactic", 40, 44, 12)] },
  });
  const reason = "From your games and Endgames require Stockfish.";
  const buttons = page.document.querySelectorAll("#insights-causes [data-practise]");
  assert.deepEqual(buttons.map(el => [text(el), !!el.disabled]), [
    ["Practise From your games", true], ["Practise Tactics", false], ["Practise From your games", true], ["Practise Tactics", false],
  ]);
  for (const el of [buttons[0], buttons[2]]) {
    assert.equal(el.title, reason);
    assert.equal(text(page.$(el.getAttribute("aria-describedby"))), reason);
  }
  assert.equal(text(page.$("insights-causes")).split(reason).length, 2, "said once, whatever number of buttons is off");
  await page.press(opener(page, "positional"));
  assert.ok(practise(page.$("insights-cause")).disabled);
  assert.match(text(page.$("insights-cause")), new RegExp("Practise From your games ?" + reason));
}

// A cause opens its moves. A move opens its game, and each step back leads to where the press was.
{
  const page = await open();
  const { $, boards, opened, window, history } = page;
  for (const kind of ["", "/importance", "/progress"]) assert.equal(page.asked(url(kind)).length, 1, kind);
  window.scrollY = 420;
  await page.press(opener(page, "hung_piece"));
  assert.deepEqual(place(page), ["Hanging pieces", "Games", "games"]);
  assert.deepEqual([history.state.source, history.state.cause], ["insights", "hung_piece"]);
  assert.deepEqual([window.scrollY, focused(page)], [0, "root-title"]);
  assert.deepEqual([text($("root-back")), $("root-back").getAttribute("aria-label")], ["Insights", "Back to Insights"]);
  assert.ok($("insights-cause").shown && !$("insights-body").shown);
  for (const kind of ["", "/importance", "/progress"]) assert.equal(page.asked(url(kind)).length, 0, "its numbers are there already");
  const head = $("insights-cause").querySelector(".cause-head");
  assert.match(text(head), /^15% of the win chance you lost ?18 moves in 9 games ?Few games so far ?Practise Safety$/);

  assert.deepEqual(moments(page).map(el => plain(boards.get(el.firstElementChild))), hung.map(({ fen, side, uci }) => (
    { fen, orientation: side, viewOnly: true, coordinates: false, lastMove: [uci.slice(0, 2), uci.slice(2, 4)] })));
  assert.deepEqual(moments(page).map(el => [...el.querySelectorAll("b, strong, .moment-game > span")].map(text)), [
    ["5.Nxf7", "−31%", "Ben", "Jan 4"], ["3…Nd4 <i>", "−23%", "Cy <b>", "Jan 12"],
  ], "the costliest first, as the server sends them");
  assert.equal(moments(page)[0].getAttribute("aria-label"), "Ben, Jan 4, 5.Nxf7. Win chance lost 31%. Review game.");
  assert.ok($("insights-scope").shown);

  window.scrollY = 260;
  await page.press(moments(page)[1]);
  assert.deepEqual(plain(opened).map(args => args.slice(0, 3)), [["game-2", "black", 5]]);
  assert.deepEqual(place(page), ["Game review", "Games", "review"]);
  assert.deepEqual([history.state.side, history.state.node, history.state.practice], ["black", 5, false]);
  await page.back();
  assert.deepEqual(place(page), ["Hanging pieces", "Games", "games"]);
  assert.deepEqual([window.scrollY, focused(page)], [260, "example-game-2-black-5"]);
  assert.equal(moments(page).length, 2);
  await page.press("root-back");
  assert.deepEqual(place(page), insights);
  assert.ok(!$("insights-cause").shown && $("insights-body").shown);
  assert.deepEqual([window.scrollY, focused(page)], [420, "cause-hung_piece"]);
  assert.equal(moments(page).length, 0);
  await page.forward();
  assert.deepEqual(place(page), ["Hanging pieces", "Games", "games"]);
  await page.press($("insights-cause").querySelector("[data-practise]"));
  assert.deepEqual(place(page), ["Safety", "Today", "drill"]);
  await page.back();
  assert.deepEqual(place(page), ["Hanging pieces", "Games", "games"]);
  assert.equal(focused(page), "practise-hung_piece");
  await page.press("tab-games");
  assert.deepEqual(place(page), ["Games", "Games", "games"], "the lit tab leads to its own place");
  const { id } = history.state;
  await page.press("tab-games");
  assert.equal(history.state.id, id, "and there it does nothing");
}

// The way back to Insights is one step also when Insights was opened from the list of games.
{
  const page = await open();
  await page.press(opener(page, "missed_tactic"));
  assert.deepEqual(place(page), ["Missed tactics", "Games", "games"]);
  assert.doesNotMatch(text(page.$("insights-cause")), /Few games/);
  await page.back();
  assert.deepEqual(place(page), insights);
  await page.press("tab-games");
  assert.deepEqual(place(page), ["Games", "Games", "games"]);
  await page.forward();
  assert.deepEqual(place(page), insights, "and that was the way back, not a new entry");
}

// A reload keeps the cause. Then the way back goes to Insights, and from there to the games.
{
  const entry = { version: 1, id: "now", parent: "gone", root: "games", kind: "games", source: "insights", cause: "hung_piece" };
  const page = await start({}, { entry });
  assert.deepEqual(place(page), ["Hanging pieces", "Games", "games"]);
  assert.equal(moments(page).length, 2);
  await page.press("root-back");
  assert.deepEqual(place(page), insights);
  assert.equal(rows(page).length, 11);
  assert.deepEqual([text(page.$("root-back")), page.history.state.cause], ["Games", undefined]);
  await page.press("root-back");
  assert.deepEqual(place(page), ["Games", "Games", "games"]);
}

for (const [key, answer] of [["positional", ranking], ["hung_piece", oldRanking]]) {
  const entry = { version: 1, id: "now", parent: "gone", root: "games", kind: "games", source: "insights", cause: key };
  const page = await start({ "/api/insights/importance": answer }, { entry });
  assert.equal(text(page.$("insights-cause")), "No example moves in this period.", key);
}

{
  const entry = { version: 1, id: "now", parent: "gone", root: "games", kind: "games", source: "insights", cause: "from_the_future" };
  const page = await start({}, { entry });
  assert.deepEqual(place(page), insights, "a cause without a name is no page");
  assert.equal(rows(page).length, 11);
  assert.ok(page.$("insights-body").shown && !page.$("insights-cause").shown);
  await page.press("tab-games");
  page.asked(url("/importance"));
  await page.back();
  assert.deepEqual(place(page), insights);
  assert.equal(page.asked(url("/importance")).length, 1, "the list asks for new numbers on every visit");
}

// A game that is not in the list any more leaves the player on the cause, with a word about it.
{
  let games = [];
  const page = await open({ "/api/history": () => ({ games, day: rating }) });
  const { $ } = page;
  await page.press(opener(page, "hung_piece"));
  assert.equal(text($("insights-status")), "");
  await page.press(moments(page)[0]);
  assert.match(text($("insights-status")), /^Could not open that game here/);
  assert.deepEqual(place(page), ["Hanging pieces", "Games", "games"]);
  await page.press("root-back");
  await page.press(opener(page, "hung_piece"));
  assert.equal(text($("insights-status")), "", "the word is gone with the page");
  games = answers["/api/history"].games;
  await page.press(moments(page)[0]);
  assert.deepEqual(place(page), ["Game review", "Games", "review"]);
  await page.back();
  assert.equal(text($("insights-status")), "");
}

// The phases are one press away, and so are the causes.
{
  const page = await open();
  const { $ } = page;
  const legend = () => $("insights-phases").querySelectorAll("li").map(text);
  assert.deepEqual(legend(), ["21%Opening", "54%Middlegame", "25%Endgame"]);
  assert.deepEqual($("insights-phases").querySelectorAll("[aria-hidden] > span").map(share), ["21", "54", "25"]);
  let shown = 0;
  $("insights-phases").scrollIntoView = () => { shown++; };
  await page.press("insights-phases-link");
  assert.deepEqual([shown, focused(page)], [1, "insights-phases-title"]);
  page.window.scrollY = 900;
  await page.press("insights-causes-link");
  assert.deepEqual([page.window.scrollY, focused(page)], [0, "root-title"]);
}
{
  const page = await open({ "/api/insights/importance": {
    ...ranking, phases: [{ key: "middlegame", share: 100 }, { key: "extra", share: 1 }], times: [{ key: "30s+", share: 9 }, { key: "extra", share: 1 }],
  } });
  assert.deepEqual(page.$("insights-phases").querySelectorAll("li").map(text), ["100%Middlegame"]);
  assert.deepEqual(page.$("insights-times").querySelectorAll("li").map(text), ["Over 30 s9%"]);
}
{
  const page = await open({ "/api/insights/importance": { ...ranking, phases: [], times: [] } });
  assert.ok(page.$("insights-phases").hidden && page.$("insights-times").hidden);
  assert.equal(page.$("insights-phases-link"), null);
}

// The last four weeks with games are a line: a dot for each week with a number, the highest number on top.
const picture = page => {
  const box = page.$("insights-weeks-body");
  const weeks = box.querySelectorAll("ol[role] > li");
  const svg = box.querySelector("svg[aria-hidden]");
  const line = svg.querySelector("path").getAttribute("d").match(/[ML][^ML]+/g) ?? [];
  const steps = line.map(step => [step[0], ...step.slice(1).split(" ").map(Number)]);
  const dots = weeks.map(el => el.attributes.style && Number(el.attributes.style.match(/^--y: ([\d.]+)$/)[1]));
  // The line goes through the dots, each in the middle of its week, and nowhere else.
  assert.deepEqual(steps.map(([, x, y]) => [x, y]), dots.flatMap((y, i) => y === undefined ? [] : [[i + .5, y]]));
  assert.deepEqual([svg.getAttribute("viewBox"), svg.getAttribute("preserveAspectRatio")], [`0 0 ${weeks.length} 96`, "none"]);
  for (const y of dots) assert.ok(y === undefined || y >= 26 && y <= 59, `${y}: the number above the dot and the date under it stay in the picture`);
  return { weeks: weeks.map(text), dots, line: steps.map(([step]) => step).join(""), latest: weeks.findIndex(el => el.classList.contains("latest")) };
};
const weekly = (...losses) => ({ "/api/insights/progress": { day: rating, weeks: losses.map((loss, i) => week(`2026-W0${i + 1}`, loss)) } });
{
  const page = await open();
  const { $ } = page;
  const { weeks, dots, line, latest } = picture(page);
  assert.deepEqual(weeks, ["Week of Dec 22: 171", "Week of Dec 29: —", "Week of Dec 28: 158", "Week of Jan 4: 80"]);
  assert.deepEqual([dots[0], dots[1], dots[3]], [26, undefined, 59]);
  assert.ok(dots[2] > 30 && dots[2] < 31);
  assert.deepEqual([line, latest], ["MML", 3], "the line has a gap at the week without a number");
  assert.match(text($("insights-weeks")), /Win chance lost per game, adding up each drop in percentage points\. Lower is better\./);
  assert.ok($("insights-times").shown);
  assert.deepEqual($("insights-times").querySelectorAll("li").map(text),
    ["Under 5 s25%", "5–10 s40%", "10–30 s29%", "Over 30 s6%"]);
  assert.deepEqual($("insights-times").querySelectorAll("li").map(share), ["25", "40", "29", "6"]);
}
for (const [losses, line, latest, dots, why] of [
  [[163, 171, 158, 149], "MLLL", 3, [38, 26, 45.5, 59], "as it is drawn"],
  [[158], "M", 0, [42.5], "one week stands in the middle"],
  [[158, 158, 158, 158], "MLLL", 3, [42.5, 42.5, 42.5, 42.5], "nothing changed, so the line is flat"],
  [[0, 0], "ML", 1, [42.5, 42.5], "weeks without a loss"],
  [[171, 163, null], "ML", 1, [36.325, 48.675, undefined], "the last dot is not the last week"],
  [[null, 90, null, 90], "MM", 3, [undefined, 42.5, undefined, 42.5], "a dot between two gaps has no line"],
]) {
  const page = await open(weekly(...losses));
  const drawn = picture(page);
  assert.deepEqual([drawn.line, drawn.latest], [line, latest], why);
  assert.deepEqual(drawn.weeks.map(words => words.split(": ")[1]), losses.map(loss => String(loss ?? "—")), why);
  dots.forEach((y, i) => assert.ok(y === drawn.dots[i] || Math.abs(y - drawn.dots[i]) < .01, `${why}: ${drawn.dots}`));
}
{
  // One terrible week takes the top. The others lie at the bottom, with their numbers in the picture.
  const high = picture(await open(weekly(171, 1999, 158, 163)));
  assert.ok(high.dots[1] === 26 && [0, 2, 3].every(i => high.dots[i] > 58));
  // A point more or less is no mountain.
  const { dots } = picture(await open(weekly(171, 170, 171, 170)));
  assert.ok(dots[1] > dots[0] && dots[1] - dots[0] < 2, `${dots}`);
}
{
  const page = await open({ "/api/insights/progress": { day: rating, weeks: [week("<i>soon</i>", 7)] } });
  assert.deepEqual(picture(page).weeks, ["Week of <i>soon</i>: 7"]);
}

// The last session stays folded, with everything it had. More ways has the sentences of the server for what is not drawn above.
{
  const page = await open();
  const { $ } = page;
  assert.equal(text($("insights-progress-title")), "Last session");
  assert.ok(!$("insights-progress").open);
  assert.match(text($("insights-progress-body")), /2 rapid games.*900 → 912 \(\+12\).*Within the noise.*2027-W01/);
  assert.equal(text($("insights-costs-title")), "More ways to look at it");
  assert.ok(!$("insights-costs").open && !$("insights-costs").hidden);
  assert.deepEqual($("insights-factor").options.map(text), ["Mistake sub-type", "Your colour"]);
  assert.equal(chosen(page), "color");
  assert.equal(text($("insights-mistakes")), "1 blunder · 22 mistakes · 51 inaccuracies");
  assert.match(text($("insights-costs-body")),
    /every time class, last 30 days: 18 games, 700 moves\. ?black: 92\.17 win%\/game \(95% CI 36\.59 to 158\.59\) ?white: less ?Not ranked: green\. ?Only a note\./);
  await pick(page, "insights-factor", "sub");
  assert.match(text($("insights-costs-body")), /Not enough data for a ranking yet\./);
  await pick(page, "insights-period", "7");
  assert.equal(chosen(page), "sub", "the choice stays in another period");
  await page.press("mode-openings");
  await page.press("tab-games");
  await page.press("games-insights");
  await pick(page, "insights-factor", "color");
  for (let step = 0; step < 3; step++) await page.back();
  assert.deepEqual([place(page)[0], chosen(page)], ["Insights", "sub"]);
}

// "Last 30 days" shows the two lists. The choice goes to every request, and the page says what it counts.
{
  const page = await open();
  const { $ } = page;
  const scope = $("insights-scope");
  assert.equal(text(scope), "Last 30 days");
  assert.deepEqual([scope.getAttribute("aria-expanded"), $("insights-class").shown, $("insights-period").shown], ["false", false, false]);
  await page.press(scope);
  assert.deepEqual([scope.getAttribute("aria-expanded"), $("insights-class").shown, $("insights-period").shown], ["true", true, true]);
  await pick(page, "insights-period", "0");
  assert.equal(text(scope), "All time");
  assert.match(text($("insights-record")), /^18 games/);
  await pick(page, "insights-class", "rapid");
  assert.match(text($("insights-record")), /^18 rapid games/, "the class stands with the games");
  for (const kind of ["", "/importance", "/progress"]) assert.equal(page.asked(url(kind, 0, "rapid")).length, 1, kind);
  await page.press(scope);
  assert.deepEqual([scope.getAttribute("aria-expanded"), $("insights-class").shown], ["false", false]);
  await page.press("root-back");
  assert.ok(!scope.shown, "it belongs to Insights");
}
{
  const page = await start();
  page.$("insights-period").value = "0"; // a browser may fill in an old choice when it loads the page again
  await page.press("tab-games");
  await page.press("games-insights");
  assert.equal(page.$("insights-period").value, "30");
}

// New numbers take the place of the old ones under the finger: the same button keeps the focus and the page does not move.
{
  const page = await open();
  const { $ } = page;
  const { focus } = El.prototype;
  const stays = async key => {
    const old = page.document.querySelectorAll(`[data-key="${key}"]`).find(el => el.shown);
    old.focus();
    El.prototype.focus = function (options) {
      assert.ok(options?.preventScroll, key);
      focus.call(this);
    };
    await pick(page, "insights-period", "30");
    El.prototype.focus = focus;
    assert.ok(!old.isConnected && page.document.activeElement.isConnected, key);
    assert.equal(focused(page), key);
  };
  await stays("cause-hung_piece");
  await stays("practise-missed_tactic");
  await page.press(opener(page, "hung_piece"));
  await stays("practise-hung_piece");
  await stays("example-game-1-white-8");
  await page.press("root-back");
  $("insights-factor").focus();
  await pick(page, "insights-period", "30");
  assert.equal(focused(page), "insights-factor");
}

// The list has each of its two buttons for the phone and for the laptop. The focus goes to the one that is drawn.
for (const [size, other] of [["mobile", "desktop"], ["desktop", "mobile"]]) {
  const page = await open();
  const drawn = el => !el || !el.classList.contains(other) && drawn(el.parentElement);
  const { getClientRects } = El.prototype;
  El.prototype.getClientRects = function () { return drawn(this) ? getClientRects.call(this) : []; };
  const button = () => page.document.querySelectorAll('[data-key="practise-hung_piece"]').filter(drawn);
  assert.equal(button().length, 1, size);
  button()[0].focus();
  await pick(page, "insights-period", "30");
  assert.ok(page.document.activeElement === button()[0], size);
  await page.press(button()[0]);
  await page.back();
  assert.ok(page.document.activeElement === button()[0], size);
  El.prototype.getClientRects = getClientRects;
}

// The first ranking takes its time. The games do not wait for it, and nothing that comes late takes the place of what was asked last.
{
  const page = await start();
  const { $ } = page;
  await page.press("tab-games");
  const [late, later, latest] = ["/importance", "", "/progress"].map(kind => page.hold(url(kind)));
  await page.press("games-insights");
  assert.match(text($("insights-causes")), /Ranking every game… the first load takes a few seconds\./);
  assert.equal(text($("insights-record")), "Loading insights…");
  assert.equal(text($("insights-weeks-body")), "Loading progress…");
  assert.ok($("insights-weeks").shown && !$("insights-causes-title").hidden && $("insights-causes").querySelector(".report-wait"));
  assert.ok($("insights-phases").hidden && $("insights-times").hidden && $("insights-costs").hidden && $("insights-themes").hidden);
  await later();
  assert.match(text($("insights-record")), /^18 games/);
  assert.match(text($("insights-causes")), /Ranking every game…/);
  await late();
  assert.equal(rows(page).length, 11);
  assert.doesNotMatch(text($("insights-causes")), /Ranking every game…/);
  await latest();
  assert.equal($("insights-weeks-body").querySelectorAll("li").length, 4);
}
{
  const few = days => ({
    "/api/insights": q => ({ ...summary, games: q.includes("days=7&") ? days : 18 }),
    "/api/insights/importance": q => q.includes("days=7&") ? { ...ranking, causes: [cause("other", 99, 1, 1)] } : ranking,
    "/api/insights/progress": q => ({ day: rating, weeks: q.includes("days=7&") ? weeks.slice(0, 1) : weeks }),
  });
  const page = await start(few(3));
  const { $ } = page;
  await page.press("tab-games");
  const old = ["", "/importance", "/progress"].map(kind => page.hold(url(kind)));
  await page.press("games-insights");
  await pick(page, "insights-period", "7");
  for (const arrive of old) await arrive();
  await page.pass(100);
  assert.match(text($("insights-record")), /^3 games/);
  assert.deepEqual(rows(page).map(name), ["Other"]);
  assert.equal($("insights-weeks-body").querySelectorAll("li").length, 1);
}

// Insights stands where it was left when all its numbers are there again.
{
  const page = await open();
  page.window.scrollY = 700;
  await page.press("mode-openings");
  const arrive = page.hold(url("/importance"));
  await page.back();
  assert.deepEqual([place(page)[0], page.window.scrollY], ["Insights", 0]);
  await arrive();
  await page.pass(100);
  assert.equal(page.window.scrollY, 700);
}

// A ranking that does not come leaves the games and says so. The sentences of before stand in for it. One press asks for all
// that is missing, and for nothing that is there or on its way.
{
  let ranked = never, progress = never;
  const page = await open({ "/api/insights/importance": () => ranked, "/api/insights/progress": () => progress });
  const { $, document } = page;
  const retry = id => $(id).querySelectorAll("button").find(el => text(el) === "Retry");
  assert.match(text($("insights-record")), /^18 games/);
  assert.match(text($("insights-causes")), /Could not load the importance table\./);
  assert.match(text($("insights-themes")), /a recurring theme.*the weakest phase/);
  assert.ok(!$("insights-themes").hidden && $("insights-costs").hidden && $("insights-phases").hidden && $("insights-times").hidden);
  for (const id of ["insights-weeks-body", "insights-progress-body"]) assert.match(text($(id)), /^Could not load progress\./);
  assert.ok($("insights-weeks").shown);
  $("insights-progress").open = true;
  const asked = () => ["", "/importance", "/progress"].map(kind => page.asked(url(kind)).length);
  asked();
  ranked = { games: 0, error: "The review of a game is broken." };
  const arrive = page.hold(url("/importance"));
  await page.press(retry("insights-progress-body"));
  assert.deepEqual(asked(), [0, 1, 1]);
  assert.match(text($("insights-causes")), /Ranking every game…/, "a second try is told like the first");
  progress = answers["/api/insights/progress"];
  await page.press(retry("insights-weeks-body"));
  assert.deepEqual(asked(), [0, 0, 1]);
  assert.match(text($("insights-progress-body")), /900 → 912/);
  assert.equal($("insights-weeks-body").querySelectorAll("li").length, 4);
  await arrive();
  assert.match(text($("insights-causes")), /The review of a game is broken\./);
  ranked = null;
  await page.press(retry("insights-causes"));
  assert.deepEqual(asked(), [0, 1, 0]);
  assert.match(text($("insights-causes")), /No data\./);
  ranked = ranking;
  await page.press(retry("insights-causes"));
  assert.equal(rows(page).length, 11);
  assert.ok($("insights-themes").hidden && !$("insights-costs").hidden);
  assert.equal(document.querySelectorAll("#insights button").filter(el => text(el) === "Retry").length, 0);
}
{
  let games = never;
  const page = await open({ "/api/insights": () => games });
  const { $ } = page;
  assert.match(text($("insights-record")), /^Could not load insights\./);
  assert.equal(rows(page).length, 11);
  games = summary;
  await page.press($("insights-record").querySelector("button"));
  assert.match(text($("insights-record")), /^18 games/);
}
{
  let games = never;
  const page = await start({ "/api/insights/openings": () => games });
  const { $ } = page;
  await page.press("mode-openings");
  assert.equal(text($("openings-status")), "Could not load your openings.");
  games = { games: 0, filter: "rapid only" };
  await page.press($("openings-body").querySelector("button"));
  assert.deepEqual([text($("openings-status")), text($("openings-scope"))], ["", "No games match: rapid only."]);
  assert.equal($("openings-body").querySelector("button"), null);
}

{
  const page = await open({ "/api/insights": q => q.includes("days=7&") ? { games: 0 } : summary, "/api/insights/importance": never });
  const { $ } = page;
  await pick(page, "insights-period", "7");
  assert.deepEqual(["insights-themes", "insights-mistakes"].map(id => text($(id))), ["", ""], "the sentences belong to the period before");
}

// A server that does not know the causes yet: the sentences of the page before, and every way to look at it.
{
  const page = await open({ "/api/insights/importance": oldRanking });
  const { $ } = page;
  assert.equal(text($("insights-themes")),
    "Recurring themes last 30 days missing tactics: a recurring theme Weakest phase middlegame: the weakest phase".replace(/ (?=last|missing|Weakest|middle)/g, ""));
  assert.ok(!$("insights-themes").hidden);
  assert.equal(rows(page).length, 0);
  assert.ok($("insights-phases").hidden && $("insights-times").hidden && $("insights-causes").hidden);
  assert.deepEqual($("insights-factor").options.map(text),
    ["Mistake type", "Mistake sub-type", "Time spent on the move", "Game phase", "Your colour"]);
  assert.equal(chosen(page), "tag");
  assert.match(text($("insights-costs-body")), /missing tactics: a sentence of the server/);
}

// Without a game there is nothing to rank, and nothing is made up.
{
  const page = await open({
    "/api/insights": { games: 0 }, "/api/insights/importance": nothing, "/api/insights/progress": { day: null, weeks: [] },
  });
  const { $ } = page;
  assert.equal(text($("insights-record")), "No analyzed games in this period yet.");
  assert.match(text($("insights-causes")), /No games match: blitz only\.$/);
  assert.equal(rows(page).length, 0);
  assert.ok($("insights-causes-title").hidden && $("insights-phases").hidden && $("insights-times").hidden && $("insights-costs").hidden);
  assert.equal(text($("insights-mistakes")), "");
  assert.ok($("insights-weeks").hidden);
  assert.equal(text($("insights-progress-body")), "No rated games yet");
}
{
  const page = await open({ "/api/insights/importance": { ...ranking, causes: [], phases: [], times: [], factors: [] } });
  assert.match(text(page.$("insights-causes")), /Not enough data for a ranking yet\./);
  assert.ok(page.$("insights-costs").hidden);
}
{
  const page = await open({ "/api/insights/importance": { ...ranking, factors: [factor("sub", "Mistake sub-type", [])] } });
  assert.equal(chosen(page), "sub");
  assert.match(text(page.$("insights-costs-body")), /Not enough data for a ranking yet\./);
}

// The period can change on a cause too. When the cause is not in the new one, its page says so and leads back.
{
  const page = await open({ "/api/insights/importance": q => q.includes("days=7&") ? { ...ranking, causes: causes.slice(0, 1) } : ranking });
  const { $ } = page;
  await page.press(opener(page, "hung_piece"));
  const arrive = page.hold(url("/importance", 7));
  await pick(page, "insights-period", "7");
  assert.match(text($("insights-cause")), /Ranking every game…/);
  assert.equal(moments(page).length, 0);
  await arrive();
  assert.equal(text($("insights-cause")), "No example moves in this period.");
  assert.deepEqual(place(page), ["Hanging pieces", "Games", "games"]);
  await page.press("root-back");
  assert.deepEqual(rows(page).map(name), ["Missed tactics"]);
  assert.equal(page.$("insights-period").value, "7", "the choice belongs to the whole page");
}
{
  let ranked = ranking;
  const page = await open({ "/api/insights/importance": () => ranked });
  const { $ } = page;
  await page.press(opener(page, "hung_piece"));
  ranked = never;
  await pick(page, "insights-period", "7");
  assert.match(text($("insights-cause")), /^Could not load the importance table\./);
  ranked = ranking;
  await page.press($("insights-cause").querySelector("button"));
  assert.equal(moments(page).length, 2);
}
await settle();
console.log("Insights fixtures passed");
