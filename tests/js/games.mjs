// Games and Add games. The whole page runs on the real index.html, in a small browser, with a server that has made-up games.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { load, settle } from "./dom.mjs";

const read = name => readFileSync(new URL("../../frontend/" + name, import.meta.url), "utf8");
const html = read("index.html");
const script = name => read(name).replace(/^import [^;]+;/gm, "").replace(/^export /gm, "");
// Two of the files have a function of the same name.
const app = [
  script("notes.js"), script("training.js"), script("insights.js").replaceAll("renderProgress(", "renderRatingProgress("),
  script("main.js"), "({ navigate, PHONE_MQ })",
].join("\n");
const { Chess, validateFen } = await import("data:text/javascript;base64," + Buffer.from(read("vendor/chess.min.js")).toString("base64"));
const noop = () => {};
const text = el => el.textContent.replace(/\s+/g, " ").trim();
const plain = value => JSON.parse(JSON.stringify(value));

// --- what the server answers ---
const headers = (white, black) => `[White "${white}"]\n[Black "${black}"]\n[TimeControl "600"]\n\n`;
const openings = ["e4 e5", "d4 d5", "c4 e5", "Nf3 d5", "e4 c5", "d4 Nf6", "e4 e6", "e4 d6", "c4 c5", "g3 d5", "b3 e5", "f4 d5"];
const moves = at => { const [first, second] = openings[at % openings.length].split(" "); return `1. ${first} ${second} 2. Nc3 Nc6`; };
const daysAgo = days => new Date(Date.now() - days * 864e5).toISOString().slice(0, 10).replaceAll("-", ".");
const worst = {
  ply: 3, move_number: 2, san: "Nc3", uci: "b1c3", best_uci: "g1f3", fen: "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2",
  classification: "blunder", win_before: 52.4, win_after: 7.1,
};
// The n-th newest game. Ann is the user and has White.
const game = (at, changes = {}) => {
  const black = changes.black ?? `Rival ${at + 1}`, white = changes.white ?? "Ann";
  return {
    game_id: "game-" + (at + 1), player_id: "me", is_me: true, reviewed_side: "white", speed: "rapid", has_pgn: true, white, black,
    player_result: "win", accuracy: 88.5, opening: "Vienna Game", date: daysAgo(at + 1), counts: { blunder: 1 }, worst,
    rating: { before: 900 + at, after: 910 + at }, pgn: headers(white, black) + moves(at), ...changes,
  };
};
const idle = { status: "idle", total_games: 1, done_games: 0, current_game: 1, failed_games: 0, white: null, black: null, side: null };
const running = { ...idle, status: "pending", done: 10, total: 40, eta_seconds: 12.2, white: "Ann", black: "Newcomer", side: "white" };
const batch = { total_games: 5, first_pgn: headers("Ann", "First") + moves(0), first_side: "white", self_handle: "ann" };
const five = Array(5).fill(batch.first_pgn).join("\n\n");
const answers = {
  "/api/app-config": { lichess_username: "ann", chesscom_username: "ann_c" },
  "/api/puzzle/config": { enabled: true, has_engine: true },
  "/api/history": { games: [game(0), game(1), game(2)], day: null },
  "/api/insights": { games: 18, results: { win: 10, loss: 8, draw: 0 }, avg_accuracy: 88.3 },
  "/api/insights/importance": { games: 18, causes: [{ key: "missed_tactic", share: 35, examples: [] }, { key: "hung_piece", share: 20, examples: [] }] },
  "/api/session": { empty: true },
  "/api/analysis-status": idle,
  "/api/analyze": running,
  "/api/analyze-batch": batch,
};
const offline = new Error("offline");

async function start(changes = {}, options) {
  const boards = [];
  const page = load(html, app, (url, body) => {
    const answer = { ...answers, ...changes }[url.split("?")[0]] ?? {};
    return typeof answer === "function" ? answer(url, body) : answer;
  }, () => ({
    Chess, validateFen, AbortSignal,
    FileReader: class {
      readAsText(file) {
        page.read = () => {
          this.result = file.text;
          (file.text === undefined ? this.onerror : this.onload)();
        };
      }
    },
    Chessground: (el, config) => {
      const board = {
        el, config: { ...config },
        state: { dom: { bounds: { clear: noop }, redraw: noop }, drawable: { brushes: {} } },
        set: changed => Object.assign(board.config, changed), redrawAll: () => { board.drawn = plain(board.config); },
        setAutoShapes: noop, setShapes: noop, cancelMove: noop, stop: noop,
      };
      boards.push(board);
      return board;
    },
  }), options);
  page.changes = changes;
  page.board = id => boards.find(board => board.el.id === id);
  // One look at the page after everything has come to rest.
  page.press = (press => async target => {
    await press(target);
    await page.pass(100);
  })(page.press);
  page.back = async () => {
    page.history.back();
    await page.pass(100);
  };
  await page.pass(1000);
  return page;
}
const paste = async (page, pgn) => {
  page.$("paste-pgn").value = pgn;
  page.$("paste-form").fire("submit");
  await page.pass(100);
};

// A batch in which every game fails comes to an end on the page, with the reason.
{
  const page = await start();
  page.api.navigate("games", { source: "paste" });
  await page.pass(100);
  await paste(page, five);
  page.changes["/api/analysis-status"] = { ...running, total_games: 5, error: "Illegal move." };
  await page.pass(1000);
  assert.equal(page.$("analysis-progress").shown, true, "one bad game does not end the batch");
  page.changes["/api/analysis-status"] = { ...idle, status: "error", error: "Illegal move.", total_games: 5, done_games: 5, failed_games: 5 };
  await page.pass(1000);
  assert.equal(page.$("analysis-progress").shown, false);
  assert.deepEqual([text(page.$("analysis-error-text")), page.$("review-retry").shown], ["Illegal move.", true]);
  page.asked("/api/analysis-status");
  await page.pass(3000);
  assert.deepEqual(page.asked("/api/analysis-status"), []);
}

const phone = { phone: true };
const shown = (page, ids) => ids.filter(id => page.$(id).shown);
const rows = (page, list = "history-list") => page.$(list).children.filter(li => li.shown).map(li => li.firstElementChild);
const names = (page, list) => rows(page, list).map(row => text(row.querySelector("strong") ?? row));
const latest = page => page.$("latest-game").shown ? page.$("latest-game").inside
  .filter(el => el.shown && ["P", "H2", "BUTTON"].includes(el.tagName)).map(text) : null;
const pressed = page => rows(page).filter(row => row.getAttribute("aria-pressed") === "true").map(row => text(row.querySelector("strong")));
const heading = page => [text(page.$("root-title")), page.$("root-back").shown ? text(page.$("root-back")) : null];
const open = async (page, source) => {
  page.api.navigate("games", source && { source });
  await page.pass(100);
};
const opened = page => page.asked("/api/analyze").map(body => text({ textContent: body.pgn.split("\n")[1] }) + " " + body.player);
const day = value => new Date(value.replaceAll(".", "-") + "T12:00:00").toLocaleDateString("en-US", { month: "short", day: "numeric" }) +
  (value.slice(0, 4) === String(new Date().getFullYear()) ? "" : ", " + value.slice(0, 4));

// The place at the top of the phone holds the newest game of the user, even when somebody else's game is newer. The list goes
// on with the other games. Without the rating, the result, the accuracy or the blunders their words are left out.
for (const [games, words, others] of [
  [[game(0), game(1)], ["Last game · " + day(daysAgo(1)), "Rival 1", "White · 10+0 · Win", "900 → 910 (+10)", "Review game", "88.5% accuracy", "1 blunder"],
    ["Rival 2"]],
  [[game(0, { is_me: false, player_id: "them", white: "Cid" }), game(1, { reviewed_side: "black", white: "Dora", black: "Ann", player_result: "loss",
    rating: { before: 1232, after: 1223 }, accuracy: 92, counts: { blunder: 3 } }), game(2)],
  ["Last game · " + day(daysAgo(2)), "Dora", "Black · 10+0 · Loss", "1232 → 1223 (−9)", "Review game", "92.0% accuracy", "3 blunders"],
  ["Cid vs Rival 1", "Rival 3"]],
  [[game(0, { rating: { before: null, after: null }, player_result: null, accuracy: null, counts: {} })],
    ["Last game · " + day(daysAgo(1)), "Rival 1", "White · 10+0", "Review game"], []],
  [[game(0, { rating: { before: null, after: 910 }, pgn: null, has_pgn: false, counts: { blunder: 0 }, date: null })],
    ["Last game", "Rival 1", "White · Rapid · Win", "910", "No PGN was saved. Import the game again to review it.", "88.5% accuracy"], []],
  [[game(0, { rating: { before: 900, after: 900 }, speed: "unknown", pgn: `[White "Ann"]\n[Black "Rival 1"]\n\n${moves(0)}`, accuracy: null, counts: null })],
    ["Last game · " + day(daysAgo(1)), "Rival 1", "White · Win", "900 → 900 (0)", "Review game"], []],
  [[game(0, { is_me: false, player_id: "them", reviewed_side: "black", rating: { before: 900, after: 901 } })],
    ["Last game · " + day(daysAgo(1)), "Ann vs Rival 1", "Black · 10+0 · Win", "900 → 901 (+1)", "Review game", "88.5% accuracy", "1 blunder"], []],
]) {
  const page = await start({ "/api/history": { games } }, phone);
  await open(page);
  assert.deepEqual(latest(page), words);
  assert.deepEqual(names(page), others);
  if (!words.includes("Review game")) continue;
  await page.press("latest-open");
  assert.equal(opened(page).length, 1);
}

// Without games it says so and leads to Add games, at both widths. Nothing is said before the answer is there.
for (const options of [phone, {}]) {
  const page = await start({ "/api/history": { games: [] } }, options);
  const answer = page.hold("/api/history");
  await open(page);
  assert.deepEqual(latest(page), ["No analyzed games yet. Choose a source or paste a PGN.", "Add games"]);
  assert.equal(text(page.$("history-status")), "", "one text is enough");
  await answer();
  assert.deepEqual(shown(page, ["games-add", "game-preview", "history-retry"]), ["games-add"]);
  await page.press("latest-add");
  assert.deepEqual(heading(page), ["Add games", "Games"]);

  const slow = load(html, app, url => answers[url] ?? {}, () => ({ Chess, validateFen, AbortSignal,
    Chessground: () => ({ state: { dom: { bounds: { clear: noop } }, drawable: { brushes: {} } }, set: noop, setShapes: noop,
      setAutoShapes: noop, cancelMove: noop, stop: noop }) }), options);
  slow.hold("/api/history");
  slow.hold("/api/history");
  slow.api.navigate("games");
  await slow.pass(100);
  assert.equal(latest(slow), null);
  assert.equal(text(slow.$("history-status")), "Loading…");
}

// The history cannot be read: the games that are there stay, and Retry asks again.
{
  const page = await start({ "/api/history": offline }, phone);
  await open(page);
  assert.equal(latest(page), null);
  assert.equal(text(page.$("history-status")), "Could not load history.");
  page.changes["/api/history"] = answers["/api/history"];
  const answer = page.hold("/api/history");
  await page.press("history-retry");
  assert.equal(text(page.$("history-status")), "Loading…");
  await answer();
  await page.pass(100);
  assert.deepEqual([text(page.$("history-status")), page.$("history-retry").shown], ["", false]);
  assert.equal(page.document.activeElement.id, "root-title");
  page.changes["/api/history"] = { error: "broken" };
  await open(page, "add");
  await page.back();
  assert.equal(text(page.$("history-status")), "Could not load history.");
  assert.deepEqual(names(page), ["Rival 2", "Rival 3"]);
  for (const again of [() => page.press("history-retry"), async () => { await open(page, "add"); await page.back(); }]) {
    const broken = page.hold("/api/history");
    await again();
    assert.deepEqual([text(page.$("history-status")), page.$("history-retry").shown, names(page).length], ["Loading…", false, 2]);
    await broken();
    assert.deepEqual([text(page.$("history-status")), page.$("history-retry").shown], ["Could not load history.", true]);
  }
}

// A game that is being analysed takes the place, also when the page was loaded again meanwhile. When it is done the new game
// is on top, and the page stops asking.
for (const options of [phone, {}]) {
  const page = await start({ "/api/analysis-status": { ...running, eta_seconds: null } }, options);
  assert.deepEqual(page.asked("/api/analysis-status"), [], "only Games asks");
  await open(page);
  const words = () => latest(page);
  assert.deepEqual(words(), ["Newcomer", "Analyzing… estimating time"]);
  assert.deepEqual(names(page), ["Rival 1", "Rival 2", "Rival 3"], "the last game goes back to the list");
  assert.equal(page.$("latest-progress").querySelector(".bar > span").className, "indeterminate");
  const row = rows(page)[1];
  page.changes["/api/analysis-status"] = running;
  await page.pass(1000);
  assert.equal(rows(page)[1], row, "the rows stay while the bar moves");
  assert.deepEqual(words(), ["Newcomer", "Analyzing… 25% · ~12s left"]);
  assert.deepEqual([page.$("latest-progress").querySelector(".bar > span").style.width, names(page).length], ["25%", 3]);
  page.changes["/api/analysis-status"] = { ...running, side: "auto", black: null };
  await page.pass(1000);
  assert.deepEqual(words(), ["Ann vs ?", "Analyzing… 25% · ~12s left"]);

  // Another page and back.
  page.api.navigate("home");
  await page.pass(1000);
  await page.press("tab-games");
  assert.deepEqual(words(), ["Ann vs ?", "Analyzing… 25% · ~12s left"]);

  page.changes["/api/history"] = { games: [game(0, { black: "Newcomer", game_id: "new" }), game(1), game(2)] };
  page.changes["/api/analysis-status"] = { ...idle, status: "ready" };
  page.asked("/api/analysis-status");
  page.asked("/api/session");
  await page.pass(1000);
  if (options.phone) assert.equal(words()[1], "Newcomer");
  else assert.deepEqual([words(), names(page)[0]], [null, "Newcomer"]);
  assert.equal(text(page.$("history-status")), "");
  assert.deepEqual([page.asked("/api/analysis-status").length, page.asked("/api/session").length], [1, 1], "Today learns which review is open now");
  await page.pass(3000);
  assert.deepEqual(page.asked("/api/analysis-status"), []);
}

// An analysis that this page started goes on in this place too after the review is left. A second look does not ask twice.
{
  const page = await start({ "/api/analysis-status": running }, phone);
  page.changes["/api/analysis-status"] = idle;
  await open(page);
  await page.press("latest-open");
  page.changes["/api/analysis-status"] = running;
  await page.pass(1000);
  assert.equal(text(page.$("analysis-progress-label")), "Analyzing… 25% · ~12s left");
  await page.back();
  assert.deepEqual(latest(page), ["Newcomer", "Analyzing… 25% · ~12s left"]);
  page.asked("/api/analysis-status");
  page.asked("/api/history");
  await page.pass(1600);
  assert.deepEqual([page.asked("/api/analysis-status").length, page.asked("/api/history")], [2, []]);
  page.changes["/api/analysis-status"] = { ...idle, status: "error", error: "Stockfish is missing." };
  await page.pass(1000);
  assert.equal(latest(page)[1], "Rival 1");
  assert.equal(text(page.$("history-status")), "Stockfish is missing.");
  await open(page, "add");
  await page.back();
  assert.equal(text(page.$("history-status")), "", "said once");

  // Words that nobody has read yet are gone as soon as the next analysis runs.
  page.changes["/api/analysis-status"] = running;
  page.api.navigate("home");
  await page.pass(100);
  await open(page);
  await page.press("tab-today");
  page.changes["/api/analysis-status"] = { ...idle, status: "error", error: "Stockfish is missing." };
  await page.pass(1000);
  page.changes["/api/analysis-status"] = running;
  await open(page, "paste");
  await paste(page, batch.first_pgn);
  await open(page);
  await page.pass(1000);
  assert.deepEqual([latest(page)[0], text(page.$("history-status"))], ["Newcomer", ""]);
}

// The end of a batch: how many of the games were read, under which name, and why one was not. The words wait until Games opens.
for (const [total_games, end, words, watched] of [
  [2, { status: "ready", failed_games: 0 }, "Analyzed 2 games as ann.", false],
  [5, { status: "ready", failed_games: 1, error: "Illegal move." }, "Analyzed 4 of 5 games as ann. Illegal move.", false],
  [5, { status: "ready", failed_games: 1, error: "Illegal move." }, "Analyzed 4 of 5 games as ann. Illegal move.", true],
  [5, { status: "error", failed_games: 5, error: "Illegal move." }, "Illegal move.", false],
]) {
  const page = await start({}, phone);
  await open(page, "paste");
  await paste(page, five);
  assert.deepEqual(page.asked("/api/analyze-batch"), [{ pgn: five.trim(), player: "auto", username: "" }]);
  const busy = { ...running, ...batch, total_games, done_games: 0, current_game: 2 };
  page.changes["/api/analysis-status"] = busy;
  if (!watched) {
    await open(page);
    await page.pass(1000);
    assert.deepEqual(latest(page), ["Newcomer", `Game 2 of ${total_games} · Analyzing… 25% · ~12s left`]);
    page.asked("/api/history");
    page.changes["/api/analysis-status"] = { ...busy, done_games: 1 };
    await page.pass(1600);
    assert.equal(page.asked("/api/history").length, 1, "a finished game shows at once");
  }
  page.changes["/api/analysis-status"] = { ...idle, total_games, done_games: total_games, ...end };
  await page.pass(1000);
  if (watched) await open(page);
  assert.equal(text(page.$("history-status")), words);
  assert.equal(latest(page)[1], "Rival 1");
  page.asked("/api/analysis-status");
  await page.pass(3000);
  assert.deepEqual(page.asked("/api/analysis-status"), []);
  if (watched) continue;

  // One game that somebody else had analysed says nothing at its end.
  page.changes["/api/analysis-status"] = running;
  await page.press("tab-today");
  await open(page);
  page.changes["/api/analysis-status"] = { ...idle, status: "ready" };
  await page.pass(1000);
  assert.deepEqual([latest(page)[1], text(page.$("history-status"))], ["Rival 1", ""]);
}

// Only one of the pasted games was a game. And a batch that was already running when the page was loaded has no name.
{
  const page = await start({ "/api/analyze-batch": { ...batch, total_games: 1 } }, phone);
  await open(page, "paste");
  await paste(page, five);
  page.changes["/api/analysis-status"] = { ...idle, status: "ready", done_games: 1 };
  await page.pass(1000);
  await open(page);
  assert.equal(text(page.$("history-status")), "Analyzed 1 game as ann.");

  const again = await start({ "/api/analysis-status": { ...running, total_games: 5 } }, phone);
  await open(again);
  again.changes["/api/analysis-status"] = { ...idle, status: "ready", total_games: 5, done_games: 5 };
  await again.pass(1000);
  assert.equal(text(again.$("history-status")), "Analyzed 5 games.");
}

// On the laptop a press selects a game and shows its worst mistake. A second press, Enter and Review game open it.
{
  const asBlack = { ...worst, uci: "b8c6", best_uci: "d5e4", fen: "rnbqkbnr/ppp1pppp/8/3p4/4P3/2N5/PPPP1PPP/R1BQKBNR b KQkq - 1 2" };
  const page = await start({ "/api/history": { games: [game(0),
    game(1, { reviewed_side: "black", white: "Dora", black: "Ann", player_result: "draw", worst: asBlack }),
    game(2, { worst: null }), game(3, { has_pgn: false, pgn: null }), game(4, { player_result: null, rating: { before: null, after: null } }),
    game(5, { is_me: false, player_id: "them" })] } });
  assert.equal(page.board("preview-board"), undefined, "a board that is drawn while its place is hidden has no size for its arrows");
  await open(page);
  const { $ } = page;
  const preview = () => [text($("preview-title")), text($("preview-result")), $("preview-board").shown, text($("preview-mistake"))];
  assert.equal(latest(page), null);
  assert.deepEqual(names(page), ["Rival 1", "Dora", "Rival 3", "Rival 4", "Rival 5", "Ann vs Rival 6"]);
  assert.deepEqual([pressed(page), rows(page)[0].querySelector(".chevron")?.getAttribute("aria-hidden")], [["Rival 1"], "true"]);
  assert.deepEqual(preview(), ["Rival 1", "White · Win", true, "Move 2 · BlunderWin chance 52% → 7%"]);
  const drawn = () => page.board("preview-board").drawn;
  assert.deepEqual([drawn().fen, drawn().orientation, drawn().viewOnly, drawn().coordinates, drawn().animation], [worst.fen, "white", true, false, { enabled: false }]);
  // The arrows are those of a review: the better move filled, the move of the game hollow. They stop in front of a piece.
  const arrows = () => drawn().drawable.autoShapes.map(({ orig, dest, customSvg: { html } }) =>
    [orig + dest, html.match(/arrow (\w+)"/)[1], Math.round(html.match(/rotate\((\S+)/)[1]), Math.round(html.match(/L50 (\S+?)L/)[1])]);
  assert.deepEqual(arrows(), [["g1f3", "green", -27, -174], ["b1c3", "played", 27, -174]]);

  await page.press(rows(page)[1]);
  assert.deepEqual([pressed(page), preview().slice(0, 2)], [["Dora"], ["Dora", "Black · Draw"]]);
  assert.equal(drawn().orientation, "black");
  assert.deepEqual(arrows(), [["d5e4", "green", -45, -55], ["b8c6", "played", -27, -174]]);
  assert.deepEqual(opened(page), []);
  assert.equal(page.document.activeElement, rows(page)[1], "the row keeps the focus");
  await page.press(rows(page)[2]);
  assert.deepEqual(preview().slice(2), [false, "No mistake to show."]);
  assert.deepEqual(rows(page).slice(2, 4).map(row => [row.tagName, row.className]), [["BUTTON", "past-game"], ["DIV", "past-game unavailable"]]);
  assert.equal(text(rows(page)[3].querySelector(".reason")), "No PGN was saved. Import the game again to review it.");
  await page.press(rows(page)[4]);
  assert.deepEqual(preview().slice(0, 2), ["Rival 5", "White"]);

  // Pressing the selected row again.
  await page.press(rows(page)[4]);
  assert.deepEqual(opened(page), ['[Black "Rival 5"] white']);
  await page.back();
  assert.deepEqual([pressed(page), page.document.activeElement], [["Rival 5"], rows(page)[4]]);
  // Enter on another row, the space bar on another one, and the button.
  assert.equal(rows(page)[5].fire("keydown", { key: "Enter" }).defaultPrevented, true, "no click follows that would open it again");
  await page.pass(100);
  assert.deepEqual(opened(page), ['[Black "Rival 6"] white']);
  await page.back();
  rows(page)[1].focus();
  await page.key(" ");
  assert.deepEqual([pressed(page), opened(page)], [["Dora"], []]);
  await page.press("preview-open");
  assert.deepEqual(opened(page), ['[Black "Ann"] black']);

  // The selection is still there after another place, and a new game does not take it away.
  page.changes["/api/history"] = { games: [game(0, { game_id: "new", black: "Newcomer" }), game(0), game(1, { reviewed_side: "black", white: "Dora", black: "Ann" })] };
  page.api.navigate("home");
  await page.pass(100);
  await page.press("tab-games");
  assert.deepEqual([names(page), pressed(page)], [["Newcomer", "Rival 1", "Dora"], ["Dora"]]);
}

// The words of a row, and what only one of the two widths shows.
{
  const games = [game(0), game(1, { counts: { blunder: 0 } }), game(2, { opening: null, date: "2020.03.04", counts: { blunder: 2 } })];
  const wide = await start({ "/api/history": { player_id: "me", games: [...games, game(3, { is_me: undefined }), game(4, { is_me: undefined, player_id: "them" })] } });
  await open(wide);
  assert.deepEqual(names(wide).slice(3), ["Rival 4", "Ann vs Rival 5"]);
  const cells = row => ["meta", "result", "rating", "accuracy", "blunders"].map(name => row.querySelector("." + name) && text(row.querySelector("." + name)));
  assert.deepEqual(rows(wide).slice(0, 3).map(cells), [
    [`White · 10+0 · ${day(daysAgo(1))} · Vienna Game`, "Win", "900 → 910", "88.5% accuracy", "1 blunder"],
    [`White · 10+0 · ${day(daysAgo(2))} · Vienna Game`, "Win", "901 → 911", "88.5% accuracy", "0 blunders"],
    ["White · 10+0 · Mar 4, 2020", "Win", "902 → 912", "88.5% accuracy", "2 blunders"],
  ]);
  assert.deepEqual(rows(wide).slice(0, 3).map(row => row.querySelector(".blunders").classList.contains("desktop")), [false, true, false]);
  assert.ok(rows(wide)[0].querySelector(".meta .desktop"), "the opening is for the laptop");
  assert.equal(rows(wide)[0].querySelector(".piece").className, "piece white");

  // Old games without an id are told apart by their moves, and only a game with a PGN can be opened.
  wide.changes["/api/history"] = { games: [game(0, { game_id: null }), game(1, { game_id: null }), game(2, { has_pgn: false }), game(3, { pgn: null })] };
  await open(wide, "add");
  await wide.back();
  assert.deepEqual([pressed(wide), rows(wide).map(row => row.tagName)], [["Rival 1"], ["BUTTON", "BUTTON", "DIV", "DIV"]]);
}

// On the phone a press opens the game at once.
{
  const page = await start({}, phone);
  await open(page);
  assert.deepEqual([names(page), pressed(page), page.$("game-preview").shown], [["Rival 2", "Rival 3"], [], false]);
  await page.press(rows(page)[1]);
  assert.deepEqual(opened(page), ['[Black "Rival 3"] white']);
  assert.equal(page.board("preview-board"), undefined);
}

// Ten rows at a time. The focus goes to the first new row, and the number of rows, the scroll and the focus survive a review.
for (const options of [phone, {}]) {
  const games = Array.from({ length: 12 }, (_, at) => game(at));
  const page = await start({ "/api/history": { games } }, options);
  await open(page);
  const first = options.phone ? 1 : 0;
  assert.deepEqual(names(page).slice(-2), ["Rival 10", "Show more (2)"]);
  await page.press(rows(page).at(-1));
  assert.deepEqual([names(page).length, names(page).at(-1)], [12 - first, "Rival 12"]);
  assert.equal(text(page.document.activeElement.querySelector("strong")), "Rival 11");
  if (!options.phone) await page.press(rows(page).at(-1));
  page.window.scrollY = 640;
  await page.press(rows(page).at(-1));
  assert.deepEqual(opened(page), ['[Black "Rival 12"] white']);
  await page.back();
  assert.deepEqual([names(page).length, page.window.scrollY], [12 - first, 640]);
  assert.equal(text(page.document.activeElement.querySelector("strong")), "Rival 12");
}

// The first new row may have nothing to open, or stand at the top of the phone. Then the one after it gets the focus.
for (const [changes, others, options] of [[{ has_pgn: false }, {}, {}], [{}, { is_me: false, player_id: "them" }, phone]]) {
  const page = await start({ "/api/history": { games: Array.from({ length: 12 }, (_, at) => game(at, at === 10 ? changes : others)) } }, options);
  await open(page);
  await page.press(rows(page).at(-1));
  assert.match(text(page.document.activeElement.querySelector("strong")), /Rival 12$/);
}

// The line about the last 30 days. The small line joins the ratings of one kind of game, and only the laptop asks for the causes.
{
  const games = [game(0, { rating: { before: 10, after: 30 } }), game(1, { speed: "blitz", rating: { before: 1, after: 999 } }),
    game(3, { is_me: false, player_id: "them", rating: { before: 0, after: 500 } }), game(29, { rating: { before: 0, after: 10 } }),
    game(30, { rating: { before: 0, after: 700 } })];
  const page = await start({ "/api/history": { games } }, phone);
  await open(page);
  assert.equal(text(page.$("games-line")), "18 games · Last 30 days");
  assert.equal(page.$("games-spark").children[1].getAttribute("d"), "M5 30 89 6");
  assert.equal(page.$("games-spark").children.filter(el => el.tagName === "CIRCLE").length, 2);
  assert.deepEqual(page.asked("/api/insights/importance?days=30&time_class=all"), []);
  page.changes["/api/history"] = { games: games.slice(0, 2) };
  page.changes["/api/insights"] = offline;
  await open(page, "add");
  await page.back();
  assert.deepEqual([text(page.$("games-line")), page.$("games-spark").childElementCount], ["Last 30 days", 0]);
  await page.press("games-insights");
  assert.deepEqual(heading(page), ["Insights", "Games"]);

  // Up to eight games have a dot each, a longer line only one at its end.
  for (const [n, dots] of [[8, 8], [9, 1]]) {
    const some = await start({ "/api/history": { games: Array.from({ length: n }, (_, at) => game(at)) } }, phone);
    await open(some);
    const circles = some.$("games-spark").children.filter(el => el.tagName === "CIRCLE").map(el => el.getAttribute("cx"));
    assert.deepEqual([circles.length, circles.at(-1)], [dots, "89"]);
  }
}
{
  const page = await start();
  await open(page);
  assert.equal(text(page.$("games-totals")), "18 games 10 won · 8 lost 88.3% average accuracy");
  assert.equal(text(page.$("games-totals").querySelector("strong")), "18 games");
  assert.equal(text(page.$("games-cause")), "Share of the win chance you lost Missed tactics35%");
  assert.equal(page.$("games-cause").querySelector(".bar > span").style.width, "35%");
  page.changes["/api/insights"] = { games: 1, results: { win: 0, loss: 0, draw: 1 }, avg_accuracy: null };
  page.changes["/api/insights/importance"] = { games: 1, causes: [] };
  await open(page, "add");
  await page.back();
  assert.equal(text(page.$("games-totals")), "1 game 0 won · 0 lost · 1 drawn");
  assert.equal(page.$("games-cause").shown, false);

  // An answer that comes after a newer one is dropped.
  const late = page.hold("/api/insights?days=30&time_class=all");
  await open(page, "add");
  await page.back();
  page.changes["/api/insights"] = answers["/api/insights"];
  await open(page, "add");
  await page.back();
  await late();
  assert.match(text(page.$("games-totals")), /^18 games/);
  page.changes["/api/insights/importance"] = answers["/api/insights/importance"];
  const causes = page.hold("/api/insights/importance?days=30&time_class=all");
  await open(page, "add");
  await page.back();
  page.changes["/api/insights/importance"] = { games: 18, causes: [{ key: "other", share: 12, examples: [] }] };
  await open(page, "add");
  await page.back();
  await causes();
  assert.equal(text(page.$("games-cause").querySelector(".cause")), "Other12%");
}

// --- Add games ---
const listed = (at, changes = {}) => ({
  id: "remote-" + at, white: "Ann", black: "Remote " + at, result: "1-0", speed: "blitz", date: "2026.01.0" + (at % 9 + 1), opening: "Vienna Game",
  pgn: headers("Ann", "Remote " + at) + moves(at), ...changes,
});
const many = n => ({ count: n, games: Array.from({ length: n }, (_, at) => listed(at)) });
const forms = ["chesscom-form", "lichess-form", "paste-form", "supabase-form"];
const ways = ["mode-chesscom", "mode-lichess", "mode-paste", "mode-supabase"];
const status = page => page.$("source-status").shown ? text(page.$("source-status")) : null;
const type = (page, id, value) => {
  page.$(id).value = value;
  page.$(id).fire("input");
};
const send = async (page, id) => {
  page.$(id).fire("submit");
  await page.pass(100);
};

// On the phone each of the four sources is a page of its own, and Back goes up one page at a time. Opening the list of a site
// reads its games at once, as the tab did.
{
  const page = await start({ "/api/lichess/games": many(5), "/api/chesscom/games": many(2), "/api/supabase/games": { games: [], total: 0 } }, phone);
  await open(page);
  await page.press("games-add");
  assert.deepEqual([heading(page), shown(page, ways), shown(page, forms), status(page)], [["Add games", "Games"], ways, [], null]);
  assert.deepEqual(shown(page, ["other-sources", "add-accounts", "source-list", "history-list", "games-tools"]), ["other-sources", "add-accounts"]);
  for (const [way, title, form, asked] of [
    ["mode-chesscom", "Chess.com", "chesscom-form", "/api/chesscom/games?max=5"], ["mode-lichess", "Lichess", "lichess-form", "/api/lichess/games?max=5"],
    ["mode-paste", "Paste PGN", "paste-form"], ["mode-supabase", "Cloud", "supabase-form", "/api/supabase/games?limit=20&offset=0"],
  ]) {
    await page.press(way);
    assert.deepEqual([heading(page), page.document.title], [[title, "Add games"], title + " · Chess Coach Board"]);
    assert.deepEqual([shown(page, forms), shown(page, ways), page.$("add-accounts").shown], [[form], [], false]);
    assert.deepEqual(forms.filter(key => page.$(key).parentElement.shown), [form], "no picture and no place is left of the others");
    assert.equal(page.$("root-back").getAttribute("aria-label"), "Back to Add games");
    assert.deepEqual(page.$("add-games").children.map(el => el.id), ["", "local-sources", "source-games", "add-accounts"], "the games stand below every form");
    assert.equal(page.document.activeElement.id, "root-title");
    if (asked) assert.equal(page.asked(asked).length, 1);
    else assert.equal(status(page), null);
    await page.back();
    assert.deepEqual([heading(page), page.document.activeElement.id], [["Add games", "Games"], way]);
  }
  await page.back();
  assert.deepEqual(heading(page), ["Games", null]);
  await open(page, "add");
  await page.press("add-accounts");
  assert.deepEqual([heading(page)[0], page.$("settings-view").shown], ["Settings", true]);
}

// On the laptop the four forms share one screen. Nothing is read before Load, and the games stand in one list with its title.
for (const source of ["add", "lichess", "chesscom", "paste", "supabase"]) {
  const page = await start({ "/api/lichess/games": many(5), "/api/chesscom/games": many(2) });
  await open(page);
  await open(page, source);
  assert.deepEqual([heading(page), shown(page, forms), shown(page, ways)], [["Add games", "Games"], forms, []]);
  assert.deepEqual([page.$("add-accounts").shown, names(page, "source-list")], [true, []]);
  assert.deepEqual([page.asked("/api/lichess/games?max=5"), page.asked("/api/chesscom/games?max=5")], [[], []]);
  assert.deepEqual(page.$("add-games").children.map(el => el.id), ["", "source-games", "local-sources", "add-accounts"]);
  await send(page, "chesscom-form");
  assert.deepEqual([text(page.$("source-title")), names(page, "source-list")], ["Chess.com games", ["Ann vs Remote 0", "Ann vs Remote 1"]]);
  await send(page, "lichess-form");
  assert.deepEqual([text(page.$("source-title")), names(page, "source-list").length], ["Lichess games", 6]);
  type(page, "chesscom-user", "somebody");
  type(page, "paste-pgn", "1. e4");
  assert.equal(names(page, "source-list").length, 6, "another form leaves the list alone");
  type(page, "lichess-user", "somebody");
  assert.deepEqual([names(page, "source-list"), status(page)], [[], "Select Load to see matching games."]);
}

// Lichess: a name, more games, and the ways to fail.
{
  const page = await start({ "/api/lichess/games": many(5) }, phone);
  await open(page, "add");
  await page.press("mode-lichess");
  assert.deepEqual(names(page, "source-list"), ["Remote 0", "Remote 1", "Remote 2", "Remote 3", "Remote 4", "Load more"]);
  assert.deepEqual(["meta", "result", "numbers"].map(name => rows(page, "source-list")[0].querySelector("." + name))
    .map(el => el && text(el)), ["White · 10+0 · " + day("2026.01.01") + " · Vienna Game", "Win", null]);
  page.changes["/api/lichess/games"] = many(7);
  const pager = rows(page, "source-list").at(-1);
  const more = page.hold("/api/lichess/games?username=ann&max=10");
  await page.press(pager);
  assert.equal(page.$("source-status").parentElement, pager.parentElement, "the words stand under the button");
  assert.equal(status(page), "Loading from Lichess…");
  await more();
  await page.pass(100);
  assert.deepEqual([names(page, "source-list").length, status(page)], [7, ""]);
  assert.equal(text(page.document.activeElement.querySelector("strong")), "Remote 5");

  type(page, "lichess-user", "Remote 6");
  assert.deepEqual([names(page, "source-list"), status(page)], [[], "Select Load to see matching games."]);
  page.changes["/api/lichess/games"] = { games: [listed(6), listed(7, { result: "1/2-1/2" }), listed(8, { result: "*", pgn: null }), listed(9)] };
  await send(page, "lichess-form");
  assert.equal(page.asked("/api/lichess/games?username=Remote+6&max=5").length, 1);
  assert.deepEqual(rows(page, "source-list").map(row => ["strong", ".result", ".numbers"].map(part => row.querySelector(part)).map(el => el && text(el))),
    [["Ann", "Loss", null], ["Ann vs Remote 7", "Draw", null], ["Ann vs Remote 8", null, null], ["Ann vs Remote 9", null, "1-0"]]);
  assert.deepEqual(rows(page, "source-list").map(row => row.querySelector(".piece")?.className), ["piece black", undefined, undefined, undefined]);
  assert.equal(new Set(rows(page, "source-list").map(row => row.dataset.key)).size, 4, "each game has a name of its own to find its row again");
  assert.equal(text(rows(page, "source-list")[2].querySelector(".reason")), "No PGN available for this game.");

  // The game opens for the side of that name. Back shows the same list again, without a new request.
  await page.press(rows(page, "source-list")[0]);
  assert.deepEqual(opened(page), ['[Black "Remote 6"] black']);
  await page.back();
  assert.deepEqual([names(page, "source-list").length, page.$("lichess-user").value, status(page)], [4, "Remote 6", ""]);
  assert.equal(page.asked("/api/lichess/games?username=Remote+6&max=5").length, 0);

  await page.press("set-as-me");
  assert.deepEqual([page.asked("/api/settings"), status(page), text(page.$("set-as-me"))], [[{ username: "Remote 6" }], "Account saved.", "✓ This is your account"]);

  for (const [answer, words] of [
    [{ games: [] }, "No games found."], [{ error: "User not found." }, "User not found."], [offline, "Could not reach Lichess. Try again."],
  ]) {
    page.changes["/api/lichess/games"] = answer;
    await send(page, "lichess-form");
    assert.deepEqual([names(page, "source-list"), status(page)], [[], words]);
  }

  // An answer that comes after the page was left changes nothing.
  page.changes["/api/lichess/games"] = many(5);
  const late = page.hold("/api/lichess/games?username=Remote+6&max=5");
  page.$("lichess-form").fire("submit");
  await settle();
  await page.back();
  await page.press("mode-paste");
  await late();
  assert.deepEqual([page.$("source-list").childElementCount, heading(page)[0]], [0, "Paste PGN"]);
}

// Sync always means the account of Settings: a typed name is never sent with it.
{
  const page = await start({ "/api/chesscom/games": many(2), "/api/sync/chesscom": { new_games: 0 } }, phone);
  await open(page, "chesscom");
  type(page, "chesscom-user", "somebody");
  await page.press("chesscom-sync");
  assert.deepEqual(page.asked("/api/sync/chesscom"), [{}]);
  assert.equal(status(page), "Chess.com is up to date — no new games.");
  for (const [answer, words] of [[{ error: "Too many requests." }, "Too many requests."], [offline, "Could not reach Chess.com."]]) {
    page.changes["/api/sync/chesscom"] = answer;
    await page.press("chesscom-sync");
    assert.equal(status(page), words);
  }
  // Pressed three times in a short while: the way around a site that is slow.
  assert.equal(page.$("chesscom-hint").shown, true);
  await page.press("chesscom-hint-paste");
  assert.deepEqual([heading(page), page.document.activeElement.id], [["Paste PGN", "Chess.com"], "paste-pgn"]);
  await page.back();
  assert.equal(page.$("chesscom-hint").shown, true);
  await open(page);
  await open(page, "chesscom");
  assert.equal(page.$("chesscom-hint").shown, false, "a new visit starts without it");

  page.changes["/api/sync/chesscom"] = { ...batch, new_games: 5 };
  await page.press("chesscom-sync");
  assert.equal(page.document.body.dataset.view, "review");
  assert.equal(page.$("analysis-progress").shown, true);
  page.changes["/api/analysis-status"] = { ...idle, status: "ready", total_games: 5, done_games: 5 };
  await page.pass(1000);
  await open(page);
  assert.equal(text(page.$("history-status")), "Analyzed 5 games as ann.");

  const nobody = await start({ "/api/app-config": {}, "/api/chesscom/games": many(0) }, phone);
  await open(nobody, "chesscom");
  await nobody.press("chesscom-sync");
  assert.deepEqual([nobody.asked("/api/sync/chesscom"), status(nobody)], [[], "Set your chess.com username in Settings first."]);
}

// Cloud: the six filters, a game that is ready, one that is not analysed yet, and one without a PGN.
{
  const cloud = (at, changes) => ({ game_id: "cloud-" + at, opponent: "Cloud " + at, color: "black", result: "loss", time_class: "rapid",
    time_control: "900+10", played_at: "2026-01-05T10:00:00Z", has_session: true, accuracy: 71.25, counts: { blunder: 2 }, ...changes });
  const page = await start({ "/api/supabase/games": { games: [cloud(1), cloud(2, { has_session: false, accuracy: null, counts: null })], total: 30 } }, phone);
  await open(page, "supabase");
  assert.deepEqual(rows(page, "source-list").map(text).map(words => words.replace("›", "").trim()), [
    `Cloud 1 Black · 15+10 · ${day("2026-01-05")} Loss 71.3% accuracy 2 blunders`, `Cloud 2 Black · 15+10 · ${day("2026-01-05")} Loss Not analysed yet`,
    "Show more (28)"]);
  await page.press(rows(page, "source-list").at(-1));
  assert.equal(page.asked("/api/supabase/games?limit=20&offset=2").length, 1);
  for (const [id, value] of [["supabase-time-class", "rapid"], ["supabase-color", "black"], ["supabase-result", "loss"], ["supabase-from", "2026-01-01"],
    ["supabase-to", "2026-01-31"], ["supabase-opening", "Vienna"]]) type(page, id, value);
  await send(page, "supabase-form");
  const query = "/api/supabase/games?time_class=rapid&color=black&result=loss&from=2026-01-01&to=2026-01-31&opening=Vienna&limit=20&offset=0";
  assert.equal(page.asked(query).length, 1);

  page.changes["/api/supabase/open"] = { analysed: false, pgn: headers("Cloud 2", "Ann") + moves(0), side: "black" };
  await page.press(rows(page, "source-list")[1]);
  assert.equal(page.$("source-status").parentElement, rows(page, "source-list")[1].parentElement);
  assert.equal(status(page), "Not analysed yet. Analyze");
  assert.deepEqual([text(page.document.activeElement), page.document.activeElement.className], ["Analyze", "primary"]);
  await page.press(page.$("source-status").querySelector("button"));
  assert.deepEqual(opened(page), ['[Black "Ann"] black']);
  await page.back();
  assert.deepEqual([page.$("supabase-opening").value, names(page, "source-list").length], ["Vienna", 3]);
  assert.equal(text(page.document.activeElement.querySelector("strong")), "Cloud 2");

  page.changes["/api/supabase/open"] = { analysed: false, pgn: null, side: "black" };
  await page.press(rows(page, "source-list")[1]);
  assert.equal(status(page), "Not analysed yet. No PGN available for this game.");
  for (const [answer, words] of [[offline, "Could not reach Supabase."], [{ error: "This game is gone." }, "This game is gone."], [{}, "Could not open this game."]]) {
    page.changes["/api/supabase/open"] = answer;
    await page.press(rows(page, "source-list")[0]);
    assert.equal(status(page), words);
  }
  page.changes["/api/supabase/games"] = { games: [], total: 0 };
  let seen = 0;
  page.$("source-status").scrollIntoView = () => seen++;
  await send(page, "supabase-form");
  assert.deepEqual([status(page), seen], ["No games match these filters.", 1], "the words are not left below the long form");
}

// Paste PGN: how many games there are, and what is missing. The words stand by the form at both widths.
for (const options of [phone, {}]) {
  const page = await start({}, options);
  await open(page, "paste");
  const words = () => text(page.$("paste-status"));
  assert.equal(words(), "Paste or upload a PGN (one or many games), then Analyze.");
  type(page, "paste-pgn", batch.first_pgn);
  assert.equal(words(), "1 game ready to analyze.");
  type(page, "paste-pgn", five);
  assert.equal(words(), "5 games detected — all will be analyzed into My games.");
  page.changes["/api/analyze-batch"] = { error: "No game in there." };
  type(page, "paste-username", " ann ");
  type(page, "paste-side", "black");
  await send(page, "paste-form");
  assert.deepEqual(page.asked("/api/analyze-batch"), [{ pgn: five.trim(), player: "black", username: "ann" }]);
  assert.equal(words(), "No game in there.");
  page.changes["/api/analyze-batch"] = offline;
  const answer = page.hold("/api/analyze-batch");
  await send(page, "paste-form");
  assert.equal(words(), "Starting batch analysis…");
  await answer();
  assert.equal(words(), "Could not start analysis.");
  type(page, "paste-pgn", " ");
  await send(page, "paste-form");
  assert.equal(words(), "Paste or upload a PGN first.");
  type(page, "paste-pgn", batch.first_pgn);
  await send(page, "paste-form");
  assert.deepEqual(opened(page), ['[Black "First"] black']);
  await page.back();
  assert.deepEqual([page.$("paste-pgn").value, page.$("paste-username").value, words()], [batch.first_pgn, " ann ", "1 game ready to analyze."]);
}

// Text typed into the paste form while a site is still answering: the list says how to go on.
{
  const page = await start({ "/api/lichess/games": many(5) });
  await open(page, "add");
  const late = page.hold("/api/lichess/games?max=5");
  page.$("lichess-form").fire("submit");
  await settle();
  assert.equal(status(page), "Loading from Lichess…");
  type(page, "paste-pgn", "1. e4");
  assert.equal(status(page), "Select Load to see matching games.");
  await late();
  assert.deepEqual(names(page, "source-list"), []);

  // And the other way round: the paste form says what it is ready for.
  type(page, "paste-pgn", five);
  const never = page.hold("/api/analyze-batch");
  await send(page, "paste-form");
  assert.equal(text(page.$("paste-status")), "Starting batch analysis…");
  await send(page, "lichess-form");
  assert.equal(text(page.$("paste-status")), "5 games detected — all will be analyzed into My games.");
  await never();
  assert.deepEqual([heading(page)[0], names(page, "source-list").length], ["Add games", 6]);

  // A stored game that is on its way is given up in the same way, and its words leave the row.
  page.changes["/api/supabase/games"] = { games: [{ game_id: "cloud", opponent: "Cloud", color: "white", result: "win", has_session: true }], total: 1 };
  await send(page, "supabase-form");
  const stored = page.hold("/api/supabase/open");
  await page.press(rows(page, "source-list")[0]);
  assert.equal(status(page), "Opening from Supabase…");
  type(page, "paste-pgn", "1. e4");
  assert.deepEqual([status(page), page.$("source-status").parentElement.id], ["", "source-games"]);
  await stored();
  assert.equal(heading(page)[0], "Add games");
}

// Somebody who types right after Back, before the page has found its place, does not lose the places of the pages after it.
{
  const page = await start({}, phone);
  await open(page, "paste");
  await open(page);
  page.history.back();
  await settle();
  type(page, "paste-pgn", "1. e4");
  await page.pass(100);
  page.$("paste-pgn").scrollTop = 30;
  await page.press("tab-games");
  page.$("paste-pgn").scrollTop = 0;
  await page.back();
  assert.equal(page.$("paste-pgn").scrollTop, 30);
}

// A dropped file goes to Paste PGN, wherever in Games it was dropped.
for (const [source, options, back] of [[undefined, phone, "Games"], ["lichess", phone, "Lichess"], ["paste", phone, "Games"], [undefined, {}, "Games"], ["add", {}, "Games"]]) {
  const page = await start({ "/api/lichess/games": many(1) }, options);
  await open(page);
  if (source) await open(page, source);
  const view = page.$(source ? "add-games" : "history-col");
  const dataTransfer = { types: ["Files"], files: [{ name: "picture.png" }] };
  view.fire("dragenter", { dataTransfer });
  assert.equal(view.classList.contains("drag-over"), true);
  assert.equal(view.fire("drop", { dataTransfer }).defaultPrevented, true);
  await page.pass(100);
  assert.equal(view.classList.contains("drag-over"), false);
  assert.deepEqual([heading(page), text(page.$("paste-status"))], [[options.phone ? "Paste PGN" : "Add games", back], "Drop a .pgn file to analyze it."]);
}

// A file that is dropped beside the pages does not make the browser leave the app. Text that is dragged stays with the browser.
{
  const { document } = await start();
  for (const type of ["dragover", "drop"]) {
    const kept = ["Files", "text/plain"].map(kind => document.body.fire(type, { dataTransfer: { types: [kind], files: [] } }).defaultPrevented);
    assert.deepEqual(kept, [true, false], type);
  }
}

// A dropped file is analysed as soon as it is read, and a chosen one waits for Analyze.
{
  const page = await start({}, phone);
  const words = () => text(page.$("paste-status"));
  const drop = async (id, file) => {
    page.$(id).fire("drop", { dataTransfer: { types: ["Files"], files: [file] } });
    await page.pass(100);
  };
  const choose = file => {
    page.$("paste-file").files = [file];
    page.$("paste-file").fire("change");
  };
  await open(page);
  await drop("history-col", { name: "game.pgn", text: batch.first_pgn });
  assert.deepEqual([heading(page)[0], words(), opened(page)], ["Paste PGN", "Reading PGN…", []]);
  page.read();
  await page.pass(100);
  assert.deepEqual(opened(page), ['[Black "First"] auto']);
  await page.back();
  assert.equal(page.$("paste-pgn").value, batch.first_pgn);
  await drop("add-games", { name: "empty.pgn", text: " " });
  page.read();
  assert.equal(words(), "That file had no PGN text.");
  await drop("add-games", { name: "gone.pgn" });
  page.read();
  assert.equal(words(), "Could not read that file.");

  choose({ name: "games.pgn", text: five });
  page.read();
  assert.deepEqual([page.$("paste-pgn").value, words()], [five, "5 games detected — all will be analyzed into My games."]);
  assert.deepEqual([opened(page), page.asked("/api/analyze-batch")], [[], []]);
  for (const file of [{ name: "game.pgn", text: batch.first_pgn }, { name: "gone.pgn" }]) {
    choose(file);
    type(page, "paste-pgn", "1. e4");
    page.read();
    assert.deepEqual([page.$("paste-pgn").value, words()], ["1. e4", "1 game ready to analyze."], "words typed meanwhile stay");
  }
}

// Import a game leads to Paste PGN, a review that is gone to Games, and a saved page comes back without asking a site.
{
  const page = await start({ "/api/history": { games: [] } }, phone);
  await page.press("today-import");
  assert.deepEqual([heading(page), shown(page, forms)], [["Paste PGN", "Today"], ["paste-form"]]);

  const entry = { version: 1, id: "old", parent: null, root: "games", kind: "games", source: "lichess" };
  const again = await start({ "/api/lichess/games": many(5) }, { ...phone, entry });
  assert.deepEqual([heading(again), status(again)], [["Lichess", "Games"], "Select Load to see matching games."]);
  assert.deepEqual(again.asked("/api/lichess/games?max=5"), []);

  const review = { version: 1, id: "old", parent: null, root: "games", kind: "review", game: "gone", side: "white" };
  const gone = await start({ "/api/session": { empty: true }, "/api/timeline": { nodes: [] } }, { ...phone, entry: review });
  assert.deepEqual([heading(gone), latest(gone)?.[1]], [["Games", null], "Rival 1"]);
  assert.equal(text(gone.$("route-message")), "This review is no longer active. Reopen the game below.");
}

// A window that gets wider or narrower takes the layout of that width along.
{
  const page = await start({}, phone);
  const turn = async on => {
    page.api.PHONE_MQ.matches = on;
    page.api.PHONE_MQ.fire("change");
    await page.pass(100);
  };
  await open(page);
  await turn(false);
  assert.deepEqual([latest(page), names(page).length, pressed(page), page.$("games-cause").shown], [null, 3, ["Rival 1"], true]);
  await turn(true);
  assert.deepEqual([latest(page)[1], names(page).length, pressed(page), page.$("game-preview").shown], ["Rival 1", 2, [], false]);
  await open(page, "paste");
  await turn(false);
  assert.deepEqual([heading(page)[0], shown(page, forms)], ["Add games", forms]);
  await turn(true);
  assert.deepEqual([heading(page)[0], shown(page, forms)], ["Paste PGN", ["paste-form"]]);
}

// Settings saves the name of the user while the form of Lichess is open again: the form knows it at once.
{
  const page = await start();
  await open(page, "add");
  type(page, "lichess-user", "Zoe");
  await page.press("add-accounts");
  page.changes["/api/settings"] = { settings: { username: "zoe" } };
  const saved = page.hold("/api/settings");
  page.$("settings-form").fire("submit");
  await settle();
  await page.back();
  assert.deepEqual([heading(page)[0], text(page.$("set-as-me"))], ["Add games", "Set as my account"]);
  await saved();
  assert.equal(text(page.$("set-as-me")), "✓ This is your account");
}

// Two visits of the same page keep their own name, rows, selection and place, and a new visit starts without the rows of the last one.
{
  const page = await start({ "/api/history": { games: Array.from({ length: 12 }, (_, at) => game(at)) } });
  const list = () => [names(page).at(-1), pressed(page)];
  await open(page);
  await page.press(rows(page)[2]);
  await page.press("mode-openings");
  await page.press("tab-games");
  assert.deepEqual(list(), ["Show more (2)", ["Rival 3"]], "a new visit goes on where the last one was");
  await page.press(rows(page).at(-1));
  await page.press(rows(page)[4]);
  assert.deepEqual(list(), ["Rival 12", ["Rival 5"]]);
  await page.back();
  const late = page.hold("/api/history");
  page.history.back();
  await settle();
  assert.deepEqual(list(), ["Show more (2)", ["Rival 3"]], "before the server has answered");
  await late();
  assert.deepEqual(list(), ["Show more (2)", ["Rival 3"]]);
}
for (const options of [phone, {}]) {
  const page = await start({ "/api/lichess/games": many(5), "/api/chesscom/games": many(1) }, options);
  await open(page);
  await open(page, "lichess");
  type(page, "lichess-user", "ann");
  await send(page, "lichess-form");
  type(page, "paste-pgn", "1. e4");
  page.$("paste-pgn").scrollTop = 40;
  assert.deepEqual([names(page, "source-list").length, text(page.$("set-as-me"))], [6, "✓ This is your account"]);
  await page.press("tab-today");
  await page.press("tab-games");
  await open(page, options.phone ? "chesscom" : "add");
  if (options.phone) assert.equal(names(page, "source-list").length, 1);
  else assert.deepEqual([names(page, "source-list"), text(page.$("source-title")), status(page)], [[], "", ""]);
  type(page, "lichess-user", "Somebody");
  page.$("paste-pgn").scrollTop = 0;
  assert.equal(text(page.$("set-as-me")), "Set as my account");
  for (let step = 0; step < 3; step++) await page.back();
  assert.deepEqual([names(page, "source-list").length, page.$("lichess-user").value, text(page.$("set-as-me"))], [6, "ann", "✓ This is your account"]);
  assert.equal(page.$("paste-pgn").scrollTop, 40);
}
