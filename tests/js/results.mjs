// What an exercise shows after the answer. The whole page runs on the real index.html, in a small browser, with made-up cards.
import assert from "node:assert/strict";
import { Chess, html, load, validateFen, wholePage } from "./dom.mjs";

const app = wholePage("({ navigate })");
const noop = () => {};
const text = el => el.textContent.replace(/\s+/g, " ").trim();
const after = (fen, ...ucis) => {
  const board = new Chess(fen);
  for (const uci of ucis) board.move({ from: uci.slice(0, 2), to: uci.slice(2, 4) });
  return board.fen();
};
const arrow = (uci, brush) => ({ orig: uci.slice(0, 2), dest: uci.slice(2, 4), brush });

// --- made-up cards and the answers of the server ---
const beginning = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1";
const quiet = "r1bqkb1r/ppp2ppp/2n1pn2/3p4/3P4/2N2N2/PPP1PPPP/R1BQKB1R w KQkq - 0 5";
const fork = "r3k2r/pp3ppp/8/3N4/8/8/PPP2PPP/R3K2R w KQ - 0 20";
const hanging = "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3";
const opened = "r1bqkb1r/pppp1ppp/2n2n2/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4";
const rooks = "4r1k1/8/8/8/8/8/4R1PP/6K1 w - - 0 40";
const day = (done, goal, clean = done) => ({ done, goal, clean, text: `Today ${done}/${goal}` });
const line = (base, ...moves) => ({ base, ucis: moves.map(([uci]) => uci), sans: moves.map(([, san]) => san) });
const show = (steps, scenes, ...story) => ({ ...steps, scenes: scenes && scenes.map(([label, plies]) => ({ label, plies })), story });

const game = { game_id: "game-1", reviewed_side: "white", ply: 9, badge: { white: "Ann", black: "Ben", date: "2026.01.04", speed: "rapid" } };
const cards = {
  scan: { ...game, id: "scan-1", source: "scan", side_to_move: "white", fen: quiet, solve_fen: quiet, day: { done: 3, total: 10, clean: 2, text: "Today 3/10" } },
  safety: { ...game, id: "safe-1", source: "safety", side_to_move: "white", fen: hanging, solve_fen: hanging, move: "f3e5", move_san: "Nxe5",
    question: "Is Nxe5 safe?", day: day(3, 10, 2) },
  lines: { id: "line-1", source: "lines", kind: "reply", side_to_move: "white", fen: beginning, question: "What do you play now?",
    words: ["You: e4", "They: e5", "You: Nf3", "They: Nc6"], day: day(3, 10, 2) },
  lichess: { id: "tac-1", source: "lichess", side_to_move: "white", fen: fork, solve_fen: fork, rating: 900, your_rating: 1200, themes: ["fork", "short", "hangingPiece"] },
  your_games: { ...game, id: "own-1", source: "your_games", side_to_move: "white", fen: opened, solve_fen: opened, played_uci: "d2d4", played_san: "d4",
    win_drop: 36.2, games: 2, dates: ["Jan 2", "Jan 3"] },
  endgame: { ...game, id: "end-1", source: "endgame", side_to_move: "white", fen: rooks, goal: "draw", move_index: 1, move_limit: 5, move_number: 40,
    tip: "rook", day: day(0, 3) },
};
const taken = line(quiet, ["c3d5", "Nxd5"], ["e6d5", "exd5"]);
const forked = line(fork, ["d5c7", "Nc7+"], ["e8d8", "Kd8"], ["c7a8", "Nxa8"]);
const lost = line(hanging, ["f3e5", "Nxe5"], ["c6e5", "Nxe5"]);
const spanish = line(beginning, ["e2e4", "e4"], ["e7e5", "e5"], ["g1f3", "Nf3"], ["b8c6", "Nc6"], ["f1b5", "Bb5"], ["a7a6", "a6"]);
const retaken = line(rooks, ["e2e7", "Re7"], ["e8e7", "Rxe7"]);

const quietShow = show(taken, [["If you take on d5", 1], ["Knight lost", 2]], "If you take on d5, Black takes your knight on d5.");
const forkShow = show(forked, [["Knight to c7", 1], ["Knight takes", 3]], "Your knight checks on c7.", "At the end you take the rook on a8.");
const scan = changes => ({
  phase: "done", ok: true, outcome: "correct_no", expected: "no_tactic", headline: "Right: no tactic.", credit: null, motif: null, free: null,
  chips: [{ name: "line", detector: true, label: "Pieces on one line", text: "Nothing on a line.", finds: [["d1", "d5"]] }],
  odds: "Half of these positions have a tactic.", line: null, show: quietShow, your_move: null, note: null, proof_note: null, best: null,
  tries: [
    { san: "Nxd5", text: "Nxd5: the pawn takes back.", words: ["You: Nxd5", "They: exd5"], ucis: taken.ucis, sans: taken.sans },
    { san: "Ne5", text: "Ne5: the knight takes it.", words: ["You: Ne5", "They: Nxe5"], ucis: ["f3e5", "c6e5"], sans: ["Ne5", "Nxe5"] },
  ],
  tries_shown: 1, tries_more: "1 more try", tries_note: null, times: { text: "You took 5 seconds." },
  day: { done: 4, total: 10, clean: 3, text: "Today 4/10" }, ...changes,
});
const tactic = changes => scan({
  outcome: "hit", expected: "tactic", headline: "Tactic found · 2/2 moves first time", motif: "fork", tries: [], tries_more: null,
  line: { ...forked, words: ["You: Nc7+", "They: Kd8", "You: Nxa8"] }, show: forkShow, ...changes,
});
const safety = changes => ({
  phase: "done", ok: false, expected: "e5", answer: "safe", outcome: "missed", headline: "Not safe: you lose the knight.",
  title: "It is taken.", tags: ["hanging piece"], explain: "You end up 2 points down.", steps_lead: "What happens", steps: ["You: Nxe5", "They: Nxe5"],
  why: ["The knight on c6 guards e5."], note: "A note.", line: lost,
  show: show(lost, [["Nxe5", 1], ["Knight lost", 2]], "If you take on e5, Black takes your knight on e5."),
  marks: { move: "f3e5", threat: "c6e5", squares: ["e5"], pick: null }, times: { text: "You took 6 seconds." }, day: day(4, 10, 2), ...changes,
});
const lines = changes => ({
  phase: "done", ok: true, answer: "f1b5", expected: "f1b5", headline: "Right.", line: spanish,
  show: show(spanish, [["After 4 moves", 4], ["Your move", 5]], "Your bishop goes to b5.", "Black attacks it."),
  marks: { move: "f1b5", squares: [] }, day: day(4, 10, 3), ...changes,
});
const slip = { ok: false, goal: "draw", moves: [{ uci: "e2e7", san: "Re7", secs: 2.5 }], median_secs: 2.5, counted: true, phase: "rook", outcome: "loss",
  slip: { move_number: 40, san: "Re7", better_san: "Rxe8+", better_uci: "e2e8" }, day: day(1, 3, 0),
  line: { ucis: ["e8e7"], sans: ["Rxe7"] }, show: show(retaken, [["Your move", 1], ["Rook takes", 2]], "If you play Re7, Black takes your rook on e7.") };
const held = { ok: true, goal: "draw", moves: [{ uci: "e2e8", san: "Rxe8+", secs: 3 }], median_secs: 3, counted: true, phase: "rook", outcome: "draw", day: day(1, 3) };
const days = {
  day: "2026-01-05", daily_streak: 3, best_daily_streak: 5, goals: { lines: 10, endgame: 3 },
  scan: { done: 4, total: 10, clean: 3, text: "Today 4/10" }, safety: day(10, 10), tactics: day(4, 10, 3), your_games: day(2, 6, 1),
};
const done = "/api/puzzle/";
const answers = {
  [done + "config"]: { enabled: true, has_engine: true, has_llm: true, your_rating: 1200, streak: 0, daily_streak: 3, best_daily_streak: 5 },
  [done + "day"]: days,
  [done + "next"]: url => cards[/source=(\w+)/.exec(url)?.[1] ?? "lichess"],
  [done + "preview"]: {},
  [done + "state"]: { rating: 1200, daily_streak: 3, best_daily_streak: 5, weak_themes: [{ theme: "hangingPiece", rate: 0.4 }] },
  [done + "solution"]: { solve_fen: fork, solution_uci: forked.ucis, solution_san: forked.sans, show: forkShow },
  [done + "explain"]: { answer: "The knight forks.", session_id: "made-up" },
  "/api/chat": { answer: "Because." },
  [done + "move"]: (_, { uci }) => ({
    d5c7: { correct: true, is_complete: false, opponent_reply_uci: "e8d8" },
    c7a8: { correct: true, is_complete: true, rating: { rated: true, rating_before: 1200, rating_after: 1208, delta: 8, streak: 2 } },
    f3g5: { correct: true, is_complete: true, better_move_san: "Ng5", is_engine_best: true, turned: "The game just turned.", story: ["Your knight attacks f7."],
      lesson: "Look at f7 first" },
    e2e7: { correct: false, is_complete: true, can_retry: true, result: slip },
    e2e8: { correct: true, is_complete: true, result: held },
  })[uci] ?? { correct: false, rating: { rated: true, rating_before: 1200, rating_after: 1190, delta: -10, streak: 0 } },
  [done + "giveup"]: { solution_uci: forked.ucis, solution_san: forked.sans },
  "/api/app-config": {},
  "/api/history": { games: [] },
  "/api/session": { empty: true },
};

async function start(changes = {}, options) {
  const board = { drawn: [], arrows: [] };
  const page = load(html, app, (url, body) => {
    const answer = { ...answers, ...changes }[url.split("?")[0]] ?? {};
    return typeof answer === "function" ? answer(url, body) : answer;
  }, ({ now }) => ({
    Chess, validateFen, AbortSignal,
    Chessground: (_, { events }) => {
      if (!events) return { state: { dom: { bounds: { clear: noop } } }, set: noop, setAutoShapes: noop };
      board.play = events.move;
      board.touch = events.select;
      return {
        state: { dom: { bounds: { clear: noop }, redraw: noop }, drawable: { brushes: {} } },
        set(config) {
          if (config.fen && config.fen !== board.fen) board.drawn.push([now(), config.fen]);
          Object.assign(board, config);
        },
        setAutoShapes(shapes) {
          board.arrows = JSON.parse(JSON.stringify(shapes)).map(({ customSvg, ...shape }) =>
            ({ ...shape, brush: customSvg.html.match(/(?:arrow|ring) (?!edge)(\w+)"/)[1] }));
        },
        setShapes: noop, cancelMove: noop, stop: noop, redrawAll: noop,
      };
    },
  }), options);
  await page.pass(1000);
  return Object.assign(page, { board });
}
async function open(source, changes, options) {
  const page = await start(changes, options);
  await page.press(page.document.querySelector(`#today-train [data-source="${source}"]`) ?? "today-continue");
  await page.pass(1000);
  return page;
}
const move = async (page, orig, dest, ms = 1000) => {
  page.board.play(orig, dest);
  await page.pass(ms);
};
const press = async (page, target, ms = 0) => {
  await page.press(target);
  await page.pass(ms);
};
const tab = (page, label) => page.document.querySelectorAll("#pz-scenes button").find(button => text(button) === label);
const place = ({ $ }) => $("pz-scenes").shown ? "tabs" : $("pz-review-nav").shown ? "moves" : $("pz-position").shown ? "question" : "empty";
const answerNow = 100;
const playedOut = 6000;
const story = page => page.$("pz-sentences").shown ? page.$("pz-sentences").querySelectorAll("span").map(text) : [];
const kind = page => page.$("pz-verdict").className.split(" ").at(-1);
const more = page => page.$("pz-more").shown;
const lastCard = page => page.$("task-header").classList.contains("last-card");
// The word about the answer that is kept with the card for Explain.
const keptOutcome = (page, kept) => {
  page.window.fire("pagehide");
  return JSON.parse(kept.pzResult).result.data._outcome;
};
// What the page says about the card that was answered.
function outcome(page) {
  const { $, document, board } = page;
  const tabs = document.querySelectorAll("#pz-scenes button");
  return {
    verdict: [text($("pz-verdict-word")), text($("pz-verdict-line"))],
    place: place(page),
    ...($("pz-scenes").shown && { tabs: tabs.map(text), open: tabs.filter(button => button.getAttribute("aria-pressed") === "true").map(text) }),
    ...($("pz-review-nav").shown && { moves: text($("pz-review-label")) }),
    answer: text($("pz-answer")), story: story(page), ...($("pz-lesson").shown && { lesson: text($("pz-lesson")) }),
    day: text($("pz-quiz-day")), next: text($("pz-next-label")), fen: board.fen, arrows: board.arrows,
  };
}

// --- the six exercises, right and wrong ---

// Tactic or not?: a line that fails is shown with the punishing move in red, and the tactic of the card with my last move in green.
{
  const page = await open("scan", { [done + "answer"]: scan() });
  assert.equal(place(page), "question");
  await press(page, "pz-scan-no", answerNow);
  assert.equal(kind(page), "ok");
  assert.equal(page.board.fen, quiet);
  await page.pass(playedOut);
  assert.deepEqual(outcome(page), {
    verdict: ["Right", "First try 3/4"], place: "tabs", tabs: ["Before", "If you take on d5", "Knight lost"], open: ["Knight lost"],
    answer: "No tactic", story: ["If you take on d5, Black takes your knight on d5."], day: "4/10 done", next: "Next card",
    fen: after(quiet, "c3d5", "e6d5"), arrows: [arrow("e6d5", "red")],
  });
  await press(page, tab(page, "If you take on d5"));
  assert.deepEqual([page.board.fen, page.board.arrows], [after(quiet, "c3d5"), [arrow("c3d5", "green")]]);
}
{
  const page = await open("scan", { [done + "answer"]: tactic({ ok: false, outcome: "miss", headline: "There was a tactic." }) });
  await press(page, "pz-scan-no", playedOut);
  assert.equal(kind(page), "bad");
  assert.deepEqual(outcome(page), {
    verdict: ["Wrong", "You chose No tactic"], place: "tabs", tabs: ["Before", "Knight to c7", "Knight takes"], open: ["Knight takes"],
    answer: "Tactic · fork", story: ["Your knight checks on c7.", "At the end you take the rook on a8."], day: "4/10 done", next: "Next card",
    fen: after(fork, ...forked.ucis), arrows: [arrow("c7a8", "green")],
  });
  assert.doesNotMatch(text(page.$("pz-result")), /There was a tactic/, "the verdict and the heading say it already");
}
// The other lines of the card play from the same position. What fails is punished in red, and the best move is not.
for (const [best, reply] of [[false, "red"], [true, "green"]]) {
  const yours = { best, san: "Nxd5", why: "the pawn takes back", words: ["You: Nxd5", "They: exd5"], ucis: taken.ucis, sans: taken.sans };
  const page = await open("scan", { [done + "answer"]: scan({ your_move: yours }) });
  await press(page, "pz-scan-yes", playedOut);
  await press(page, page.document.querySelector('[data-scan-play="yours"]'), playedOut);
  assert.deepEqual([page.board.fen, page.board.arrows], [after(quiet, ...taken.ucis), [arrow("e6d5", reply)]]);
  await press(page, page.document.querySelector('[data-scan-play="0"]'), playedOut);
  assert.deepEqual(page.board.arrows, [arrow("e6d5", "red")]);
}
// A condition is shown on the first position, and the arrow keys go on from there on the line of the card.
{
  const page = await open("scan", { [done + "answer"]: scan() });
  await press(page, "pz-scan-no", playedOut);
  await press(page, page.document.querySelector('[data-scan-play="0"]'));
  await press(page, page.document.querySelector('[data-scan-chip="line"]'), playedOut);
  assert.deepEqual([page.board.fen, page.board.arrows, outcome(page).open], [quiet, [arrow("d1d5", "yellow")], ["Before"]]);
}
// A false alarm, and a tactic without a name.
for (const [result, line, answer] of [
  [scan({ ok: false, outcome: "false_alarm", headline: "No tactic here." }), "You chose Tactic", "No tactic"],
  [tactic({ motif: null, ok: true }), "First try 3/4", "Tactic"],
]) {
  const page = await open("scan", { [done + "answer"]: result });
  await press(page, "pz-scan-yes", playedOut);
  assert.deepEqual([text(page.$("pz-verdict-line")), text(page.$("pz-answer"))], [line, answer]);
}
// Explain why stands there only when there is a tactic to explain.
for (const [result, explained] of [[scan(), false], [tactic({ ok: false, outcome: "miss" }), true]]) {
  const page = await open("scan", { [done + "answer"]: result });
  await press(page, "pz-scan-no", answerNow);
  assert.deepEqual([page.$("pz-result").shown, page.$("pz-explain").shown], [true, explained]);
}
// After Tactic the moves decide. Only a line that the user finished counts as right after a miss, and only then the long sentence of
// the server opens the rest. Without a tactic the answer itself was wrong, whatever came after it.
const playing = (moves, solution) => ({
  [done + "next"]: { ...cards.scan, fen: fork, solve_fen: fork }, [done + "answer"]: { phase: "line" },
  [done + "move"]: () => moves.shift(), [done + "giveup"]: { solution_uci: forked.ucis, headline: "The tactic was Nc7+.", ...solution },
});
const goesOn = { correct: true, is_complete: false, opponent_reply_uci: "e8d8" };
const tryAgain = { correct: false, can_retry: true, headline: "Not the tactic.", refutation_uci: [], refutation: null };
const ends = (result, more) => ({ correct: false, is_complete: true, refutation: null, solution_uci: forked.ucis, headline: "The tactic was Nc7+.", result, ...more });
const noLine = { solution_uci: [], headline: undefined, result: scan({ ok: false, outcome: "false_alarm" }) };
const unfinished = tactic({ ok: false });
for (const [tried, moves, solution, verdict, look, kept, opens] of [
  [["d5c7", "c7a8"], [goesOn, { correct: true, is_complete: true, result: tactic() }], null, ["Right", "First try 3/4"], "ok", "solved_first_try"],
  [["d5b4", "d5c7", "c7a8"], [tryAgain, goesOn, { correct: true, is_complete: true, result: unfinished }], null,
    ["Right", "after a miss"], "part", "solved_with_hints", "Tactic found · 2/2 moves first time"],
  [["d5b4", "d5b4"], [tryAgain, ends(unfinished)], null, ["Wrong", "Two wrong tries"], "bad", "failed", "The tactic was Nc7+."],
  [["d5b4"], [ends(unfinished, { verdict: "slower", headline: "Good, but the tactic was Nc7+." })], null,
    ["Wrong", "You played Nb4"], "bad", "failed", "Good, but the tactic was Nc7+."],
  [["d5b4"], [ends(noLine.result, { false_alarm: true, headline: undefined })], null, ["Wrong", "You chose Tactic"], "bad", "failed"],
  [[], [], { result: unfinished }, ["Wrong", "Solution shown"], "bad", "failed", "The tactic was Nc7+."],
  [["d5b4"], [tryAgain], { result: unfinished }, ["Wrong", "Solution shown"], "bad", "failed", "The tactic was Nc7+."],
  [[], [], noLine, ["Wrong", "You chose Tactic"], "bad", "failed"],
]) {
  const session = { chessAppSession: "1" };
  const page = await open("scan", playing(moves, solution), { session });
  await press(page, "pz-scan-yes");
  for (const uci of tried) await move(page, uci.slice(0, 2), uci.slice(2));
  if (solution) await press(page, "pz-solution");
  await page.pass(playedOut);
  assert.deepEqual([outcome(page).verdict, kind(page), keptOutcome(page, session)], [verdict, look, kept]);
  if (opens) assert.equal(text(page.$("pz-quiz-result").firstElementChild), opens);
}
// A move that is worth as much as the stored one ends the card as right. The sentence that says so stands above the stored line, which
// plays on the board. It is still there after a look back and after a reload, and not on the next card.
for (const [ok, verdict] of [[true, ["Right", "First try 3/4"]], [false, ["Right", "after a miss"]]]) {
  const note = "That works too. Main line: Nc7+.", session = { chessAppSession: "1" };
  const asGood = { correct: true, is_complete: true, verdict: "keeps", result: tactic({ ok, repeat: note }) };
  const changes = playing(ok ? [asGood] : [tryAgain, asGood]), said = page => text(page.$("pz-repeat"));
  const page = await open("scan", changes, { session });
  await press(page, "pz-scan-yes");
  if (!ok) await move(page, "d5", "e7");
  assert.doesNotMatch(text(page.document.body), /That works too/);
  await move(page, "d5", "b4", answerNow);
  assert.deepEqual([said(page), outcome(page).verdict, page.$("pz-status").textContent], [note, verdict, ""]);
  await page.pass(playedOut);
  assert.deepEqual([said(page), page.board.fen, outcome(page).tabs], [note, after(fork, ...forked.ucis), ["Before", "Knight to c7", "Knight takes"]]);
  await press(page, "pz-next", 1000);
  assert.equal(said(page), "");
  await press(page, "pz-prev", 1000);
  assert.equal(said(page), note);
  page.window.fire("pagehide");
  assert.equal(said(await start(changes, { session, entry: page.history.state })), note);
}

// Safety: the squares are red only before the move, and the reason of the server opens the rest.
{
  const page = await open("safety", { [done + "answer"]: safety() });
  await press(page, "pz-safety-safe", playedOut);
  assert.equal(kind(page), "bad");
  assert.deepEqual(outcome(page), {
    verdict: ["Wrong", "You chose Safe"], place: "tabs", tabs: ["Before", "Nxe5", "Knight lost"], open: ["Knight lost"],
    answer: "Unsafe: Nxe5", story: ["If you take on e5, Black takes your knight on e5."], day: "4/10 done", next: "Next card",
    fen: after(hanging, ...lost.ucis), arrows: [arrow("c6e5", "red")],
  });
  await press(page, tab(page, "Before"));
  assert.deepEqual(page.board.arrows, [arrow("f3e5", "blue"), arrow("c6e5", "red"), { orig: "e5", brush: "red" }]);
  await press(page, tab(page, "Nxe5"));
  assert.deepEqual(page.board.arrows, [arrow("f3e5", "green")]);
  const rest = text(page.$("pz-quiz-result"));
  for (const part of ["It is taken.", "You end up 2 points down.", "What happens", "Explain why", "A note.", "You took 6 seconds."]) {
    assert.ok(rest.includes(part), part);
  }
  assert.equal(text(page.$("pz-theme")), "hanging piece");
}
// Unsafe was right and only the piece was wrong, so the piece is named. On a safe move the answer itself was wrong.
for (const [result, verdict, answer] of [
  [safety({ outcome: "wrong_piece", answer: "d4" }), ["Wrong", "You tapped d4"], "Unsafe: Nxe5"],
  [safety({ outcome: "false_alarm", expected: "safe", answer: "d4" }), ["Wrong", "You chose Unsafe"], "Safe: Nxe5"],
  [safety({ ok: true, outcome: "caught", answer: "e5" }), ["Right", "First try 2/4"], "Unsafe: Nxe5"],
]) {
  const page = await open("safety", { [done + "answer"]: result });
  await press(page, "pz-safety-unsafe");
  page.board.touch("d4");
  await page.pass(playedOut);
  assert.deepEqual([outcome(page).verdict, outcome(page).answer], [verdict, answer]);
}
// A safe move without a reply has one scene and no sentence: no row of tabs, and the reason of the server instead.
{
  const page = await open("safety", { [done + "answer"]: safety({
    ok: true, expected: "safe", outcome: "trusted", explain: "Nothing takes it.", show: show(line(hanging, ["f1c4", "Bc4"]), [["Bc4", 1]]),
  }) });
  await press(page, "pz-safety-safe", playedOut);
  assert.deepEqual([place(page), text(page.$("pz-review-label")), story(page)], ["moves", "Move 1 of 1", ["Nothing takes it."]]);
  assert.equal(page.board.fen, after(hanging, "f1c4"));
  assert.doesNotMatch(text(page.$("pz-quiz-result")), /Nothing takes it/, "the reason stands once");
}
// The reply to a safe move punishes nothing.
{
  const page = await open("safety", { [done + "answer"]: safety({
    ok: true, expected: "safe", outcome: "trusted", show: show(line(hanging, ["f1c4", "Bc4"], ["g8f6", "Nf6"]), [["Bc4", 1], ["Knight to f6", 2]]),
  }) });
  await press(page, "pz-safety-safe", playedOut);
  assert.deepEqual([page.board.fen, page.board.arrows], [after(hanging, "f1c4", "g8f6"), [arrow("g8f6", "green")]]);
}
// The move that punishes, played by the reader. The line goes on from the position on the board, and a wrong try starts after the move.
const prove = { phase: "prove", prompt: "Now punish it.", fen: after(hanging, "f3e5"), legal_moves: ["c6e5", "c6d4"] };
const long = show(line(hanging, ["f3e5", "Nxe5"], ["c6e5", "Nxe5"], ["d2d4", "d4"], ["e5g6", "Ng6"]), [["Nxe5", 1], ["Knight takes", 2], ["Knight to g6", 4]]);
for (const [found, reply, verdict, drawn, kept] of [
  [true, "c6e5", ["Right", "after a miss"], ["d2d4", "e5g6"], "solved_with_hints"],
  [false, "c6d4", ["Wrong", "You played Nd4"], ["c6e5", "d2d4", "e5g6"], "failed"],
]) {
  const session = { chessAppSession: "1" };
  const page = await open("safety", {
    [done + "answer"]: prove, [done + "move"]: safety({ found, show: long, expected_uci: "c6e5", expected_san: "Nxe5" }),
  }, { session });
  await press(page, "pz-safety-safe", answerNow);
  await move(page, reply.slice(0, 2), reply.slice(2), answerNow);
  assert.deepEqual(outcome(page).verdict, verdict);
  page.board.drawn = [];
  await page.pass(playedOut);
  const from = found ? ["f3e5", "c6e5"] : ["f3e5"];
  assert.deepEqual(page.board.drawn.map(([, fen]) => fen), drawn.map((_, i) => after(hanging, ...from, ...drawn.slice(0, i + 1))));
  assert.equal(keptOutcome(page, session), kept);
}

// Line vision: the verdict comes at once, the line plays behind it, and the moves of the question stay with the rest.
{
  const page = await open("lines", { [done + "answer"]: lines() });
  page.board.touch("f1");
  page.board.touch("b5");
  await page.pass(answerNow);
  assert.deepEqual([outcome(page).verdict, page.board.fen], [["Right", "First try 3/4"], beginning]);
  await page.pass(playedOut);
  assert.deepEqual(outcome(page), {
    verdict: ["Right", "First try 3/4"], place: "tabs", tabs: ["Before", "After 4 moves", "Your move"], open: ["Your move"],
    answer: "Best move: Bb5", story: ["Your bishop goes to b5.", "Black attacks it."], day: "4/10 done", next: "Next card",
    fen: after(beginning, ...spanish.ucis.slice(0, 5)), arrows: [arrow("f1b5", "green")],
  });
  assert.equal(page.$("pz-lines").shown, false);
  assert.match(text(page.$("pz-quiz-result")), /You: e4 ?They: e5 ?You: Nf3 ?They: Nc6/);
  await page.key("ArrowRight");
  assert.equal(page.board.fen, after(beginning, ...spanish.ucis), "the line goes on after the best move");
  assert.deepEqual(outcome(page).open, ["Your move"]);
}
{
  const page = await open("lines", { [done + "answer"]: lines({ show: show(spanish, null) }) });
  page.board.touch("f1");
  page.board.touch("b5");
  await page.pass(playedOut);
  assert.deepEqual([story(page), outcome(page).moves], [[], "Move 5 of 6"]);
}
for (const [answer, line] of [["d2d4", "You played d4"], ["a1b1", "You chose a1 → b1"]]) {
  const page = await open("lines", { [done + "answer"]: lines({ ok: false, answer, headline: "Not quite: Bb5." }) });
  page.board.touch(answer.slice(0, 2));
  page.board.touch(answer.slice(2));
  await page.pass(playedOut);
  assert.deepEqual([kind(page), outcome(page).verdict], ["bad", ["Wrong", line]]);
}

// The result leads to the game that the card is from, if it is from one.
for (const [source, result, answer] of [
  ["safety", safety(), page => press(page, "pz-safety-safe", answerNow)],
  ["lines", lines(), async page => {
    page.board.touch("f1");
    page.board.touch("b5");
    await page.pass(answerNow);
  }],
]) {
  for (const game_id of ["game-1", undefined]) {
    const page = await open(source, { [done + "next"]: { ...cards[source], game_id }, [done + "answer"]: result });
    await answer(page);
    assert.deepEqual([page.$("pz-result").shown, page.$("pz-replay").shown], [true, !!game_id], source);
  }
}

// Tactics: the line was played out during the answer, so it does not play again.
{
  const page = await open("lichess");
  await move(page, "d5", "c7");
  await move(page, "c7", "a8", answerNow);
  page.board.drawn = [];
  await page.pass(playedOut);
  assert.deepEqual(page.board.drawn, []);
  assert.equal(kind(page), "ok");
  assert.deepEqual(outcome(page), {
    verdict: ["Right", "First try 3/4"], place: "tabs", tabs: ["Before", "Knight to c7", "Knight takes"], open: ["Knight takes"],
    answer: "The solution", story: ["Your knight checks on c7.", "At the end you take the rook on a8."], day: "4/10 done", next: "Next card",
    fen: after(fork, ...forked.ucis), arrows: [arrow("c7a8", "green")],
  });
  assert.equal(text(page.$("pz-rating-change")), "1200 → 1208 (+8)");
  assert.equal(text(page.$("pz-theme")), "Theme: fork, hanging piece");
  assert.match(text(page.$("pz-quiz-result")), /Nc7\+ Kd8 Nxa8/);
  assert.match(text(page.$("pz-statcard")), /hanging piece 40%$/);
}
{
  const page = await open("lichess");
  await move(page, "d5", "b4");
  await move(page, "d5", "c7");
  await move(page, "c7", "a8");
  assert.deepEqual([kind(page), outcome(page).verdict], ["part", ["Right", "after a miss"]]);
}
// A hint is told in the same colour, on the board too. A miss says more than a hint, and only a miss is one in the session.
for (const [source, moves, missed, line, steps] of [
  ["lichess", ["d5c7", "c7a8"], null, "with a hint", "[true]"], ["lichess", ["d5c7", "c7a8"], "d5b4", "after a miss", "[false]"],
  ["your_games", ["f3g5"], null, "with a hint"],
]) {
  const session = { chessAppSession: "1" };
  const page = await open(source, { [done + "hint"]: { from_square: moves[0].slice(0, 2) } }, { session });
  await press(page, "pz-hint");
  for (const uci of missed ? [missed, ...moves] : moves) await move(page, uci.slice(0, 2), uci.slice(2), uci === moves.at(-1) ? answerNow : 1000);
  assert.deepEqual([outcome(page).verdict, kind(page), session.pzResults], [["Right", line], "part", steps]);
  assert.deepEqual(page.document.querySelectorAll("#board-overlay .sq-blink").map(blink => blink.className), ["sq-blink part"]);
  assert.equal(keptOutcome(page, session), "solved_with_hints");
}
{
  const session = { chessAppSession: "1" };
  const page = await open("lichess", {}, { session });
  await press(page, "pz-solution", playedOut);
  assert.deepEqual([kind(page), outcome(page).verdict, outcome(page).open], ["bad", ["Wrong", "Solution shown"], ["Knight takes"]]);
  assert.equal(session.pzResults, "[false]");
}
// The first miss costs the rating, and the end of the card shows the loss: after the whole line and after Show solution.
const ending = rating => ({
  [done + "move"]: (url, body) => ({ ...answers[done + "move"](url, body), ...(body.uci === "c7a8" && { rating }) }),
});
const solve = async page => {
  await move(page, "d5", "c7");
  await move(page, "c7", "a8");
};
for (const finish of [solve, page => press(page, "pz-solution", playedOut)]) {
  const page = await open("lichess", ending(null));
  await move(page, "d5", "b4");
  await finish(page);
  assert.equal(text(page.$("pz-rating-change")), "1200 → 1190 (-10)");
}
// Show solution rests between two moves of the line, and the result is there with the last one. The board stays where the line has ended.
for (const [source, base, line] of [["lichess", fork, forked], ["scan", fork, forked], ["your_games", opened, { ucis: ["f3g5"], sans: ["Ng5"] }]]) {
  for (const phone of [false, true]) {
    const page = await open(source, {
      [done + "next"]: { ...cards[source], fen: base, solve_fen: base },
      [done + "answer"]: { phase: "line" },
      [done + "giveup"]: { solution_uci: line.ucis, solution_san: line.sans, result: tactic({ ok: false }) },
    }, { phone });
    if (source === "scan") {
      await press(page, "pz-scan-yes");
      if (phone) await press(page, "pz-confirm");
    }
    await press(page, "pz-solution");
    if (phone) await press(page, "pz-sure-yes");
    const seen = () => [page.board.fen, page.$("pz-result").shown];
    for (let plies = 1; plies < line.ucis.length; plies++) {
      assert.deepEqual(seen(), [after(base, ...line.ucis.slice(0, plies)), false], source);
      await page.pass(479);
      assert.deepEqual(seen(), [after(base, ...line.ucis.slice(0, plies)), false], source);
      await page.pass(1);
    }
    assert.deepEqual(seen(), [after(base, ...line.ucis), true], source);
    await page.pass(playedOut);
    assert.deepEqual(seen(), [after(base, ...line.ucis), true], source);
  }
}
// Who goes on before its end sees nothing of it on the next card.
{
  const halfway = after(fork, "d5c7"), onward = { ...cards.lichess, id: "tac-2", side_to_move: "black", fen: halfway, solve_fen: halfway };
  let served = 0;
  const page = await open("lichess", { [done + "next"]: () => served++ ? onward : cards.lichess });
  await press(page, "pz-solution", 100);
  await press(page, "pz-skip");
  const drawn = page.board.drawn.length;
  await page.pass(playedOut);
  assert.deepEqual([page.board.drawn.length, page.board.fen, page.$("pz-result").shown], [drawn, halfway, false]);
}
// A puzzle that came back after a miss moves no rating, so nothing stands there. The day of the miss stands above the solution, at
// the end of the card only. It is still there after a look back and after a reload.
{
  const note = "You missed this one on Jan 2.", unrated = { rated: false, rating_before: 1200, rating_after: 1200, delta: 0, streak: 0 };
  const back = {
    [done + "move"]: (url, body) => {
      const answer = answers[done + "move"](url, body);
      return { ...answer, ...(answer.rating && { rating: unrated }), ...(answer.is_complete && { repeat: note }) };
    },
    [done + "giveup"]: { ...answers[done + "giveup"], repeat: note },
  };
  const notes = page => ["pz-repeat", "pz-rating-change"].map(id => text(page.$(id)));
  for (const finish of [solve, page => press(page, "pz-solution", playedOut)]) {
    for (const missed of [false, true]) {
      const session = { chessAppSession: "1" };
      const page = await open("lichess", back, { session });
      if (missed) await move(page, "d5", "b4");
      assert.doesNotMatch(text(page.document.body), /You missed this one/);
      await finish(page);
      assert.deepEqual(notes(page), [note, ""]);
      await press(page, "pz-next", 1000);
      assert.deepEqual(notes(page), ["", ""]);
      await press(page, "pz-prev", 1000);
      assert.deepEqual(notes(page), [note, ""]);
      page.window.fire("pagehide");
      assert.deepEqual(notes(await start(back, { session, entry: page.history.state })), [note, ""]);
    }
  }
}
// After a hint the card is unrated, and Explain why is told that it took one.
for (const [help, rating, change, told] of [
  [noop, { rated: true, rating_before: 1200, rating_after: 1208, delta: 8, streak: 2 }, "1200 → 1208 (+8)", "solved_first_try"],
  [page => press(page, "pz-hint"), { rated: false, rating_before: 1200, rating_after: 1200, delta: 0, streak: 0 }, "(unrated)", "solved_with_hints"],
]) {
  const page = await open("lichess", { ...ending(rating), [done + "hint"]: { from_square: "d5", rated: false } });
  await help(page);
  await solve(page);
  assert.equal(text(page.$("pz-rating-change")), change);
  await press(page, "pz-explain", answerNow);
  assert.deepEqual(page.asked(done + "explain"), [{ id: "tac-1", outcome: told, your_move: null }]);
}
// The line alone, without the names of its positions, has the counter. It comes late to a card that is gone.
{
  const { show: _, ...bare } = answers[done + "solution"];
  const page = await open("lichess", { [done + "solution"]: bare, [done + "next"]: { ...cards.lichess, source: undefined } });
  await move(page, "d5", "c7");
  await move(page, "c7", "a8");
  assert.deepEqual([outcome(page).moves, story(page), outcome(page).day], ["Move 3 of 3", [], "4/10 done"]);
  assert.match(text(page.$("pz-quiz-result")), /Moves: Nc7\+ Kd8 Nxa8$/);
}
{
  const page = await open("lichess");
  const arrive = page.hold(done + "solution?id=tac-1");
  await move(page, "d5", "c7");
  await move(page, "c7", "a8", answerNow);
  await press(page, "pz-next", 1000);
  await arrive();
  await page.pass(playedOut);
  assert.deepEqual([place(page), page.board.fen, page.$("pz-quiz-result").shown], ["question", fork, false]);
}
// Without the solution or the number of the day the verdict stays, and the page goes on.
for (const solution of [new Error("offline"), { solve_fen: fork, solution_uci: [], solution_san: [] }]) {
  const page = await open("lichess", { [done + "solution"]: solution, [done + "day"]: new Error("offline") });
  await move(page, "d5", "c7");
  await move(page, "c7", "a8");
  assert.deepEqual([outcome(page).verdict, place(page), story(page), text(page.$("pz-answer"))], [["Right", "First try"], "question", [], "The solution"]);
  assert.equal(page.$("pz-quiz-result").shown, false);
  await press(page, "pz-next", 1000);
  assert.equal(page.$("pz-result").shown, false);
}

// From your games: the move of the game in grey and the better one in green, both from the same position.
{
  const page = await open("your_games");
  await move(page, "f3", "g5");
  assert.deepEqual(outcome(page), {
    verdict: ["Right", "First try 1/2"], place: "tabs", tabs: ["Before", "Your game move", "Better move"], open: ["Better move"],
    answer: "Better move: Ng5", story: ["Your knight attacks f7."], lesson: "Coach's lessonLook at f7 first", day: "2/6 done",
    next: "Next card", fen: after(opened, "f3g5"), arrows: [arrow("f3g5", "green")],
  });
  await press(page, tab(page, "Your game move"));
  assert.deepEqual([page.board.fen, page.board.arrows], [after(opened, "d2d4"), [arrow("d2d4", "played")]]);
  page.board.drawn = [];
  await press(page, tab(page, "Before"));
  await press(page, tab(page, "Better move"), playedOut);
  assert.deepEqual(page.board.drawn.map(([, fen]) => fen), [opened, after(opened, "f3g5")]);
  assert.equal(text(page.$("pz-theme")), "The game just turned.");
  assert.match(text(page.$("pz-game-source")), /^From your game vs Ben ?Rapid · White · 2026\.01\.04 · cost −36% win chance · same mistake in 2 games: Jan 2, Jan 3$/);
}
{
  const page = await open("your_games", { [done + "next"]: { ...cards.your_games, played_uci: null, played_san: null } });
  await move(page, "f3", "g5");
  assert.deepEqual([outcome(page).moves, page.board.fen], ["Move 1 of 1", after(opened, "f3g5")]);
  await press(page, "pz-review-prev");
  assert.equal(outcome(page).moves, "Before");
}
for (const [card, line] of [
  [{ win_drop: 1, games: 1, move_number: 5 }, "From your game vs Ben Rapid · White · 2026.01.04 · move 5 · cost −1% win chance"],
  [{ win_drop: 0.4, games: 1 }, "From your game vs Ben Rapid · White · 2026.01.04"],
  [{ game_id: null, win_drop: 0, games: 1 }, "From your game vs Ben Rapid · White · 2026.01.04"],
  [{ badge: {}, reviewed_side: undefined, win_drop: 0, games: 1 }, "From your game"],
]) {
  const page = await open("your_games", { [done + "next"]: { ...cards.your_games, ...card } });
  assert.equal(page.$("pz-game-source").shown, false, "the question has its own line");
  await move(page, "f3", "g5");
  assert.equal(text(page.$("pz-game-source")).replace("BenRapid", "Ben Rapid"), line);
}
{
  const page = await open("scan", { [done + "next"]: { ...cards.scan, move_number: 5, win_drop: 30, games: 2 }, [done + "answer"]: scan() });
  await press(page, "pz-scan-no", answerNow);
  assert.equal(text(page.$("pz-game-source")).replace("BenRapid", "Ben Rapid"), "From your game vs Ben Rapid · White", "a drill tells no more than before the answer");
}
{
  const page = await open("your_games", { [done + "giveup"]: { solution_uci: ["f3g5"], solution_san: ["Ng5"], turned: null, story: ["Your knight attacks f7."],
    lesson: "Look at <i>f7</i> first" } });
  await press(page, "pz-solution", playedOut);
  assert.deepEqual([outcome(page).verdict, outcome(page).answer, outcome(page).open], [["Wrong", "Solution shown"], "Better move: Ng5", ["Better move"]]);
  assert.equal(outcome(page).lesson, "Coach's lessonLook at <i>f7</i> first");
}
// The coach's lesson on the move of the card comes with the result and goes with it. A move without one shows nothing.
{
  const found = { correct: true, is_complete: true, story: ["Your knight attacks f7."], lesson: "Look at f7 first" };
  let answer = found;
  const page = await open("your_games", { [done + "move"]: () => answer });
  assert.equal(page.$("pz-lesson").shown, false);
  answer = { correct: false, is_complete: false, can_retry: true, source: "your_games", repeat: null };
  await move(page, "b1", "c3");
  assert.equal(page.$("pz-lesson").shown, false, "the card is still open");
  const lesson = () => [page.$("pz-result").shown, page.$("pz-lesson").shown];
  for (const [title, shown] of [["Look at f7 first", true], [null, false]]) {
    answer = { ...found, lesson: title };
    await move(page, "f3", "g5");
    assert.deepEqual(lesson(), [true, shown]);
    await press(page, "pz-next", 1000);
    assert.deepEqual(lesson(), [false, false]);
    await press(page, "pz-prev", 100);
    assert.deepEqual(lesson(), [true, shown], "the card before");
    await press(page, "pz-next", 1000);
    assert.deepEqual(lesson(), [false, false]);
  }
}
{
  const page = await open("your_games", { [done + "answer"]: scan() });
  await move(page, "f3", "g5");
  page.history.back();
  await page.pass(1000);
  await press(page, "today-continue", 1000);
  await press(page, "pz-scan-no", playedOut);
  assert.deepEqual([page.document.body.dataset.source, page.$("pz-result").shown, page.$("pz-lesson").shown], ["scan", true, false]);
}
// It opens the game of the card at its move, and the way back leads to the result.
{
  const pgn = "1. e4 e5 2. Nf3 Nc6 3. Bc4 Nf6 4. d4 *";
  const page = await open("your_games", {
    [done + "next"]: { ...cards.your_games, ply: 7 },
    "/api/history": { games: [{ game_id: "game-1", reviewed_side: "white", has_pgn: true, pgn }] },
  });
  await move(page, "f3", "g5", playedOut);
  const early = outcome(page);
  await press(page, "pz-lesson", 1000);
  const { kind: place, node, side, practice } = page.history.state;
  assert.deepEqual([place, node, side, practice, page.$("pz-result").shown], ["review", 6, "white", false, false]);
  page.history.back();
  await page.pass(1000);
  assert.deepEqual([page.history.state.kind, outcome(page)], ["solve", early]);
}

// Endgames: a move that loses opens on its punishment, with a second try and the better move.
{
  const page = await open("endgame");
  await move(page, "e2", "e7", playedOut);
  assert.deepEqual(outcome(page), {
    verdict: ["Wrong", "Move 1 of 5"], place: "tabs", tabs: ["Before", "Your move", "Rook takes"], open: ["Rook takes"],
    answer: "Move 40: Re7 lost the draw.", story: ["If you play Re7, Black takes your rook on e7."], day: "1/3 done", next: "Next card",
    fen: after(rooks, ...retaken.ucis), arrows: [arrow("e8e7", "red")],
  });
  assert.equal(page.$("pz-quiz-result").shown, false, "the better move is not told yet");
  await press(page, "pz-endgame-show");
  assert.deepEqual([page.board.fen, page.board.arrows, outcome(page).open], [rooks, [arrow("e2e8", "green")], ["Before"]]);
  assert.deepEqual([page.$("pz-endgame-show").shown, page.document.activeElement.id], [false, "pz-next"]);
  assert.deepEqual(story(page), ["Better was Rxe8+. This holds the draw.", "If you play Re7, Black takes your rook on e7."]);
  assert.match(text(page.$("pz-quiz-result")), /Your moves: 2\.5s \(median 2\.5s\)/);
  await press(page, tab(page, "Rook takes"), playedOut);
  await press(page, tab(page, "Before"));
  assert.deepEqual(page.board.arrows, [arrow("e2e8", "green")]);

  await press(page, "pz-endgame-retry");
  assert.deepEqual([page.board.fen, page.$("pz-result").shown, place(page), page.$("pz-game-source").shown], [rooks, false, "question", false]);
  await move(page, "e2", "e7", playedOut);
  assert.deepEqual([page.board.fen, story(page)[0]], [rooks, "Better was Rxe8+. This holds the draw."], "a second slip shows the better move");
}
// The line of the engine goes on after the tabs, and without a second try the button for it is missing.
{
  const line = { ucis: ["e8e7", "g1f2", "g8f7"], sans: ["Rxe7", "Kf2", "Kf7"] };
  const page = await open("endgame", { [done + "move"]: { correct: false, is_complete: true, can_retry: false, result: { ...slip, line } } });
  await move(page, "e2", "e7", playedOut);
  assert.deepEqual([page.$("pz-endgame-retry").shown, page.$("pz-endgame-show").shown], [false, true]);
  assert.match(text(page.$("pz-quiz-result")), /Moves: Re7 Rxe7 Kf2 Kf7$/);
  for (const shownBetter of [false, true]) {
    if (shownBetter) await press(page, "pz-endgame-show");
    await press(page, page.document.querySelector("[data-answer-play]"), playedOut);
    assert.deepEqual([page.board.fen, page.board.arrows], [after(rooks, "e2e7", ...line.ucis), [arrow("g8f7", "red")]]);
    assert.equal(outcome(page).moves, "Move 4 of 4");
  }
  // The way back ends a replay that still runs, and nothing moves the line of the card from the place where it rests.
  await press(page, page.document.querySelector("[data-answer-play]"), 700);
  assert.equal(outcome(page).moves, "Move 1 of 4");
  await press(page, "pz-review-close", playedOut);
  assert.deepEqual([page.board.fen, page.board.arrows, outcome(page).open], [rooks, [arrow("e2e8", "green")], ["Before"]]);
}
{
  const page = await open("endgame");
  await move(page, "e2", "e8");
  assert.deepEqual([kind(page), outcome(page).verdict, outcome(page).answer, place(page)],
    ["ok", ["Right", "First try 1/1"], "Held the draw for 1 move.", "question"]);
  assert.match(text(page.$("pz-quiz-result")), /Your moves: 3s/);
  assert.equal(page.$("pz-endgame-retry").shown || page.$("pz-endgame-show").shown, false);
}
// A second try that does not count, and a run without a slip in which the engine still sees less at the end than at the start.
for (const [result, verdict, answer, told] of [
  [{ ...held, outcome: "win" }, ["Right", "First try 1/1"], "Held the draw for 1 move.", []],
  [{ ...held, outcome: "loss" }, ["Right", "First try 1/1"], "No mistake in 1 move.",
    ["The engine now sees a lost position here, but none of your moves gave the draw away."]],
  [{ ...held, goal: "win", outcome: "win" }, ["Right", "First try 1/1"], "Kept the win for 1 move.", []],
  [{ ...held, goal: "win", outcome: "draw" }, ["Right", "First try 1/1"], "No mistake in 1 move.",
    ["The engine now sees a draw here, but none of your moves gave the win away."]],
  [{ ...held, goal: "win", outcome: "draw", counted: false }, ["Right", "after a miss"], "No mistake this time.",
    ["The engine now sees a draw here, but none of your moves gave the win away.", "Your first try still counts as a miss."]],
  [{ ...held, counted: false }, ["Right", "after a miss"], "Held the draw this time.", ["Your first try still counts as a miss."]],
  [{ ...slip, counted: false }, ["Wrong", "Unscored"], "Move 40: Re7 lost the draw.", ["If you play Re7, Black takes your rook on e7."]],
]) {
  const page = await open("endgame", { [done + "move"]: { correct: result.ok, is_complete: true, result } });
  await move(page, "e2", result.ok ? "e8" : "e7");
  assert.deepEqual([outcome(page).verdict, outcome(page).answer, story(page)], [verdict, answer, told]);
}

// After a wrong first try only their moves of the punishing line are drawn. The one between them is the user's own, and it can be the
// right move.
for (const [source, tried, ucis] of [
  ["scan", "f3e5", ["c6e5", "d4e5", "f6d7"]], ["your_games", "b1c3", ["f6e4", "c3e4", "d7d5", "c4d3", "d5e4"]],
]) {
  const page = await open(source, {
    [done + "answer"]: { phase: "line" }, [done + "move"]: { correct: false, can_retry: true, source, headline: "Not the tactic.", refutation_uci: ucis },
  });
  if (source === "scan") await press(page, "pz-scan-yes");
  await move(page, tried.slice(0, 2), tried.slice(2));
  assert.deepEqual(page.board.arrows, [arrow(ucis[0], "red"), arrow(ucis[2], "red")], source);
}

// Nothing of the question is left after the answer.
for (const [source, changes, answer] of [
  ["scan", { [done + "answer"]: scan() }, page => press(page, "pz-scan-no", 1000)],
  ["safety", { [done + "answer"]: safety() }, page => press(page, "pz-safety-safe", 1000)],
  ["lines", { [done + "answer"]: lines() }, async page => {
    page.board.touch("f1");
    page.board.touch("b5");
    await page.pass(1000);
  }],
  ["lichess", {}, page => press(page, "pz-solution", playedOut)],
  ["your_games", {}, page => move(page, "f3", "g5")],
  ["endgame", {}, page => move(page, "e2", "e7")],
]) {
  const page = await open(source, changes);
  const question = () => ["pz-prompt", "pz-ghosts", "pz-scan", "pz-safety", "pz-lines", "pz-endgame-help"].filter(id => page.$(id).shown);
  assert.notDeepEqual(question(), []);
  await answer(page);
  assert.deepEqual([page.$("pz-result").shown, question()], [true, []], source);
}

// --- the positions of the answer ---
// A tab plays the moves in between, one after the other. Its place is marked at once, and going back takes no time.
{
  const page = await open("scan", { [done + "answer"]: tactic({ ok: true }) });
  await press(page, "pz-scan-no", playedOut);
  await press(page, tab(page, "Before"));
  assert.deepEqual([page.board.fen, page.board.arrows, outcome(page).open], [fork, [], ["Before"]]);
  await press(page, "pz-scenes");
  assert.deepEqual(outcome(page).open, ["Before"], "a tap between the tabs does nothing");
  page.board.drawn = [];
  await press(page, tab(page, "Knight takes"));
  assert.deepEqual(outcome(page).open, ["Knight takes"]);
  await page.pass(playedOut);
  const [first, second, third] = page.board.drawn;
  assert.deepEqual(page.board.drawn.map(([, fen]) => fen), [1, 2, 3].map(n => after(fork, ...forked.ucis.slice(0, n))));
  assert.deepEqual([second[0] - first[0], third[0] - second[0]], [650, 650]);
}
// The replay shows the first position, then a move every 650 ms, and the tabs go along.
{
  const page = await open("scan", { [done + "answer"]: tactic({ ok: true }) });
  await press(page, "pz-scan-no");
  const started = page.board.drawn.at(-1)[0];
  assert.deepEqual([page.board.fen, outcome(page).open], [fork, ["Before"]]);
  await page.pass(650);
  assert.deepEqual(outcome(page).open, ["Knight to c7"]);
  await page.pass(650);
  assert.deepEqual([page.board.fen, outcome(page).open], [after(fork, "d5c7", "e8d8"), ["Knight to c7"]]);
  await page.pass(650);
  assert.deepEqual([page.board.fen, outcome(page).open], [after(fork, ...forked.ucis), ["Knight takes"]]);
  assert.ok(page.board.drawn.at(-1)[0] > started);
}
// Four or more steps have a counter instead of the tabs, and without a line the row of the question stays.
{
  const page = await open("scan", { [done + "answer"]: tactic({ ok: true, show: { ...forkShow, scenes: null } }) });
  await press(page, "pz-scan-no", playedOut);
  assert.deepEqual([place(page), outcome(page).moves], ["moves", "Move 3 of 3"]);
  assert.equal(page.$("pz-review-next").disabled, true);
  await press(page, "pz-review-prev");
  assert.deepEqual([outcome(page).moves, page.board.fen], ["Move 2 of 3", after(fork, "d5c7", "e8d8")]);
  await page.key("ArrowLeft");
  await page.key("ArrowLeft");
  assert.deepEqual([outcome(page).moves, page.board.fen, page.$("pz-review-prev").disabled], ["Before", fork, true]);
}
for (const without of [null, undefined]) {
  const page = await open("scan", { [done + "answer"]: scan({ show: without, tries: [] }) });
  await press(page, "pz-scan-no", playedOut);
  assert.deepEqual([outcome(page).verdict, place(page), story(page), page.board.fen], [["Right", "First try 3/4"], "question", [], quiet]);
  await press(page, "pz-next", 1000);
  assert.equal(page.asked("/api/puzzle/next?source=scan").length, 2);
}
// With little motion the last position stands at once.
{
  const page = await open("scan", { [done + "answer"]: tactic({ ok: true }) }, { still: true });
  await press(page, "pz-scan-no");
  assert.deepEqual([page.board.fen, outcome(page).open], [after(fork, ...forked.ucis), ["Knight takes"]]);
  await press(page, tab(page, "Before"));
  await press(page, tab(page, "Knight takes"));
  assert.equal(page.board.fen, after(fork, ...forked.ucis));
}
// A replay that starts again stands at its start as long as the first one did, and the page shows the board.
{
  const page = await open("scan", { [done + "answer"]: tactic({ ok: true }) });
  await press(page, "pz-scan-no", playedOut);
  let seen = 0;
  page.$("board").scrollIntoView = () => { seen++; };
  const again = page.document.querySelector('[data-scan-play="line"]');
  await press(page, again, 1000);
  assert.equal(page.board.fen, after(fork, "d5c7"));
  await press(page, again, 600);
  assert.deepEqual([page.board.fen, seen], [fork, 2]);
  await page.pass(playedOut);
  assert.equal(page.board.fen, after(fork, ...forked.ucis));
}
// A line that breaks off is played as far as it goes, and a line that was played beyond the last tab goes back to it.
{
  const broken = { ...spanish, ucis: [...spanish.ucis.slice(0, 4), "f1a5"] };
  const page = await open("lines", { [done + "answer"]: lines({ line: broken, show: show(broken, null) }) });
  page.board.touch("f1");
  page.board.touch("b5");
  await page.pass(playedOut);
  page.board.arrows = "as they were";
  await page.pass(playedOut);
  assert.equal(page.board.arrows, "as they were", "the replay has ended");
  await page.key("ArrowRight");
  assert.equal(outcome(page).moves, "Move 4 of 4");
}
{
  const page = await open("lichess", { [done + "solution"]: { ...answers[done + "solution"], show: show(forked, [["Knight to c7", 1], ["King moves", 2]]) } });
  await move(page, "d5", "c7");
  await move(page, "c7", "a8", answerNow);
  assert.deepEqual([outcome(page).open, page.board.fen], [["King moves"], after(fork, "d5c7", "e8d8")]);
}
// The last move of the game is marked on the position of the card, and on no other.
{
  const fen = "r2k3r/pp3ppp/8/3N4/8/8/PPP2PPP/R3K2R b KQ - 0 19";
  const solve_fen = after(fen, "d8e8");
  const page = await open("lichess", {
    [done + "next"]: { ...cards.lichess, fen, solve_fen, setup_move: "d8e8" },
    [done + "solution"]: { ...answers[done + "solution"], solve_fen, show: { ...forkShow, base: solve_fen } },
  });
  await move(page, "d5", "c7");
  await move(page, "c7", "a8");
  await press(page, tab(page, "Before"));
  assert.deepEqual([...page.board.lastMove], ["d8", "e8"]);
}
{
  const fen = "4r2k/8/8/8/8/8/4R1PP/6K1 b - - 0 39";
  const later = line("4r1k1/8/8/8/8/7P/4R1P1/6K1 w - - 0 44", ["e2e7", "Re7"], ["e8e7", "Rxe7"]);
  const page = await open("endgame", {
    [done + "next"]: { ...cards.endgame, fen, solve_fen: after(fen, "h8g8"), setup_move: "h8g8" },
    [done + "move"]: { correct: false, is_complete: true, can_retry: true, result: { ...slip, show: show(later, [["Your move", 1], ["Rook takes", 2]]) } },
  });
  assert.deepEqual([...page.board.lastMove], ["h8", "g8"]);
  await move(page, "e2", "e7", playedOut);
  await press(page, tab(page, "Before"));
  assert.equal(page.board.lastMove, undefined);
}
// Whatever is pressed while the replay runs, the replay ends there.
for (const [act, fen] of [
  [page => press(page, tab(page, "Before")), fork],
  [page => page.key("ArrowRight"), after(fork, "d5c7", "e8d8")],
  [page => page.key("ArrowLeft"), fork],
  [page => press(page, page.document.querySelector("[data-scan-chip]")), fork],
]) {
  const page = await open("scan", { [done + "answer"]: tactic({ ok: true }) });
  await press(page, "pz-scan-no", 700);
  assert.equal(page.board.fen, after(fork, "d5c7"));
  await act(page);
  await page.pass(playedOut);
  assert.equal(page.board.fen, fen);
}
{
  const page = await open("scan", { [done + "answer"]: tactic({ ok: true }) });
  await press(page, "pz-scan-no", 700);
  page.board.drawn = [];
  await press(page, "pz-next", playedOut);
  assert.deepEqual(page.board.drawn.map(([, fen]) => fen), [quiet], "the old line never moves the new card");
  assert.deepEqual([place(page), page.$("pz-result").shown], ["question", false]);
}
// Another try plays on the same board. The counter stands in the place of the tabs then, and its last button leads back to the
// line of the card, where that rests, without playing it again.
const above = page => [place(page), page.$("pz-review-close").shown];
for (const still of [false, true]) {
  const page = await open("scan", { [done + "answer"]: scan() }, { still });
  await press(page, "pz-scan-no", playedOut);
  assert.deepEqual(above(page), ["tabs", false]);
  await press(page, page.document.querySelector("[data-scan-more]"));
  await press(page, page.document.querySelector('[data-scan-play="1"]'));
  assert.deepEqual([above(page), outcome(page).moves], [["moves", true], still ? "Move 2 of 2" : "Before"]);
  await page.pass(playedOut);
  assert.deepEqual([page.board.fen, page.board.arrows, outcome(page).moves], [after(quiet, "f3e5", "c6e5"), [arrow("c6e5", "red")], "Move 2 of 2"]);
  await press(page, "pz-review-prev");
  assert.deepEqual([page.board.fen, outcome(page).moves], [after(quiet, "f3e5"), "Move 1 of 2"]);
  page.board.drawn = [];
  await press(page, "pz-review-close", playedOut);
  assert.deepEqual([above(page), outcome(page).open, page.board.drawn.map(([, fen]) => fen)],
    [["tabs", false], ["Knight lost"], [after(quiet, ...taken.ucis)]]);
  await press(page, page.document.querySelector('[data-scan-play="0"]'));
  assert.deepEqual(above(page), ["moves", true]);
  await press(page, page.document.querySelector("[data-scan-chip]"));
  assert.deepEqual([above(page), page.board.fen, page.board.arrows], [["tabs", false], quiet, [{ orig: "d1", dest: "d5", brush: "yellow" }]]);
}
// Without tabs there is one counter for every line, and nothing to lead back to.
{
  const page = await open("scan", { [done + "answer"]: scan({ show: { ...quietShow, scenes: null } }) });
  await press(page, "pz-scan-no", playedOut);
  assert.deepEqual(above(page), ["moves", false]);
  await press(page, page.document.querySelector('[data-scan-play="0"]'), playedOut);
  assert.deepEqual(above(page), ["moves", false]);
}
// The line of the card plays again from its start.
for (const [source, changes, button, fen] of [
  ["scan", tactic({ ok: true }), '[data-scan-play="line"]', after(fork, ...forked.ucis)],
  ["safety", safety(), "[data-answer-play]", after(hanging, ...lost.ucis)],
]) {
  const page = await open(source, { [done + "answer"]: changes });
  await press(page, source === "scan" ? "pz-scan-no" : "pz-safety-safe", playedOut);
  page.board.drawn = [];
  await press(page, page.document.querySelector(button), playedOut);
  assert.equal(page.board.drawn[0][1], source === "scan" ? fork : hanging);
  assert.deepEqual([page.board.fen, outcome(page).open.length], [fen, 1]);
}

// --- coming back to an answered card ---
for (const [source, changes, act] of [
  ["scan", { [done + "answer"]: tactic({ ok: false, outcome: "miss" }) }, page => press(page, "pz-scan-no", 700)],
  ["safety", { [done + "answer"]: safety() }, page => press(page, "pz-safety-safe", playedOut)],
  ["lichess", {}, async page => { await move(page, "d5", "c7"); await move(page, "c7", "a8"); }],
  ["your_games", {}, page => move(page, "f3", "g5")],
  ["endgame", {}, page => move(page, "e2", "e7", playedOut)],
  ["endgame", {}, page => move(page, "e2", "e8")],
]) {
  const kept = { chessAppSession: "1" };
  const page = await open(source, changes, { session: kept });
  await act(page);
  const early = outcome(page);
  const verdict = kind(page);
  const rest = text(page.$("pz-quiz-result"));
  if (source === "scan") Object.assign(early, { open: ["Knight takes"], fen: after(fork, ...forked.ucis), arrows: [arrow("c7a8", "green")] });
  const asked = page => page.asked(source === "lichess" ? "/api/puzzle/next?" : "/api/puzzle/next?source=" + source).length;
  const check = (page, way) => {
    assert.deepEqual([outcome(page), kind(page), text(page.$("pz-quiz-result")), asked(page)], [early, verdict, rest, 0], source + " " + way);
    page.board.drawn = [];
  };
  asked(page);

  page.history.back();
  await page.pass(1000);
  assert.equal(page.$("today-view").shown, true);
  page.history.forward();
  await page.pass(100);
  check(page, "forward");
  await page.pass(playedOut);
  assert.deepEqual(page.board.drawn, [], "it does not play again");

  page.window.fire("pagehide");
  const again = await start(changes, { session: kept, before: [{ ...page.history.state, id: "home", parent: null, kind: "home", source: undefined }], entry: page.history.state });
  await again.pass(100);
  check(again, "reload");
  assert.equal(kept.pzResult, undefined, "a result is given back once");
  assert.notEqual(again.document.activeElement?.id, "pz-next", "only an answer moves the focus");
  await press(again, "pz-next", 1000);
  assert.equal(asked(again), 1);
  await press(again, "pz-prev", 100);
  check(again, "previous card");
  await again.pass(playedOut);
  assert.deepEqual(again.board.drawn, []);
}
// A reload in the middle of a question asks for the card as before.
{
  const kept = { chessAppSession: "1" };
  const page = await open("scan", { [done + "answer"]: scan() }, { session: kept });
  await press(page, "pz-scan-no", 100);
  page.window.fire("pagehide");
  await press(page, "pz-next", 1000);
  page.window.fire("pagehide");
  const again = await start({}, { session: kept, entry: page.history.state });
  assert.deepEqual([again.$("pz-result").shown, again.asked("/api/puzzle/next?source=scan").length], [false, 1]);
}
// A page that is only put aside keeps its result too, and an older entry of the same exercise does not get it.
{
  const kept = { chessAppSession: "1" };
  const { state: entry } = (await open("scan", {}, { session: kept })).history;
  const page = await start({ [done + "answer"]: scan() }, { session: kept, before: [{ ...entry, id: "old" }], entry });
  await press(page, "pz-scan-no", 100);
  page.window.fire("pagehide");
  page.history.back();
  await page.pass(1000);
  assert.equal(page.$("pz-result").shown, false);
}
// Another exercise does not get the answered card of the last one.
{
  const kept = { chessAppSession: "1" };
  const page = await open("scan", { [done + "answer"]: scan() }, { session: kept });
  await press(page, "pz-scan-no", 100);
  page.window.fire("pagehide");
  const again = await start({}, { session: kept, entry: { ...page.history.state, source: "safety" } });
  assert.deepEqual([again.$("pz-result").shown, again.asked("/api/puzzle/next?source=safety").length], [false, 1]);
}
// An answer that is still on its way when the user goes back is for a card that is gone. The one on the page stays as it is.
for (const [source, first, next, changes] of [
  ["endgame", page => move(page, "e2", "e8"), ["e2", "e7"], {}],
  ["lichess", solve, ["d5", "b4"], {
    [done + "move"]: (url, body) => body.uci === "d5b4" ? new Error("offline") : answers[done + "move"](url, body),
  }],
]) {
  const page = await open(source, changes);
  await first(page);
  await press(page, "pz-next", 1000);
  const arrive = page.hold(done + "move");
  await move(page, ...next);
  await press(page, "pz-prev", playedOut);
  const reviewed = () => [outcome(page), text(page.$("pz-status")), page.board.movable.color];
  const before = reviewed();
  assert.deepEqual([kind(page), before[0].verdict[0]], ["ok", "Right"]);
  await arrive();
  await page.pass(playedOut);
  assert.deepEqual(reviewed(), before, source);
}

// ‹ is there while a card is open and waits for its answer. On an answered card it would throw the result away.
const bishopMove = async page => {
  page.board.touch("f1");
  page.board.touch("b5");
  await page.pass(1000);
};
for (const [source, changes, act] of [
  ["scan", { [done + "answer"]: scan() }, page => press(page, "pz-scan-no", 1000)],
  ["lines", { [done + "answer"]: lines() }, bishopMove],
  ["lichess", {}, async page => { await move(page, "d5", "c7"); await move(page, "c7", "a8"); }],
  ["endgame", {}, page => move(page, "e2", "e7")],
]) {
  const page = await open(source, changes);
  const seen = [];
  const look = async acted => {
    await acted;
    seen.push(page.$("pz-prev").shown);
  };
  await look();
  await look(act(page));
  await look(press(page, "pz-next", 1000));
  await look(act(page));
  await look(page.window.fire("pagehide"));
  page.history.back();
  await page.pass(1000);
  page.history.forward();
  await look(page.pass(1000));
  assert.deepEqual([page.$("pz-result").shown, seen], [true, [false, false, true, false, false, false]], source);
}
// A card that was skipped has no answer to go back to, and the one before it is gone.
{
  const page = await open("lichess");
  await press(page, "pz-solution", playedOut);
  await press(page, "pz-next", 1000);
  assert.equal(page.$("pz-prev").shown, true);
  await press(page, "pz-skip", 1000);
  assert.equal(page.$("pz-prev").shown, false);
}
// Next card goes back to the card that was open before the look back, at the move it had come to. Only a card that is gone or answered
// makes room for a new one. After a reload it is the same.
for (const reload of [false, true]) {
  for (const [now, status, fen, dealt] of [
    [{ active: true, id: "tac-2", fen: after(quiet, "f3e5", "c6e5"), side_to_move: "white" }, "Resumed your puzzle.", after(quiet, "f3e5", "c6e5"), 0],
    [{ active: true, id: "tac-2", fen: quiet, side_to_move: "white", failed: true }, "Resumed — keep trying, or press Show solution.", quiet, 0],
    [{ active: true, id: "tac-2", fen: quiet, finished: true }, "", rooks, 1], [{ active: false }, "", rooks, 1],
    [{ active: true, id: "tac-9", fen: quiet }, "", rooks, 1], [new Error("offline"), "", rooks, 1],
  ]) {
    const kept = { chessAppSession: "1" }, served = [cards.lichess, { ...cards.lichess, id: "tac-2", fen: quiet, solve_fen: quiet }];
    const last = { ...cards.lichess, id: "tac-3", fen: rooks, solve_fen: rooks };
    let current = { active: false };
    const changes = { [done + "next"]: () => served.shift() ?? last, [done + "current"]: () => current };
    let page = await open("lichess", changes, { session: kept });
    current = now;
    await press(page, "pz-solution", playedOut);
    await press(page, "pz-next", 1000);
    await press(page, "pz-prev", playedOut);
    if (reload) {
      page.window.fire("pagehide");
      page = await start(changes, { session: kept, entry: page.history.state });
    } else page.asked(done + "next?");
    await press(page, "pz-next", 1000);
    assert.deepEqual([page.$("pz-status").textContent, page.board.fen, page.asked(done + "next?").length, page.$("pz-prev").shown], [status, fen, dealt, true]);
    await press(page, "pz-skip", 1000);
    assert.equal(page.board.fen, rooks);
  }
}
// When nothing can be loaded, Retry goes back to the open card too.
{
  let online = true;
  const served = [cards.lichess, { ...cards.lichess, id: "tac-2", fen: quiet, solve_fen: quiet }];
  const page = await open("lichess", {
    [done + "next"]: () => online ? served.shift() : new Error("offline"),
    [done + "current"]: () => served.length ? { active: false } : online ? { active: true, id: "tac-2", fen: quiet, side_to_move: "white" } : new Error("offline"),
  });
  await press(page, "pz-solution", playedOut);
  await press(page, "pz-next", 1000);
  await press(page, "pz-prev", playedOut);
  online = false;
  await press(page, "pz-next", 1000);
  assert.equal(page.$("pz-retry").shown, true);
  online = true;
  await press(page, "pz-retry", 1000);
  assert.deepEqual([page.$("pz-status").textContent, page.board.fen, page.$("pz-retry").shown], ["Resumed your puzzle.", quiet, false]);
}
// The header names the opponent of the card that comes back, or none.
for (const [first, second, name] of [[cards.your_games, cards.lichess, "vs Ben · Jan 4"], [cards.lichess, cards.your_games, ""]]) {
  const kept = { chessAppSession: "1" };
  let served = first;
  const page = await open("lichess", { [done + "next"]: () => served }, { session: kept });
  const header = ({ $ }) => $("pz-source-badge").shown ? text($("pz-source-badge")) : "";
  if (first === cards.your_games) await move(page, "f3", "g5");
  else await press(page, "pz-solution", playedOut);
  served = second;
  await press(page, "pz-next", 1000);
  assert.notEqual(header(page), name);
  await press(page, "pz-prev", 100);
  assert.equal(header(page), name);
  page.window.fire("pagehide");
  assert.equal(header(await start({}, { session: kept, entry: page.history.state })), name);
}
// Without a card there is nothing to go back from: ‹ waits for the next card that comes.
for (const failure of [new Error("offline"), { error: "Busy." }, { empty: "That is all for today." }]) {
  let served = cards.scan;
  const page = await open("scan", { [done + "answer"]: scan(), [done + "next"]: () => served });
  await press(page, "pz-scan-no", playedOut);
  served = failure;
  await press(page, "pz-next", 1000);
  page.window.fire("pagehide");
  assert.deepEqual([page.$("pz-result").shown, page.$("pz-retry").shown, page.$("pz-prev").shown], [false, !failure.empty, false]);
  if (failure.empty) continue;
  await press(page, "pz-retry", 1000);
  assert.equal(page.$("pz-prev").shown, false);
  served = cards.scan;
  await press(page, "pz-retry", 1000);
  assert.deepEqual([page.$("pz-retry").shown, page.$("pz-prev").shown], [false, true]);
  await press(page, "pz-prev", 100);
  assert.deepEqual([outcome(page).verdict, page.board.fen], [["Right", "First try 3/4"], after(quiet, ...taken.ucis)]);
}
// Retry belongs to the card whose answer was not sent, not to the one before it.
{
  let reply = lines();
  const page = await open("lines", { [done + "answer"]: () => reply });
  await bishopMove(page);
  await press(page, "pz-next", 1000);
  reply = { error: "Try again." };
  await bishopMove(page);
  assert.deepEqual([page.$("pz-retry").shown, page.$("pz-prev").shown], [true, true]);
  await press(page, "pz-prev", 100);
  assert.deepEqual([page.$("pz-result").shown, page.$("pz-retry").shown], [true, false]);
}

// --- the last card of the day's share ---
const last = { [done + "next"]: url => ({ ...answers[done + "next"](url), day: { ...day(9, 10, 7), text: "Today 9/10" } }) };
const full = { [done + "day"]: { ...days, safety: day(10, 10, 8) } };
const finishSafety = changes => open("safety", { ...last, ...full, [done + "answer"]: safety({ day: day(10, 10, 8) }), ...changes });
{
  const page = await finishSafety({ [done + "preview"]: url => url.endsWith("=safety") ? { fen: hanging } : { fen: beginning } });
  assert.equal(more(page), false);
  await press(page, "pz-safety-safe", 100);
  assert.deepEqual([text(page.$("pz-next")), page.$("pz-next").getAttribute("aria-label")], ["Next · 6 cards Tactic or not? Enter", "Next exercise, Tactic or not?, 6 cards"]);
  assert.deepEqual([text(page.$("pz-quiz-day")), text(page.$("pz-first-try")), more(page)], ["10/10 done", "First try 8/10", true]);
  assert.equal(lastCard(page), true);
  await press(page, "pz-next", 1000);
  assert.deepEqual([page.document.body.dataset.source, text(page.$("task-title")), text(page.$("task-back"))], ["scan", "Tactic or not?", "Today"]);
  assert.equal(more(page), false);
  assert.equal(lastCard(page), false);
}
// More cards goes on in the same exercise, and from then on the big button is Next card.
{
  let served = 0;
  const page = await finishSafety({
    [done + "preview"]: { fen: hanging },
    [done + "next"]: () => ({ ...cards.safety, day: day(served++ ? 10 : 9, 10) }),
  });
  await press(page, "pz-safety-safe", 100);
  await press(page, "pz-more", 1000);
  assert.deepEqual([page.document.body.dataset.source, page.$("pz-result").shown, more(page)], ["safety", false, false]);
  await press(page, "pz-safety-safe", 1000);
  assert.deepEqual([text(page.$("pz-next-label")), page.$("pz-next").getAttribute("aria-label"), more(page)], ["Next card", null, false]);
}
// After a look back More cards goes to the card that is still open, as Next card does.
{
  let number = 9, current = { active: false };
  const served = [cards.lichess, { ...cards.lichess, id: "tac-2", fen: quiet, solve_fen: quiet }];
  const page = await open("lichess", {
    [done + "next"]: () => served.shift(), [done + "current"]: () => current, [done + "day"]: () => ({ ...days, tactics: day(number, 10) }),
  });
  await move(page, "d5", "c7");
  number = 10;
  await move(page, "c7", "a8", playedOut);
  await press(page, "pz-more", 1000);
  assert.equal(page.board.fen, quiet);
  await press(page, "pz-prev", playedOut);
  assert.equal(more(page), true);
  current = { active: true, id: "tac-2", fen: quiet, side_to_move: "white" };
  await press(page, "pz-more", 1000);
  assert.deepEqual([page.$("pz-status").textContent, page.board.fen], ["Resumed your puzzle.", quiet]);
}
// Over the goal only the number of cards is told.
{
  const page = await open("safety", { [done + "answer"]: safety({ day: day(12, 10, 9) }), [done + "next"]: { ...cards.safety, day: day(11, 10) } });
  await press(page, "pz-safety-safe", 1000);
  assert.deepEqual([text(page.$("pz-quiz-day")), text(page.$("pz-next-label"))], ["12 done", "Next card"]);
  assert.deepEqual(page.asked("/api/puzzle/preview?source=safety"), [], "only the last card looks ahead");
}
// One step per card up to twenty, and all of them are filled only when the share is done.
for (const [number, goal, steps, filled] of [[3, 10, 10, 3], [10, 10, 10, 10], [12, 10, 10, 10], [1, 45, 20, 0], [44, 45, 20, 19], [45, 45, 20, 20]]) {
  const page = await open("safety", {
    [done + "answer"]: safety({ day: day(number, goal, 1) }), [done + "next"]: { ...cards.safety, day: day(number - 1, goal) },
  });
  await press(page, "pz-safety-safe", 100);
  assert.deepEqual([page.$("pz-track").children.length, page.document.querySelectorAll("#pz-track .done").length], [steps, filled], `${number}/${goal}`);
  assert.equal(text(page.$("pz-first-try")), `First try 1/${number}`);
}
// An own game among the tactics is not counted: no number and no steps.
{
  const page = await open("lichess", { [done + "next"]: cards.your_games });
  await move(page, "f3", "g5");
  assert.deepEqual([text(page.$("pz-quiz-day")), page.$("pz-track").children.length, text(page.$("pz-first-try")), text(page.$("pz-verdict-line"))],
    ["From your games", 0, "", "First try"]);
}
// An exercise that has no card after all is passed over; without another one the way leads to Today.
const oneLeft = { ...days, scan: { done: 10, total: 10, clean: 9, text: "Today 10/10" }, lines: day(10, 10), tactics: day(10, 10), your_games: day(6, 6), endgame: day(2, 3), goals: {} };
for (const [preview, label, another] of [
  [url => url.endsWith("=scan") ? { empty: true } : { fen: beginning }, "Tactics", true],
  [url => url.endsWith("=scan") || url.endsWith("=lichess") ? { empty: true } : { fen: beginning }, "From your games", true],
  [new Error("offline"), "Tactic or not?", false],
]) {
  const page = await finishSafety({ [done + "preview"]: preview });
  await press(page, "pz-safety-safe", 1000);
  assert.deepEqual([text(page.$("pz-next-label")), more(page)], [label, another]);
}
{
  const page = await finishSafety({ [done + "day"]: { ...oneLeft, endgame: day(3, 3) }, [done + "preview"]: { empty: true } });
  await press(page, "pz-safety-safe", 1000);
  assert.deepEqual([text(page.$("pz-next")), more(page)], ["Today Enter", false]);
  await press(page, "pz-next", 1000);
  assert.equal(page.$("today-view").shown, true);
}
// One card is not "1 cards", and an answer that comes late or never leaves a button that works.
{
  const page = await finishSafety({ [done + "day"]: oneLeft });
  await press(page, "pz-safety-safe", 1000);
  assert.deepEqual([text(page.$("pz-next-count")), text(page.$("pz-next-label"))], ["Next · 1 card", "Endgames"]);
}
for (const [count, label] of [[new Error("offline"), "Next card"], [{ ...oneLeft, safety: day(9, 10) }, "Endgames"]]) {
  const page = await finishSafety({ [done + "day"]: count });
  await press(page, "pz-safety-safe", 1000);
  assert.equal(text(page.$("pz-next-label")), label, "never the exercise that is done");
}
{
  const page = await finishSafety({});
  page.hold(done + "day");
  await press(page, "pz-safety-safe", 1000);
  assert.equal(text(page.$("pz-next-label")), "Next card");
  await press(page, "pz-next", 1000);
  assert.deepEqual([page.document.body.dataset.source, page.$("pz-result").shown], ["safety", false]);
}
{
  const page = await finishSafety({});
  const preview = page.hold(done + "preview?source=safety");
  await press(page, "pz-safety-safe", 100);
  await press(page, "pz-next", 1000);
  await preview();
  await page.pass(1000);
  assert.deepEqual([page.document.body.dataset.source, more(page)], ["scan", false], "a late answer does not reach the next exercise");
}
// Who goes on early leaves no questions to the server behind.
for (const [late, following] of [["day", "scan"], ["preview?source=scan", "lichess"]]) {
  const page = await finishSafety({ [done + "preview"]: { empty: true } });
  const arrive = page.hold(done + late);
  page.asked("/api/puzzle/preview?source=" + following); // by Today
  await press(page, "pz-safety-safe", 100);
  await press(page, "pz-next", 1000);
  await arrive();
  await page.pass(1000);
  assert.deepEqual(page.asked("/api/puzzle/preview?source=" + following), []);
}
// The next exercise starts clean, also when nothing of it is counted yet.
{
  let asked = 0;
  const page = await open("your_games", {
    [done + "day"]: () => ({ ...oneLeft, lines: undefined, endgame: day(3, 3), your_games: day(asked++ < 2 ? 5 : 6, 6), goals: { lines: 10 } }),
    [done + "answer"]: lines(),
  });
  await move(page, "f3", "g5");
  assert.deepEqual([page.$("pz-replay").shown, page.$("pz-explain").shown, text(page.$("pz-next"))], [true, true, "Next · 10 cards Line vision Enter"]);
  await press(page, "pz-next", 1000);
  page.board.touch("f1");
  page.board.touch("b5");
  await page.pass(playedOut);
  assert.deepEqual([page.$("pz-replay").shown, page.$("pz-explain").shown, text(page.$("pz-theme"))], [false, false, ""]);
}
// A second try at the last card is a question again. Its answer leads on as before.
{
  const last = day(3, 3, 1);
  const kept = { chessAppSession: "1" };
  const page = await open("endgame", {
    [done + "next"]: { ...cards.endgame, day: day(2, 3, 1) }, [done + "day"]: { ...days, endgame: last },
    [done + "move"]: (_, { uci }) => uci === "e2e7"
      ? { correct: false, is_complete: true, can_retry: true, result: { ...slip, day: last } }
      : { correct: true, is_complete: true, result: { ...held, counted: false, day: last } },
  }, { session: kept });
  await move(page, "e2", "e7", playedOut);
  assert.deepEqual([lastCard(page), text(page.$("pz-next-label"))], [true, "Tactic or not?"]);
  await press(page, "pz-endgame-retry");
  assert.deepEqual([lastCard(page), text(page.$("pz-quiz-day"))], [false, "Card 3/3"]);
  await move(page, "e2", "e8", playedOut);
  assert.deepEqual([lastCard(page), text(page.$("pz-next-label")), outcome(page).verdict], [true, "Tactic or not?", ["Right", "after a miss"]]);
  assert.deepEqual(["pz-endgame-retry", "pz-endgame-show"].filter(id => page.$(id).shown), []);
  page.window.fire("pagehide");
  const again = await start({}, { session: kept, entry: page.history.state });
  assert.deepEqual([outcome(again).verdict, place(again)], [["Right", "after a miss"], "question"], "the line of the first try is gone");
}
// Tactics always has more. Its day is asked for twice, and the last card is the one that fills the goal.
{
  let asked = 0;
  const page = await open("lichess", { [done + "day"]: () => ({ ...days, tactics: day(asked++ < 2 ? 9 : 10, 10) }), [done + "answer"]: scan() });
  await move(page, "d5", "c7");
  await move(page, "c7", "a8");
  assert.deepEqual([text(page.$("pz-next-label")), more(page), asked, text(page.$("pz-theme"))], ["Tactic or not?", true, 3, "Theme: fork, hanging piece"]);
  await press(page, "pz-next", 1000);
  await press(page, "pz-scan-no", 1000);
  assert.deepEqual([page.$("pz-result").shown, text(page.$("pz-theme"))], [true, ""]);
}
// The state of the last card comes back with it.
{
  const kept = { chessAppSession: "1" };
  const changes = { ...last, ...full, [done + "answer"]: safety({ day: day(10, 10, 8) }), [done + "preview"]: { fen: hanging } };
  const page = await open("safety", changes, { session: kept });
  await press(page, "pz-safety-safe", playedOut);
  const label = text(page.$("pz-next"));
  page.window.fire("pagehide");
  const again = await start(changes, { session: kept, entry: page.history.state });
  assert.deepEqual([text(again.$("pz-next")), more(again), text(again.$("pz-quiz-day"))], [label, true, "10/10 done"]);
}
// A run from Openings counts its own puzzles and ends there.
{
  const page = await start();
  page.api.navigate("solve", { source: "your_games", root: "openings", branch: { label: "Italian", side: "white", moves: "e2e4", done: 0, total: 2 } });
  await page.pass(1000);
  await move(page, "f3", "g5");
  assert.deepEqual([text(page.$("pz-quiz-day")), text(page.$("pz-next-label")), text(page.$("pz-verdict-line"))], ["1/2 done", "Next card", "First try"]);
  await press(page, "pz-next", 1000);
  await move(page, "f3", "g5");
  assert.deepEqual([text(page.$("pz-quiz-day")), text(page.$("pz-next-label")), more(page)], ["2/2 done", "Openings", false]);
  assert.deepEqual([lastCard(page), text(page.$("pz-first-try"))], [false, ""], "a run has a number and no first tries");
  await press(page, "pz-next", 1000);
  assert.equal(page.$("openings-view").shown, true);
}

// --- going on ---
// The next card opens by itself when the setting is on, but never another exercise.
for (const [tactics, source, served] of [[4, "lichess", 2], [10, "lichess", 1]]) {
  let asked = 0;
  const page = await open("lichess", {
    "/api/app-config": { puzzle_auto_advance: true },
    [done + "day"]: () => ({ ...days, tactics: day(asked++ < 2 ? tactics - 1 : tactics, 10) }),
  });
  await move(page, "d5", "c7");
  await move(page, "c7", "a8", 5000);
  assert.deepEqual([page.document.body.dataset.source, page.asked("/api/puzzle/next?").length], [source, served]);
  assert.equal(page.$("pz-result").shown, served === 1);
}
// It waits for whoever looks at the line or presses anything in the rest.
for (const act of [
  page => page.key("ArrowLeft"), page => press(page, tab(page, "Before")), page => press(page, page.document.querySelector("[data-answer-play]")),
  page => press(page, "pz-quiz-result"),
]) {
  const page = await open("lichess", { "/api/app-config": { puzzle_auto_advance: true } });
  await move(page, "d5", "c7");
  await move(page, "c7", "a8", answerNow);
  assert.notEqual(page.document.activeElement?.id, "pz-next", "the button takes the focus only from whoever has to press it");
  await act(page);
  await page.pass(playedOut);
  assert.equal(page.$("pz-result").shown, true);
}
// The button has the focus, the page stays where it is, and Enter goes on from anywhere but another button.
for (const phone of [false, true]) {
  const page = await open("safety", { [done + "answer"]: safety() }, { phone });
  page.window.scrollY = 40;
  const button = page.$("pz-next");
  const focus = button.focus;
  button.focus = function (options) {
    assert.equal(options?.preventScroll, true);
    focus.call(this, options);
  };
  await press(page, "pz-safety-safe");
  if (phone && !page.$("pz-result").shown) await press(page, "pz-confirm");
  await page.pass(100);
  assert.deepEqual([page.document.activeElement.id, page.window.scrollY], ["pz-next", 40]);
}
// A new card can be answered as soon as their last move sets out, 150 ms after the card is there. Without such a move it can be at once.
for (const [source, before, setup_move] of [
  ["lichess", "r2k3r/pp3ppp/8/3N4/8/8/PPP2PPP/R3K2R b KQ - 0 19", "d8e8"],
  ["your_games", "r1bqkbnr/pppp1ppp/2n5/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R b KQkq - 3 3", "g8f6"],
  ["scan", "r1bqkb1r/ppp1pppp/2n2n2/3p4/3P4/2N2N2/PPP1PPPP/R1BQKB1R b KQkq - 1 4", "e7e6"],
  ["safety", "rnbqkbnr/pppp1ppp/8/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 1 2", "b8c6"],
  ["lichess"], ["your_games"], ["safety"], ["endgame"],
]) {
  const solve_fen = before ? after(before, setup_move) : cards[source].fen;
  const page = await start({ [done + "next"]: { ...cards[source], fen: before ?? solve_fen, solve_fen, setup_move } });
  const looks = () => [page.board.fen, page.$("board").inert, page.board.lastMove?.join("")];
  await press(page, page.document.querySelector(`#today-train [data-source="${source}"]`) ?? "today-continue", before && 149);
  if (before) {
    assert.deepEqual(looks(), [before, true, undefined], source);
    await page.pass(1);
  }
  assert.deepEqual(looks(), [solve_fen, false, setup_move], source);
}
// The next card starts at the top of the page, after an answer and after Skip.
for (const [source, changes, finish, onward] of [
  ["safety", { [done + "answer"]: safety() }, page => press(page, "pz-safety-safe", playedOut), "pz-next"], ["lichess", {}, noop, "pz-skip"],
]) {
  const page = await open(source, changes);
  await finish(page);
  page.window.scrollY = 300;
  await press(page, onward, 1000);
  assert.deepEqual([place(page), page.window.scrollY], ["question", 0], source);
}
{
  const page = await open("safety", { [done + "answer"]: safety() });
  await page.key("Enter");
  assert.equal(page.asked("/api/puzzle/next?source=safety").length, 1);
  await press(page, "pz-safety-safe", playedOut);
  tab(page, "Before").focus();
  await page.key("Enter");
  assert.equal(page.$("pz-result").shown, true);
  page.document.activeElement.blur();
  assert.equal(page.document.body.fire("keydown", { key: "Enter" }).defaultPrevented, true, "the next card does not get the key");
  await page.pass(1000);
  assert.deepEqual([page.$("pz-result").shown, page.asked("/api/puzzle/next?source=safety").length], [false, 1]);
}
// After a press with the mouse on the line or on a row, Enter belongs to the big button again, and the page doesn't move. With the
// keyboard the focus stays on what was pressed. The way back from another line disappears, so the tab that is marked then gets it.
{
  const page = await open("scan", { [done + "answer"]: scan() });
  await press(page, "pz-scan-no", playedOut);
  const [next, back, on, close] = ["pz-next", "pz-review-prev", "pz-review-next", "pz-review-close"].map(page.$);
  const [condition, another] = ["[data-scan-chip]", '[data-scan-play="0"]'].map(row => page.document.querySelector(row));
  const { focus } = next;
  next.focus = function (options) {
    assert.equal(options?.preventScroll, true);
    focus.call(this, options);
  };
  for (const target of [tab(page, "Before"), condition, another, back, on, close]) {
    for (const detail of [1, 0]) {
      if (target.closest("#pz-review-nav")) await press(page, another, 700);
      target.focus();
      target.fire("click", { detail });
      const stays = target === close ? tab(page, "Knight lost") : target;
      assert.equal(page.document.activeElement === (detail ? next : stays), true, `${target.id || text(target)} ${detail}`);
      await page.pass(playedOut);
    }
  }
}
{
  const page = await open("safety", { [done + "answer"]: safety() });
  await press(page, "pz-safety-safe", playedOut);
  await press(page, page.document.querySelector("[data-answer-play]"));
  assert.equal(page.document.activeElement.id, "pz-next");
}
// What the server sends is text and never markup.
{
  const mean = "<img src=x>";
  const page = await open("scan", playing([goesOn, { correct: true, is_complete: true, result: tactic({
    ok: false, motif: mean, headline: mean, show: { ...forkShow, scenes: [{ label: mean, plies: 1 }, { label: "Knight takes", plies: 3 }], story: [mean] },
  }) }]));
  await press(page, "pz-scan-yes");
  await move(page, "d5", "c7");
  await move(page, "c7", "a8", playedOut);
  assert.equal(page.document.querySelectorAll("#workspace img").length + page.document.querySelectorAll("#task-header img").length, 0);
  assert.deepEqual([story(page), outcome(page).tabs[1], text(page.$("pz-answer"))], [[mean], mean, "Tactic · " + mean]);
  assert.equal(text(page.$("pz-quiz-result").firstElementChild), mean);
}
// Explain why and the chat stay with the card.
{
  const page = await open("your_games");
  await move(page, "f3", "g5");
  await press(page, "pz-explain", 100);
  assert.equal(text(page.$("pz-explain-out")), "The knight forks.");
  assert.equal(page.$("pz-chat").shown && page.$("pz-replay").shown, true);
}

// --- their answer to a wrong move in Tactics ---
const wrong = after(fork, "d5b4"), punished = after(fork, "d5b4", "a7a5");
const refuted = done + "refutation", asking = `${refuted}?id=tac-1&uci=d5b4`;
const attacks = { uci: "a7a5", text: "Black's pawn goes to a5 and attacks your knight. The win is gone." };
const clued = { [done + "move"]: (url, body) => body.uci === "d5b4" ? { correct: false, clue: "a quiet move" } : answers[done + "move"](url, body) };
const clue = "Not quite. Clue: a quiet move.";
const looks = page => [page.board.fen, page.board.arrows, page.$("pz-status").textContent, page.board.movable.color ?? null];
const again = [fork, [], clue, "white"];
const tapped = async page => {
  page.document.fire("pointerdown");
  page.document.fire("pointerup");
  await page.pass(0);
};
const goesOnByTap = " Tap to go on.";
// "Not quite" comes at once. Then their move is played with a red arrow and one sentence, goes back, and the clue stands as before.
for (const touch of [false, true]) {
  const page = await open("lichess", { ...clued, [refuted]: attacks }, { phone: touch });
  await move(page, "d5", "b4", 0);
  if (touch) {
    assert.deepEqual(page.asked(asking), []);
    await press(page, "pz-confirm");
  }
  assert.deepEqual(looks(page), [wrong, [], "Not quite.", null]);
  await page.pass(430);
  assert.deepEqual(looks(page), [wrong, [], "Not quite.", null]);
  await page.pass(20);
  assert.deepEqual(looks(page), [punished, [arrow("a7a5", "red")], "Not quite. " + attacks.text + goesOnByTap, null]);
  await page.pass(3000);
  assert.equal(page.board.fen, punished);
  await page.pass(playedOut);
  assert.deepEqual(looks(page), again);
  assert.equal(text(page.$("pz-step")), "Try 2");
  assert.equal(page.asked(asking).length, 1);
}
// A longer sentence stands longer.
for (const [words, long] of [["Checkmate.", 2000], ["m".repeat(87), 5850]]) {
  const page = await open("lichess", { ...clued, [refuted]: { ...attacks, text: words } });
  await move(page, "d5", "b4", 440 + long - 10);
  assert.equal(page.board.fen, punished);
  await page.pass(20);
  assert.deepEqual(looks(page), again);
}
// A tap ends it, and the next wrong move gets its own answer. A tap before the answer is there leaves it out.
{
  const page = await open("lichess", { ...clued, [refuted]: attacks });
  for (const [ms, seen] of [[500, punished], [0, wrong], [200, wrong]]) {
    await move(page, "d5", "b4", ms);
    assert.equal(page.board.fen, seen);
    await tapped(page);
    const drawn = page.board.drawn.length;
    await page.pass(ms < 440 ? 440 - ms : 0);
    assert.deepEqual(looks(page), again);
    await page.pass(playedOut);
    assert.deepEqual(looks(page), again);
    assert.ok(!page.board.drawn.slice(drawn).some(([, fen]) => fen === punished));
  }
  assert.equal(page.asked(asking).length, 3);
}
// The words about the tap stand there only where the question and its buttons need no more height with them. The pause is as long as before.
for (const [room, words] of [[200, goesOnByTap], [80, ""]]) {
  const page = await open("lichess", { ...clued, [refuted]: attacks });
  const height = () => 214 + Math.max(0, page.$("pz-status").textContent.length - room);
  Object.defineProperty(page.$("pz-ask"), "offsetHeight", { get: height });
  await move(page, "d5", "b4", 440 + 1500 + 50 * attacks.text.length - 10);
  assert.deepEqual([page.board.fen, page.$("pz-status").textContent, height()], [punished, "Not quite. " + attacks.text + words, 214]);
  await page.pass(20);
  assert.deepEqual(looks(page), again);
}
// The end of the press that made the move is not a tap.
{
  const page = await open("lichess", { ...clued, [refuted]: attacks });
  await move(page, "d5", "b4", 80);
  page.document.fire("pointerup");
  await page.pass(400);
  assert.equal(page.board.fen, punished);
}
// Without an answer, or with one that needs longer than a second, the move goes back as if nothing had been asked.
for (const nothing of [{}, { detail: "Not Found" }, new Error("made up")]) {
  const page = await open("lichess", { ...clued, [refuted]: nothing });
  await move(page, "d5", "b4", 430);
  assert.equal(page.board.fen, wrong);
  await page.pass(20);
  assert.deepEqual(looks(page), again);
}
for (const [waited, seen] of [[900, punished], [1100, fork]]) {
  const page = await open("lichess", { ...clued, [refuted]: attacks });
  const arrive = page.hold(asking);
  await move(page, "d5", "b4", waited);
  await arrive();
  await page.pass(10);
  assert.equal(page.board.fen, seen);
  await page.pass(playedOut);
  assert.deepEqual(looks(page), again);
}
// A sentence without a move of theirs stands alone, and only the wrong move goes back.
{
  const page = await open("lichess", { [refuted]: { text: "Stalemate: Black has no move left, so the game is a draw." } });
  await move(page, "d5", "c7");
  await move(page, "c7", "b5", 500);
  assert.deepEqual(looks(page), [after(fork, "d5c7", "e8d8", "c7b5"), [], "Not quite. Stalemate: Black has no move left, so the game is a draw." + goesOnByTap, null]);
  await page.pass(playedOut);
  assert.deepEqual(looks(page), [after(fork, "d5c7", "e8d8"), [], "Not quite — try again.", "white"]);
}
// The mark of the hint is back with the position.
{
  const page = await open("lichess", { ...clued, [refuted]: attacks, [done + "hint"]: { from_square: "d5" } });
  await press(page, "pz-hint");
  const marked = page.board.arrows;
  assert.equal(marked.length, 1);
  await move(page, "d5", "b4", 500);
  assert.deepEqual(page.board.arrows, [arrow("a7a5", "red")]);
  await tapped(page);
  assert.deepEqual(looks(page), [fork, marked, clue, "white"]);
}
// Who goes on in that second never sees it, on this card, on the next one or on Today.
const elsewhere = {
  ...cards.lichess, id: "tac-2", fen: "r1bqkb1r/ppp1pppp/2n2n2/3p4/3P4/2N2N2/PPP1PPPP/R1BQKB1R b KQkq - 1 4", setup_move: "e7e6", solve_fen: quiet,
};
for (const ms of [200, 500, 2000]) {
  let served = 0;
  const page = await open("lichess", { ...clued, [refuted]: attacks, [done + "next"]: () => served++ ? elsewhere : cards.lichess });
  const arrive = ms === 500 && page.hold(asking);
  await move(page, "d5", "b4", ms);
  const drawn = page.board.drawn.length;
  await press(page, "pz-skip");
  if (arrive) await arrive();
  await page.pass(playedOut);
  assert.deepEqual(looks(page), [quiet, [], "", "white"]);
  assert.ok(!page.board.drawn.slice(drawn).some(([, fen]) => fen === punished));
  await move(page, "f3", "e5", 0);
  assert.equal(page.board.fen, after(quiet, "f3e5"));
}
for (const ms of [200, 500, 2000]) {
  const page = await open("lichess", { ...clued, [refuted]: attacks });
  const arrive = ms === 500 && page.hold(asking);
  await move(page, "d5", "b4", ms);
  const drawn = page.board.drawn.length;
  page.history.back();
  await page.pass(0);
  if (arrive) await arrive();
  await page.pass(playedOut);
  assert.equal(page.$("today-continue").shown, true);
  assert.ok(!page.board.drawn.slice(drawn).some(([, fen]) => fen === punished));
}
// A card from the user's own games shows what the server says there, and nothing else is asked.
{
  const page = await open("lichess", { [done + "next"]: cards.your_games, [done + "move"]: { correct: false, source: "your_games", refutation_uci: ["f6e4"] } });
  await move(page, "d2", "d3", playedOut);
  assert.deepEqual(looks(page), [opened, [arrow("f6e4", "red")], "Still drops too much — try another move.", "white"]);
  assert.deepEqual(page.asked(`${refuted}?id=own-1&uci=d2d3`), []);
}

// --- the text of a wrong move comes together with the red mark ---
const marked = ({ $ }) => [$("board-overlay").querySelectorAll(".sq-blink.bad").length, $("board").classList.contains("shake")];
const miss = { correct: false, can_retry: true, source: "your_games", repeat: null, refutation_uci: ["f6e4"] };
const question = { ...miss, phase: "prove", prompt: "You are the opponent now: punish it.", fen: after(opened, "d2d3"), legal_moves: ["f6e4", "h7h6"] };
const slower = ends(unfinished, { verdict: "slower", headline: "Good, but the tactic was Nc7+." });
const refusals = [
  ["your_games", "d2d3", miss, "Still drops too much — try another move.", [opened, [arrow("f6e4", "red")], "white"]],
  ["your_games", "d2d3", { ...miss, repeat: "You tried this on Jan 2 too." }, "You tried this on Jan 2 too. Try another move.",
    [opened, [arrow("f6e4", "red")], "white"]],
  ["your_games", "d2d3", question, "Still drops too much.", [question.fen, [], "black"]],
  ["your_games", "d2d3", { ...question, repeat: "You tried this on Jan 2 too." }, "You tried this on Jan 2 too.", [question.fen, [], "black"]],
  ["scan", "d5b4", { ...tryAgain, refutation_uci: ["a7a5"], refutation: { san: "Nb4", why: "the pawn attacks it", words: [] } },
    "Not the tactic. Nb4: the pawn attacks it. One more try.", [fork, [arrow("a7a5", "red")], "white"]],
  ["scan", "d5b4", slower, slower.headline, [fork, [], null]],
  ["lichess", "d5b4", { correct: false, clue: "a quiet move" }, "Not quite.", [fork, [], "white"]],
];
// A page on which one move of an exercise was just answered like this, on the phone after Confirm.
async function played([source, uci, answer], { phone, ...options } = {}) {
  const page = await open(source, {
    [done + "next"]: url => /source=scan/.test(url) ? { ...cards.scan, fen: fork, solve_fen: fork } : answers[done + "next"](url),
    [done + "answer"]: { phase: "line" }, [done + "move"]: answer,
  }, { phone, ...options });
  const confirm = () => phone && press(page, "pz-confirm");
  if (source === "scan") {
    await press(page, "pz-scan-yes");
    await confirm();
  }
  await move(page, uci.slice(0, 2), uci.slice(2), 0);
  await confirm();
  return page;
}
// Only the piece waits before it goes back, and until then nothing can be moved. Without motion there is no mark, but every word.
for (const options of [{}, { phone: true }, { still: true }]) {
  for (const refusal of refusals) {
    const [source, uci, , words, [fen, arrows, movable]] = refusal;
    const page = await played(refusal, options);
    const stands = [after(source === "your_games" ? opened : fork, uci), source === "your_games" ? [arrow("d2d4", "played")] : [], words, null];
    assert.deepEqual([looks(page), marked(page)], [stands, options.still ? [0, false] : [1, true]]);
    await page.pass(430);
    assert.deepEqual(looks(page), stands);
    assert.equal(text(page.$("pz-prompt-line")).startsWith("You are the opponent"), false);
    await page.pass(20);
    assert.deepEqual(looks(page), [fen, arrows, source === "lichess" ? clue : words, movable]);
  }
  // A move where there was no tactic says nothing below the board: the verdict comes when it has gone back.
  const page = await played(["scan", "d5b4", ends(noLine.result, { false_alarm: true, headline: undefined })], options);
  assert.deepEqual([looks(page), marked(page)], [[wrong, [], "", null], options.still ? [0, false] : [1, true]]);
  await page.pass(450);
  assert.deepEqual([looks(page)[2], text(page.$("pz-verdict"))], ["", "Wrong You chose Tactic"]);
}
// The line of the card follows its text as before.
{
  const page = await played(["scan", "d5b4", slower]);
  const drawn = page.board.drawn.length;
  await page.pass(1130);
  assert.deepEqual(page.board.drawn.slice(drawn).map(([, fen]) => fen), [fork]);
  await page.pass(20);
  assert.deepEqual([page.board.fen, page.$("pz-status").textContent, page.$("pz-result").shown], [after(fork, "d5c7"), slower.headline, false]);
  await page.pass(playedOut);
  assert.deepEqual([page.board.fen, text(page.$("pz-verdict"))], [after(fork, ...forked.ucis), "Wrong You played Nb4"]);
}
// Who leaves the card in that moment sees nothing of it in the next exercise.
for (const refusal of refusals) {
  const page = await played(refusal);
  await page.pass(200);
  page.history.back();
  await page.pass(0);
  await press(page, page.document.querySelector('#today-train [data-source="safety"]'), 100);
  assert.deepEqual([page.board.fen, page.$("pz-status").textContent], [hanging, ""]);
  await page.pass(playedOut);
  assert.deepEqual([looks(page), text(page.$("pz-prompt-line"))], [[hanging, [arrow("f3e5", "blue")], "", null], "Is Nxe5 safe?"]);
}

// --- their reply to a right move ---
// On a touch screen the move has stood on the board until Confirm, so the reply comes at once. After a move with the mouse it waits a moment.
const answered = { correct: true, is_complete: true };
for (const [source, uci, reply, answer, result] of [
  ["lichess", "d5c7", "e8d8", goesOn, false], ["lichess", "d5c7", "e8d8", { ...answered, opponent_reply_uci: "e8d8" }, true],
  ["scan", "d5c7", "e8d8", goesOn, false],
  ["endgame", "h2h3", "g8f7", { correct: true, is_complete: false, opponent_reply_uci: "g8f7", move_index: 2 }, false],
  ["endgame", "h2h3", "g8f7", { ...answered, opponent_reply_uci: "g8f7", result: held }, true],
]) {
  const base = source === "endgame" ? rooks : fork, replied = [after(base, uci, reply), result];
  const now = page => [page.board.fen, page.$("pz-result").shown];
  const quick = await played([source, uci, answer], { phone: true });
  assert.deepEqual(now(quick), replied, source);
  const page = await played([source, uci, answer]);
  assert.deepEqual(now(page), [after(base, uci), false], source);
  await page.pass(110);
  assert.deepEqual(now(page), source === "endgame" ? [replied[0], false] : replied, source);
  await page.pass(100);
  assert.deepEqual(now(page), replied, source);
}

// --- the review of one Storm puzzle ---
{
  const log = [{ id: "storm-1", fen: fork, solved: false, your_move: "d5b4", ply_index: 1, side_to_move: "white", themes: ["fork"], rating: 800 }];
  const view = { active: true, remaining: 0, score: 0, combo: 0, results: [], puzzle: { fen: fork, side_to_move: "white" } };
  const page = await open("your_games", {
    [done + "storm/start"]: view, [done + "storm/next"]: { ended: true, score: 0, misses: 1, best_combo: 0, log },
  });
  await move(page, "f3", "g5");
  await press(page, "task-back", 1000);
  await press(page, "pz-mode-storm", 500);
  page.asked("/api/puzzle/preview?source=scan"); // by Today
  await press(page, "pz-storm-start", 300);
  assert.deepEqual([text(page.$("pz-verdict")), kind(page)], ["Missed You played White", "bad"]);
  assert.deepEqual([page.board.arrows, page.$("pz-replay").shown], [[arrow("d5b4", "played")], false]);
  await page.pass(playedOut);
  assert.deepEqual([page.$("pz-scenes").shown, text(page.$("pz-review-label")), page.board.fen], [false, "Move 3 of 3", after(fork, ...forked.ucis)]);
  assert.match(text(page.$("pz-quiz-result")), /Moves: Nc7\+ Kd8 Nxa8$/);
  await press(page, "pz-review-prev");
  assert.equal(page.board.fen, after(fork, "d5c7", "e8d8"));
  // The arrow keys move the line. Enter goes on only in the exercises, and no other exercise is offered.
  page.document.activeElement.blur();
  await page.key("ArrowRight");
  await page.key("Enter");
  await page.pass(playedOut);
  assert.deepEqual([page.$("pz-result").shown, text(page.$("pz-review-label")), more(page)], [true, "Move 3 of 3", false]);
  assert.deepEqual(["lichess", "scan"].flatMap(source => page.asked("/api/puzzle/preview?source=" + source)), []);
}
