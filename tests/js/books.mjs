// Books, the exercise with problems of the user's own: its row on Today, a problem from the question to the next one, the chapters
// under the title, and the ways back to an open problem. The whole page runs on the real index.html, with made-up books.
import assert from "node:assert/strict";
import { Chess, El, html, load, validateFen, wholePage } from "./dom.mjs";

const app = wholePage("({ navigate, trainingChoice })");
const noop = () => {};
const text = el => el.textContent.replace(/\s+/g, " ").trim();
const plain = value => JSON.parse(JSON.stringify(value));
const after = (fen, ...ucis) => {
  const board = new Chess(fen);
  for (const uci of ucis) board.move({ from: uci.slice(0, 2), to: uci.slice(2, 4) });
  return board.fen();
};

// --- made-up books and the answers of the server ---
const fork = "r3k2r/pp3ppp/8/3N4/8/8/PPP2PPP/R3K2R w KQ - 0 20";
const forked = { ucis: ["d5c7", "e8d8", "c7a8"], sans: ["Nc7+", "Kd8", "Nxa8"] };
const forkShow = {
  base: fork, ...forked, scenes: [{ label: "Knight to c7", plies: 1 }, { label: "Knight takes", plies: 3 }],
  story: ["Your knight checks on c7.", "At the end you take the rook on a8."],
};
// The id of a chapter is its book and its title, so any character can stand in it.
const ids = ["Evening Tactics: Forks", "Evening Tactics: Along the line", "Evening Tactics: Loose pieces", "Rainy Day Puzzles: Rook tricks & more, 50% + 1?"];
const chapter = (number, title, done, total) => ({ id: ids[number], title, done, total });
const nextIn = number => "/api/puzzle/next?" + new URLSearchParams({ source: "books", chapter: ids[number] });
const library = {
  done: 12, total: 40, books: [
    { title: "Evening Tactics", chapters: [chapter(0, "Forks", 5, 12), chapter(1, "Along the line", 7, 7), chapter(2, "Loose pieces", 0, 9)] },
    { title: "Rainy Day Puzzles", chapters: [chapter(3, "Rook tricks", 0, 12)] },
  ],
};
const card = {
  id: "books-abc", source: "books", fen: fork, solve_fen: fork, side_to_move: "white", themes: [], your_rating: 1200,
  chapter: chapter(0, "Forks", 5, 12),
};
// The card that is still open on the server, after the first move and its reply.
const halfway = {
  ...card, active: true, finished: false, fen: after(fork, "d5c7", "e8d8"), setup_move: "e8d8", setup_san: "Kd8", failed: false, hinted: false,
};
// An answer that finishes the card, and the line in which their last move ends the game.
const finish = changes => ({
  correct: true, is_complete: true, rating: null, chapter: chapter(0, "Forks", 6, 12), books: { done: 13, total: 40 }, ...changes,
});
const wrong = { correct: false, is_complete: false, can_retry: true, rating: null, clue: "a check" };
const less = { correct: false, is_complete: false, can_retry: true, rating: null, still_wins: "That wins too, but there is better." };
const trapped = "8/8/8/8/8/3q4/2R5/k1K5 w - - 0 1";
const stale = { ucis: ["c2a2", "a1a2"], sans: ["Ra2+", "Kxa2"] };
const staleShow = {
  base: trapped, ...stale, scenes: [{ label: "Rook to a2", plies: 1 }, { label: "Stalemate", plies: 2 }],
  story: ["Your rook goes to a2 with check.", "Black takes your rook on a2. Stalemate."],
};
const day = (done, goal, clean = done) => ({ done, goal, clean, text: `Today ${done}/${goal}` });
const at = "/api/puzzle/";
const config = {
  enabled: true, has_engine: true, has_llm: true, your_rating: 1200, streak: 0, daily_streak: 3, best_daily_streak: 5, storm_high: 19,
  storm_duration: 180, books: { done: 12, total: 40 },
};
const answers = {
  [at + "config"]: config,
  [at + "day"]: {
    day: "2026-01-05", daily_streak: 3, best_daily_streak: 5, goals: { lines: 10, endgame: 3 },
    scan: day(10, 10), safety: day(10, 10), tactics: day(4, 10, 3), your_games: day(2, 6, 1),
  },
  [at + "state"]: { rating: 1200, daily_streak: 3, best_daily_streak: 5 },
  [at + "current"]: { active: false },
  [at + "next"]: card,
  [at + "books"]: library,
  [at + "move"]: (_, { uci }) => ({ d5c7: { correct: true, is_complete: false, opponent_reply_uci: "e8d8" }, c7a8: finish() })[uci] ?? wrong,
  [at + "giveup"]: {
    solution_uci: forked.ucis, solution_san: forked.sans, chapter: chapter(0, "Forks", 5, 12), books: { done: 12, total: 40 },
  },
  [at + "hint"]: { from_square: "d5" },
  [at + "solution"]: { solve_fen: fork, solution_uci: forked.ucis, solution_san: forked.sans, show: forkShow },
  "/api/history": { games: [] },
  "/api/session": { empty: true },
};

async function start(changes = {}, options) {
  const board = { drawn: [] };
  const page = load(html, app, (url, body) => {
    const answer = { ...answers, ...changes }[url.split("?")[0]] ?? {};
    return typeof answer === "function" ? answer(url, body) : answer;
  }, ({ now }) => ({
    Chess, validateFen, AbortSignal,
    Chessground: (_, { events }) => {
      if (events) board.play = events.move;
      return {
        state: { dom: { bounds: { clear: noop }, redraw: noop }, drawable: { brushes: {} } },
        set(config) {
          if (config.fen && config.fen !== board.fen) board.drawn.push([now(), config.fen]);
          Object.assign(board, config);
        },
        setAutoShapes(shapes) { board.arrows = shapes; }, setShapes: noop, cancelMove: noop, stop: noop, redrawAll: noop,
      };
    },
  }), options);
  await page.pass(1000);
  return Object.assign(page, { board, changes });
}
async function open(changes, options) {
  const page = await start(changes, options);
  await page.press("pz-mode-books");
  await page.pass(1000);
  return page;
}
const press = async (page, target, ms = 1000) => {
  await page.press(target);
  await page.pass(ms);
};
const move = async (page, uci, ms = 1000) => {
  page.board.play(uci.slice(0, 2), uci.slice(2, 4));
  await page.pass(ms);
};
const next = (page, number) => page.asked(number == null ? "/api/puzzle/next?source=books" : nextIn(number)).length;
const words = ({ $ }, id) => $(id).shown ? text($(id)) : "";
const mark = ({ $ }, id) => $(id).querySelectorAll(".done").length;
// The line under the title and the one at the right of it: the open chapter and its count, with the cells of the laptop.
const header = page => [words(page, "book-chapter"), words(page, "pz-quiz-day")];
const cells = ({ $ }) => $("pz-track").children.map(cell => cell.className === "done" ? "x" : "-").join("");
// What a visitor can read in an element.
const seen = el => el.hidden ? "" : el.childNodes.map(node => node instanceof El ? seen(node) : node.textContent).join(" ");
const solve = async page => {
  await move(page, "d5c7");
  await move(page, "c7a8");
};
// The position, the marked move, what is said about it, the number of the try and who may move.
const looks = ({ $, board }) => plain([board.fen, board.lastMove, text($("pz-status")), text($("pz-step")), board.movable.color]);
const verdict = page => [words(page, "pz-verdict-word"), words(page, "pz-verdict-line")];
const button = page => [words(page, "pz-next-label"), words(page, "pz-next-count"), page.$("pz-next").getAttribute("aria-label")];
const scenes = ({ document }) => document.querySelectorAll("#pz-scenes button").map(text);
// The menu with the chapters, opened as a tap on its name does. In its list the open chapter has a star, and a finished one its check mark.
const unfold = async (page, ms = 0) => {
  page.$("book-chapters").open = true;
  page.$("book-chapters").fire("toggle");
  await page.pass(ms);
};
const list = ({ $ }) => $("book-chapters").querySelector(".group").children;
const rows = page => list(page).map(row => row.tagName !== "BUTTON" ? `${row.tagName} ${text(row)}` : [
  row.getAttribute("aria-current") && "*", row.getAttribute("aria-label") ?? row.children.map(text).join(" | "),
  row.querySelectorAll(".done").length && "check",
].filter(Boolean).join(" "));
const entry = (page, title) => list(page).find(row => row.tagName === "BUTTON" && text(row).startsWith(title));
const asked = page => page.asked("/api/puzzle/books").length;
const summary = ({ $ }) => $("book-chapters").querySelector("summary");

// --- the row on Today ---

// It stands right under Storm with the number of solved problems, and is not one of the exercises of the day.
{
  const page = await start();
  const { $, document } = page;
  const rows = $("today-view").children;
  assert.equal(rows[rows.indexOf($("pz-mode-storm")) + 1], $("pz-mode-books"));
  assert.ok($("pz-mode-books").shown);
  assert.equal(text($("pz-mode-books")), "Books 12 of 40");
  assert.equal(text($("today-summary")), "2 of 6 done");
  assert.equal($("today-train").querySelector('[data-source="books"]'), null);
  assert.deepEqual(document.querySelectorAll("#today-view .name, #today-next-title").map(text).includes("Books"), false);
  assert.deepEqual(plain(page.api.trainingChoice("books")), { source: "books", known: true, available: true, title: "Books", kind: "solve" });
  await page.press("week-link");
  await page.pass(1000);
  assert.doesNotMatch(text($("week-view")), /Books/);
  await page.press("root-back");
  await page.press("pz-mode-books");
  await page.pass(1000);
  assert.deepEqual([page.history.state.kind, page.history.state.source], ["solve", "books"]);
  assert.deepEqual([text($("task-title")), document.title, document.body.dataset.source], ["Books", "Books · Chess Coach Board", "books"]);
  await page.press("task-back");
  await page.pass(100);
  assert.equal(document.activeElement, $("pz-mode-books"), "the way back leads to the row");
}

// What is solved elsewhere leaves the row alone.
{
  const page = await start({
    [at + "next"]: { id: "tac-1", source: "lichess", fen: fork, solve_fen: fork, side_to_move: "white", themes: [], rating: 1375, your_rating: 1200 },
    [at + "move"]: { correct: true, is_complete: true, rating: null },
  });
  await press(page, "today-continue");
  assert.equal(page.document.body.dataset.source, "lichess");
  await move(page, "d5c7");
  assert.deepEqual([verdict(page)[0], page.$("book-chapters").shown], ["Right", false]);
  await press(page, "task-back");
  assert.equal(words(page, "pz-mode-books"), "Books 12 of 40");
}

// Without a file with problems there is no row, and none when training is off or gone.
{
  const { books, ...without } = config;
  for (const answer of [without, { enabled: false, books }, new Error("offline")]) {
    const page = await start({ [at + "config"]: answer });
    assert.equal(page.$("pz-mode-books").shown, false);
    assert.equal(page.$("pz-mode-storm").shown, answer === without);
  }
  const page = await start({ [at + "day"]: new Error("offline") });
  assert.ok(page.$("pz-mode-books").shown);
  page.changes[at + "config"] = new Error("offline");
  await page.press("today-training-retry");
  await page.pass(100);
  assert.equal(page.$("pz-mode-books").shown, false, "gone at the second look");
}

// --- a problem ---

// Under the title stands the chapter, at the right how much of it is solved. The page has the question and the ways out of Tactics,
// and nothing about a rating. Only the first request has no chapter.
{
  const page = await open();
  const { $ } = page;
  assert.deepEqual([next(page), next(page, 0)], [1, 0]);
  assert.deepEqual(header(page), ["Forks", "5 of 12"]);
  assert.equal(summary(page).getAttribute("aria-label"), "Chapter Forks");
  assert.equal(cells(page), "xxxxx-------");
  assert.deepEqual([words(page, "pz-prompt-line"), words(page, "pz-prompt-sub"), words(page, "pz-side")], ["Find the best move", "", "White to move"]);
  assert.ok(["pz-hint", "pz-solution", "pz-skip"].every(id => $(id).shown));
  assert.deepEqual([page.board.fen, page.board.orientation], [fork, "white"]);
  assert.equal(page.asked("/api/puzzle/day").length, 1, "the numbers of the day are for Today only");
  await press(page, "pz-skip");
  assert.deepEqual([next(page), next(page, 0)], [0, 1]);
}

// The answer: the verdict, the solution with its story and its moves, and the new counts here and on Today. The next card comes from
// the same chapter. Nowhere stands a word about a rating or a theme.
{
  const session = { chessAppSession: "1" };
  const page = await open({}, { session });
  const { $ } = page;
  const quiet = () => {
    assert.doesNotMatch(seen($("task-header")) + seen($("workspace")), /rat(ed|ing)|theme|1200|stats|difficulty/i);
    assert.ok(["solve-difficulty", "pz-source", "pz-quiz-stats", "pz-more"].every(id => !$(id).shown));
    assert.equal(words(page, "pz-first-try"), "");
  };
  quiet();
  next(page);
  await move(page, "d5c7");
  assert.equal(page.board.fen, after(fork, "d5c7", "e8d8"));
  assert.equal(words(page, "pz-last"), "20…Kd8");
  quiet();
  await move(page, "c7a8", 0);
  assert.deepEqual([verdict(page), header(page), cells(page)], [["Right", "First try"], ["Forks", "6 of 12"], "xxxxxx------"]);
  await page.pass(6000);
  assert.deepEqual([page.board.fen, scenes(page)], [after(fork, ...forked.ucis), ["Before", "Knight to c7", "Knight takes"]]);
  assert.deepEqual([words(page, "pz-answer"), words(page, "pz-sentences")], ["The solution", forkShow.story.join(" ")]);
  assert.equal(words(page, "pz-quiz-result"), "Play lineMoves: Nc7+ Kd8 Nxa8");
  assert.deepEqual([button(page), words(page, "pz-repeat"), mark(page, "pz-quiz-day")], [["Next card", "", null], "", 0]);
  assert.ok($("pz-explain").shown);
  quiet();
  assert.equal(session.pzResults, undefined, "the row of the last results belongs to Tactics");
  assert.equal(page.asked("/api/puzzle/day").length, 1);
  await press(page, "pz-next");
  assert.deepEqual([next(page), next(page, 0)], [0, 1]);
  await page.press("task-back");
  assert.equal(text($("pz-mode-books")), "Books 13 of 40");
}

// After a miss, with a hint, and when the solution was shown. A wrong move gets a clue and can be tried again.
{
  const page = await open();
  await move(page, "d5b4", 6000);
  assert.deepEqual([page.board.fen, words(page, "pz-status"), words(page, "pz-step")], [fork, "Not quite. Clue: a check.", "Try 2"]);
  assert.deepEqual(header(page), ["Forks", "5 of 12"]);
  await solve(page);
  assert.deepEqual(verdict(page), ["Right", "after a miss"]);
}
{
  const page = await open();
  await press(page, "pz-hint");
  assert.equal(words(page, "pz-status"), "Move the piece on d5.");
  await solve(page);
  assert.deepEqual(verdict(page), ["Right", "with a hint"]);
}
{
  const page = await open({ [at + "giveup"]: { ...answers[at + "giveup"], chapter: chapter(0, "Forks", 4, 12), books: { done: 11, total: 40 } } });
  await press(page, "pz-solution", 6000);
  assert.deepEqual([verdict(page), page.board.fen], [["Wrong", "Solution shown"], after(fork, ...forked.ucis)]);
  assert.deepEqual([header(page), button(page)[0]], [["Forks", "4 of 12"], "Next card"], "a problem that was solved before counts no more");
  await page.press("task-back");
  assert.equal(text(page.$("pz-mode-books")), "Books 11 of 40");
}

// On touch a hint and the solution ask first, with the price of the card. After a miss there is nothing more to pay.
for (const [id, question] of [["pz-hint", "Show a hint?"], ["pz-solution", "Show solution?"]]) {
  const page = await open({}, { phone: true });
  await press(page, id);
  assert.equal(words(page, "pz-sure-text"), question + " This card will count as a miss.");
  await press(page, "pz-keep");
  await move(page, "d5b4");
  assert.deepEqual(looks(page), [after(fork, "d5b4"), ["d5", "b4"], "", "", null], "the move waits for Confirm");
  await press(page, "pz-confirm", 6000);
  await press(page, id);
  assert.equal(words(page, "pz-sure-text"), question);
  await press(page, "pz-sure-yes", 6000);
  assert.equal(id === "pz-hint" ? words(page, "pz-status") : verdict(page)[1], id === "pz-hint" ? "Move the piece on d5." : "Solution shown");
}

// Their answer to a wrong move is shown as in Tactics.
{
  const page = await open({ [at + "refutation"]: { uci: "a7a5", text: "Black's pawn goes to a5 and attacks your knight." } });
  await move(page, "d5b4", 500);
  assert.deepEqual([page.board.fen, words(page, "pz-status")], [after(fork, "d5b4", "a7a5"), "Not quite. Black's pawn goes to a5 and attacks your knight. Tap to go on."]);
  await page.pass(6000);
  assert.deepEqual(looks(page), [fork, null, "Not quite. Clue: a check.", "Try 2", "white"]);
}

// Another good move ends the card as well. Its text stands under the verdict, and the board plays the line of the book.
{
  const repeat = "That works too. Main line: Nc7+.";
  const page = await open({ [at + "move"]: finish({ repeat }) });
  await move(page, "d5f6", 6000);
  assert.deepEqual([verdict(page), words(page, "pz-repeat")], [["Right", "First try"], repeat]);
  assert.equal(page.board.fen, after(fork, ...forked.ucis));
  await press(page, "pz-next");
  assert.equal(words(page, "pz-repeat"), "");
}

// A move that wins too, but clearly less, is no miss: it stands for the moment of a wrong one, goes back, and only its sentence stays.
// The same move gets the same answer again, and the next one decides.
const tries = {
  [at + "move"]: (_, { uci }) => ({ d5f6: less, d5c7: answers[at + "move"](_, { uci }), c7d5: less, c7a8: finish() })[uci] ?? wrong,
};
const blinks = ({ $ }, kind) => $("board-overlay").querySelectorAll(".sq-blink." + kind).length;
const check = "/api/puzzle/refutation?id=books-abc&uci=";
for (const phone of [false, true]) {
  const page = await open(tries, { phone });
  const play = async (uci, ms) => {
    await move(page, uci, phone ? 0 : ms);
    if (phone) await press(page, "pz-confirm", ms);
  };
  const forward = after(fork, "d5c7", "e8d8");
  await play("d5c7", 1000);
  for (const _ of ["once", "twice"]) {
    await play("c7d5", 430);
    assert.deepEqual(looks(page), [after(forward, "c7d5"), ["c7", "d5"], less.still_wins, "", null]);
    assert.deepEqual([blinks(page, "part"), blinks(page, "bad"), page.$("board").classList.contains("shake")], [1, 0, false]);
    await page.pass(20);
    assert.deepEqual(looks(page), [forward, ["e8", "d8"], less.still_wins, "", "white"]);
    await page.pass(3000);
    assert.deepEqual(looks(page), [forward, ["e8", "d8"], less.still_wins, "", "white"]);
  }
  assert.deepEqual(page.asked(check + "c7d5"), []);
  await play("c7a8", 1000);
  assert.deepEqual([verdict(page), words(page, "pz-status")], [["Right", "First try"], ""]);
}

// After it a wrong move is a miss as always, and after a miss it leaves the number of the try alone.
{
  const page = await open(tries);
  await move(page, "d5f6");
  assert.deepEqual(looks(page), [fork, null, less.still_wins, "", "white"]);
  const missed = [fork, null, "Not quite. Clue: a check.", "Try 2", "white"];
  await move(page, "d5b4", 6000);
  assert.deepEqual([looks(page), page.asked(check + "d5b4").length], [missed, 1]);
  await move(page, "d5f6");
  assert.deepEqual(looks(page), [fork, null, less.still_wins, "Try 2", "white"]);
  await solve(page);
  assert.deepEqual(verdict(page), ["Right", "after a miss"]);
}

// The mark of the hint stays with the position.
{
  const page = await open(tries);
  await press(page, "pz-hint");
  const { arrows } = page.board;
  assert.equal(arrows.length, 1);
  await move(page, "d5f6");
  assert.deepEqual([page.board.arrows, page.board.fen], [arrows, fork]);
}

// Who leaves the card in that moment takes nothing of it along: with Skip, to another chapter, and over Today.
for (const leave of [
  page => press(page, "pz-skip", 0),
  async page => {
    await unfold(page);
    await press(page, entry(page, "Loose pieces"), 0);
  },
  async page => {
    await press(page, "task-back", 0);
    await press(page, "pz-mode-books", 0);
  },
]) {
  const page = await open(tries);
  await move(page, "d5c7");
  await move(page, "c7d5", 100);
  assert.equal(words(page, "pz-status"), less.still_wins);
  await leave(page);
  const drawn = page.board.drawn.length;
  await page.pass(3000);
  assert.deepEqual([looks(page), page.board.drawn.length], [[fork, null, "", "", "white"], drawn]);
}

// --- the chapters ---

// The menu lists them book by book, with what is solved of each. It asks for them each time it opens, and the open one is in view.
const scrolled = [];
El.prototype.scrollIntoView = function (options) { scrolled.push([text(this), options.block]); };
{
  const page = await open();
  assert.equal(asked(page), 0);
  const arrive = page.hold("/api/puzzle/books");
  await unfold(page);
  assert.deepEqual(rows(page), ["P Loading…"]);
  scrolled.length = 0;
  await arrive();
  assert.deepEqual(rows(page), [
    "H2 Evening Tactics", "* Forks | 5 of 12", "Along the line, done check", "Loose pieces | 0 of 9", "H2 Rainy Day Puzzles",
    "Rook tricks | 0 of 12",
  ]);
  assert.deepEqual([scrolled.length, scrolled[0][1], asked(page)], [1, "nearest", 1]);
  assert.ok(scrolled[0][0].startsWith("Forks"));

  page.$("book-chapters").open = false;
  page.$("book-chapters").fire("toggle");
  await page.pass(0);
  assert.equal(asked(page), 0, "closing it asks for nothing");
  page.changes[at + "books"] = { done: 13, total: 40, books: [{ title: "Evening Tactics", chapters: [chapter(0, "Forks", 6, 12)] }] };
  await unfold(page);
  assert.deepEqual([rows(page), asked(page)], [["H2 Evening Tactics", "* Forks | 6 of 12"], 1]);
}

// A tap on a chapter closes the menu and loads its next problem. Its name and its count stand in the header at once, and the menu stays
// there but takes no taps until the card is there. The cards after it come from the same chapter.
{
  const page = await open();
  const { $ } = page;
  next(page);
  await unfold(page);
  page.changes[at + "next"] = { ...card, id: "books-def", chapter: chapter(3, "Rook tricks", 0, 12) };
  const arrive = page.hold(nextIn(3));
  await press(page, entry(page, "Rook tricks"));
  assert.deepEqual([$("book-chapters").open, $("book-chapters").shown, $("book-chapters").inert], [false, true, true]);
  assert.deepEqual([header(page), summary(page).getAttribute("aria-label")], [["Rook tricks", "0 of 12"], "Chapter Rook tricks"]);
  assert.equal(page.document.activeElement, $("task-title"));
  await arrive();
  await page.pass(1000);
  assert.deepEqual([header(page), $("book-chapters").inert, words(page, "pz-prompt-line")], [["Rook tricks", "0 of 12"], false, "Find the best move"]);
  await press(page, "pz-skip");
  assert.deepEqual([next(page), next(page, 0), next(page, 3)], [0, 0, 2]);
  await unfold(page);
  assert.deepEqual(rows(page).filter(row => row.startsWith("*")), ["* Rook tricks | 0 of 12"]);
}

// A finished chapter can be chosen as well. A tap on the open one only closes the menu, and the card stays as it is.
{
  const page = await open();
  await move(page, "d5c7");
  next(page);
  await unfold(page);
  await press(page, entry(page, "Forks"));
  assert.deepEqual([page.$("book-chapters").open, page.board.fen], [false, after(fork, "d5c7", "e8d8")]);
  assert.deepEqual([next(page), next(page, 0), page.document.activeElement === summary(page)], [0, 0, true]);
  await unfold(page);
  await press(page, entry(page, "Along the line"));
  assert.equal(next(page, 1), 1);
}

// Two books can have a chapter of the same name. Only the open one closes the menu, the other one is opened.
{
  const page = await open({ [at + "books"]: { done: 5, total: 24, books: [
    { title: "Evening Tactics", chapters: [chapter(0, "Forks", 5, 12)] }, { title: "Rainy Day Puzzles", chapters: [chapter(3, "Forks", 0, 12)] },
  ] } });
  next(page);
  await unfold(page);
  assert.deepEqual(rows(page), ["H2 Evening Tactics", "* Forks | 5 of 12", "H2 Rainy Day Puzzles", "Forks | 0 of 12"]);
  await press(page, list(page)[3]);
  assert.deepEqual([next(page, 0), next(page, 3)], [0, 1]);
}

// When the list doesn't come, the menu says so, and the next time it is there again. A late answer of an earlier try changes nothing.
for (const failure of [new Error("offline"), { error: "Made up." }, { done: 0, total: 0, books: [] }]) {
  const page = await open({ [at + "books"]: failure });
  await unfold(page);
  assert.deepEqual(rows(page), ["P Couldn't load the chapters."]);
  const arrive = page.hold("/api/puzzle/books");
  await unfold(page);
  page.changes[at + "books"] = library;
  await unfold(page);
  assert.equal(rows(page).length, 6);
  await arrive();
  assert.equal(rows(page).length, 6);
}

// Titles are text and never markup.
{
  const mean = '<img src="x">';
  const page = await open({
    [at + "next"]: { ...card, chapter: chapter(0, mean, 5, 12) },
    [at + "books"]: { done: 12, total: 19, books: [{ title: mean, chapters: [chapter(0, mean, 5, 12), chapter(1, mean, 7, 7)] }] },
  });
  await unfold(page);
  assert.deepEqual([rows(page), header(page)[0]], [["H2 " + mean, `* ${mean} | 5 of 12`, `${mean}, done check`], mean]);
  assert.equal(page.document.querySelectorAll("#task-header img").length, 0);
}

// It closes like the menu of the difficulty: with a tap elsewhere, with Escape, and when the card is finished or goes.
{
  const page = await open();
  const { $ } = page, menu = $("book-chapters");
  for (const event of ["pointerdown", "focusin"]) {
    await unfold(page);
    entry(page, "Forks").fire(event);
    assert.ok(menu.open);
    $("task-title").fire(event);
    assert.ok(!menu.open);
  }
  await unfold(page);
  assert.ok(entry(page, "Forks").fire("keydown", { key: "Escape" }).defaultPrevented);
  assert.deepEqual([menu.open, page.document.activeElement === summary(page)], [false, true]);
  await move(page, "d5c7");
  await unfold(page);
  await move(page, "c7a8");
  assert.equal(menu.open, false);
  await unfold(page);
  $("pz-next").click();
  assert.equal(menu.open, false);
}

// The automatic next card waits as soon as the menu is open. A menu that was open before the answer is closed with it.
{
  const page = await open({ "/api/app-config": { puzzle_auto_advance: true } });
  await move(page, "d5c7");
  await unfold(page);
  await move(page, "c7a8", 100);
  assert.deepEqual([page.$("pz-result").shown, page.$("book-chapters").open], [true, false]);
}
for (const opened of [false, true]) {
  const page = await open({ "/api/app-config": { puzzle_auto_advance: true } });
  await solve(page);
  next(page, 0);
  if (opened) await unfold(page);
  await page.pass(6000);
  assert.deepEqual([page.$("pz-result").shown, next(page, 0)], opened ? [true, 0] : [false, 1]);
}

// Without a card the menu still works: when every problem is solved, and when no card could be loaded.
const { empty } = { empty: "You have solved every problem. Choose a chapter to practise it again." };
for (const [nothing, status, controls] of [
  [{ empty }, empty, ["pz-home"]], [new Error("offline"), "Couldn't load a puzzle.", ["pz-retry"]], [{ error: "Made up." }, "Made up.", ["pz-retry"]],
]) {
  const page = await open({ [at + "next"]: nothing });
  const { $ } = page;
  assert.deepEqual([words(page, "pz-status"), ["pz-home", "pz-retry"].filter(id => $(id).shown)], [status, controls]);
  assert.deepEqual([header(page), summary(page).getAttribute("aria-label")], [["Chapters", ""], "Chapters"]);
  assert.deepEqual([$("book-chapters").shown, $("book-chapters").inert], [true, false]);
  await unfold(page);
  assert.equal(rows(page).filter(row => row.startsWith("*")).length, 0);
  await press(page, entry(page, "Loose pieces"));
  assert.deepEqual([words(page, "pz-status"), header(page)], [status, ["Loose pieces", "0 of 9"]]);
  next(page, 2);
  page.changes[at + "next"] = { ...card, chapter: chapter(2, "Loose pieces", 0, 9) };
  if (controls[0] === "pz-retry") {
    page.changes[at + "next"] = nothing;
    await press(page, "pz-retry");
    assert.equal(next(page, 2), 1, "another try asks for the chosen chapter");
    page.changes[at + "next"] = { ...card, chapter: chapter(2, "Loose pieces", 0, 9) };
  }
  await unfold(page);
  await press(page, entry(page, "Loose pieces"));
  assert.deepEqual([next(page, 2), words(page, "pz-prompt-line"), words(page, "pz-status")], [1, "Find the best move", ""], "and so does a tap on it");
}

// --- the end of a chapter ---
const last = changes => ({ [at + "move"]: finish({ chapter: chapter(0, "Forks", 12, 12), books: { done: 19, total: 40 }, ...changes }) });
const lastCard = ({ $ }) => $("task-header").classList.contains("last-card");

// The answer that finishes a chapter offers the next open one. The big button loads it on the same page.
for (const [cards, count] of [[9, "9 cards"], [1, "1 card"]]) {
  const page = await open(last({ next_chapter: { id: ids[2], title: "Loose pieces", cards } }));
  const { $ } = page;
  await move(page, "d5c7");
  assert.deepEqual([header(page), mark(page, "pz-quiz-day"), cells(page)], [["Forks", "12 of 12"], 1, "xxxxxxxxxxxx"]);
  assert.deepEqual(button(page), ["Loose pieces", "Next · " + count, `Next chapter, Loose pieces, ${count}`]);
  assert.deepEqual([$("pz-more").shown, lastCard(page)], [false, false]);
  await page.pass(6000);
  next(page);
  const { id } = page.history.state;
  page.changes[at + "next"] = { ...card, id: "books-def", chapter: chapter(2, "Loose pieces", 9 - cards, 9) };
  const arrive = page.hold(nextIn(2));
  await press(page, "pz-next");
  assert.deepEqual([header(page), cells(page)], [["Loose pieces", ""], ""], "its count comes with the card");
  assert.equal(summary(page).getAttribute("aria-label"), "Chapter Loose pieces");
  await arrive();
  await page.pass(1000);
  assert.deepEqual([page.history.state.id, next(page), next(page, 0), next(page, 2)], [id, 0, 0, 1]);
  assert.deepEqual([header(page), mark(page, "pz-quiz-day")], [["Loose pieces", `${9 - cards} of 9`], 0]);
  assert.equal(page.document.activeElement, $("task-title"));
}

// When every problem of every chapter is solved, the button leads to Today.
{
  const page = await open(last({ next_chapter: null, books: { done: 40, total: 40 } }));
  await move(page, "d5c7");
  assert.deepEqual([header(page), mark(page, "pz-quiz-day"), lastCard(page)], [["Forks", "12 of 12"], 1, false]);
  assert.deepEqual([button(page), page.$("pz-more").shown], [["Today", "", null], false]);
  await press(page, "pz-next", 100);
  assert.ok(page.$("today-view").shown);
  assert.equal(text(page.$("pz-mode-books")), "Books 40 of 40");
}

// A finished chapter that is practised again goes on with its next card, also when it is full.
{
  const full = chapter(1, "Along the line", 7, 7);
  const page = await open({ [at + "next"]: { ...card, chapter: full }, [at + "move"]: finish({ chapter: full }) });
  assert.deepEqual([header(page), mark(page, "pz-quiz-day")], [["Along the line", "7 of 7"], 1]);
  next(page);
  await move(page, "d5c7");
  assert.deepEqual([button(page), header(page), lastCard(page)], [["Next card", "", null], ["Along the line", "7 of 7"], false]);
  await press(page, "pz-next");
  assert.deepEqual([next(page), next(page, 1)], [0, 1]);
}

// --- their last move ends the game ---
const ending = {
  [at + "next"]: { ...card, fen: trapped, solve_fen: trapped },
  [at + "move"]: (_, { uci }) => uci === "c2a2" ? finish({ opponent_reply_uci: "a1a2" }) : wrong,
  [at + "giveup"]: { ...answers[at + "giveup"], solution_uci: stale.ucis, solution_san: stale.sans },
  [at + "solution"]: { solve_fen: trapped, solution_uci: stale.ucis, solution_san: stale.sans, show: staleShow },
};

// Their move is played as soon as every other reply: a moment after a move with the mouse, and at once after Confirm. Then the card is
// finished, and the board rests on it.
for (const phone of [false, true]) {
  const page = await open(ending, { phone });
  const mated = after(trapped, ...stale.ucis);
  await move(page, "c2a2", 0);
  assert.deepEqual([page.board.fen, words(page, "pz-verdict-word")], [after(trapped, "c2a2"), ""]);
  if (phone) await press(page, "pz-confirm", 0);
  else await page.pass(110);
  assert.deepEqual([page.board.fen, verdict(page), header(page)[1]], [mated, ["Right", "First try"], "6 of 12"]);
  const drawn = page.board.drawn.length;
  await page.pass(6000);
  assert.deepEqual([page.board.fen, page.board.drawn.length], [mated, drawn], "nothing moves any more");
  assert.deepEqual([scenes(page), words(page, "pz-sentences")], [["Before", "Rook to a2", "Stalemate"], staleShow.story.join(" ")]);
  const [before, rook] = page.document.querySelectorAll("#pz-scenes button");
  await press(page, rook);
  assert.equal(page.board.fen, after(trapped, "c2a2"));
  await press(page, before);
  assert.equal(page.board.fen, trapped);
  await press(page, "pz-next");
  await press(page, "pz-prev");
  assert.deepEqual([page.board.fen, scenes(page)], [mated, ["Before", "Rook to a2", "Stalemate"]], "looking back shows it too");
}
{
  const page = await open(ending);
  await press(page, "pz-solution", 6000);
  assert.deepEqual([page.board.fen, verdict(page)], [after(trapped, ...stale.ucis), ["Wrong", "Solution shown"]]);
}

// A card that is left while their move is on its way stays left.
{
  const page = await open(ending);
  await move(page, "c2a2", 50);
  await press(page, "pz-skip");
  assert.deepEqual([page.board.fen, page.$("pz-result").shown], [trapped, false]);
}

// --- back to a card ---

// Books goes on with its open card, with the chapter and the count as before: from Today, and after a reload.
for (const reload of [false, true]) {
  const [first, second] = [{ ...halfway, fen: fork, setup_move: null, setup_san: null }, { ...halfway, chapter: chapter(3, "Rook tricks", 2, 12) }];
  for (const [current, last, status, end] of [
    [first, "", "Resumed your puzzle.", "First try"], [second, "20\u2026Kd8", "Resumed your puzzle.", "First try"],
    [{ ...second, failed: true }, "20\u2026Kd8", "Resumed \u2014 keep trying, or press Show solution.", "after a miss"],
    [{ ...second, hinted: true }, "20\u2026Kd8", "Resumed your puzzle.", "with a hint"],
  ]) {
    let page = await open({ [at + "current"]: reload ? { active: false } : current });
    if (reload) page = await start({ [at + "current"]: current }, { entry: plain(page.history.state) });
    const { id, title, done, total } = current.chapter;
    assert.deepEqual([next(page), header(page), words(page, "pz-last")], [0, [title, `${done} of ${total}`], last]);
    assert.deepEqual([page.board.fen, words(page, "pz-status"), page.$("book-chapters").inert], [current.fen, status, false]);
    assert.deepEqual([words(page, "pz-side"), page.$("pz-source").shown, page.$("solve-difficulty").shown], ["White to move", false, false]);
    await unfold(page);
    assert.ok(rows(page).some(row => row.startsWith("* " + title)));
    if (current === first) await move(page, "d5c7");
    await move(page, "c7a8", 6000);
    assert.equal(verdict(page)[1], end);
    await press(page, "pz-next");
    assert.equal(next(page, 0) + next(page, id), 1);
  }
}

// An open card belongs to its own exercise: Tactics takes up none of Books, and Books none of Tactics.
{
  const { chapter: _, source, ...tactic } = { ...halfway, id: "tac-1", rating: 1375 };
  for (const [current, target, address] of [
    [halfway, "lichess", "/api/puzzle/next?"], [halfway, "your_games", "/api/puzzle/next?source=your_games"],
    [tactic, "books", "/api/puzzle/next?source=books"], [{ ...tactic, source: "lichess" }, "books", "/api/puzzle/next?source=books"],
    [{ ...tactic, source: "your_games" }, "books", "/api/puzzle/next?source=books"],
  ]) {
    const page = await start({ [at + "current"]: current, [at + "next"]: { ...card, source: target } });
    await press(page, page.document.querySelector(`#today-view [data-source="${target}"]`));
    assert.equal(page.asked(address).length, 1, target);
    assert.deepEqual([page.board.fen, page.$("book-chapters").shown], [fork, target === "books"]);
  }
}

// When the open card can't be checked after a reload, another try takes it up. The menu can be used in the meantime.
{
  const { history } = await open();
  const page = await start({ [at + "current"]: new Error("offline") }, { entry: plain(history.state) });
  assert.deepEqual([words(page, "pz-status"), header(page)], ["Could not check your puzzle. Retry to resume.", ["Chapters", ""]]);
  assert.deepEqual([page.$("book-chapters").shown, page.$("book-chapters").inert], [true, false]);
  page.changes[at + "current"] = halfway;
  await press(page, "pz-retry");
  assert.deepEqual([page.board.fen, header(page), next(page)], [halfway.fen, ["Forks", "5 of 12"], 0]);
}

// A look back shows the last card with its chapter and its count. While another card is open the button leads to that one, not to a new
// one, whatever it said before. After a reload it is the same.
for (const [onward, label] of [[{ next_chapter: { id: ids[2], title: "Loose pieces", cards: 9 } }, "Loose pieces"], [{ next_chapter: null }, "Today"], [{}, "Next card"]]) {
  for (const reload of [false, true]) {
    const session = { chessAppSession: "1" }, loose = chapter(2, "Loose pieces", 0, 9);
    const changes = last(onward);
    let page = await open(changes, { session });
    await move(page, "d5f6", 6000);
    assert.equal(button(page)[0], label);
    changes[at + "next"] = page.changes[at + "next"] = { ...card, id: "books-def", chapter: loose };
    await unfold(page);
    await press(page, entry(page, "Loose pieces"));
    assert.deepEqual([header(page), page.$("pz-prev").shown], [["Loose pieces", "0 of 9"], true]);
    changes[at + "current"] = page.changes[at + "current"] = { ...halfway, id: "books-def", chapter: loose };
    await press(page, "pz-prev");
    if (reload) {
      page.window.fire("pagehide");
      page = await start(changes, { session, entry: plain(page.history.state) });
    }
    assert.deepEqual([verdict(page), header(page), mark(page, "pz-quiz-day")], [["Right", "First try"], ["Forks", "12 of 12"], 1]);
    assert.deepEqual([button(page), page.board.fen], [["Next card", "", null], after(fork, ...forked.ucis)]);
    for (const id of [null, 2]) next(page, id);
    await press(page, "pz-next");
    assert.deepEqual([next(page), next(page, 0), next(page, 2)], [0, 0, 0]);
    assert.deepEqual([page.board.fen, header(page), mark(page, "pz-quiz-day")], [halfway.fen, ["Loose pieces", "0 of 9"], 0]);
  }
}

// A reload on a finished card keeps the way to the next chapter, or the chapter the next card comes from.
for (const [onward, label, id] of [[{ next_chapter: { id: ids[2], title: "Loose pieces", cards: 9 } }, "Loose pieces", 2], [{}, "Next card", 0]]) {
  const session = { chessAppSession: "1" };
  const before = await open(last(onward), { session });
  await move(before, "d5f6", 6000);
  before.window.fire("pagehide");
  const page = await start(last(onward), { session, entry: plain(before.history.state) });
  assert.deepEqual([verdict(page), header(page), button(page)[0]], [["Right", "First try"], ["Forks", "12 of 12"], label]);
  assert.deepEqual([next(page), next(page, 0)], [0, 0]);
  await press(page, "pz-next");
  assert.equal(next(page, id), 1);
}

// From Today the first request carries no chapter again, whatever was open before.
{
  const page = await open();
  await press(page, "pz-skip");
  await press(page, "task-back");
  assert.equal(page.$("book-chapters").shown, false);
  next(page);
  next(page, 0);
  const arrive = page.hold("/api/puzzle/next?source=books");
  await press(page, "pz-mode-books");
  assert.deepEqual([header(page), page.$("book-chapters").inert], [["Chapters", ""], true], "nothing is left of the last visit");
  await arrive();
  await page.pass(1000);
  assert.deepEqual([next(page), next(page, 0), header(page)], [1, 0, ["Forks", "5 of 12"]]);
}

// Storm and a review have the same header, but no chapters in it.
{
  const page = await open();
  await press(page, "task-back");
  await press(page, "pz-mode-storm");
  assert.equal(page.document.body.dataset.view, "storm");
  assert.deepEqual([page.$("book-chapters").shown, header(page), cells(page)], [false, ["", ""], ""]);
}

// When the problems are gone after a reload, an open one can still be answered, and the next one says what is missing. Without an open
// one the page leads back to Today.
{
  const { books, ...without } = config, { history } = await open(), error = "No problems found in puzzles/books.jsonl.";
  for (const current of [halfway, { active: false }]) {
    const changes = { [at + "config"]: without, [at + "current"]: current, [at + "next"]: { error } };
    const page = await start(changes, { entry: plain(history.state) });
    assert.equal(page.$("today-view").shown, !current.active);
    assert.equal(page.$("pz-mode-books").shown, false);
    if (!current.active) {
      assert.equal(text(page.$("route-message")), "This puzzle is no longer active. Start again below.");
      continue;
    }
    await move(page, "c7a8", 6000);
    assert.equal(verdict(page)[1], "First try");
    await press(page, "pz-next");
    assert.deepEqual([words(page, "pz-status"), page.$("pz-retry").shown], [error, true]);
  }
}
