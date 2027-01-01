// The card brings the answers to the moves of its line, so the page shows at once whether a move is right. The request goes out at the
// same time and keeps the record. The whole page runs on the real index.html with made-up cards. The server here stands where the card
// stands and judges every move there, as the real one does.
import assert from "node:assert/strict";
import { Chess, Failure, html, load, settle, validateFen, wholePage } from "./dom.mjs";

const app = wholePage("({ navigate })");
const noop = () => {};
const text = el => el.textContent.replace(/\s+/g, " ").trim();
const plain = value => JSON.parse(JSON.stringify(value));
const played = (fen, ucis) => {
  const board = new Chess(fen), sans = [];
  for (const uci of ucis) sans.push(board.move({ from: uci.slice(0, 2), to: uci.slice(2, 4), promotion: uci.slice(4) || undefined }).san);
  return { fen: board.fen(), sans };
};
const after = (fen, ...ucis) => played(fen, ucis).fen;

// --- made-up cards ---
const fork = "r3k2r/pp3ppp/8/3N4/8/8/PPP2PPP/R3K2R w KQ - 0 20";
const forked = ["d5c7", "e8d8", "c7a8", "b7b6", "a8b6"];
const opened = "r1bqkb1r/pppp1ppp/2n2n2/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4";
const trapped = "8/8/8/8/8/3q4/2R5/k1K5 w - - 0 1";
const day = { done: 3, goal: 10, total: 10, clean: 2, text: "Today 3/10" };
const cards = {
  lichess: { id: "tac-1", source: "lichess", side_to_move: "white", fen: fork, solve_fen: fork, rating: 900, your_rating: 1200, themes: ["fork"] },
  books: { id: "books-1", source: "books", side_to_move: "white", fen: fork, solve_fen: fork, themes: [], your_rating: 1200,
    chapter: { id: 0, title: "Forks", done: 5, total: 12 } },
  your_games: { id: "own-1", source: "your_games", side_to_move: "white", fen: opened, solve_fen: opened, played_uci: "d2d4", played_san: "d4",
    win_drop: 36.2, game_id: "game-1", reviewed_side: "white", ply: 9, badge: { white: "Ann", black: "Ben", date: "2026.01.04", speed: "rapid" } },
  scan: { id: "scan-1", source: "scan", side_to_move: "white", fen: fork, solve_fen: fork, day },
};
const RIGHT = { correct: true, is_complete: true }, WRONG = { correct: false, is_complete: false };
const BETTER = "That wins too, but there is better.";
const ELSEWHERE = "Your card went on elsewhere. Go on from here.";
const OFFLINE = "No connection. Trying again…", UNSAVED = "Couldn't save your answer. Trying again…";
const api = "/api/puzzle/", moved = api + "move", refuted = api + "refutation";

// The server of one card. `field: false` is a server from before the field. `game.lost` says what happens to the next moves and calls on
// their way: the request or the answer gets lost, or the server breaks down after it has judged. As the real one, it judges what has the
// same number once and gives the same answer again. It also judges a move only where it was played: `game.at` can be further than the page,
// if the card went on in another tab.
function server(source, { line = forked, also = {}, wins = {}, last, field = true, fen = cards[source].fen } = {}) {
  const asks = ["your_games", "scan"].includes(source);
  const card = { ...cards[source], fen, solve_fen: fen }, all = last ? [...line, last] : line;
  const own = Array.from({ length: Math.ceil(line.length / 2) }, (_, i) => 2 * i);
  const right = at => ({
    ...Object.fromEntries((wins[at] ?? []).map(uci => [uci, { ...WRONG, still_wins: BETTER }])),
    ...Object.fromEntries((also[at] ?? []).map(uci => [uci, RIGHT])),
    [line[at]]: at + 1 < line.length ? { correct: true, is_complete: false, opponent_reply_uci: line[at + 1] } :
      { ...RIGHT, ...(last && { opponent_reply_uci: last }) },
  });
  const ahead = at => field ? { ahead: own.filter(ply => ply >= at).map(ply => ({ moves: right(ply), others: asks ? null : WRONG })) } : {};
  const game = { card, at: 0, missed: false, hinted: false, log: [], dropped: [], says: {}, lost: [], judged: [], numbers: [] };
  const once = (body, answer) => {
    const lost = game.lost.shift(), what = body.uci ?? body.call, known = game.judged.find(({ sent }) => sent === body.sent);
    game.numbers.push(body.sent);
    if (lost === "request") return new Error("offline");
    if (known && known.what !== what) return new Failure({ error: `Your move ${known.what} was already sent.` }, 409);
    const says = known?.says ?? answer();
    if (!known && !(says instanceof Error) && !(says instanceof Failure)) game.judged.push({ sent: body.sent, what, says });
    return lost === "answer" ? new Error("offline") : lost === "status 500" ? new Failure({ detail: "broken" }, 500) : says;
  };
  const places = own.map(ply => played(fen, line.slice(0, ply)).fen);
  const elsewhere = ({ uci, fen }) => {
    const at = own[places.indexOf(fen)];
    if (!fen || at === game.at) return null;
    const answer = at < game.at && right(at)[uci];
    return answer?.correct && !answer.is_complete ? answer : new Failure({ error: ELSEWHERE, elsewhere: true }, 409);
  };
  const rated = (before, now) => source === "lichess" ? { rated: true, rating_before: before, rating_after: now, delta: now - before, streak: 1 } : null;
  const judge = uci => {
    const answer = right(game.at)[uci];
    if (!answer) {
      const first = !game.missed;
      game.missed = true;
      const wrong = { ...WRONG, can_retry: true, rating: first ? rated(1200, 1190) : null };
      if (source === "scan") return { ...WRONG, can_retry: true, headline: "Not the tactic.", refutation_uci: ["a7a5"], refutation: null };
      return source === "your_games" ? { ...wrong, source, refutation_uci: ["f6e4"], repeat: null } : { ...wrong, clue: "a check" };
    }
    if (!answer.is_complete) {
      if (answer.correct) game.at += 2;
      return answer.correct ? answer : { ...answer, can_retry: true, rating: null };
    }
    game.finished = true;
    return {
      ...answer, rating: game.missed || game.hinted ? null : rated(1200, 1208),
      ...(source === "books" && { chapter: { ...card.chapter, done: 6 }, books: { done: 13, total: 40 } }),
      ...(source === "your_games" && { source, turned: "The game just turned.", story: ["Your knight attacks f7."], lesson: "Look at f7 first" }),
      ...(source === "scan" && { result: {
        phase: "done", ok: !game.missed, outcome: "hit", expected: "tactic", headline: "Tactic found.", motif: "fork", credit: null, free: null, chips: [],
        odds: "", your_move: null, note: null, proof_note: null, best: null, tries: [], tries_shown: 0, tries_more: null, tries_note: null, times: null,
        line: { base: fork, ucis: line, sans: played(fork, line).sans, words: [] }, show: null, day: { ...day, done: 4 },
      } }),
    };
  };
  game.answers = {
    [api + "config"]: { enabled: true, has_engine: true, has_llm: true, your_rating: 1200, streak: 0, daily_streak: 3, best_daily_streak: 5,
      books: { done: 12, total: 40 } },
    [api + "day"]: { day: "2026-01-05", daily_streak: 3, best_daily_streak: 5, goals: { lines: 10, endgame: 3 }, scan: day, safety: day,
      tactics: day, your_games: day },
    [api + "state"]: { rating: 1200, daily_streak: 3, best_daily_streak: 5 },
    [api + "preview"]: {},
    [api + "current"]: () => {
      if (!game.open || game.finished || source === "scan") return { active: false };
      const { fen, sans } = played(card.fen, line.slice(0, game.at));
      return { ...card, active: true, finished: false, fen, setup_move: line[game.at - 1] ?? null, setup_san: sans.at(-1) ?? null,
        failed: game.missed, hinted: game.hinted, ...ahead(game.at) };
    },
    [api + "next"]: () => {
      Object.assign(game, { open: true, at: 0, missed: false, hinted: false, finished: false });
      return { ...card, ...(source !== "scan" && ahead(0)) };
    },
    [api + "answer"]: (_, body) => once(body, () => ({ phase: "line", ...ahead(0) })),
    [moved]: (_, body) => once(body, () => game.says[body.uci] ?? elsewhere(body) ?? judge(body.uci)),
    [api + "moves"]: (_, { moves }) => {
      for (const body of moves) {
        if (body.uci) once(body, () => judge(body.uci));
        else game.hinted = true;
      }
    },
    [api + "hint"]: () => {
      game.hinted = true;
      return { from_square: line[game.at].slice(0, 2), rated: false };
    },
    [api + "giveup"]: () => ({ solution_uci: line.slice(game.at), solution_san: played(card.fen, line).sans.slice(game.at) }),
    [api + "solution"]: { solve_fen: card.fen, solution_uci: all, solution_san: played(card.fen, all).sans },
    [refuted]: () => ({
      0: { uci: "e8d7", text: "Black brings the king out." }, 2: { uci: "d8e8", text: "Black takes your knight." },
      4: { uci: "d8c7", text: "Black takes your knight." },
    })[game.at],
    [api + "books"]: { books: [] },
    "/api/history": { games: [] },
    "/api/session": { empty: true },
  };
  return game;
}

async function open(game, { saved = {}, session = { chessAppSession: "1" }, first, Date = globalThis.Date, ...options } = {}) {
  const board = { drawn: [], arrows: [] }, limits = [];
  const page = load(html, app, (url, body, request) => {
    if (url === api + "dropped") game.dropped.push(body.uci);
    else if (body && url.startsWith(api)) game.log.push([url.slice(api.length), body.uci ?? body.call ?? "", !!request.keepalive]);
    else if (/next|current/.test(url)) game.log.push([/next|current/.exec(url)[0]]);
    const answer = game.answers[url.split("?")[0]] ?? {};
    return typeof answer === "function" ? answer(url, body) : answer;
  }, ({ now }) => ({
    Chess, validateFen, Date,
    AbortSignal: {
      timeout(ms) {
        const limit = new AbortController();
        limits.push([ms, () => limit.abort()]);
        return limit.signal;
      },
    },
    Chessground: (_, { events }) => {
      if (events) board.play = events.move;
      return {
        state: { dom: { bounds: { clear: noop }, redraw: noop }, drawable: { brushes: {} } },
        set(config) {
          if (config.fen && config.fen !== board.fen) board.drawn.push([now(), config.fen]);
          Object.assign(board, config);
        },
        setAutoShapes(shapes) { board.arrows = [...shapes].map(({ orig, dest = "" }) => orig + dest); },
        setShapes: noop, cancelMove: noop, stop: noop, redrawAll: noop,
      };
    },
  }), { saved, session, ...options });
  await page.pass(1000);
  Object.assign(page, { board, game, session, saved, limits, phone: options.phone });
  if (options.entry) return page;
  const { source } = game.card;
  await first?.(page);
  await page.press(page.document.querySelector(`#today-view [data-source="${source}"]`) ?? (source === "books" ? "pz-mode-books" : "today-continue"));
  await page.pass(1000);
  if (source === "scan") {
    await page.press("pz-scan-yes");
    await confirm(page);
    await page.pass(100);
  }
  game.log.length = 0;
  return page;
}
const confirm = async page => {
  if (page.phone) await page.press("pz-confirm");
  await settle();
};
// A move as the user makes it: with the mouse its drop, on the phone the tap on Confirm. No time has gone by after it.
const play = async (page, uci) => {
  page.board.play(uci.slice(0, 2), uci.slice(2, 4));
  await settle();
  await confirm(page);
};
const press = async (page, target, ms = 0) => {
  await page.press(target);
  await page.pass(ms);
};
const status = ({ $ }) => text($("pz-status"));
const looks = page => [page.board.fen, status(page), page.board.movable.color ?? null];
const marks = ({ $ }) => $("board-overlay").querySelectorAll(".sq-blink").map(el => el.className.split(" ").at(-1));
// What the result card says, without the count of the day behind "First try".
const verdict = ({ $ }) => $("pz-result").shown ? text($("pz-verdict")).replace(/ \d+\/\d+$/, "") : null;
const last = ({ $ }) => $("pz-last-line").shown ? text($("pz-last")) : "";
const said = ({ $ }) => text($("route-message"));
const sent = ({ game }) => game.log.splice(0).filter(([url]) => url !== "current").map(entry => entry.slice(0, 2).join(" ").trim());
const rest = page => page.phone ? 0 : 100; // the moment in which their reply waits after the drop of a piece
// Keeps back the answers to the next moves, one after the other. Each call lets one through.
function late(page) {
  const waiting = [];
  const keep = () => waiting.push(page.hold(moved));
  keep();
  return async () => {
    const arrive = waiting.shift();
    keep();
    await arrive();
  };
}
// What the page waits before it sends a move again that got no answer. After the last one it gives up.
const waits = [200, 1000, 2000, 4000, 8000];
async function giveUp(page, arrive = settle) {
  for (const ms of [...waits, 0]) {
    await arrive();
    await page.pass(ms);
  }
}
const everywhere = [{}, { phone: true }];

// --- a right move shows at once ---

// Their reply stands on the board as soon as the move is made, and the next own move can be played. The answers that come a second later
// change nothing but the rating and the card at the end.
for (const options of everywhere) {
  const page = await open(server("lichess"), options);
  const wait = rest(page), arrive = late(page);
  page.asked(api + "day");
  await play(page, "d5c7");
  await page.pass(wait);
  assert.deepEqual([looks(page), last(page), marks(page)], [[after(fork, "d5c7", "e8d8"), "", "white"], "20…Kd8", []]);
  await play(page, "c7a8");
  await page.pass(wait);
  assert.deepEqual([looks(page), last(page)], [[after(fork, ...forked.slice(0, 4)), "", "white"], "21…b6"]);
  await play(page, "a8b6");
  assert.deepEqual([looks(page), marks(page), verdict(page)], [[after(fork, ...forked), "Right", null], ["ok"], null]);
  assert.deepEqual(plain(page.game.log), [["move", "d5c7", true]], "the next ones wait until this one is recorded");
  await page.pass(1000);
  await arrive();
  await arrive();
  assert.deepEqual([looks(page), verdict(page)], [[after(fork, ...forked), "Right", null], null], "the board stays as it is and locked");
  assert.equal(page.asked(api + "day").length, 0, "Today is not asked for its counts during a card");
  await arrive();
  await page.pass(50);
  assert.deepEqual([verdict(page), status(page), marks(page)], ["Right First try", "", []], "and is not marked a second time");
  assert.equal(text(page.$("pz-rating-change")), "1200 → 1208 (+8)");
  assert.deepEqual(sent(page), ["move d5c7", "move c7a8", "move a8b6"]);
}

// Nothing is sent or shown before Confirm, whether the move is right or not.
for (const uci of ["d5c7", "d5b4"]) {
  const page = await open(server("lichess"), { phone: true });
  page.board.play(uci.slice(0, 2), uci.slice(2, 4));
  await page.pass(1000);
  assert.deepEqual([looks(page), marks(page), page.$("pz-undo").shown, sent(page)], [[after(fork, uci), "", null], [], true, []]);
  await press(page, "pz-undo");
  assert.deepEqual(looks(page), [fork, "", "white"]);
}

// Without motion, or with the animations switched off, there is no mark on the board. The word is there at once.
for (const [options, animated] of [[{ still: true }, true], [{ phone: true, still: true }, true], [{ phone: true }, false]]) {
  const game = server("lichess", { line: forked.slice(0, 3) });
  game.answers["/api/settings"] = game.answers["/api/app-config"] = { puzzle_animations: animated };
  const page = await open(game, options);
  await play(page, "d5c7");
  await page.pass(rest(page));
  late(page);
  await play(page, "c7a8");
  if (options.still) assert.deepEqual(marks(page), []);
  assert.deepEqual([status(page), verdict(page)], ["Right", null]);
}

// A wrong move is marked at once. What only the server knows comes with the answer: the clue, the rating and their reply to the move.
for (const options of everywhere) {
  const page = await open(server("lichess"), options);
  const arrive = late(page);
  await play(page, "d5b4");
  const wrong = after(fork, "d5b4");
  assert.deepEqual([looks(page), marks(page), page.$("board").classList.contains("shake")], [[wrong, "Not quite.", null], ["bad"], true]);
  await page.pass(1000);
  assert.deepEqual([looks(page), page.asked(`${refuted}?id=tac-1&uci=d5b4`).length], [[wrong, "Not quite.", null], 0]);
  await arrive();
  assert.equal(page.asked(`${refuted}?id=tac-1&uci=d5b4`).length, 1, "the server knows the move now");
  await page.pass(20);
  assert.deepEqual([looks(page), marks(page)], [[after(fork, "d5b4", "e8d7"), "Not quite. Black brings the king out. Tap to go on.", null], []]);
  await page.pass(6000);
  assert.deepEqual([looks(page), text(page.$("pz-step"))], [[fork, "Not quite. Clue: a check.", "white"], "Try 2"]);
  assert.equal(text(page.$("pz-rating").querySelector("b")), "1190");
  for (const uci of ["d5c7", "c7a8", "a8b6"]) {
    await play(page, uci);
    await page.pass(200);
    await arrive();
  }
  assert.deepEqual([verdict(page), marks(page)], ["Right after a miss", ["part"]]);
}

// A quick answer shows the same in the end as the server of before did, with the same requests.
for (const source of ["lichess", "books"]) {
  for (const moves of [["d5c7", "c7a8", "a8b6"], ["d5b4", "d5c7", "c7a8", "a8b6"], ["d5c7", "c7e8", "c7a8", "a8c7", "a8b6"]]) {
    const ends = [];
    for (const field of [true, false]) {
      const page = await open(server(source, { field }), { phone: true });
      const steps = [];
      for (const uci of moves) {
        await play(page, uci);
        await page.pass(7000);
        steps.push([looks(page), last(page), verdict(page), text(page.$("pz-step")), text(page.$("pz-rating")), text(page.$("pz-quiz-day"))]);
      }
      ends.push([steps, sent(page), text(page.$("pz-rating-change")), text(page.$("pz-answer")), page.board.drawn.map(([, fen]) => fen)]);
    }
    assert.deepEqual(...ends, source + " " + moves);
  }
}

// --- Books ---

// Another move that the book takes ends the problem. One that only wins is no miss: it says so at once and goes back.
for (const options of everywhere) {
  const page = await open(server("books", { also: { 0: ["d5e7"] }, wins: { 0: ["d5f6"] } }), options);
  let arrive = late(page);
  await play(page, "d5f6");
  assert.deepEqual([looks(page), marks(page)], [[after(fork, "d5f6"), BETTER, null], ["part"]]);
  await page.pass(450);
  assert.deepEqual([looks(page), text(page.$("pz-step"))], [[fork, BETTER, "white"], ""], "the next move waits for nothing");
  await play(page, "d5e7");
  assert.deepEqual([looks(page), marks(page).at(-1), verdict(page)], [[after(fork, "d5e7"), "Right", null], "ok", null]);
  await arrive();
  await arrive();
  await page.pass(50);
  assert.deepEqual([verdict(page), text(page.$("pz-quiz-day")), sent(page)], ["Right First try", "6 of 12", ["move d5f6", "move d5e7"]]);
}
// Their last move, which ends the game, is there before the answer too.
for (const options of everywhere) {
  const page = await open(server("books", { line: ["c2a2"], last: "a1a2", fen: trapped }), options);
  const arrive = late(page);
  await play(page, "c2a2");
  assert.deepEqual([marks(page), status(page)], [["ok"], "Right"]);
  await page.pass(rest(page));
  assert.deepEqual([looks(page), verdict(page)], [[after(trapped, "c2a2", "a1a2"), "Right", null], null]);
  await arrive();
  await page.pass(6000);
  assert.deepEqual([page.board.fen, verdict(page)], [after(trapped, "c2a2", "a1a2"), "Right First try"]);
}

// --- the drop of a piece ---

// On the phone a piece stands on the board before Confirm. Where the engine judges the moves, the server hears of this one then and can
// look at it first. Nobody waits for that request, nothing shows it however it ends, and a move that goes back leaves no trace.
for (const [source, uci] of [["your_games", "d2d3"], ["scan", "d5b4"]]) {
  for (const ends of [{}, new Error("offline"), new Failure({ detail: "Not Found" }, 404), "never"]) {
    const game = server(source, source === "scan" ? {} : { line: ["f3g5"] });
    game.answers[api + "dropped"] = ends;
    const page = await open(game, { phone: true });
    if (ends === "never") for (let i = 0; i < 2; i++) page.hold(api + "dropped");
    const before = looks(page);
    page.board.play(uci.slice(0, 2), uci.slice(2, 4));
    await page.pass(1000);
    assert.deepEqual([game.dropped, sent(page), status(page), marks(page), said(page)], [[uci], [], before[1], [], ""]);
    await press(page, "pz-undo");
    assert.deepEqual([looks(page), sent(page)], [before, []]);
    await play(page, uci);
    await page.pass(50);
    assert.deepEqual([game.dropped, sent(page), marks(page)], [[uci, uci], ["move " + uci], ["bad"]]);
  }
}
// In Tactics and Books no move needs the engine, so nobody hears of it. A Tactics card can come without the name of its drill.
for (const [source, fields] of [["lichess"], ["lichess", { source: undefined }], ["books"]]) {
  const game = server(source), next = game.answers[api + "next"];
  game.answers[api + "next"] = () => ({ ...next(), ...fields });
  const page = await open(game, { phone: true });
  await play(page, "d5c7");
  await page.pass(1000);
  assert.deepEqual([game.dropped, sent(page), marks(page)], [[], ["move d5c7"], []]);
}

// --- where only the stored move is known ---

// In From your games the better move shows at once. Any other move has to be asked, and nothing says so before the answer.
for (const options of everywhere) {
  let page = await open(server("your_games", { line: ["f3g5"] }), options);
  let arrive = late(page);
  await play(page, "f3g5");
  assert.deepEqual([looks(page), marks(page), verdict(page)], [[after(opened, "f3g5"), "Right", null], ["ok"], null]);
  await arrive();
  await page.pass(50);
  assert.deepEqual([verdict(page), text(page.$("pz-theme")), text(page.$("pz-lesson-title"))], ["Right First try", "The game just turned.", "Look at f7 first"]);

  page = await open(server("your_games", { line: ["f3g5"] }), options);
  arrive = late(page);
  await play(page, "d2d3");
  await page.pass(1000);
  assert.deepEqual([looks(page), marks(page)], [[after(opened, "d2d3"), "", null], []]);
  await arrive();
  assert.deepEqual([status(page), marks(page)], ["Still drops too much — try another move.", ["bad"]]);
  await page.pass(1000);
  assert.deepEqual(page.game.log.map(([, , keepalive]) => keepalive), [false]);
  await play(page, "f3g5");
  assert.deepEqual([status(page), marks(page)], ["Right", ["part"]]);
}

// In "Tactic or not?" the line comes with the call. Another move has to be asked, and the page says so until the answer is there. The mark
// has the colour of the card at the end: after a miss it is no first try.
for (const options of everywhere) {
  for (const missed of [false, true]) {
    const page = await open(server("scan", { line: forked.slice(0, 3) }), options);
    const arrive = late(page);
    if (missed) {
      await play(page, "d5b4");
      await page.pass(1000);
      assert.deepEqual([looks(page), marks(page)], [[after(fork, "d5b4"), "Checking…", null], []]);
      await arrive();
      await page.pass(1000);
      assert.deepEqual(looks(page), [fork, "Not the tactic. One more try.", "white"]);
    }
    await play(page, "d5c7");
    await page.pass(rest(page));
    assert.deepEqual([looks(page), last(page)], [[after(fork, "d5c7", "e8d8"), "", "white"], "20…Kd8"]);
    await play(page, "c7a8");
    assert.deepEqual([looks(page), marks(page), verdict(page)], [[after(fork, ...forked.slice(0, 3)), "Right", null], [missed ? "part" : "ok"], null]);
    await arrive();
    await arrive();
    await page.pass(50);
    assert.deepEqual([verdict(page), status(page)], [missed ? "Right after a miss" : "Right First try", ""]);
    assert.deepEqual(marks(page), [missed ? "part" : "ok"]);
  }
}
// The word belongs to the answer: on the phone it comes with Confirm, not with the piece on its square, and at the second try as well. The
// move of the line needs none.
for (const options of everywhere) {
  const page = await open(server("scan", { line: forked.slice(0, 3) }), options);
  const arrive = late(page), again = "Not the tactic. One more try.";
  for (const [uci, before] of [["d5b4", ""], ["d5e7", again]]) {
    page.board.play(uci.slice(0, 2), uci.slice(2));
    await page.pass(1000);
    assert.equal(status(page), options.phone ? before : "Checking…");
    await confirm(page);
    assert.equal(status(page), "Checking…");
    await arrive();
    await page.pass(1000);
    assert.equal(status(page), again);
  }
  await play(page, "d5c7");
  assert.notEqual(status(page), "Checking…");
}
// A move that keeps the win changes the line, so its answer brings the rest of the new one.
{
  const game = server("scan", { line: forked.slice(0, 3) });
  const keeps = { correct: true, is_complete: false, verdict: "keeps", opponent_reply_uci: "e8f8", ahead: [{ moves: { f6h7: RIGHT }, others: null }] };
  game.says = { d5f6: keeps, d5b4: { ...keeps, opponent_reply_uci: "h7h6", ahead: undefined } };
  for (const [uci, next, status] of [["d5f6", "f6h7", "Right"], ["d5b4", "b4d3", "Checking…"]]) {
    const page = await open(game, { phone: true });
    await play(page, uci);
    assert.deepEqual(looks(page), [after(fork, uci, game.says[uci].opponent_reply_uci), "That works too. Keep going.", "white"]);
    late(page);
    await play(page, next);
    assert.deepEqual([looks(page)[1], marks(page).length], [status, status === "Right" ? 1 : 0]);
  }
}

// --- without the field ---
for (const options of everywhere) {
  for (const [source, waiting] of [["lichess", ""], ["books", ""], ["scan", "Checking…"]]) {
    for (const [uci, shown] of [["d5c7", after(fork, "d5c7", "e8d8")], ["d5b4", after(fork, "d5b4")]]) {
      const page = await open(server(source, { field: false }), options);
      const arrive = late(page);
      await play(page, uci);
      await page.pass(1000);
      assert.deepEqual([looks(page), marks(page)], [[after(fork, uci), waiting, null], []], "nothing before the answer");
      assert.deepEqual(plain(page.game.log), [["move", uci, false]]);
      await arrive();
      await page.pass(rest(page));
      assert.equal(page.board.fen, shown);
      assert.notEqual(status(page), "Checking…");
    }
  }
}

// --- the server says something else ---

// Its answer counts, and the board goes to what it says. What was played after that move is not sent, and nothing more is known beforehand.
for (const options of everywhere) {
  for (const placed of options.phone ? [false, true] : [false]) {
    const page = await open(server("lichess"), options);
    page.game.says = { d5c7: { ...WRONG, can_retry: true, rating: null, clue: "a quiet move" } };
    const arrive = late(page);
    await play(page, "d5c7");
    await page.pass(rest(page));
    if (placed) page.board.play("c7", "a8");
    else await play(page, "c7a8");
    await settle();
    await arrive();
    assert.deepEqual([looks(page), marks(page), last(page)], [[after(fork, "d5c7"), "Not quite.", null], ["bad"], ""]);
    assert.ok(page.$("pz-confirm").disabled);
    await page.pass(7000);
    assert.deepEqual(looks(page), [fork, "Not quite. Clue: a quiet move.", "white"]);
    assert.deepEqual(sent(page), ["move d5c7"]);
    await play(page, "d5b4");
    assert.deepEqual([status(page), marks(page)], ["Not quite. Clue: a quiet move.", []], "the next move is asked");
    await arrive();
    assert.deepEqual([status(page), marks(page)], ["Not quite.", ["bad"]]);
  }
}
for (const [uci, answer, fen, words, result] of [
  ["d5b4", { correct: true, is_complete: false, opponent_reply_uci: "h7h6" }, after(fork, "d5b4", "h7h6"), "", null],
  ["d5b4", { ...RIGHT, rating: null }, null, "", "Right First try"], ["d5c7", { ...RIGHT, rating: null }, null, "", "Right First try"],
  ["d5c7", { correct: true, is_complete: false, opponent_reply_uci: "e8e7" }, after(fork, "d5c7", "e8e7"), "", null],
  ["d5c7", { ...WRONG, still_wins: BETTER }, fork, BETTER, null],
]) {
  const page = await open(server("books"), { phone: true });
  page.game.says = { [uci]: answer };
  const arrive = late(page);
  await play(page, uci);
  await arrive();
  await page.pass(500);
  assert.deepEqual([verdict(page) ? null : page.board.fen, status(page), verdict(page)], [fen, words, result]);
}
{
  const page = await open(server("books", { wins: { 0: ["d5f4"] } }), { phone: true });
  page.game.says = { d5f4: { ...WRONG, can_retry: true, rating: null, clue: "a check" } };
  await play(page, "d5f4");
  await page.pass(7000);
  assert.deepEqual([looks(page), text(page.$("pz-step"))], [[fork, "Not quite. Clue: a check.", "white"], "Try 2"], "it only wins on the page");
}

// --- the move can't be recorded ---

// The board goes back to the place before the first move that is not recorded, whatever the user does by then: two moves ahead, a move
// that waits for Confirm, a hint, the question about the solution. Nothing that was played or asked after it is sent.
const failures = [
  [() => new Error("offline"), "Move check failed — try again."], [() => new Failure({}, 500), "Move check failed — try again."],
  [() => new Failure({}), "Move check failed — try again."], [() => new Failure({ ...RIGHT }), "Move check failed — try again."],
  [() => ({}), "Move check failed — try again."],
  [() => new Failure({ error: "No active puzzle (load one first)." }), "No active puzzle (load one first)."],
];
const silent = failure => failure instanceof Error || failure?.status === 500;
const meanwhile = {
  "two moves": async page => {
    await play(page, "c7a8");
    await page.pass(rest(page));
    await play(page, "a8b6");
  },
  "a wrong move": page => play(page, "c7e8"),
  "a move on its way": page => { page.board.play("c7", "a8"); },
  hint: async page => {
    await press(page, "pz-hint");
    if (page.phone) await press(page, "pz-sure-yes");
  },
  "a question": page => press(page, "pz-solution"),
  nothing: noop,
};
for (const options of everywhere) {
  for (const [name, act] of Object.entries(meanwhile)) {
    for (const [failure, words] of name === "two moves" ? failures : failures.slice(0, 1)) {
      const page = await open(server("lichess"), options);
      page.game.at = 0;
      await play(page, "d5b4");
      await page.pass(7000);
      const before = [looks(page)[0], last(page), text(page.$("pz-step"))];
      page.game.says = { d5c7: failure() };
      const arrive = late(page);
      await play(page, "d5c7");
      await page.pass(rest(page));
      assert.deepEqual(text(page.$("pz-step")), "");
      await act(page);
      await page.pass(rest(page));
      sent(page);
      const [shown, , number] = [page.board.fen, page.game.numbers.splice(0, 1), page.game.numbers.at(-1)];
      if (silent(failure())) {
        for (const ms of waits) {
          await arrive();
          assert.equal(page.board.fen, shown, "nothing goes back while it is sent again");
          await page.pass(ms);
        }
        assert.deepEqual(sent(page), waits.map(() => "move d5c7"));
        assert.deepEqual(new Set(page.game.numbers), new Set([number]));
      }
      await arrive();
      assert.deepEqual([looks(page), last(page), text(page.$("pz-step"))], [[fork, words, "white"], ...before.slice(1)], name);
      assert.deepEqual([page.$("pz-confirm").disabled, page.$("pz-sure").shown, page.$("pz-ghosts").shown], [true, false, true], name);
      await page.pass(7000);
      assert.deepEqual([looks(page), sent(page)], [[fork, words, "white"], []], name);

      // The next try is shown at once again, and now it is recorded.
      page.game.says = {};
      await play(page, "d5c7");
      await page.pass(rest(page));
      assert.deepEqual(looks(page), [after(fork, "d5c7", "e8d8"), "", "white"]);
      await play(page, "c7a8");
      await page.pass(rest(page));
      await play(page, "a8b6");
      page.game.numbers.length = 1;
      assert.equal(page.game.numbers[0], number, "it has the number of the one that got no answer");
      await arrive();
      await arrive();
      await arrive();
      await page.pass(50);
      assert.deepEqual([verdict(page), sent(page)], ["Right after a miss", ["move d5c7", "move c7a8", "move a8b6"]], name);
      assert.equal(new Set(page.game.numbers).size, 3);
    }
  }
}
// Only the place of the move that failed counts: the one before it is recorded and stays.
for (const options of everywhere) {
  const page = await open(server("books"), options);
  page.game.says = { c7a8: new Error("offline") };
  await play(page, "d5c7");
  await page.pass(200);
  const arrive = late(page);
  await play(page, "c7a8");
  await page.pass(rest(page));
  await play(page, "a8b6");
  assert.equal(status(page), "Right");
  await giveUp(page, arrive);
  assert.deepEqual([looks(page), last(page)], [[after(fork, "d5c7", "e8d8"), "Move check failed — try again.", "white"], "20…Kd8"]);
  assert.equal(said(page), "");
}

// A move that only the server can judge is not sent either behind one that is not recorded.
for (const options of everywhere) {
  const page = await open(server("scan", { line: forked.slice(0, 3) }), options);
  page.game.says = { d5c7: new Error("offline") };
  const arrive = late(page);
  await play(page, "d5c7");
  await page.pass(rest(page));
  await play(page, "c7e8");
  await giveUp(page, arrive);
  await page.pass(1000);
  assert.deepEqual([looks(page), sent(page)], [[fork, "Move check failed — try again.", "white"], [0, ...waits].map(() => "move d5c7")]);
}

// --- an answer that never comes ---
for (const options of everywhere) {
  const page = await open(server("lichess"), options);
  late(page);
  for (const uci of ["d5c7", "c7a8", "a8b6"]) {
    await play(page, uci);
    await page.pass(rest(page));
  }
  await page.pass(60000);
  assert.deepEqual([looks(page), verdict(page), sent(page)], [[after(fork, ...forked), "Right", null], null, ["move d5c7"]]);
  page.board.play("a1", "b1");
  await page.pass(0);
  assert.equal(page.board.fen, after(fork, ...forked), "the board is locked");
}

// --- the card is left ---

// Every move that was shown is recorded before the next card is asked for. If the last one is not, the next card says so where it says
// everything else. Today has a line of its own for it.
const ways = {
  skip: async page => {
    await press(page, "pz-skip");
    if (page.phone) await press(page, "pz-sure-yes");
  },
  today: async page => {
    page.history.back();
    await page.pass(0);
  },
};
for (const options of everywhere) {
  for (const [name, leave] of Object.entries(ways)) {
    for (const [answer, words] of [[undefined, ""], [new Error("offline"), "Your last move may not be on record."],
      [{ ...WRONG, can_retry: true, rating: null }, "Your last move was not recorded as right."]]) {
      const page = await open(server("lichess"), options);
      page.game.says = { c7a8: answer };
      const arrive = late(page);
      await play(page, "d5c7");
      await page.pass(rest(page));
      await play(page, "c7a8");
      await page.pass(rest(page));
      await play(page, "a8b6");
      await leave(page);
      await arrive();
      if (silent(answer)) await giveUp(page, arrive);
      else for (let i = 0; i < (answer ? 1 : 2); i++) await arrive();
      await page.pass(2000);
      const asked = sent(page), next = name === "skip" ? ["next"] : [];
      const again = silent(answer) ? waits.map(() => "move c7a8") : [];
      assert.deepEqual(asked, answer ? ["move d5c7", "move c7a8", ...again, ...next] : ["move d5c7", "move c7a8", "move a8b6", ...next]);
      if (name === "today") {
        assert.equal(said(page), words);
        continue;
      }
      assert.deepEqual([looks(page), said(page), marks(page), verdict(page)], [[fork, words, "white"], "", [], null]);
      await ways.skip(page);
      await page.pass(1000);
      assert.deepEqual([looks(page), said(page)], [[fork, "", "white"], ""], "the word goes with the card on which it stood");
    }
  }
}
// A hint or the solution that was asked for while a move was on its way belongs to the record as well.
for (const options of everywhere) {
  for (const [name, leave] of Object.entries(ways)) {
    for (const [button, url] of [["pz-hint", "hint"], ["pz-solution", "giveup"]]) {
      const page = await open(server("lichess"), options);
      const arrive = late(page);
      await play(page, "d5c7");
      await page.pass(rest(page));
      await press(page, button);
      if (page.phone) await press(page, "pz-sure-yes");
      await leave(page);
      await arrive();
      await page.pass(2000);
      assert.deepEqual(sent(page), ["move d5c7", url, ...(name === "skip" ? ["next"] : [])]);
      if (name === "skip") assert.deepEqual([looks(page), page.board.arrows, verdict(page)], [[fork, "", "white"], [], null]);
    }
  }
}
// The word is there for the last move alone, and also if the right move only waited behind another one that could not be recorded.
for (const options of everywhere) {
  for (const [name, leave] of Object.entries(ways)) {
    for (const [answer, words] of [[new Error("offline"), "Your last move may not be on record."], [failures.at(-1)[0](), "Your last move may not be on record."],
      [{ ...WRONG, can_retry: true, rating: null }, "Your last move was not recorded as right."]]) {
      for (const [ucis, word] of [[["d5c7"], words], [["d5f6", "d5c7"], words], [["d5f6", "d5b4"], ""]]) {
        const page = await open(server("books", { line: ["d5c7"], wins: { 0: ["d5f6"] } }), options);
        page.game.says = { [ucis[0]]: answer };
        const arrive = late(page);
        for (const uci of ucis) {
          await play(page, uci);
          await page.pass(450);
        }
        await leave(page);
        if (silent(answer)) await giveUp(page, arrive);
        else await arrive();
        await page.pass(1000);
        const told = name === "today" ? [word, ""] : ["", word];
        assert.deepEqual([said(page), status(page), page.game.judged.some(({ what }) => what === ucis[1])], [...told, false], name);
      }
    }
  }
}
// A move that only the server can judge waits for the one before it as well. It is sent although its card is gone.
for (const options of everywhere) {
  const page = await open(server("scan", { line: forked.slice(0, 3) }), options);
  const arrive = late(page);
  await play(page, "d5c7");
  await page.pass(rest(page));
  await play(page, "c7e8");
  await ways.today(page);
  await arrive();
  await arrive();
  await page.pass(1000);
  assert.deepEqual([sent(page), said(page)], [["move d5c7", "move c7e8"], ""]);
}
// Today counts the card as soon as it is recorded, also when the way back was quicker.
for (const options of everywhere) {
  const game = server("lichess", { line: forked.slice(0, 3) }), full = { ...day, done: 10 };
  game.answers[api + "day"] = () => ({ day: "2026-01-05", daily_streak: 3, best_daily_streak: 5, goals: {}, scan: full, safety: full,
    your_games: full, tactics: game.finished ? { ...day, done: 4, clean: 3 } : day });
  const page = await open(game, options);
  const arrive = late(page), score = () => text(page.$("today-next-score"));
  await play(page, "d5c7");
  await page.pass(rest(page));
  await play(page, "c7a8");
  page.history.back();
  await page.pass(1000);
  const before = score();
  page.asked(api + "day");
  await arrive();
  await arrive();
  await page.pass(0);
  assert.match(before, /First try 2\/3$/);
  assert.match(score(), /First try 3\/4$/);
  await page.pass(5000);
  assert.equal(page.asked(api + "day").length, 2);
}
// A wrong move that could not be recorded needs no word when the card is gone.
{
  const page = await open(server("lichess"), { phone: true });
  page.game.says = { d5b4: new Error("offline") };
  const arrive = late(page);
  await play(page, "d5b4");
  await ways.skip(page);
  await giveUp(page, arrive);
  await page.pass(1000);
  assert.deepEqual([said(page), looks(page)], ["", [fork, "", "white"]]);
}
const refused = { ...WRONG, can_retry: true, rating: null }, LOST = "Your last move was not recorded as right.";
async function refusedBehind(leave, source, line, options) {
  const page = await open(server(source, { line }), options);
  page.game.says = { [line[0]]: refused };
  const arrive = late(page);
  await play(page, line[0]);
  await leave(page);
  await arrive();
  page.game.says = {};
  await page.pass(1000);
  return page;
}
// The word gives way to the next one in its line: to the answer, or already to the first move if the server has to be asked about it.
for (const options of everywhere) {
  for (const [source, line, uci, next] of [
    ["lichess", forked, "d5c7", ""], ["lichess", forked, "d5b4", "Not quite."], ["books", forked.slice(0, 1), "d5c7", "Right"],
    ["your_games", ["f3g5"], "d2d3", ""],
  ]) {
    const page = await refusedBehind(ways.skip, source, line, options);
    const arrive = late(page);
    assert.deepEqual([status(page), said(page)], [LOST, ""]);
    page.board.play(uci.slice(0, 2), uci.slice(2, 4));
    await settle();
    if (page.phone) {
      assert.equal(status(page), LOST, "before Confirm nothing is played");
      await press(page, "pz-undo");
      assert.equal(status(page), LOST);
      await play(page, uci);
    }
    await page.pass(rest(page));
    assert.equal(status(page), next, source + " " + uci);
    await arrive();
    await page.pass(7000);
    assert.notEqual(status(page), LOST);
  }
}
// It waits for a card. As long as none comes it stands above, and it is gone from there when one does.
for (const options of everywhere) {
  for (const [answer, words] of [[new Error("offline"), "Couldn't load a puzzle."], [{ empty: "No cards left." }, "No cards left."]]) {
    let next;
    const page = await refusedBehind(async page => {
      next = page.game.answers[api + "next"];
      page.game.answers[api + "next"] = answer;
      await ways.skip(page);
    }, "lichess", forked, options);
    assert.deepEqual([status(page), said(page)], [words, LOST]);
    if (page.$("pz-retry").shown) {
      await press(page, "pz-retry", 1000);
      assert.deepEqual([status(page), said(page)], [words, LOST], "it still waits");
      page.game.answers[api + "next"] = next;
      await press(page, "pz-retry", 1000);
      assert.deepEqual([looks(page), said(page)], [[fork, LOST, "white"], ""]);
      await ways.skip(page);
      await page.pass(1000);
      assert.deepEqual([status(page), said(page)], ["", ""], "it comes once");
    }
    await ways.today(page);
    assert.equal(said(page), answer.empty ? LOST : "");
  }
}
// If the user does not wait for the next card either, Today says it.
for (const options of everywhere) {
  const page = await open(server("lichess"), options);
  page.game.says = { d5c7: refused };
  const arrive = late(page), dealt = page.hold(api + "next?");
  await play(page, "d5c7");
  await ways.skip(page);
  await arrive();
  await page.pass(1000);
  assert.deepEqual([status(page), said(page)], ["Loading…", ""]);
  await ways.today(page);
  assert.equal(said(page), LOST);
  await dealt();
  await page.pass(1000);
  assert.equal(said(page), LOST);
}
// So does Storm, which has no card that could say it, whether the answer comes there or the page is loaded again.
for (const options of everywhere) {
  const game = server("lichess");
  let page = await open(game, options);
  const toStorm = async () => {
    const arrive = late(page);
    await play(page, "d5c7");
    await ways.today(page);
    await press(page, "pz-mode-storm", 500);
    return arrive;
  };
  game.says = { d5c7: refused };
  await (await toStorm())();
  assert.deepEqual([page.$("pz-storm").shown, said(page)], [true, LOST]);
  page = await open(game, options);
  await toStorm();
  game.answers[api + "moves"] = new Failure({ error: "No active puzzle (load one first)." }, 409);
  page.window.fire("pagehide");
  page = await open(game, { ...options, session: plain(page.session), entry: plain(page.history.state) });
  assert.deepEqual([page.$("pz-storm").shown, said(page)], [true, "Your last move may not be on record."]);
}
// While the card before is looked at, nothing comes in between. The card that was left says it when the user is back on it.
for (const options of everywhere) {
  const page = await open(server("books", { line: forked.slice(0, 1) }), options);
  await play(page, "d5c7");
  await page.pass(1000);
  await press(page, "pz-next", 1000);
  page.game.says = { d5c7: refused };
  const arrive = late(page);
  await play(page, "d5c7");
  await press(page, "pz-prev");
  await arrive();
  await page.pass(1000);
  assert.deepEqual([verdict(page), said(page)], ["Right First try", ""]);
  await press(page, "pz-next", 1000);
  assert.deepEqual([looks(page), said(page)], [[fork, LOST, "white"], ""]);
}
// A look at the card before, in the middle of a line: the way back leads to the place after the recorded move.
{
  const page = await open(server("books", { line: forked.slice(0, 3) }), { phone: true });
  await play(page, "d5c7");
  await play(page, "c7a8");
  await page.pass(6000);
  await press(page, "pz-next", 1000);
  const arrive = late(page);
  await play(page, "d5c7");
  await press(page, "pz-prev");
  await arrive();
  await page.pass(1000);
  assert.deepEqual([page.board.fen, verdict(page)], [after(fork, ...forked.slice(0, 3)), "Right First try"]);
  await press(page, "pz-next", 1000);
  assert.deepEqual([page.board.fen, last(page)], [after(fork, "d5c7", "e8d8"), "20…Kd8"]);
}

// --- a reload in the middle of a line ---
for (const options of everywhere) {
  const game = server("books");
  let page = await open(game, options);
  await play(page, "d5c7");
  await page.pass(200);
  page = await open(game, { ...options, entry: plain(page.history.state) });
  assert.deepEqual(looks(page), [after(fork, "d5c7", "e8d8"), "Resumed your puzzle.", "white"]);
  const arrive = late(page);
  await play(page, "c7e8");
  assert.deepEqual([status(page), marks(page)], ["Not quite.", ["bad"]]);
  await arrive();
  await page.pass(6000);
  await play(page, "c7a8");
  await page.pass(rest(page));
  assert.deepEqual(looks(page), [after(fork, ...forked.slice(0, 4)), "", "white"]);
  // When this one fails, the board goes back to the place of the reload, with the move that led to it.
  game.says = { a8b6: new Error("offline") };
  await arrive();
  await play(page, "a8b6");
  await giveUp(page, arrive);
  assert.deepEqual([looks(page), last(page)], [[after(fork, ...forked.slice(0, 4)), "Move check failed — try again.", "white"], "21…b6"]);
}

// --- a request or an answer gets lost on its way ---

// It is sent again with the same number, and everything ends as if nothing had been lost: on the screen and on the server.
for (const options of everywhere) {
  for (const [source, line, moves] of [
    ["lichess", forked, ["d5b4", "d5c7", "c7a8", "a8b6"]], ["books", forked, ["d5b4", "d5c7", "c7a8", "a8b6"]],
    ["your_games", ["f3g5"], ["d2d3", "f3g5"]], ["scan", forked, ["d5b4", "d5c7", "c7a8", "a8b6"]],
  ]) {
    const run = async (lost, at) => {
      const game = server(source, { line });
      const page = await open(game, { ...options, first: async page => { if (at === -1) page.game.lost = [lost]; } });
      if (source === "scan") await page.pass(300);
      const steps = [];
      for (const [number, uci] of moves.entries()) {
        if (number === at) game.lost = [lost];
        await play(page, uci);
        await page.pass(7000);
        steps.push([looks(page), last(page), verdict(page), text(page.$("pz-step")), text(page.$("pz-rating"))]);
      }
      return [steps, game.judged.map(({ what }) => what), new Set(game.judged.map(one => one.sent)).size, text(page.$("pz-rating-change"))];
    };
    const leisure = await run();
    for (const lost of ["request", "answer", "status 500"]) {
      for (let at = source === "scan" ? -1 : 0; at < moves.length; at++) assert.deepEqual(await run(lost, at), leisure, [source, lost, at].join());
    }
  }
}
// A move that is shown already says nothing meanwhile. One that is not says so if it fails a second time, and it says what was wrong the
// last time: no answer came, or the server had one but could not keep the move.
for (const [uci, words] of [
  ["f3g5", ["Right", "Right", "Right", "Right", ""]], ["d2d3", ["", OFFLINE, UNSAVED, OFFLINE, "Still drops too much — try another move."]],
]) {
  const page = await open(server("your_games", { line: ["f3g5"] }), {});
  page.game.lost = ["status 500", "answer", "status 500", "request"];
  const said = [];
  await play(page, uci);
  for (const ms of [0, 200, 1000, 2000, 4000]) {
    await page.pass(ms);
    said.push(status(page));
  }
  assert.deepEqual([said, page.game.judged.length, page.game.numbers.length], [words, 1, 5]);
}
// The words go as soon as the answer is there, before their reply.
for (const [lost, words] of [["request", OFFLINE], ["status 500", UNSAVED]]) {
  const page = await open(server("lichess", { field: false }), {});
  page.game.lost = [lost, lost];
  await play(page, "d5c7");
  await page.pass(200);
  assert.equal(status(page), words);
  await page.pass(1000);
  assert.deepEqual(looks(page), [after(fork, "d5c7"), "", null]);
  await page.pass(100);
  assert.deepEqual(looks(page), [after(fork, "d5c7", "e8d8"), "", "white"]);
}
// So does a call.
for (const [lost, words] of [["request", OFFLINE], ["status 500", UNSAVED]]) {
  const page = await open(server("scan"), { first: page => { page.game.lost = [lost, lost]; } });
  assert.equal(status(page), "");
  await page.pass(200);
  assert.deepEqual([status(page), page.$("pz-scan").shown], [words, true]);
  await page.pass(1000);
  assert.deepEqual([status(page), page.$("pz-scan").shown, page.game.judged.length], ["", false, 1]);
}
// The server may have taken a move although the page gave it up. The same move again gets its answer, and another one is told about it.
for (const options of everywhere) {
  for (const [source, line] of [["lichess", forked.slice(0, 3)], ["your_games", ["f3g5"]]]) {
    const page = await open(server(source, { line }), options), [uci] = line, other = source === "lichess" ? "d5b4" : "d2d3";
    const start = page.board.fen;
    page.game.lost = [...waits, 0].map(() => "answer");
    await play(page, uci);
    await giveUp(page);
    assert.deepEqual(looks(page), [start, "Move check failed — try again.", "white"]);
    await play(page, other);
    await page.pass(50);
    assert.deepEqual(looks(page), [start, `Your move ${uci} was already sent.`, "white"]);
    for (const own of line.filter((_, at) => at % 2 === 0)) {
      await play(page, own);
      await page.pass(200);
    }
    assert.deepEqual([verdict(page), page.game.judged.map(({ what }) => what)], ["Right First try", line.filter((_, at) => at % 2 === 0)]);
  }
}
// The next card waits while a move that was shown is sent again. One that was not shown is given up with its card.
for (const [uci, asked] of [["f3g5", ["move f3g5", "move f3g5", "move f3g5", "next"]], ["d2d3", ["move d2d3", "next"]]]) {
  const page = await open(server("your_games", { line: ["f3g5"] }), {});
  page.game.lost = ["request", "request"];
  await play(page, uci);
  await press(page, "pz-skip");
  await page.pass(1200);
  assert.deepEqual([sent(page), status(page), said(page)], [asked, "", ""]);
}

// --- the page is closed ---

// The moves that wait for their turn are sent together, in their order, and the one that is on its way too: it may not have arrived.
for (const options of everywhere) {
  const page = await open(server("lichess"), options);
  late(page);
  const closed = () => {
    page.window.fire("pagehide");
    return plain(page.asked(api + "moves"));
  };
  assert.deepEqual(closed(), []);
  for (const uci of ["d5c7", "c7a8", "a8b6"]) {
    await play(page, uci);
    await page.pass(rest(page));
  }
  page.game.log.length = 0;
  const [{ moves }] = closed();
  assert.deepEqual(moves.map(({ id, uci }) => [id, uci]), [["tac-1", "d5c7"], ["tac-1", "c7a8"], ["tac-1", "a8b6"]]);
  assert.deepEqual(plain(page.game.log), [["moves", "", true]]);
  assert.deepEqual([page.game.judged.map(({ what }) => what), new Set(moves.map(({ sent }) => sent)).size], [["d5c7", "c7a8", "a8b6"], 3]);
  assert.equal(moves[0].sent, page.game.numbers[0]);
}
// So is a move that only the server can judge, as long as it has no answer. A call has no move before it and is on its way at once.
for (const options of everywhere) {
  const closed = () => {
    page.window.fire("pagehide");
    return page.asked(api + "moves").flatMap(({ moves }) => moves).map(({ uci }) => uci);
  };
  let called;
  const page = await open(server("scan", { line: forked.slice(0, 3) }), { ...options, first: opened => { called = opened.hold(api + "answer"); } });
  assert.deepEqual(closed(), []);
  await called();
  const arrive = late(page);
  await play(page, "d5c7");
  await page.pass(rest(page));
  await play(page, "c7e8");
  assert.deepEqual(closed(), ["d5c7", "c7e8"]);
  await arrive();
  assert.deepEqual(closed(), ["c7e8"]);
  await arrive();
  assert.deepEqual(closed(), []);
  page.game.says = { c7e8: new Error("offline") };
  await page.pass(6000);
  await play(page, "c7e8");
  await giveUp(page, arrive);
  assert.deepEqual([status(page), closed()], ["Move check failed — try again.", []]);
}
// A phone closes a page that is out of sight without telling it. So the moves are kept as soon as it is out of sight. They are not sent:
// the page may live on, and then a later one has nothing to send. What has its answer meanwhile is not kept any longer.
for (const options of everywhere) {
  const game = server("lichess"), page = await open(game, options), { document, session } = page;
  const arrive = late(page), kept = () => JSON.parse(session.pzMoves ?? "[]").map(({ uci }) => uci ?? "hint");
  const hide = hidden => {
    document.hidden = hidden;
    document.fire("visibilitychange");
  };
  await play(page, "d5c7");
  await page.pass(rest(page));
  await press(page, "pz-hint");
  if (page.phone) await press(page, "pz-sure-yes");
  await play(page, "c7a8");
  await page.pass(rest(page));
  assert.deepEqual(kept(), []);
  hide(true);
  assert.deepEqual([kept(), page.asked(api + "moves")], [["d5c7", "hint", "c7a8"], []]);
  hide(false);
  assert.deepEqual(kept(), []);
  hide(true);
  await arrive();
  assert.deepEqual(kept(), ["c7a8"]);
  hide(false);
  assert.deepEqual(kept(), []);
  // Now the phone closes it. The next page sends the move first.
  hide(true);
  game.log.length = 0;
  const next = await open(game, { ...options, session: plain(session), entry: plain(page.history.state) });
  assert.deepEqual(next.asked(api + "moves").map(({ moves }) => moves.map(({ uci }) => uci)), [["c7a8"]]);
  assert.deepEqual([looks(next), game.judged.map(({ what }) => what)], [[after(fork, ...forked.slice(0, 4)), "Resumed your puzzle.", "white"], ["d5c7", "c7a8"]]);
  assert.deepEqual([next.session.pzMoves, game.log.map(([url]) => url)], [undefined, ["moves", "current"]]);
}
// What was played behind a move that is refused is not kept either. Moves of an earlier page that could not be sent yet are always kept.
for (const earlier of [undefined, JSON.stringify([{ id: "tac-0", uci: "a2a4", sent: 1 }])]) {
  const game = server("lichess"), { [api + "moves"]: take } = game.answers;
  const page = await open(game, { phone: true }), { document, session } = page;
  const arrive = late(page);
  page.game.says = { d5c7: { ...WRONG, can_retry: true, rating: null } };
  for (const uci of ["d5c7", "c7a8"]) await play(page, uci);
  document.hidden = true;
  document.fire("visibilitychange");
  assert.equal(JSON.parse(session.pzMoves).length, 2);
  await arrive();
  assert.equal(session.pzMoves, undefined);
  game.answers[api + "moves"] = new Error("offline");
  const next = await open(game, { phone: true, session: { ...plain(session), ...(earlier && { pzMoves: earlier }) }, entry: plain(page.history.state) });
  for (const hidden of [true, false, true]) {
    next.document.hidden = hidden;
    next.document.fire("visibilitychange");
    assert.equal(next.session.pzMoves, earlier);
  }
  game.answers[api + "moves"] = take;
}
// Safari keeps a page that the user has left and shows it again on the way back. A request that is meant to outlive its page gets no
// answer after that, so it is sent again, and the line goes on where it was.
for (const options of everywhere) {
  for (const [source, line] of [["lichess", forked.slice(0, 3)], ["books", forked.slice(0, 3)], ["scan", forked.slice(0, 3)], ["your_games", ["f3g5"]]]) {
    const page = await open(server(source, { line }), options);
    late(page);
    await play(page, line[0]);
    page.window.fire("pagehide", { persisted: true });
    page.game.numbers.length = 0;
    await page.pass(30000);
    assert.deepEqual(page.game.numbers, []);
    page.window.fire("pageshow", { persisted: true });
    await page.pass(200);
    assert.equal(page.game.numbers.length, 1);
    for (const uci of line.slice(2)) {
      await play(page, uci);
      await page.pass(200);
    }
    await page.pass(50);
    assert.deepEqual([verdict(page), page.game.judged.map(({ what }) => what)], ["Right First try",
      [...(source === "scan" ? ["tactic"] : []), ...line.filter((_, at) => at % 2 === 0)]], source);
  }
}
// No number comes twice, not even if the clock is set back.
{
  let now = 1e12;
  const page = await open(server("lichess"), { Date: class extends Date { static now() { return --now; } } });
  for (const uci of ["d5c7", "c7a8"]) {
    await play(page, uci);
    await page.pass(rest(page));
  }
  const [first, second] = page.game.numbers;
  assert.ok(first < second);
}
// A hint that waits with them goes along, with the number that it is asked with. What has its answer does not go again.
for (const options of everywhere) {
  const page = await open(server("lichess"), options);
  let numbers;
  const arrive = late(page), waiting = () => {
    page.window.fire("pagehide");
    const moves = page.asked(api + "moves").flatMap(({ moves }) => moves);
    numbers = moves.map(({ sent }) => sent);
    return moves.map(({ uci }) => uci ?? "hint");
  };
  const hint = async () => {
    await press(page, "pz-hint");
    if (page.phone) await press(page, "pz-sure-yes");
  };
  await play(page, "d5c7");
  await page.pass(rest(page));
  await hint();
  await play(page, "c7a8");
  await page.pass(rest(page));
  assert.deepEqual(waiting(), ["d5c7", "hint", "c7a8"]);
  assert.ok(numbers[0] < numbers[1] && numbers[1] < numbers[2]);
  const [, number] = numbers;
  await arrive();
  assert.deepEqual(page.asked(api + "hint").map(({ sent }) => sent), [number]);
  assert.deepEqual(waiting(), ["c7a8"]);
  await arrive();
  assert.deepEqual(waiting(), []);
  page.game.answers[api + "hint"] = new Error("offline");
  await hint();
  assert.deepEqual([waiting(), status(page)], [[], "Could not load a hint. Try again."]);
  page.game.says = { a8b6: new Error("offline") };
  await play(page, "a8b6");
  await giveUp(page, arrive);
  assert.deepEqual(waiting(), []);
}

// That request can get lost as well, or come after the first one of the page that is loaded next. So the next page sends the moves again
// before it asks for a card. They have their numbers, and nothing counts twice.
for (const options of everywhere) {
  for (const source of ["lichess", "scan"]) {
    for (const arrived of [true, false]) {
      const game = server(source, { line: forked.slice(0, 3) }), answers = { ...game.answers };
      let page = await open(game, options);
      game.judged.length = 0;
      late(page);
      for (const uci of ["d5c7", "c7a8"]) {
        if (!arrived) game.says[uci] = new Error("offline");
        await play(page, uci);
        await page.pass(rest(page));
      }
      assert.equal(status(page), "Right");
      if (!arrived) for (const url of ["moves", "current", "next"]) game.answers[api + url] = new Error("offline");
      page.window.fire("pagehide");
      assert.equal(game.judged.length, arrived ? 2 : 0);
      game.says = {};
      game.log.length = 0;
      page = await open(game, { ...options, session: plain(page.session), entry: plain(page.history.state) });
      if (!arrived) {
        assert.ok(page.$("pz-retry").shown);
        page.window.fire("pagehide");
        page = await open(game, { ...options, session: plain(page.session), entry: plain(page.history.state) });
        game.answers = answers;
        game.log.length = 0;
        await press(page, "pz-retry", 1000);
      }
      assert.deepEqual(game.log.map(([url]) => url), source === "scan" ? ["moves", "next"] : ["moves", "current", "next"]);
      assert.deepEqual(game.judged.map(({ what }) => what), ["d5c7", "c7a8"]);
      assert.deepEqual([page.game.at, page.session.pzMoves, said(page)], [0, undefined, ""], "the next card, and nothing is left to send");
    }
  }
}
// A server that takes them and never answers does not hold the page for good. They go once more, then comes the card.
for (const options of everywhere) {
  const game = server("lichess", { line: forked.slice(0, 1) });
  let page = await open(game, options);
  late(page);
  await play(page, "d5c7");
  page.window.fire("pagehide");
  page = await open(game, { ...options, session: plain(page.session), entry: plain(page.history.state), late: api + "moves" });
  const [[ms, over]] = page.limits;
  assert.deepEqual([ms, page.asked(api + "moves").length, page.asked(api + "current").length], [15000, 1, 0]);
  over();
  await page.pass(0);
  assert.deepEqual([page.asked(api + "moves").length, page.asked(api + "current").length, page.session.pzMoves], [1, 1, undefined]);
}
// Today needs no card. It sends them as well, and counts the card then.
for (const options of everywhere) {
  const game = server("lichess", { line: forked.slice(0, 1) }), full = { ...day, done: 10 };
  let recorded = false;
  game.answers[api + "day"] = () => ({ day: "2026-01-05", daily_streak: 3, best_daily_streak: 5, goals: {}, scan: full, safety: full,
    your_games: full, tactics: recorded ? { ...day, done: 4, clean: 3 } : day });
  let page = await open(game, options);
  game.says = { d5c7: new Error("offline") };
  const { [api + "moves"]: take } = game.answers;
  game.answers[api + "moves"] = new Error("offline");
  await play(page, "d5c7");
  await ways.today(page);
  page.window.fire("pagehide");
  game.answers[api + "moves"] = take;
  game.log.length = 0;
  page = await open(game, { ...options, session: plain(page.session), entry: plain(page.history.state), late: api + "moves" });
  const score = () => text(page.$("today-next-score"));
  assert.match(score(), /First try 2\/3$/);
  recorded = true;
  await page.arrive();
  assert.match(score(), /First try 3\/4$/);
  assert.deepEqual([sent(page), page.session.pzMoves], [["moves"], undefined]);
}
// In the middle of a line the card comes back behind the moves, with the hint that waited between them.
for (const options of everywhere) {
  const game = server("books");
  let page = await open(game, options);
  late(page);
  const take = game.answers[api + "moves"];
  game.answers[api + "moves"] = new Error("offline");
  await play(page, "d5c7");
  await page.pass(rest(page));
  await press(page, "pz-hint");
  if (page.phone) await press(page, "pz-sure-yes");
  await play(page, "c7a8");
  await page.pass(rest(page));
  page.window.fire("pagehide");
  game.at = 0;
  game.judged.length = 0;
  game.answers[api + "moves"] = take;
  page = await open(game, { ...options, session: plain(page.session), entry: plain(page.history.state) });
  assert.deepEqual(looks(page), [after(fork, ...forked.slice(0, 4)), "Resumed your puzzle.", "white"]);
  await play(page, "a8b6");
  await page.pass(50);
  assert.equal(verdict(page), "Right with a hint");
}
// A server that does not take them leaves the way to the card free. It was started again, another card is open there, or it is from before
// them. Then the card or Today says that the last move may be missing, until the next card.
for (const options of everywhere) {
  for (const today of [false, true]) {
    for (const [code, open_] of [[409, false], [404, true]]) {
      const game = server("lichess");
      let page = await open(game, options);
      late(page);
      await play(page, "d5c7");
      if (today) await ways.today(page);
      game.answers[api + "moves"] = new Failure({ error: "No active puzzle (load one first)." }, code);
      page.window.fire("pagehide");
      game.open = open_;
      page = await open(game, { ...options, session: plain(page.session), entry: plain(page.history.state) });
      const words = "Your last move may not be on record.";
      assert.deepEqual([said(page), page.session.pzMoves], [today ? words : "", undefined]);
      if (today) continue;
      assert.deepEqual(looks(page), [open_ ? after(fork, ...forked.slice(0, 2)) : fork, words, "white"]);
      await ways.skip(page);
      await page.pass(1000);
      assert.deepEqual([said(page), status(page)], ["", ""]);
    }
  }
}

// If the card can't be had either, the words wait above Retry and come with the card.
for (const options of everywhere) {
  const game = server("lichess"), { [api + "current"]: current } = game.answers, words = "Your last move may not be on record.";
  let page = await open(game, options);
  late(page);
  await play(page, "d5c7");
  Object.assign(game.answers, { [api + "moves"]: new Failure({ error: "No active puzzle (load one first)." }, 409), [api + "current"]: new Error("offline") });
  page.window.fire("pagehide");
  page = await open(game, { ...options, session: plain(page.session), entry: plain(page.history.state) });
  assert.deepEqual([status(page), said(page)], ["Could not check your puzzle. Retry to resume.", words]);
  game.answers[api + "current"] = current;
  await press(page, "pz-retry", 1000);
  assert.deepEqual([looks(page), said(page)], [[after(fork, ...forked.slice(0, 2)), words, "white"], ""]);
}

// --- the card is open in another tab as well ---

// Each move says from where it was played.
for (const options of everywhere) {
  for (const [source, line, moves] of [
    ["lichess", forked, ["d5b4", "d5c7", "c7a8", "a8b6"]], ["books", forked, ["d5b4", "d5c7", "c7a8", "a8b6"]],
    ["scan", forked.slice(0, 3), ["d5b4", "d5c7", "c7a8"]], ["your_games", ["f3g5"], ["d2d3", "f3g5"]],
  ]) {
    const page = await open(server(source, { line }), options), places = [];
    for (const uci of moves) {
      places.push(page.board.fen);
      await play(page, uci);
      await page.pass(7000);
    }
    assert.deepEqual(page.asked(moved).map(({ uci, fen }) => [uci, fen]), moves.map((uci, at) => [uci, places[at]]), source);
    assert.match(verdict(page), /^Right/);
  }
}
// The line can have gone on there. A right move that is on record already is right here too, and the page catches up.
for (const options of everywhere) {
  for (const source of ["lichess", "books", "scan"]) {
    const page = await open(server(source), options);
    page.game.at = 2;
    for (const uci of ["d5c7", "c7a8", "a8b6"]) {
      await play(page, uci);
      await page.pass(200);
      assert.equal(said(page), "");
    }
    await page.pass(50);
    assert.equal(verdict(page), "Right First try", source);
  }
}
// Any other move from there was played on a board that is not the board of the card any more. It counts for nothing. The page shows the
// card as it stands now, says why, and the user goes on from there.
for (const options of everywhere) {
  for (const source of ["lichess", "books"]) {
    const page = await open(server(source), options);
    await play(page, "d5c7");
    await page.pass(200);
    page.game.at = 4;
    page.game.log.length = 0;
    await play(page, "c7e8");
    await page.pass(1000);
    const now = after(fork, ...forked.slice(0, 4));
    assert.deepEqual([looks(page), text(page.$("pz-step")), said(page), last(page)], [[now, ELSEWHERE, "white"], "", "", "21…b6"]);
    assert.deepEqual(page.game.log.map(([url]) => url), ["move", "current"]);
    await play(page, "a8b6");
    await page.pass(50);
    assert.deepEqual([verdict(page), status(page)], ["Right First try", ""], source);
  }
}
// What was played behind such a move is not sent, and nothing of it is left on the board.
for (const options of everywhere) {
  const page = await open(server("books", { also: { 0: ["d5b6"] } }), options);
  page.game.at = 2;
  const arrive = late(page);
  // This one ends the problem at its place, but the card did not end there.
  await play(page, "d5b6");
  assert.equal(status(page), "Right");
  await arrive();
  await page.pass(1000);
  assert.deepEqual([looks(page), verdict(page), marks(page)], [[after(fork, ...forked.slice(0, 2)), ELSEWHERE, "white"], null, []]);
  page.game.at = 0;
  for (const uci of ["c7a8", "a8b6"]) {
    await play(page, uci);
    await page.pass(rest(page));
  }
  assert.equal(status(page), "Right");
  sent(page);
  await arrive();
  await page.pass(1000);
  assert.deepEqual([looks(page), sent(page), page.game.judged], [[fork, ELSEWHERE, "white"], [], []]);
}
// A card that the server can't show again is over. The next one says why.
for (const options of everywhere) {
  const game = server("scan"), page = await open(game, options);
  game.at = 2;
  sent(page);
  await play(page, "d5b4");
  await page.pass(1000);
  assert.deepEqual([status(page), said(page), page.$("pz-scan").shown, sent(page)], [ELSEWHERE, "", true, ["move d5b4", "next"]]);
  await press(page, "pz-scan-yes");
  await confirm(page);
  assert.equal(status(page), "");
}
// If the card is left by then, its last right move may be missing, and nothing else has to be said.
for (const options of everywhere) {
  for (const [name, leave] of Object.entries(ways)) {
    for (const [uci, word] of [["d5b6", "Your last move may not be on record."], ["d5b4", ""]]) {
      const page = await open(server("books", { also: { 0: ["d5b6"] } }), options);
      page.game.at = 2;
      const arrive = late(page);
      await play(page, uci);
      await leave(page);
      await arrive();
      await page.pass(1000);
      assert.deepEqual([said(page), status(page)], name === "today" ? [word, ""] : ["", word]);
    }
  }
}

// --- a hint and the solution between a move and its answer ---

// The hint is for the place on the board. One that was asked before the move and comes after it is not drawn there any more, but it counts.
for (const options of everywhere) {
  const page = await open(server("books", { line: forked.slice(0, 3) }), options);
  const hint = async () => {
    await press(page, "pz-hint");
    if (page.phone) await press(page, "pz-sure-yes");
  };
  const arrive = late(page);
  await play(page, "d5c7");
  await page.pass(rest(page));
  await hint();
  assert.deepEqual([status(page), page.board.arrows], ["", []]);
  await arrive();
  assert.deepEqual([status(page), page.board.arrows], ["Move the piece on c7.", ["c7"]]);
  await play(page, "c7a8");
  assert.deepEqual([status(page), marks(page)], ["Right", ["part"]]);
  await arrive();
  await page.pass(50);
  assert.equal(verdict(page), "Right with a hint");
}
for (const options of everywhere) {
  const page = await open(server("books", { line: forked.slice(0, 3) }), options);
  const hinted = page.hold(api + "hint"), arrive = late(page);
  await press(page, "pz-hint");
  if (page.phone) await press(page, "pz-sure-yes");
  await play(page, "d5c7");
  await page.pass(rest(page));
  await play(page, "c7a8");
  assert.deepEqual(marks(page), ["part"]);
  await hinted();
  assert.deepEqual([looks(page), page.board.arrows], [[after(fork, ...forked.slice(0, 3)), "Right", null], []]);
  await arrive();
  await arrive();
  await page.pass(50);
  assert.deepEqual([verdict(page), sent(page)], ["Right with a hint", ["hint", "move d5c7", "move c7a8"]]);
}
{
  const page = await open(server("books"), {});
  const hinted = page.hold(api + "hint");
  await press(page, "pz-hint");
  await play(page, "d5c7");
  await page.pass(100);
  await hinted();
  assert.deepEqual([looks(page), page.board.arrows], [[after(fork, "d5c7", "e8d8"), "", "white"], []]);
}
// A hint that could not be had is none.
{
  const game = server("books", { line: forked.slice(0, 3) });
  game.answers[api + "hint"] = new Error("offline");
  const page = await open(game, {});
  await press(page, "pz-hint");
  assert.equal(status(page), "Could not load a hint. Try again.");
  for (const uci of ["d5c7", "c7a8"]) {
    await play(page, uci);
    await page.pass(100);
  }
  assert.deepEqual([marks(page), verdict(page)], [["ok"], "Right First try"]);
}
// The solution goes on from the place on the board.
for (const options of everywhere) {
  const page = await open(server("books"), options);
  const arrive = late(page);
  await play(page, "d5c7");
  await page.pass(rest(page));
  await press(page, "pz-solution");
  if (page.phone) await press(page, "pz-sure-yes");
  assert.deepEqual(looks(page), [after(fork, "d5c7", "e8d8"), "", null]);
  const drawn = page.board.drawn.length;
  await arrive();
  await page.pass(1400);
  assert.deepEqual(page.board.drawn.slice(drawn).map(([, fen]) => fen), [3, 4, 5].map(n => after(fork, ...forked.slice(0, n))));
  await page.pass(6000);
  assert.equal(verdict(page), "Wrong Solution shown");
}
// The server can be a move further than the board, if the answer never came. The card ends with its solution all the same.
for (const options of everywhere) {
  for (const source of ["lichess", "books"]) {
    const page = await open(server(source, { line: forked.slice(0, 3) }), options);
    page.game.lost = [...waits, 0].map(() => "answer");
    await play(page, "d5c7");
    await giveUp(page);
    assert.deepEqual([looks(page), page.game.at], [[fork, "Move check failed — try again.", "white"], 2]);
    await press(page, "pz-solution");
    if (page.phone) await press(page, "pz-sure-yes");
    await page.pass(6000);
    assert.deepEqual([verdict(page), page.$("pz-next").shown, page.board.fen], ["Wrong Solution shown", true, after(fork, ...forked.slice(0, 3))]);
  }
}
// The question whether to skip closes when the card is finished under it.
{
  const page = await open(server("books", { line: forked.slice(0, 1) }), { phone: true });
  const arrive = late(page);
  await play(page, "d5c7");
  await press(page, "pz-skip");
  await arrive();
  await page.pass(50);
  assert.deepEqual([verdict(page), page.$("pz-sure").shown, page.$("pz-ghosts").shown], ["Right First try", false, false]);
}

// --- the line stays with the page ---

// No attribute, no text, nothing that is saved and no request has anything of it, before the move and while the answer is on its way.
for (const source of ["lichess", "books", "your_games", "scan"]) {
  const line = source === "your_games" ? ["f3g5"] : forked, card = cards[source];
  const { sans } = played(card.fen, line);
  const game = server(source, { line });
  const page = await open(game, { phone: true });
  const everything = () => {
    page.window.fire("pagehide");
    const { document, history, session, saved } = page;
    // The names of the history entries are a time and a random text, and "b6" can stand in them.
    const { id, parent, ...entry } = history.state;
    return JSON.stringify([document.inside.map(el => [el.attributes, el.typed]), entry, session, saved, game.log]) + text(document);
  };
  const silent = (from, when) => {
    for (const word of [...line.slice(from), ...sans.slice(from), "is_complete", "opponent_reply"]) {
      assert.ok(!everything().includes(word), `${source}: ${word} ${when}`);
    }
  };
  silent(0, "before the move");
  const arrive = late(page);
  for (let at = 0; at < line.length; at += 2) {
    await play(page, line[at]);
    silent(at + 2, "before the next move");
    await arrive();
    silent(at + 2, "after the answer");
  }
  await page.pass(6000);
  assert.match(verdict(page), /^Right/);
  assert.ok(page.session.pzResult);
  assert.doesNotMatch(everything(), /is_complete|opponent_reply/, "nor does the finished card keep the list");
}
