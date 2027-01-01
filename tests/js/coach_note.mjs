// The review of a game: the coach's notes on the board, what stands under it, and the lines above it. main.js and notes.js run whole on the
// real index.html, in a small DOM, with a board that records what is drawn, a server with made-up games, and a clock that only moves when a
// test says so.
import assert from "node:assert/strict";
import { Chess, Failure, html, load as loadPage, script, settle } from "./dom.mjs";

const review = script("notes.js") + script("main.js") + "\n({ openGameAt, navigate, entries, PHONE_MQ })";
const noop = () => {};

// --- made-up games, as the server answers for them ---
const movesByFen = new Map();
function other(fen, not) {
  if (!movesByFen.has(fen)) movesByFen.set(fen, new Chess(fen).moves({ verbose: true }));
  return movesByFen.get(fen).find(move => move.lan !== not);
}

// `flagged` names the plies of the mistakes. The best move is just another legal one.
function game(side, line, flagged) {
  const pgn = `[White "Ann"]\n[Black "Ben"]\n[Result "1-0"]\n\n${line} 1-0`;
  const played = new Chess();
  played.loadPgn(pgn);
  const moves = played.history({ verbose: true });
  const nodes = moves.map((move, node) => {
    const own = move.color === side[0], best = other(move.before, move.lan), flag = flagged.indexOf(node + 1);
    return {
      node, ply: node + 1, fen: move.before, move_uci: move.lan, move_san: move.san, is_my_move: own, win_white: 40 + node,
      color: move.color === "w" ? "white" : "black", move_number: Math.floor(node / 2) + 1, mate_white: null,
      classification: flag >= 0 ? "mistake" : own ? "good" : null, mistake_index: flag >= 0 ? flag : null,
      best_uci: best.lan, best_san: best.san,
    };
  });
  nodes.push({ node: moves.length, fen: moves.at(-1).after, win_white: 40 + moves.length, color: "white", move_number: 10 });
  const mistakes = flagged.map(ply => {
    const { move_number, color, move_san, move_uci, best_san } = nodes[ply - 1];
    return {
      node_index: ply - 1, ply, move_number, color, move_san, move_uci, classification: "mistake", win_swing: 12,
      comment: `Better was ${best_san}.`, best_move_san: best_san,
    };
  });
  const steps = move => [{ uci: move.lan ?? move.move_uci, san: move.san ?? move.move_san, material: 0 }];
  const explain = flagged.map(ply => ({
    best: [], played: [], best_line: steps(other(nodes[ply - 1].fen, nodes[ply - 1].move_uci)), played_line: steps(nodes[ply - 1]),
  }));
  return {
    side, pgn, nodes, notes: [], coach: [],
    session: {
      pgn, player: side, white: "Ann", black: "Ben", result: "1-0", speed: "rapid", time_control: "600", opening: "Made up",
      accuracy_white: 80, accuracy_black: 70, num_mistakes: mistakes.length, mistakes, explain, current_index: 0,
      coach_summary: "A quick summary.", coach_ai_text: null,
    },
  };
}

// The position in front of a ply, or after a line that starts there.
const at = ({ nodes }, ply, line = "") => {
  const board = new Chess(nodes[ply - 1].fen);
  for (const san of line.split(" ").filter(Boolean)) board.move(san);
  return board.fen();
};

// A coach note, as the server sends it: the line of a step always starts at the position in front of the move.
function note(game, ply, title, ...steps) {
  const { move_san, fen } = game.nodes[ply - 1];
  game.coach.push({
    key: "key-" + ply, game_id: "game", side: game.side, ply, move_san, fen_before: fen, title, saved_at: "2026-01-05T10:00:00Z",
    steps: steps.map(([line, marks, text]) => {
      const board = new Chess(fen);
      return {
        text, moves: line.split(" ").filter(Boolean).map(san => board.move(san)).map(({ lan, san }) => ({ uci: lan, san })),
        marks: marks.map(mark => mark.split(" ")).map(([color, squares]) =>
          ({ from: squares.slice(0, 2), ...(squares[2] && { to: squares.slice(2) }), color })),
        fen: board.fen(),
      };
    }),
  });
  return game;
}

// The server has analysed these games and answers for the one that was opened last.
function serve(...games) {
  let open = games[0];
  const answers = {
    "/api/history": () => ({
      games: games.map(({ side, pgn }, i) => ({
        game_id: "game-" + i, is_me: true, reviewed_side: side, speed: "rapid", has_pgn: true, pgn, white: "Ann", black: "Ben",
        player_result: "win", date: "2026.01.05",
      })),
    }),
    "/api/analyze": ({ pgn, player }) => {
      open = games.find(game => game.pgn === pgn && game.side === player);
      return { status: "ready" };
    },
    "/api/session": () => open.session,
    "/api/timeline": () => ({ player: open.side, result: open.session.result, nodes: open.nodes }),
    "/api/notes": () => open.coach ? { notes: open.notes, coach: open.coach } : new Error("offline"),
    "/api/position": () => ({ prompt: "The prompt of the mistake." }),
    "/api/best-move": ({ fen }) => ({ side_to_move: fen.includes(" w ") ? "white" : "black", win_percent: 71, eval: "+1.00" }),
    "/api/best-moves": ({ fen }) => ({ moves: [{ uci: other(fen).lan, win_percent: 71 }] }),
    "/api/threats": () => ({ moves: [{ uci: "a1a2", win_percent: 60 }] }),
    "/api/evaluate": ({ fen, move }) => ({
      move: {
        move_san: new Chess(fen).move({ from: move.slice(0, 2), to: move.slice(2, 4), promotion: move[4] }).san,
        classification: "good", win_before: 55, win_after: 52, win_swing: 3, eval_after: "+0.10", better_move_san: "Kd7",
        is_engine_best: false, refutation_line_san: [],
      },
      shapes: [{ orig: "h8", dest: "h1", brush: "red" }],
    }),
    "/api/coach": () => ({ summary: "**The whole game**\n\nA late summary.\n\nMore of it." }),
    "/api/chat": () => ({ answer: "Because." }),
  };
  return (url, body) => answers[url.split("?")[0].replace(/\/\d+$/, "")]?.(body) ?? {};
}

// --- one load of the page ---
function load(server, options) {
  const board = { drawn: [], shapes: [], placed: 0, measured: 0 };
  const watched = [];
  const page = loadPage(html, review, server, ({ now }) => ({
    Chess,
    Chessground: (_, { events }) => {
      board.play = events.move;
      return {
        state: { dom: { bounds: { clear() { board.measured++; } } }, drawable: { brushes: {} } },
        set(config) {
          if (config.fen && config.fen !== board.fen) board.drawn.push([now(), config.fen]);
          Object.assign(board, config);
        },
        setAutoShapes(shapes) { board.shapes = shapes; },
        setShapes: noop, cancelMove: noop, stop: noop, redrawAll() { board.placed++; },
      };
    },
    ResizeObserver: class {
      constructor(changed) { this.changed = changed; }
      observe(el) { watched.push([el, this.changed]); }
    },
    // The other pages: the review only asks whether one of them is open.
    puzzleMode: false, openingsMode: false, stormRunning: false, solutionPlay: null, puzzleGen: 0, puzzleShapes: [], exercises: [],
    initPhotos: noop, initTraining: noop, initInsights: noop, loadInsights: noop, restoreInsights: noop, reportState: noop, loadTodayCauses: noop,
    refreshCatalogue: noop, refreshDrillSource: noop, closeStormReview: noop, fitStormReview: noop, trainingSnapshot: noop, renderDailyStreak: noop,
    renderExercises: noop,
    trainingChoice: () => ({ title: "Tactics" }), setPuzzleConfig: noop, setPuzzleSettings: noop, onPuzzleSquare: noop,
    setPuzzleMode: async () => true, setOpeningsMode: async () => {},
  }), options);

  return Object.assign(page, {
    board, watched, ...page.api,
    // The positions that were drawn since the last look, and the times between them.
    drawn() {
      const seen = board.drawn.splice(0);
      page.gaps = seen.slice(1).map(([time], i) => time - seen[i][0]);
      return seen.map(([, fen]) => fen);
    },
    async swipe(dx) {
      const el = page.document.querySelector(".transport .primary:not([hidden])");
      el.fire("touchstart", { touches: [{ clientX: 200, clientY: 10 }] });
      el.fire("touchend", { changedTouches: [{ clientX: 200 + dx, clientY: 12 }] });
      el.click();
      await settle();
    },
    async move(uci) {
      const [from, to] = [uci.slice(0, 2), uci.slice(2, 4)];
      assert.ok(board.movable.dests.get(from)?.includes(to), `${uci} is a legal move on the board`);
      board.play(from, to);
      await settle();
    },
    async turn(id) {
      page.$(id).checked = !page.$(id).checked;
      page.$(id).fire("change");
      await settle();
    },
    async open(i = 0) {
      await page.press("tab-games");
      const row = page.document.querySelectorAll("#history-list button")[i];
      await page.press(row.shown ? row : "latest-open");
      if (page.$("game-preview").shown) await page.press("preview-open");
    },
  });
}

const text = el => el.textContent.replace(/\s+/g, " ").trim();
// The buttons of the row under the board, with the count of a note.
const row = ({ document }) => document.querySelectorAll(".transport button, #coach-count").filter(el => el.shown)
  .map(el => (text(el) || el.getAttribute("aria-label")) + (el.disabled ? " (off)" : ""));
// The coach's note: its title and its text while it is open, else the line that opens it again.
const box = ({ $ }) => $("coach-excerpt").shown ? [text($("coach-heading")), text($("coach-opening"))] :
  $("coach-show").shown ? text($("coach-show")) : null;
// What stands between the board and the buttons.
const place = ({ $ }) => $("review-now").children.filter(el => el.shown).map(el => el.id).join();
const marks = ({ board }) =>
  Array.from(board.shapes, ({ orig, dest = "", customSvg }) => `${customSvg.html.match(/(?:arrow|ring) (?!edge)([^"]+)"/)[1]} ${orig}${dest}`);
// The lines above the board.
const above = ({ $ }) => ["task-title", "game-meta", "review-meta", "flag-index", "win-chance"].map(id => $(id).shown ? text($(id)) : null);
const chance = page => above(page).at(-1);

async function start(server, options) {
  const page = load(server, options);
  await settle();
  return page;
}

const WHITE = "1. e4 e5 2. Nf3 Nc6 3. a3 a6 4. Bc4 h6 5. h3 b5 6. Ba2 Nf6 7. Nc3 d6 8. d3 Be7 9. Nh2 O-O";
const BLACK = "1. d4 d5 2. c4 e6 3. Nc3 Bb4 4. Nf3 b6 5. e3 Bb7 6. a3 Be7 7. b4 a5 8. b5 Nd7";

const last = ({ board }) => board.lastMove && Array.from(board.lastMove).join("");
const path = (game, ply, ...lines) => lines.map(line => at(game, ply, line));
const ENGINE = ["/api/best-move", "/api/best-moves", "/api/threats", "/api/evaluate"];
const engine = page => ENGINE.map(url => page.asked(url).length);

// White: 5. h3 and 8. d3 are the mistakes. 7. Nc3 has a note too. The lines have castling, taking en passant (step 4) and a
// promotion (step 5). Step 5 takes another way than step 4 from its sixth move on.
function lesson(summary = null) {
  const white = game("white", WHITE, [9, 15]);
  white.session.coach_ai_text = summary;
  note(white, 9, `<b>Castle</b> & "wait" with 5.h3`,
    ["", ["red h2h3", "yellow g8"], `Say "<b>O-O</b>" & look: what's asleep?`],
    ["O-O Nf6", ["green e1g1"], "Castle at once."],
    ["O-O Nf6 d4 exd4 e5", ["green e4e5", "yellow f6"], "Then open the centre."],
    ["O-O Nf6 d4 exd4 e5 d5 exd6", ["red e5d6"], "Do not take here."],
    ["O-O Nf6 d4 exd4 e5 d5 exf6 dxc4 fxg7 b5 gxh8=Q", ["green g7h8"], "Take the knight, and the pawn runs."]);
  note(white, 13, "Your king again", ["O-O d6", ["green e1g1", "green d7d6"], "Castling comes first here too."]);
  note(white, 15, "A square for the knight", ["", ["yellow d5"], "Nobody guards d5."], ["Nd5", ["green c3d5"], "Go there."]);
  return white;
}

// The page shows one step of a note: its whole line on the board, its marks and no others, its text and its number.
function shows(page, game, ply, step, next = "Next") {
  const { title, steps } = game.coach.find(note => note.ply === ply);
  const { text, moves, marks: wanted, fen } = steps[step - 1];
  assert.equal(page.board.fen, fen);
  assert.equal(last(page), (moves.at(-1)?.uci ?? game.nodes[ply - 2].move_uci).slice(0, 4));
  assert.deepEqual(marks(page), wanted.map(({ color, from, to = "" }) => `${color} ${from}${to}`));
  assert.equal(place(page), "coach-excerpt");
  assert.deepEqual(box(page), [title, text]);
  assert.deepEqual(row(page), [step === 1 ? "Previous step (off)" : "Previous step", `${step} of ${steps.length}`, next]);
  assert.equal(page.$("coach-next").lastElementChild.hasAttribute("hidden"), next === "Done", "its arrow");
}

// The normal view in front of a move that has a note: only the title of the note is left.
const NEXT_MISTAKE = ["Previous", "Next", "Next mistake"], LAST_MISTAKE = ["Previous", "Next", "Next mistake (off)"];
const RETURN = ["Previous", "Next", "Return"], LINE = ["Previous", "Next (off)", "Back to the game"];
function folded(page, game, ply, buttons, line) {
  assert.equal(page.board.fen, at(game, ply, line));
  const { title } = game.coach.find(note => note.ply === ply);
  assert.equal(box(page), `Coach: ${title} Show`);
  assert.equal(text(page.$("coach-lesson")), "Coach's lesson" + title);
  assert.deepEqual(row(page), buttons);
}

// A game without coach notes is reviewed as before.
{
  const plain = game("white", WHITE, [9, 15]);
  plain.session.coach_ai_text = "**In short**\n\nCastle earlier.";
  const page = await start(serve(plain));
  await page.open();
  assert.deepEqual(page.drawn(), [at(plain, 1), at(plain, 9)]);
  assert.deepEqual(row(page), NEXT_MISTAKE);
  assert.equal(box(page), null);
  assert.deepEqual(marks(page), ["played h2h3", "green c4b5"]);
  assert.equal(page.$("best-toggle").checked, true);
  await page.press("next-mistake");
  assert.equal(page.board.fen, at(plain, 15));
  assert.equal(box(page), null);
  await page.key("ArrowLeft");
  assert.deepEqual(row(page), RETURN);
  await page.move("c8b7");
  assert.deepEqual(row(page), LINE);
  await page.key("ArrowLeft");
  await page.press("reset");
  assert.equal(page.board.fen, at(plain, 15));
  assert.deepEqual(engine(page), [0, 0, 0, 1]);

  // Two buttons unfold something and fold it again. With the AI summary there the quick one is folded.
  const { $ } = page, folds = id => [text($(id)), $(id).getAttribute("aria-expanded")];
  assert.deepEqual(folds("movelist-expand"), ["Show all", "false"]);
  for (const [id, words, open] of [
    ["movelist-expand", ["Show all", "Collapse"], () => $("movelist").classList.contains("expanded")],
    ["coach-toggle", ["Show quick summary", "Hide quick summary"], () => !$("coach").hidden],
  ]) {
    const [folded, unfolded] = words;
    for (const now of [false, true, false]) {
      assert.deepEqual([...folds(id), open()], [now ? unfolded : folded, String(now), now], id);
      $(id).click();
    }
  }
}

// A game with notes starts at the first one: one request for the notes, one move of the board, none for the evaluation.
{
  const white = lesson("**In short**\n\nCastle earlier.");
  const page = await start(serve(white));
  await page.open();
  assert.equal(page.asked("/api/notes").length, 1);
  assert.deepEqual(page.drawn(), [at(white, 1), at(white, 9)]);
  shows(page, white, 9, 1);
  assert.equal(page.$("coach-excerpt").querySelector("b"), null);
  assert.equal(page.$("coach-lesson").shown, false);
  assert.equal(text(page.$("evaluation")), "Win chance · White 48% · Black 52%");

  // Next: the text is there at once, only the new moves are played, and the marks come with the last one.
  await page.press("coach-next");
  assert.equal(page.board.fen, at(white, 9, "O-O"));
  assert.deepEqual(box(page), [white.coach[0].title, "Castle at once."]);
  assert.deepEqual(row(page), ["Previous step", "2 of 5", "Next"]);
  assert.deepEqual(marks(page), []);
  assert.deepEqual(engine(page), [0, 0, 0, 0]);
  await page.pass(3000);
  assert.deepEqual(page.drawn(), path(white, 9, "O-O", "O-O Nf6"));
  shows(page, white, 9, 2);
  assert.equal(text(page.$("evaluation")), "Win chance · White 71% · Black 29%");
  // One request for the step. The positions in between ask nothing.
  assert.deepEqual(page.asked("/api/best-move"), [{ fen: at(white, 9, "O-O Nf6") }]);

  await page.press("coach-next");
  await page.pass(3000);
  assert.deepEqual(page.drawn(), path(white, 9, "O-O Nf6 d4", "O-O Nf6 d4 exd4", "O-O Nf6 d4 exd4 e5"));
  assert.ok(page.gaps.every(gap => gap >= 400 && gap <= 600), "the moves are about half a second apart: " + page.gaps);
  shows(page, white, 9, 3);

  await page.press("coach-next");
  await page.pass(3000);
  assert.deepEqual(page.drawn(), path(white, 9, "O-O Nf6 d4 exd4 e5 d5", "O-O Nf6 d4 exd4 e5 d5 exd6"));
  shows(page, white, 9, 4);
  engine(page);

  // A line that takes another way: back to where the two part, then on from there.
  await page.press("coach-next");
  assert.equal(box(page)[1], "Take the knight, and the pawn runs.");
  await page.pass(6000);
  assert.deepEqual(page.drawn(), path(white, 9, "O-O Nf6 d4 exd4 e5 d5", "O-O Nf6 d4 exd4 e5 d5 exf6", "O-O Nf6 d4 exd4 e5 d5 exf6 dxc4",
    "O-O Nf6 d4 exd4 e5 d5 exf6 dxc4 fxg7", "O-O Nf6 d4 exd4 e5 d5 exf6 dxc4 fxg7 b5",
    "O-O Nf6 d4 exd4 e5 d5 exf6 dxc4 fxg7 b5 gxh8=Q"));
  assert.ok(page.gaps.every(gap => gap >= 400 && gap <= 600));
  shows(page, white, 9, 5, "Next note");
  assert.deepEqual(engine(page), [1, 0, 0, 0]);

  // ‹ shows the step before at once, up to the first.
  for (const step of [4, 3, 2, 1]) {
    await page.press("coach-back");
    shows(page, white, 9, step);
    assert.equal(page.drawn().length, 1);
  }
  await page.pass(3000);
  assert.deepEqual(page.drawn(), []);
  assert.equal(text(page.$("evaluation")), "Win chance · White 48% · Black 52%");
}

// The way through three notes. 7. Nc3 is no mistake: Next mistake leads on from there.
{
  const white = lesson();
  const page = await start(serve(white), { still: true });
  await page.open();
  for (const step of [2, 3, 4]) {
    await page.press("coach-next");
    shows(page, white, 9, step);
  }
  await page.press("coach-next");
  shows(page, white, 9, 5, "Next note");
  await page.press("coach-next");
  shows(page, white, 13, 1, "Next note");
  await page.press("coach-close");
  folded(page, white, 13, NEXT_MISTAKE);
  assert.deepEqual(marks(page), []);
  // Its last step was left through Next note, so the first note starts from the beginning again.
  for (let move = 0; move < 4; move++) await page.press("back");
  await page.press("coach-show");
  shows(page, white, 9, 1);
  await page.press("coach-close");
  folded(page, white, 9, NEXT_MISTAKE);
  assert.deepEqual(marks(page), ["played h2h3", "green c4b5"]);

  // The last note belongs to the second mistake.
  await page.key("ArrowDown");
  await page.press(page.document.querySelector(`.ply[data-node="12"]`));
  await page.press("coach-show");
  shows(page, white, 13, 1, "Next note");
  await page.press("coach-next");
  shows(page, white, 15, 1);
  await page.press("coach-next");
  shows(page, white, 15, 2, "Done");
  engine(page);
  await page.press("coach-next");
  folded(page, white, 15, LAST_MISTAKE);
  assert.deepEqual(marks(page), ["played d2d3", "green a3a4"]);
  assert.equal(text(page.$("evaluation")), "Win chance · White 54% · Black 46%");
  assert.deepEqual(engine(page), [0, 0, 0, 0]);
  await page.press("coach-show");
  shows(page, white, 15, 1);
}

// Done leaves the board at the move of the note, also when that is no mistake.
{
  const white = lesson();
  white.coach.pop();
  const page = await start(serve(white), { still: true });
  await page.open();
  for (let step = 1; step <= 5; step++) await page.press("coach-next");
  shows(page, white, 13, 1, "Done");
  await page.press("coach-next");
  folded(page, white, 13, NEXT_MISTAKE);
}

// With a note open its own move is under review: for the heading, the graph and the move list. When it is closed, also by a move that is
// tried, they name the move that led to the position, as the panel does.
{
  const white = lesson();
  const page = await start(serve(white), { still: true });
  const named = () => [text(page.$("review-meta")), text(page.$("graph-move")), text(page.document.querySelector("#movelist .active"))];
  const drawnAt = () => [page.$("graph").querySelector(".guide").getAttribute("d"), page.$("graph").querySelector(".cursor").getAttribute("cx")];
  await page.open();
  assert.deepEqual(named(), ["Move 5", "Move 5 · 48% → 49%", "h3"]);
  for (let step = 1; step <= 5; step++) await page.press("coach-next");
  for (const close of [() => page.press("coach-close"), () => page.move("d2d4")]) {
    shows(page, white, 13, 1, "Next note");
    assert.deepEqual(named(), ["Move 7", "Move 7 · 52% → 53%", "Nc3"]);
    assert.deepEqual(drawnAt(), ["M228.4 0V100", "228.4"]);
    await close();
    assert.deepEqual(named(), ["Move 6", "Move 6 · 51% → 52%", "Nf6"]);
    assert.deepEqual(drawnAt(), ["M211.3 0V100", "211.3"]);
    await page.press("coach-show");
  }
}

// The place of a note that is opened is the one to come back to, however the user got there. At a mistake it is the same as choosing that
// mistake, at any other move none is chosen. The note keeps its step.
{
  const white = game("white", WHITE, [9, 15]);
  note(white, 13, "Your king again", ["", ["yellow e1"], "It is still in the middle."], ["O-O d6", ["green e1g1"], "Castle."]);
  note(white, 15, "A square for the knight", ["", ["yellow d5"], "Nobody guards d5."], ["Nd5", ["green c3d5"], "Go there."]);
  white.session.explain[1].played = ["You: pawn to d3"];
  const page = await start(serve(white), { still: true });
  const chosen = () => page.$("mistakes").children.findIndex(line => line.classList.contains("active"));
  const forward = async moves => { while (moves--) await page.press("fwd"); };
  await page.open();
  shows(page, white, 13, 1);
  assert.equal(chosen(), -1);
  await page.press("prev-mistake");
  assert.deepEqual([page.board.fen, chosen()], [at(white, 9), 0]);
  // 7. Nc3 is no mistake: from the position in front of it, and from the one behind it.
  for (const [moves, step] of [[4, 1], [1, 2]]) {
    await forward(moves);
    assert.deepEqual(row(page), RETURN);
    await page.press("coach-show");
    shows(page, white, 13, step, step === 1 ? "Next" : "Next note");
    assert.equal(chosen(), -1);
    if (step === 1) await page.press("coach-next");
    await page.press("coach-close");
    folded(page, white, 13, NEXT_MISTAKE);
    assert.equal(place(page), "verdict");
  }

  // 8. d3 is the second mistake.
  await forward(2);
  assert.deepEqual([row(page), page.$("explanations").hidden, page.asked("/api/position/1").length], [RETURN, true, 0]);
  await page.press("coach-show");
  shows(page, white, 15, 1);
  assert.deepEqual([chosen(), text(page.$("explanations")), page.$("explanations").hidden], [1, "Played lineYou: pawn to d3", false]);
  assert.equal(page.asked("/api/position/1").length, 1);
  await page.press("coach-next");
  await page.press("coach-close");
  folded(page, white, 15, LAST_MISTAKE);
  assert.deepEqual([place(page), above(page)[3]], ["compare", "Mistake 2 of 2"]);
  await page.press("coach-show");
  shows(page, white, 15, 2, "Done");
}

// The first note can stand at a move that is no mistake. The game starts there, and the move is the one under review.
{
  const white = game("white", WHITE, [9, 15]);
  note(white, 5, "A slow move", ["", ["red a2a3"], "This does nothing."], ["Bc4 Nf6", ["green f1c4"], "Develop."]);
  const page = await start(serve(white));
  await page.open();
  assert.deepEqual(page.drawn(), [at(white, 1), at(white, 5)]);
  shows(page, white, 5, 1);
  await page.press("coach-close");
  folded(page, white, 5, NEXT_MISTAKE);
  assert.deepEqual(marks(page), []);
  await page.press("fwd");
  await page.press("reset");
  folded(page, white, 5, NEXT_MISTAKE);
  await page.press("next-mistake");
  assert.equal(page.board.fen, at(white, 9));
  assert.equal(box(page), null);
}

// Notes on a game without mistakes.
{
  const white = note(game("white", WHITE, []), 5, "A slow move", ["", ["red a2a3"], "This does nothing."]);
  const page = await start(serve(white));
  await page.open();
  shows(page, white, 5, 1, "Done");
  await page.press("coach-next");
  folded(page, white, 5, ["Previous", "Next"]);
  assert.deepEqual([place(page), text(page.$("verdict"))], ["verdict", "Nc6Win chance44%"]);
}

// A tap while the moves are played jumps to the end of that step, not to the next one. ‹ leaves the moves where they are.
{
  const white = lesson();
  const page = await start(serve(white));
  await page.open();
  await page.press("coach-next");
  await page.press("coach-next");
  shows(page, white, 9, 2);
  await page.press("coach-next");
  await page.pass(700);
  assert.equal(page.board.fen, at(white, 9, "O-O Nf6 d4 exd4"));
  engine(page);
  await page.press("coach-next");
  shows(page, white, 9, 3);
  page.drawn();
  await page.pass(3000);
  assert.deepEqual(page.drawn(), []);
  assert.deepEqual(engine(page), [1, 0, 0, 0]);

  await page.press("coach-next");
  await page.press("coach-next");
  await page.press("coach-next");
  await page.pass(1200);
  await page.press("coach-back");
  shows(page, white, 9, 4);
  page.drawn();
  await page.pass(6000);
  assert.deepEqual(page.drawn(), []);
  shows(page, white, 9, 4);
  assert.deepEqual(engine(page), [2, 0, 0, 0]);

  // Nor does anything go on after × in the middle. Show has the whole step.
  await page.press("coach-next");
  await page.pass(700);
  await page.press("coach-close");
  page.drawn();
  await page.pass(6000);
  assert.deepEqual(page.drawn(), []);
  folded(page, white, 9, NEXT_MISTAKE);
  await page.press("coach-show");
  shows(page, white, 9, 5, "Next note");
}

// The longest line has twelve half-moves, and a line may end the game: with mate, or with no move left.
for (const [line, ply, moves, end] of [
  ["1. e4 e5 2. a3 a6", 3, "Nf3 Nc6 Bb5 a6 Ba4 Nf6 O-O Be7 Re1 b5 Bb3 d6", ""],
  ["1. e4 e5 2. a3 a6", 3, "Qh5 Nc6 Bc4 Nf6 Qxf7#", "isCheckmate"],
  ["1. e3 a5 2. Qh5 Ra6 3. Qxa5 h5 4. h4 Rah6 5. Qxc7 f6 6. a3 g5", 11, "Qxd7+ Kf7 Qxb7 Qd3 Qxb8 Qh7 Qxc8 Kg6 Qe6", "isStalemate"],
]) {
  const white = note(game("white", line, [ply]), ply, "To the end", ["", [], "Look first."], [moves, ["green " + moves.slice(1, 3)], "The end."]);
  const { fen, moves: { length } } = white.coach[0].steps[1];
  if (end) assert.equal(new Chess(fen)[end](), true);
  const page = await start(serve(white));
  await page.open();
  page.drawn();
  await page.press("coach-next");
  await page.pass(length * 700);
  assert.equal(page.drawn().length, length);
  assert.ok(page.gaps.every(gap => gap <= 700), "each move is seen for a moment");
  shows(page, white, ply, 2, "Done");

  // Next while they are played jumps to the end.
  await page.press("coach-back");
  await page.press("coach-next");
  await page.pass(700);
  page.drawn();
  await page.press("coach-next");
  assert.deepEqual(page.drawn(), [fen]);
  shows(page, white, ply, 2, "Done");
  await page.press("coach-next");
  folded(page, white, ply, LAST_MISTAKE);
}

// Without motion a step is there at once.
{
  const white = lesson();
  const page = await start(serve(white), { still: true });
  await page.open();
  page.drawn();
  await page.press("coach-next");
  await page.press("coach-next");
  assert.deepEqual(page.drawn(), path(white, 9, "O-O Nf6", "O-O Nf6 d4 exd4 e5"));
  shows(page, white, 9, 3);
}

// A move tried in a step goes on from there as in any side line, with its verdict. The note waits at its step.
{
  const white = lesson();
  const page = await start(serve(white), { still: true });
  await page.open();
  await page.press("coach-next");
  engine(page);
  await page.move("b1c3");
  folded(page, white, 9, LINE, "O-O Nf6 Nc3");
  assert.match(text(page.$("verdict")), /^Nc3Good/);
  assert.deepEqual(marks(page), ["red h8h1"]);
  assert.deepEqual(engine(page), [0, 0, 0, 1]);
  await page.press("back");
  folded(page, white, 9, LINE, "O-O Nf6");
  await page.move("f1e1");
  await page.press("reset");
  folded(page, white, 9, NEXT_MISTAKE);
  await page.move("d2d4");
  await page.press("coach-show");
  shows(page, white, 9, 2);

  // The first step has no move of its own, and still the move of the game gets a verdict there.
  await page.press("coach-back");
  await page.move("h2h3");
  folded(page, white, 9, LINE, "h3");
  assert.match(text(page.$("verdict")), /^h3Good/);
  await page.press("back");
  folded(page, white, 9, NEXT_MISTAKE);

  // While the moves are played too: they stop, and the move goes on from the position on the board.
  const moving = await start(serve(white));
  await moving.open();
  await moving.press("coach-next");
  await moving.move("d7d6");
  await moving.pass(3000);
  folded(moving, white, 9, LINE, "O-O d6");
}

// Everything else that moves the board closes the note, in the middle of its moves too.
{
  const white = lesson();
  const list = (page, node) => page.document.querySelector(`.ply[data-node="${node}"]`);
  for (const [name, go, ply] of [
    ["up", page => page.key("ArrowUp"), 1],
    ["down", page => page.key("ArrowDown"), 19],
    ["the move list", page => page.press(list(page, 5)), 7],
    ["the graph", async page => page.$("graph").fire("click", { clientX: 6 + 308 * 5 / 18 }), 6],
    ["×", page => page.press("coach-close"), 9],
  ]) {
    const page = await start(serve(white));
    await page.open();
    await page.press("coach-next");
    await go(page);
    page.drawn();
    await page.pass(3000);
    assert.deepEqual(page.drawn(), [], name);
    assert.equal(page.board.fen, white.nodes[ply - 1].fen, name);
    assert.equal(row(page)[0].replace(" (off)", ""), "Previous", name);
    assert.equal(box(page), ply === 9 ? `Coach: ${white.coach[0].title} Show` : null, name);
  }

  // The ways to another mistake open its note instead. So does the way to the same one, from the beginning.
  for (const [name, go, ply] of [
    ["n", page => page.key("n"), 15],
    ["the mistakes", page => page.press(page.$("mistakes").children[1]), 15],
    ["the move list", page => page.press(list(page, 14)), 15],
    ["the same mistake", page => page.press(page.$("mistakes").children[0]), 9],
    ["a mark in the graph", page => page.press(page.document.querySelector(`[data-mi="1"]`)), 15],
  ]) {
    const page = await start(serve(white));
    await page.open();
    await page.press("coach-next");
    await page.pass(3000);
    await page.press("coach-next");
    await go(page);
    page.drawn();
    await page.pass(3000);
    assert.deepEqual(page.drawn(), [], name);
    shows(page, white, ply, 1);
  }

  // A move of the Line facts is a side line of its own.
  const page = await start(serve(white), { still: true });
  await page.open();
  await page.press("coach-next");
  await page.press(page.$("note-facts").querySelector(".step"));
  folded(page, white, 9, LINE, "Bb5");
  await page.press("coach-show");
  shows(page, white, 9, 2);
}

// The arrow keys, Space and a swipe on the row go through the steps. They do what the button does at the last one.
{
  const white = lesson();
  const page = await start(serve(white), { still: true });
  await page.open();
  await page.key("ArrowLeft");
  shows(page, white, 9, 1);
  await page.key("ArrowRight");
  shows(page, white, 9, 2);
  await page.key(" ");
  shows(page, white, 9, 3);
  await page.swipe(-80);
  shows(page, white, 9, 4);
  await page.swipe(80);
  shows(page, white, 9, 3);
  await page.key("ArrowLeft");
  shows(page, white, 9, 2);
  // Space on the button itself is one step, not two.
  await page.press("coach-next");
  await page.key(" ");
  shows(page, white, 9, 4);
  await page.key("ArrowRight");
  await page.key("ArrowRight");
  shows(page, white, 13, 1, "Next note");
  await page.key("ArrowRight");
  await page.key(" ");
  await page.key("ArrowRight");
  folded(page, white, 15, LAST_MISTAKE);
  // And now they go through the game again.
  await page.key("ArrowRight");
  assert.equal(page.board.fen, at(white, 16));

  // While the moves are played, → jumps to their end.
  const moving = await start(serve(white));
  await moving.open();
  await moving.key("ArrowRight");
  await moving.key("ArrowRight");
  shows(moving, white, 9, 2);
}

// Both switches: no engine arrows and no search for them while a note is open. They keep their state and go on after it.
{
  const white = lesson();
  const page = await start(serve(white), { still: true });
  await page.open();
  assert.equal(page.$("best-toggle").checked, true);
  await page.press("coach-next");
  assert.equal(page.$("best-toggle").checked, true);
  await page.turn("best-toggle");
  await page.turn("best-toggle");
  await page.key("t");
  await page.pass(1000);
  shows(page, white, 9, 2);
  engine(page);
  await page.press("coach-close");
  await page.pass(1000);
  assert.deepEqual(engine(page), [0, 3, 1, 0]);
  assert.deepEqual(marks(page), ["played h2h3", "green c4b5", "red a1a2"]);

  // The answer of a search that was on its way when the note was opened draws nothing.
  const late = page.hold("/api/best-moves");
  await page.key("l");
  await page.key("l");
  await page.pass(200);
  await page.press("coach-show");
  await late();
  await page.press("coach-back");
  await page.press("coach-next");
  await page.pass(1000);
  shows(page, white, 9, 2);
  assert.deepEqual([page.$("best-toggle").checked, page.$("threat-toggle").checked], [true, true]);
  assert.deepEqual(engine(page).slice(1), [1, 1, 0]);
  await page.move("b1c3");
  await page.pass(1000);
  assert.deepEqual(engine(page), [0, 3, 1, 1]);
}

// Leaving a position gives up the searches for its arrows, so that the engines are free for the next one.
{
  const white = game("white", WHITE, [9, 15]);
  const page = await start(serve(white));
  const searches = (ply, ...depths) => depths.map(depth => ({ fen: at(white, ply), depth, multipv: 3 }));
  const asked = () => [page.asked("/api/best-moves"), page.asked("/api/threats")];
  const aborted = () => [page.aborted("/api/best-moves"), page.aborted("/api/threats")];
  const errors = () => page.document.querySelectorAll("[role=status], [role=alert]").map(text).filter(line => /could|error|fail/i.test(line));
  await page.open();
  for (const id of ["best-toggle", "best-toggle", "threat-toggle"]) await page.turn(id);
  await page.pass(1000);
  const before = errors();
  asked();

  const best = page.hold("/api/best-moves"), threat = page.hold("/api/threats");
  await page.press("back");
  await page.pass(1000);
  assert.deepEqual([asked(), aborted()], [[searches(8, 14), searches(8, 16)], [[], []]]);
  await page.press("back");
  assert.deepEqual([asked(), aborted()], [[[], []], [searches(8, 14), searches(8, 16)]]);
  await page.pass(1000);
  assert.deepEqual([asked(), aborted()], [[searches(7, 14, 18, 22), searches(7, 16)], [[], []]]);
  const arrows = marks(page);
  await best();
  await threat();
  assert.deepEqual([arrows.length, marks(page), errors()], [2, arrows, before]);

  // So does a switch, and another page. By then the first of the three searches has its answer.
  for (const [ply, leave, bestDepths, threatDepths] of [
    [6, () => page.turn("best-toggle"), [], [16]],
    [5, () => page.turn("threat-toggle"), [14, 18, 22], []],
    [4, () => page.press("tab-games"), [], []],
  ]) {
    const first = page.hold("/api/best-moves"), threat = page.hold("/api/threats");
    await page.press("back");
    await page.pass(1000);
    const second = page.hold("/api/best-moves");
    await first();
    assert.deepEqual([asked(), aborted()], [[searches(ply, 14, 18), searches(ply, 16)], [[], []]]);
    await leave();
    assert.deepEqual([asked(), aborted()], [[[], []], [searches(ply, 18), searches(ply, 16)]]);
    await page.pass(1000);
    assert.deepEqual([asked(), aborted()], [[searches(ply, ...bestDepths), searches(ply, ...threatDepths)], [[], []]]);
    await second();
    await threat();
    assert.deepEqual(errors(), before);
    for (const id of ["best-toggle", "threat-toggle"]) if (!page.$(id).checked) await page.turn(id);
    await page.pass(1000);
    asked();
  }
}

// Flipping the board in a step turns the board, and nothing else.
{
  const white = lesson();
  const page = await start(serve(white));
  await page.open();
  await page.press("coach-next");
  await page.key("f");
  assert.equal(page.board.orientation, "black");
  await page.pass(3000);
  shows(page, white, 9, 2);
  await page.key("f");
  assert.equal(page.board.orientation, "white");
  shows(page, white, 9, 2);
  await page.pass(3000);
  assert.deepEqual(engine(page), [1, 0, 0, 0]);
}

// An AI summary that arrives late does not touch the note.
{
  const white = lesson();
  white.coach.shift();
  const page = await start(serve(white), { still: true });
  await page.open();
  shows(page, white, 13, 1, "Next note");
  const late = page.hold("/api/coach");
  await page.press("coach-ai-btn");
  shows(page, white, 13, 1, "Next note");
  await late();
  shows(page, white, 13, 1, "Next note");
  assert.match(text(page.$("coach-ai")), /The whole gameA late summary\.More of it\.$/);
  await page.press("coach-close");
  folded(page, white, 13, NEXT_MISTAKE);
}

// A hidden answer hides the note too. It can be opened once the answer is shown.
{
  const white = lesson("**In short**\n\nCastle earlier.");
  const page = await start(serve(white), { still: true });
  await page.openGameAt("game-0", "white", 8, { practice: true });
  await settle();
  assert.equal(page.board.fen, at(white, 9));
  assert.equal(box(page), null);
  assert.deepEqual(row(page), ["Show answer"]);
  assert.deepEqual(marks(page), []);
  await page.key("ArrowRight");
  assert.equal(page.board.fen, at(white, 9));
  await page.press("show-answer");
  folded(page, white, 9, NEXT_MISTAKE);
  await page.press("coach-show");
  shows(page, white, 9, 1);

  // A tried move shows the answer as well, and no note opens by itself.
  await page.press("task-back");
  await page.openGameAt("game-0", "white", 8, { practice: true });
  await settle();
  await page.move("e1g1");
  folded(page, white, 9, LINE, "O-O");
}

// The other ways into a game: no jump to the first note from a given move, or when the user moved while the analysis was running.
{
  const white = lesson();
  const page = await start(serve(white), { still: true });
  const analysed = page.hold("/api/analyze");
  await page.open();
  await page.press("fwd");
  await page.press("fwd");
  await analysed();
  assert.equal(page.board.fen, at(white, 3));
  assert.equal(box(page), null);
  await page.press("task-back");
  await page.openGameAt("game-0", "white", 12);
  await settle();
  folded(page, white, 13, NEXT_MISTAKE);
  // A given move that is a mistake is reviewed like any other: with its note.
  await page.press("task-back");
  await page.openGameAt("game-0", "white", 14);
  await settle();
  shows(page, white, 15, 1);

  // It is the same when the user went on while the notes were on their way.
  const slow = await start(serve(white));
  const notes = slow.hold("/api/notes");
  await slow.open();
  assert.equal(slow.board.fen, at(white, 1));
  await slow.press("fwd");
  await notes();
  assert.equal(slow.board.fen, at(white, 2));
  assert.deepEqual(row(slow), NEXT_MISTAKE);

  // Without an answer for the notes the game starts at its first mistake.
  const offline = { ...lesson(), coach: null };
  const alone = await start(serve(offline));
  await alone.open();
  assert.equal(alone.board.fen, at(white, 9));
  assert.deepEqual(row(alone), NEXT_MISTAKE);
  assert.equal(box(alone), null);
}

// Leaving the page closes the note. On the way back the review stands where it was left, and a mistake opens its note again.
{
  const white = lesson();
  const page = await start(serve(white));
  await page.open();
  await page.press("coach-next");
  await page.press("task-back");
  page.drawn();
  engine(page);
  await page.pass(3000);
  assert.deepEqual(page.drawn(), []);
  assert.deepEqual(engine(page), [0, 0, 0, 0]);
  assert.deepEqual(row(page), []);
  await page.press("tab-today");
  await page.press("today-review");
  await page.pass(100);
  shows(page, white, 9, 1);
  await page.key("ArrowDown");
  await page.press("task-back");
  page.history.forward();
  await page.pass(100);
  assert.equal(page.board.fen, at(white, 19));
  assert.deepEqual(row(page), ["Previous", "Next (off)", "Return"]);
  // The same after a reload.
  const reloaded = await start(serve(white), { entry: page.history.state });
  await reloaded.pass(100);
  assert.equal(reloaded.board.fen, at(white, 19));
}

// A review that was not open on this page before starts at the first note. One that stands at a later mistake goes there.
for (const [index, ply] of [[0, 9], [1, 15]]) {
  const white = lesson();
  white.session.current_index = index;
  const page = await start(serve(white));
  await page.press("today-review");
  await page.pass(100);
  shows(page, white, ply, 1);
}

// Another game is opened while the notes of the first one are on their way: their late answer changes nothing.
{
  const white = lesson(), black = note(game("black", BLACK, [10]), 10, "Black castles",
    ["Nf6 Bd2 O-O", ["green e8g8"], "Your king is safe."], ["", ["red c8b7"], "The bishop can wait."]);
  const page = await start(serve(white, black), { still: true });
  const late = page.hold("/api/notes");
  await page.open(0);
  assert.equal(box(page), null);
  await page.press("task-back");
  await page.open(1);
  assert.equal(page.board.orientation, "black");
  shows(page, black, 10, 1);
  await late();
  shows(page, black, 10, 1);
  await page.press("coach-next");
  shows(page, black, 10, 2, "Done");
  await page.press("coach-next");
  folded(page, black, 10, LAST_MISTAKE);
  assert.equal(page.asked("/api/notes").length, 2);
}

// The coach's note of the game before does not stand in the next one, however late or never its own notes come.
for (const late of [true, false]) {
  const first = lesson(), second = game("black", BLACK, [10]);
  if (!late) delete second.coach;
  const page = await start(serve(first, second));
  await page.open();
  await page.press("coach-next");
  await page.press("coach-close");
  await page.press("task-back");
  const answer = late ? page.hold("/api/notes") : noop;
  await page.open(1);
  for (const wait of [noop, answer]) {
    await wait();
    assert.deepEqual([box(page), page.$("coach-lesson").shown, page.$("coach-mark").shown], [null, false, false]);
  }
  assert.deepEqual([page.board.fen, place(page)], [at(second, 10), "compare"]);
}

// Nor when Retry is pressed twice and only the first answer for its notes is there.
{
  const first = lesson(), second = game("white", BLACK, [9]), server = serve(first, second);
  let fails = false;
  const page = await start((url, body) => url === "/api/session" && fails ? { error: "busy" } : server(url, body));
  await page.open();
  await page.press("task-back");
  fails = true;
  await page.open(1);
  assert.deepEqual([place(page), text(page.$("analysis-error-text"))], ["analysis-error", "Could not load review."]);
  fails = false;
  const answers = [];
  for (let i = 0; i < 2; i++) {
    answers.push(page.hold("/api/notes"));
    await page.press("review-retry");
  }
  for (const arrive of answers) {
    await arrive();
    assert.deepEqual([page.board.fen, place(page), box(page)], [at(second, 9), "compare", null]);
  }
}

// A long title or text gets smaller letters, so that the note fits its place.
for (const [title, words, long] of [[28, 102, false], [29, 102, true], [28, 103, true]]) {
  const page = await start(serve(note(game("white", WHITE, [9]), 9, "t".repeat(title), ["", [], "w".repeat(words)])));
  await page.open();
  assert.equal(page.$("coach-excerpt").classList.contains("long"), long);
}

// My note keeps what was typed, saved or not, through all steps.
{
  const white = lesson();
  white.notes = [{ ply: 9, note: "The saved one." }];
  const page = await start(serve(white), { still: true });
  await page.open();
  assert.equal(page.$("note-text").value, "The saved one.");
  page.$("note-text").value = "I wanted luft, but";
  page.$("note-text").fire("input");
  for (const id of ["coach-next", "coach-next", "coach-back", "coach-close", "coach-show", "coach-next"]) {
    await page.press(id);
    assert.equal(page.$("note").shown, true);
    assert.equal(page.$("note-text").value, "I wanted luft, but");
  }
  assert.deepEqual(page.asked("/api/note"), []);
}

// Only Save saves it. "Saved" stands where the button was, until something is typed or another move comes.
{
  const white = game("white", WHITE, [9, 15]), server = serve(white);
  let saves = true;
  const page = await start((url, body) => url !== "/api/note" ? server(url, body) :
    saves ? { note: body.note && { ply: body.ply, note: body.note } } : { error: "The disk is full." });
  const state = () => [text(page.$("note-status")), page.$("note-save").shown];
  const type = words => {
    page.$("note-text").value = words;
    page.$("note-text").fire("input");
  };
  await page.open();
  assert.deepEqual(state(), ["", true]);
  type("I wanted luft.");
  await page.press("fwd");
  await page.press("reset");
  assert.deepEqual(page.asked("/api/note"), []);
  await page.press("note-save");
  assert.deepEqual(page.asked("/api/note"), [{ pgn: white.pgn, player: "white", ply: 9, note: "I wanted luft." }]);
  assert.deepEqual(state(), ["✓ Saved", false]);
  type("I wanted luft!");
  assert.deepEqual(state(), ["", true]);
  saves = false;
  await page.press("note-save");
  assert.deepEqual(state(), ["Couldn't save the note: The disk is full.", true]);
  saves = true;
  await page.press("note-save");
  assert.deepEqual(state(), ["✓ Saved", false]);
  type("");
  await page.press("note-save");
  assert.deepEqual(state(), ["Note cleared.", true]);
  type("I wanted luft.");
  await page.press("note-save");
  await page.press("next-mistake");
  assert.deepEqual(state(), ["", true]);
  assert.equal(page.$("note-text").value, "");
}

// The server can have another game open since, from another device. So a note and its check name the game of this page.
{
  const white = game("white", WHITE, [9, 15]), server = serve(white), own = { pgn: white.pgn, player: "white", ply: 9 };
  const page = await start((url, body) => url.startsWith("/api/note/") || url === "/api/note" ? { note: { ply: 9, note: "I wanted luft." } } : server(url, body));
  await page.open();
  page.$("note-text").value = "I wanted luft.";
  await page.press("note-check");
  assert.deepEqual(page.asked("/api/note"), [{ ...own, note: "I wanted luft." }]);
  assert.deepEqual(page.asked("/api/note/check"), [{ ...own, tried: [] }]);
}

// The chat asks about the position on the screen.
{
  const white = lesson();
  const page = await start(serve(white), { still: true });
  await page.open();
  await page.press("coach-next");
  page.$("chat-form").fire("submit");
  await settle();
  const [{ fen, last_move, move_fen }] = page.asked("/api/chat");
  assert.deepEqual([fen, last_move, move_fen], [at(white, 9, "O-O Nf6"), "Nf6", at(white, 9, "O-O")]);
}

// On the phone a note that opens brings the board into view. The page stays where it is without a note, and on the laptop.
for (const [phone, coach, y] of [[true, true, 0], [true, false, 500], [false, true, 500]]) {
  const white = lesson();
  if (!coach) white.coach = [];
  const page = await start(serve(white), { phone });
  await page.open();
  if (coach) {
    await page.press("coach-close");
    page.window.scrollY = 500;
    await page.press("coach-show");
    assert.equal(page.window.scrollY, y);
    await page.press("coach-close");
  }
  page.window.scrollY = 500;
  await page.press("task-back");
  page.history.forward();
  await page.pass(100);
  assert.equal(page.board.fen, at(white, 9));
  assert.equal(page.window.scrollY, y);
}

// --- what stands under the board ---
const rows = ({ $ }) => ["compare-played", "compare-better"].filter(id => $(id).shown).map(id => text($(id)));
// A bar as [the chance before the move, the chance after it].
const bar = el => [el, el.children[0]].map(part => part.getAttribute("style").match(/\d+(?=%)/)[0]);
const chosen = ({ $ }) => ["compare-played", "compare-better"].filter(id => $(id).getAttribute("aria-pressed") === "true");

const reviews = [["white", WHITE, 9], ["black", BLACK, 10]];
const moveButton = (page, node) => page.$("movelist").querySelector(`[data-node="${node}"]`);
const badgeText = page => text(page.$("move-badge-layer"));
const compareButtons = ["compare-played", "compare-better"];
const reload = (played, page) => start(serve(played), { phone: true, entry: page.history.state });

// Both colours get the same marks. Only our mistakes have an index in the session.
for (const [side, line, ply] of reviews) {
  const played = game(side, line, [ply]);
  played.nodes[0].classification = played.nodes[1].classification = "best";
  const grades = [[ply - 3, "good", "✓"], [ply - 6, "good", "✓"], [ply - 4, "inaccuracy", "?!"],
    [ply, "mistake", "?"], [ply + 2, "blunder", "??"]];
  for (const [node, classification] of grades) {
    played.nodes[node].classification = classification;
    played.nodes[node].compare = { played: classification === "good" ? null : "A <pin>.", better: "No pin." };
  }
  const page = await start(serve(played), { phone: true });
  await page.open();
  const plies = page.$("movelist").querySelectorAll(".ply");
  assert.deepEqual(plies.slice(0, 2).map(el => el.querySelector(".glyph")?.textContent), ["✓", "✓"]);
  assert.equal(plies[ply - 1].querySelector(".dot").getAttribute("aria-label"), "mistake");
  for (const node of [0, 1, ply + 4]) {
    await page.press(plies[node]);
    assert.deepEqual([place(page), text(page.document.querySelector("#verdict .grade")), badgeText(page)],
      ["verdict", node < 2 ? "Best" : "", node < 2 ? "★" : ""]);
    assert.deepEqual([marks(page), page.$("best-toggle").checked], [[], false]);
  }
  for (const [node, grade, badge] of grades) {
    const { move_san, best_san, move_uci, best_uci, is_my_move } = played.nodes[node];
    const good = grade === "good", first = good ? "Good" : "Their " + grade;
    const second = is_my_move ? "Better" : "Better for them";
    const [before, after] = [node, node + 1].map(i => String(side === "white" ? 40 + i : 60 - i));
    assert.equal(plies[node].querySelector(".dot")?.getAttribute("aria-label"), good ? undefined : grade);
    await page.press(plies[node]);
    assert.deepEqual([page.board.fen, place(page), above(page)[3], badgeText(page)], [played.nodes[node + 1].fen, "compare", "1 mistake", badge]);
    assert.deepEqual(rows(page), [move_san + first + after + "%" + (good ? "" : "A <pin>."), best_san + second + before + "%No pin."]);
    assert.equal(page.$("compare-played").classList.contains("good"), good);
    assert.deepEqual(page.document.querySelectorAll("#compare .bar").map(bar), [[before, after], [before, before]]);
    assert.deepEqual([marks(page), page.$("best-toggle").checked], [[], false]);
    for (const id of compareButtons) assert.ok(!page.$(id).hasAttribute("aria-pressed"));

    const both = [(good ? "played good " : "played ") + move_uci, "green " + best_uci];
    for (const turn of [() => page.turn("best-toggle"), () => page.key("l")]) {
      for (const id of compareButtons) {
        await turn();
        assert.equal(page.$("best-toggle").checked, true);
        await turn();
        assert.equal(page.$("best-toggle").checked, false);
        await page.press(id);
        assert.deepEqual([marks(page), page.$("best-toggle").checked], [both, true]);
        await page.press("compare-played");
        assert.deepEqual(marks(page), [both[0]]);
        await page.press("fwd");
        assert.deepEqual([marks(page), page.$("best-toggle").checked], [[], false]);
        await page.press(id);
        assert.deepEqual([marks(page), page.$("best-toggle").checked], [both, true]);
        await page.press("fwd");
      }
    }
  }
  await page.pass(1000);
  assert.deepEqual(engine(page), [0, 0, 0, 0]);
}

// A row steps back to the same move. Here the opponent played immediately after our mistake.
for (const [side, line, ply] of reviews) {
  const played = game(side, line, [ply, ply + 4]);
  const move = played.nodes[ply];
  Object.assign(move, { classification: "blunder", compare: { played: "A slip.", better: null } });
  const page = await start(serve(played), { phone: true });
  await page.open();
  const { $, document } = page;
  const after = () => page.press(moveButton(page, ply));
  await after();
  const words = rows(page), graph = text($("graph-move")), guide = $("graph").querySelector(".guide").getAttribute("d");
  const both = ["played " + move.move_uci, "green " + move.best_uci];
  const before = () => {
    assert.deepEqual([page.board.fen, rows(page), marks(page), row(page)], [move.fen, words, both, RETURN]);
    assert.deepEqual([above(page)[2], above(page)[3], badgeText(page), $("best-toggle").checked],
      ["Move " + move.move_number, "2 mistakes", "", true]);
    assert.deepEqual(document.querySelectorAll("#movelist .active").map(el => el.dataset.node), [String(ply)]);
    assert.deepEqual([text($("graph-move")), $("graph").querySelector(".guide").getAttribute("d")], [graph, guide]);
    assert.deepEqual(compareButtons.map(id => $(id).getAttribute("aria-pressed")), ["false", "false"]);
  };
  for (const [i, id] of compareButtons.entries()) {
    await page.press(id);
    before();
    await page.press(id);
    assert.deepEqual([marks(page), chosen(page)], [[both[i]], [id]]);
    await page.press(id);
    before();
    await page.press("fwd");
    assert.deepEqual([page.board.fen, marks(page), badgeText(page), rows(page)], [played.nodes[ply + 1].fen, [], "??", words]);
  }
  for (const leave of [() => page.press("back"), () => page.key("ArrowLeft"), () => page.press("reset")]) {
    await page.press("compare-played");
    await leave();
    assert.deepEqual([page.board.fen, above(page)[3]], [at(played, ply), "Mistake 1 of 2"]);
    await after();
  }
  for (const leave of [after, () => page.key("ArrowRight"), () => page.move(move.move_uci)]) {
    await page.press("compare-better");
    await leave();
    assert.deepEqual([page.board.fen, marks(page), badgeText(page)], [played.nodes[ply + 1].fen, [], "??"]);
  }
  await page.press("compare-played");
  $("graph").fire("click", { clientX: 6 + 308 * (ply + 2) / (played.nodes.length - 1) });
  await settle();
  assert.equal(page.board.fen, played.nodes[ply + 2].fen);
  await page.press("compare-better");
  assert.deepEqual([page.board.fen, badgeText(page)], [played.nodes[ply + 1].fen, ""]);
  await page.key("n");
  assert.deepEqual([page.board.fen, above(page)[3]], [at(played, ply + 4), "Mistake 2 of 2"]);
}

// A try, Back to the game, undo, the history and a reload all keep the position before our good move.
for (const [side, line, ply] of reviews) {
  const played = game(side, line, [ply]);
  const node = ply + 1, move = played.nodes[node];
  move.compare = { played: null, better: "Faster." };
  played.nodes[ply].classification = "best";
  const page = await start(serve(played), { phone: true });
  await page.open();
  await page.press(moveButton(page, node));
  const words = rows(page);
  await page.press("compare-better");
  const before = view => {
    assert.deepEqual([view.board.fen, rows(view), row(view), badgeText(view), marks(view)],
      [move.fen, words, RETURN, "", ["played good " + move.move_uci, "green " + move.best_uci]]);
  };
  for (const id of ["reset", "back"]) {
    await page.move(move.best_uci);
    assert.deepEqual([place(page), row(page), badgeText(page)], ["verdict", LINE, "✓"]);
    await page.press(id);
    before(page);
  }
  await page.press("task-back");
  page.history.forward();
  await page.pass(100);
  before(page);
  const reloaded = await reload(played, page);
  before(reloaded);
  await reloaded.press("reset");
  assert.deepEqual([reloaded.board.fen, above(reloaded)[3]], [at(played, ply), "Mistake 1 of 1"]);
  await page.press("compare-played");
  await page.move(move.move_uci);
  assert.deepEqual([page.board.fen, marks(page), rows(page), badgeText(page)], [played.nodes[node + 1].fen, [], words, "✓"]);
  assert.deepEqual(chosen(page), []);
}

// From the first move, Return can lead to the very same position. No mistakes is still the starting screen.
for (const [side, line] of reviews) {
  const played = game(side, line, []);
  played.nodes[0].classification = "good";
  played.nodes[1].classification = "best";
  const page = await start(serve(played));
  await page.open();
  await page.press("fwd");
  const reloaded = await reload(played, page);
  assert.deepEqual([rows(reloaded), row(reloaded)], [rows(page), ["Previous", "Next"]]);
  await reloaded.press(moveButton(reloaded, 0));
  assert.deepEqual(rows(reloaded), rows(page));
  await reloaded.press("fwd");
  assert.equal(place(await reload(played, reloaded)), "no-mistakes");
  await page.press("compare-played");
  assert.deepEqual([page.board.fen, row(page), above(page)[3]], [played.nodes[0].fen, ["Previous (off)", "Next", "Return"], "No mistakes"]);
  assert.deepEqual(marks(page), ["played good " + played.nodes[0].move_uci, "green " + played.nodes[0].best_uci]);
  await page.press("reset");
  assert.deepEqual([place(page), row(page), marks(page)], ["no-mistakes", ["Previous (off)", "Next"], []]);
}

// An ending by agreement, a missing alternative and mate on the last move.
for (const [side] of reviews) {
  const draw = game(side, "1. e4 e5 2. Nf3 Nc6", []);
  draw.session.result = "1/2-1/2";
  draw.pgn = draw.session.pgn = draw.pgn.replaceAll("1-0", draw.session.result);
  Object.assign(draw.nodes[3], { classification: "good", compare: { played: null, better: "Keep playing." } });
  Object.assign(draw.nodes[2], { classification: "good", best_uci: null, best_san: null, compare: { played: null, better: null } });
  draw.nodes[4].win_white = 50;
  const page = await start(serve(draw));
  await page.open();
  await page.key("ArrowDown");
  assert.deepEqual([rows(page)[0], marks(page), page.$("fwd").disabled], ["Nc6Good50%", [], true]);
  assert.match(rows(page)[1], /Keep playing\.$/);
  await page.press("compare-better");
  await page.press("fwd");
  assert.equal(page.board.fen, draw.nodes.at(-1).fen);
  await page.press("back");
  assert.deepEqual(rows(page), [side === "white" ? "Nf3Good43%" : "Nf3Good57%"]);
  assert.equal(page.$("compare-played").querySelector(".sentence"), null);
  await page.press("compare-played");
  assert.deepEqual(marks(page), ["played good g1f3"]);
  const mate = game(side, "1. f3 e5 2. g4 Qh4#", []);
  mate.session.result = "0-1";
  mate.pgn = mate.session.pgn = mate.pgn.replaceAll("1-0", mate.session.result);
  mate.nodes[3].classification = "best";
  mate.nodes[4].win_white = 0;
  const end = await start(serve(mate), { phone: true });
  await end.open();
  await end.key("ArrowDown");
  assert.deepEqual([place(end), text(end.$("verdict")), badgeText(end)], ["verdict", "Qh4#BestWin chance" + (side === "white" ? "0%" : "100%"), "★"]);
}

// Show best moves searches on the displayed board. Before starts right behind our mistake, where normally no search runs.
for (const [side, line, ply] of reviews) {
  const played = game(side, line, [ply]);
  const move = played.nodes[ply], next = played.nodes[ply + 1];
  Object.assign(move, { classification: "mistake", compare: { played: null, better: null } });
  const page = await start(serve(played));
  await page.open();
  await page.press(moveButton(page, ply));
  const status = () => [page.$("best-toggle").checked, marks(page)];
  const both = ["played " + move.move_uci, "green " + move.best_uci];
  assert.deepEqual(status(), [false, []]);
  await page.press("compare-better");
  assert.deepEqual(status(), [true, both]);
  await page.turn("best-toggle");
  assert.deepEqual(status(), [false, [both[0]]]);
  await page.press("compare-better");
  assert.deepEqual(status(), [false, [both[1]]]);
  await page.press("compare-better");
  assert.deepEqual(status(), [false, [both[0]]]);
  await page.press("fwd");
  assert.deepEqual(status(), [false, []]);
  await page.press("compare-played");
  assert.deepEqual(status(), [true, both]);
  await page.pass(1000);
  assert.deepEqual(engine(page), [0, 0, 0, 0]);
  await page.press("fwd");
  await page.key("l");
  assert.deepEqual(status(), [true, []]);
  await page.press("compare-better");
  assert.deepEqual(status(), [true, both]);
  for (const [position, arrows] of [[move, [both[0]]], [next, []]]) {
    if (position === next) await page.press("fwd");
    await page.pass(1000);
    assert.deepEqual(page.asked("/api/best-moves").map(search => search.fen), Array(3).fill(position.fen));
    assert.deepEqual(status(), [true, [...arrows, "green " + other(position.fen).lan]]);
  }
}

// Play the last line of the castling lesson through to promotion. Each pair gives the start and tip of an arrow.
for (const [side, ply, better] of [["white", 5, "a4"], ["black", 6, "a5"]]) {
  const promotion = lesson().coach[0].steps.at(-1).moves.map(move => move.san).join(" ");
  const played = game(side, WHITE.split("5.")[0] + promotion, [ply]);
  const [c4, b5] = [3, 4].map(n => 50 - 100 * Math.hypot(n, n));
  const h8 = 86 - 100 * Math.SQRT2;
  const cases = [
    [ply - 1, better, [[20, -50], [-50, -150]]], // Our mistake, a3 or a6.
    [7, "h5", [[20, -50], [-50, -150]]],        // h6 was good.
    [6, "Bb5", [[20, c4], [c4, b5]]],           // Bc4 along a diagonal.
    [8, "Ke2", [[20, -150], [20, -50]]],        // O-O from the same square.
    [12, "g4", [[20, -50], [20, -150]]],        // e5 in the same direction.
    [18, "gxh8=R", [[20, h8], [20, h8]]],       // gxh8=Q to the same square.
    [0, "e3", [[-50, -150], [20, -50]]],        // e4 went further.
  ];
  for (const [node, san] of cases) {
    const move = played.nodes[node];
    const best = new Chess(move.fen).move(san);
    Object.assign(move, { best_uci: best.lan, best_san: best.san });
    if (node !== ply - 1) move.classification = "good";
  }
  const page = await start(serve(played));
  await page.open();
  const ends = () => Array.from(page.board.shapes, ({ customSvg }) => {
    const [, start, neck, tip] = customSvg.html.match(/ d="M43 (.+?)V(.+?)H33L50 (.+?)L67 \2H57V\1Z"/);
    assert.equal(+neck, +tip + 30);
    return [+start, +tip];
  });
  for (const [node, , expected] of cases) {
    if (node !== ply - 1) {
      await page.press(moveButton(page, node));
      await page.press("compare-played");
    }
    const move = played.nodes[node];
    const brush = node === ply - 1 ? "played " : "played good ";
    const arrows = [brush + move.move_uci.slice(0, 4), "green " + move.best_uci.slice(0, 4)];
    const both = () => assert.deepEqual([marks(page), ends()], [arrows, expected]);
    both();
    await page.key("f");
    both();
    for (const [i, id] of compareButtons.entries()) {
      await page.press(id);
      assert.deepEqual([marks(page), ends()], [[arrows[i]], [[20, expected[i][1]]]]);
      await page.press(id);
      both();
    }
    if (node === ply - 1) {
      await page.press("fwd");
      assert.deepEqual([marks(page), ends()], [[arrows[1]], [[20, -150]]]);
    }
  }
  await page.turn("best-toggle");
  assert.deepEqual([marks(page), ends()], [["played good e2e4"], [[20, -150]]]);
}

// The previous move in the list and our mistake have the same position. Only the list leaves the mistake.
for (const [side, line, ply] of reviews) {
  const played = game(side, line, [ply, ply + 4]), previous = played.nodes[ply - 2];
  Object.assign(previous, { classification: "blunder", compare: { played: "A gift.", better: "Defend." } });
  const page = await start(serve(played), { phone: true });
  await page.open();
  const after = view => {
    assert.deepEqual([view.board.fen, above(view)[3], badgeText(view), row(view)], [at(played, ply), "2 mistakes", "??", NEXT_MISTAKE]);
    assert.equal(view.$("mistakes").querySelector(".active"), null);
    assert.ok(moveButton(view, ply - 2).classList.contains("active"));
    assert.equal(text(view.$("graph-move")), side === "white" ? "Move 4 · 47% → 48%" : "Move 5 · 52% → 51%");
    assert.match(rows(view)[0], /Their blunder/);
  };
  await page.press(moveButton(page, ply - 2));
  after(page);
  after(await reload(played, page));
  for (const id of ["reset", "fwd"]) {
    await page.press("compare-better");
    assert.equal(page.board.fen, previous.fen);
    await page.press(id);
    after(page);
  }
  await page.press("next-mistake");
  assert.equal(above(page)[3], "Mistake 1 of 2");
}

// After a review with different limits, the move in the puzzle may no longer be a mistake.
for (const [side, line, ply] of reviews) {
  const played = game(side, line, [ply + 4]), previous = played.nodes[ply - 2];
  Object.assign(previous, { classification: "blunder", compare: { played: "A gift.", better: "Defend." } });
  const page = await start(serve(played), { phone: true });
  await page.openGameAt("game-0", side, ply - 1, { practice: true });
  await settle();
  assert.deepEqual([page.board.fen, place(page), row(page)], [at(played, ply), "practice", ["Show answer"]]);
  assert.equal(text(page.$("practice")), "You played " + played.nodes[ply - 1].move_san + " here. Find a better move.");
  assert.deepEqual([badgeText(page), text(page.document.querySelector("#verdict .grade")), marks(page)], ["", "", []]);
  for (const id of ["review-more", "review-graph", "note", "review-lines", "win-chance"]) assert.ok(!page.$(id).shown);
  await page.press("show-answer");
  assert.deepEqual([page.board.fen, badgeText(page), marks(page)], [at(played, ply), "??", []]);
  assert.deepEqual(rows(page), [previous.move_san + "Their blunder" + (side === "white" ? "48%" : "51%") + "A gift.",
    previous.best_san + "Better for them" + (side === "white" ? "47%" : "52%") + "Defend."]);
}

// At the same position, a selected mistake, a lesson and a hidden answer all take precedence over the previous blunder.
for (const [side, line, ply] of reviews) {
  const played = game(side, line, [ply, ply + 4]);
  const own = played.nodes[ply - 1], previous = played.nodes[ply - 2];
  note(played, ply, "A lesson", ["", ["yellow d5"], "Look again."]);
  Object.assign(previous, { classification: "blunder", compare: { played: "A gift.", better: "Defend." } });
  played.session.compare = [{ played: "Too slow.", better: "Take." }];
  played.notes.push({ ply, note: "My idea." });
  played.session.time_view = {
    moves: [{ ply: ply - 2, label: "Fast" }, { ply, label: "Slow" }], checkpoints: [], summary_text: "", bar_cap_seconds: 60,
    rushed_seconds: 10, legend: { scale: "", rushed: "", classes: ["mistake"] },
  };
  const server = serve(played), positions = [];
  const page = await start((url, body) => {
    if (url.startsWith("/api/position/")) positions.push(url);
    return server(url, body);
  }, { phone: true });
  const { $, document } = page;
  const hidden = () => {
    assert.equal(text($("move-badge-layer")), "");
    assert.doesNotMatch(text($("verdict")), /Blunder/);
  };
  await page.openGameAt("game-0", side, ply - 1, { practice: true });
  await settle();
  assert.deepEqual([place(page), row(page), marks(page), $("best-toggle").checked], ["practice", ["Show answer"], [], false]);
  for (const id of ["compare", "verdict", "movelist", "review-graph", "note", "review-lines", "win-chance"]) assert.ok(!$(id).shown);
  hidden();
  await page.press("show-answer");
  hidden();
  await page.press("coach-show");
  shows(page, played, ply, 1, "Done");
  hidden();
  await page.press("coach-close");
  hidden();
  const words = side === "white" ? ["h3Mistake49%Too slow.", "Bb5Better48%Take."] :
    ["Bb7Mistake50%Too slow.", own.best_san + "Better51%Take."];
  const arrows = ["played " + own.move_uci, "green " + own.best_uci];
  assert.deepEqual([rows(page), marks(page), row(page)], [words, arrows, NEXT_MISTAKE]);
  await page.press("compare-played");
  await page.move(own.move_uci);
  assert.deepEqual([page.board.fen, marks(page), chosen(page)], [at(played, ply + 1), [arrows[0]], ["compare-played"]]);
  await page.press("back");
  await page.press("compare-played");
  assert.deepEqual(marks(page), [arrows[0]]);
  await page.press("compare-played");
  assert.deepEqual(marks(page), arrows);
  await page.press("fwd");
  assert.deepEqual([rows(page), marks(page), row(page), badgeText(page), above(page)[3]], [words, [arrows[1]], RETURN, "?", "2 mistakes"]);
  await page.press("compare-played");
  assert.deepEqual(marks(page), [arrows[0]]);
  await page.press("compare-played");
  assert.deepEqual(marks(page), [arrows[1]]);
  await page.press("back");
  hidden();
  assert.deepEqual([above(page)[3], $("note-text").value, $("note-text").getAttribute("aria-label")],
    ["Mistake 1 of 2", "My idea.", side === "white" ? "My note for 5. h3" : "My note for 5… Bb7"]);
  assert.deepEqual($("note-facts").querySelectorAll(".step").map(text), [own.best_san + "=", own.move_san + "="]);
  assert.deepEqual($("mistakes").children.map(li => text(li.querySelector(".move"))), side === "white" ? ["5.h3", "7.Nc3"] : ["5…Bb7", "7…a5"]);
  assert.deepEqual($("scoreboard").querySelectorAll(".chip").map(text), ["0 Blunders", "2 Mistakes", "0 Inaccuracies"]);
  assert.match(above(page)[1], side === "white" ? /80% accuracy/ : /70% accuracy/);
  assert.deepEqual(document.querySelectorAll(".time-bar").map(el => [el.title, el.querySelector(".dot")?.className]),
    [["Fast", undefined], ["Slow", "dot mistake"]]);
  assert.deepEqual(document.querySelectorAll(".graph-legend .dot").map(el => el.className), ["dot inaccuracy", "dot mistake", "dot blunder"]);
  assert.deepEqual($("graph").querySelectorAll(".mark").map(el => el.className), ["mark mistake", "mark mistake"]);
  assert.deepEqual($("graph").querySelectorAll("[data-mi]").map(el => el.dataset.mi), ["0", "1"]);
  for (const key of ["n", "p"]) {
    await page.key(key);
    if (key === "p") await page.press("coach-close");
    assert.equal(above(page)[3], key === "n" ? "Mistake 2 of 2" : "Mistake 1 of 2");
  }
  await page.press("next-mistake");
  assert.equal(page.board.fen, at(played, ply + 4));
  await page.press("prev-mistake");
  assert.equal(page.board.fen, at(played, ply));
  await page.press($("graph").querySelector('[data-mi="1"]'));
  assert.equal(page.board.fen, at(played, ply + 4));
  for (let step = 0; step < 4; step++) await page.key("ArrowLeft");
  assert.deepEqual([page.board.fen, above(page)[3], text($("move-badge-layer"))], [at(played, ply), "2 mistakes", "??"]);
  assert.equal(rows(page)[0], previous.move_san + "Their blunder" + (side === "white" ? "48%" : "51%") + "A gift.");
  const reloaded = await reload(played, page);
  assert.deepEqual([rows(reloaded), row(reloaded), badgeText(reloaded)], [rows(page), RETURN, "??"]);
  await reloaded.press("reset");
  assert.equal(above(reloaded)[3], "Mistake 2 of 2");
  await page.press("compare-better");
  assert.deepEqual([page.board.fen, above(page)[3], badgeText(page)], [previous.fen, "2 mistakes", ""]);
  await page.press("compare-played");
  await page.move(previous.move_uci);
  assert.equal($("note-text").value, "My idea.");
  assert.deepEqual($("note-facts").querySelectorAll(".step").map(text), [own.best_san + "=", own.move_san + "="]);
  assert.deepEqual(positions, [0, 0, 1, 0, 1, 0, 1].map(i => "/api/position/" + i));
  await page.move(own.move_uci);
  assert.deepEqual([marks(page), chosen(page)], [[arrows[1]], []]);
}

// Before a mistake: the move of the game and the better one, each with the player's own chance and the sentence of the server.
{
  const white = game("white", WHITE, [9, 15]);
  white.nodes[8].win_white = 52;
  white.nodes[9].win_white = 7;
  white.nodes[8].classification = "blunder";
  white.session.compare = [{ played: "Black <b>attacks</b> your bishop.", better: "Your bishop goes to b5." }, { played: null, better: null }];
  const page = await start(serve(white));
  await page.open();
  assert.equal(place(page), "compare");
  assert.deepEqual(row(page), NEXT_MISTAKE);
  assert.deepEqual(rows(page), ["h3Blunder7%Black <b>attacks</b> your bishop.", "Bb5Better52%Your bishop goes to b5."]);
  assert.deepEqual(page.document.querySelectorAll("#compare .bar").map(bar), [["52", "7"], ["52", "52"]]);

  // A press leaves only the arrow of that row, a second one brings both back.
  const both = ["played h2h3", "green c4b5"];
  assert.deepEqual([marks(page), chosen(page)], [both, []]);
  for (const [id, arrow] of [["compare-played", both[0]], ["compare-better", both[1]]]) {
    await page.press(id);
    assert.deepEqual([marks(page), chosen(page)], [[arrow], [id]]);
    await page.press(id);
    assert.deepEqual([marks(page), chosen(page)], [both, []]);
  }
  await page.press("compare-played");
  await page.press("compare-better");
  assert.deepEqual([marks(page), chosen(page)], [[both[1]], ["compare-better"]]);
  // The choice ends with the position, and it wins over the switches of the engine.
  await page.turn("threat-toggle");
  await page.pass(1000);
  assert.deepEqual(marks(page), [both[1]]);
  await page.press("compare-better");
  assert.deepEqual(marks(page), [...both, "red a1a2"]);
  assert.match(page.board.shapes[2].customSvg.html, / d="M44\.5 20V/, "thinner than the arrows of the two rows");
  await page.turn("threat-toggle");
  await page.press("compare-better");
  await page.press("next-mistake");
  assert.deepEqual([marks(page), chosen(page)], [["played d2d3", "green a3a4"], []]);

  // Without sentences only the move, the word, the bar and the number are there.
  assert.deepEqual(rows(page), ["d3Mistake55%", "a4Better54%"]);
  assert.equal(page.document.querySelector("#compare .sentence"), null);

  // Show best moves switched off leaves the arrow of the played move.
  await page.turn("best-toggle");
  assert.deepEqual(marks(page), ["played d2d3"]);
  await page.press("compare-played");
  await page.press("compare-played");
  assert.deepEqual([page.$("best-toggle").checked, marks(page)], [false, ["played d2d3"]]);
  await page.press("fwd");
  assert.deepEqual([page.$("best-toggle").checked, marks(page)], [false, []]);
  await page.press("back");
  assert.deepEqual([page.$("best-toggle").checked, marks(page)], [false, ["played d2d3"]]);
}

// Played as Black, the numbers of the server are the other player's. A mate has its own words, and a full or an empty bar.
{
  const black = game("black", BLACK, [10, 14]);
  black.nodes[9].win_white = 30;
  black.nodes[10].win_white = 82;
  black.nodes[13].mate_white = -3;
  black.nodes[14].mate_white = 2;
  black.session.compare = [{ played: "White takes.", better: "You take." }];
  const page = await start(serve(black));
  await page.open();
  assert.deepEqual(rows(page).map(words => words.match(/\d+%/)[0]), ["18%", "70%"]);
  assert.deepEqual(page.document.querySelectorAll("#compare .bar").map(bar), [["70", "18"], ["70", "70"]]);
  await page.press("next-mistake");
  const [, other] = black.session.mistakes;
  assert.deepEqual(rows(page), [`${other.move_san}MistakeMated in 2`, `${other.best_move_san}BetterMate in 3`]);
  assert.equal(page.document.querySelectorAll("#compare .mate").length, 2);
  assert.deepEqual(page.document.querySelectorAll("#compare .bar").map(bar), [["100", "0"], ["100", "100"]]);
}

// The server hears which mistake is on the board, and Line facts explains that one. Without an answer the review goes on.
{
  const white = game("white", WHITE, [9, 15]), server = serve(white);
  white.session.explain[0].best = ["You: castle"];
  white.session.explain[1].played = ["You: pawn to d3", "They: castle"];
  const page = await start((url, body) => url.startsWith("/api/position/") ? new Error("offline") : server(url, body));
  const told = () => [0, 1].map(index => page.asked(`/api/position/${index}`).length);
  await page.open();
  assert.deepEqual([told(), text(page.$("explanations")), page.$("explanations").hidden], [[1, 0], "Better lineYou: castle", false]);
  for (let i = 0; i < 6; i++) await page.press("fwd");
  assert.equal(page.board.fen, at(white, 15));
  assert.ok(page.$("explanations").hidden, "the move on the board is another one");
  await page.press("reset");
  await page.press("next-mistake");
  assert.deepEqual([told(), text(page.$("explanations"))], [[0, 1], "Played lineYou: pawn to d3They: castle"]);
  // They are there again after Back, also behind the mistake.
  await page.press("fwd");
  await page.press("task-back");
  page.history.forward();
  await page.pass(100);
  assert.deepEqual([page.board.fen, text(page.$("explanations"))], [at(white, 16), "Played lineYou: pawn to d3They: castle"]);
}

// Line facts says each thing once, for the mistake under review and for one that the user has stepped to.
{
  const white = game("white", WHITE, [9, 15]);
  white.session.explain[0].best = ["You: castle"];
  white.session.explain[1].played = ["They: castle"];
  const page = await start(serve(white));
  const said = () => page.$("review-lines").children.filter(el => el.shown).map(text).join().match(/(You|They): castle/g);
  await page.open();
  assert.deepEqual(said(), ["You: castle"]);
  for (let i = 0; i < 6; i++) await page.press("fwd");
  assert.deepEqual([page.board.fen, said()], [at(white, 15), ["They: castle"]]);
}

// The better move may stand only in the explanation of the mistake.
{
  const white = game("white", WHITE, [9]);
  Object.assign(white.nodes[8], { best_uci: null, best_san: null });
  const page = await start(serve(white));
  await page.open();
  assert.deepEqual([rows(page)[1], marks(page)], ["Bb5Better48%", ["played h2h3", "green c4b5"]]);
}

// No second row without a better move, or when the move of the game was the best one.
for (const better of [{ best_san: null }, { best_uci: null, best_san: "Bb5" }, { best_uci: "h2h3", best_san: "h3" }]) {
  const white = game("white", WHITE, [9]);
  Object.assign(white.nodes[8], better);
  white.session.mistakes[0].best_move_san = better.best_san;
  white.session.explain = [];
  const page = await start(serve(white));
  await page.open();
  assert.deepEqual(rows(page), ["h3Mistake49%"]);
  assert.deepEqual(marks(page), ["played h2h3"]);
  assert.doesNotMatch(text(page.$("review-now")), /null/);
}

// Nor does the better move of the mistake before stay there.
{
  const white = game("white", WHITE, [9, 15]);
  Object.assign(white.nodes[14], { best_uci: "d2d3", best_san: "d3" });
  const page = await start(serve(white));
  await page.open();
  assert.deepEqual(rows(page), ["h3Mistake49%", "Bb5Better48%"]);
  await page.press("next-mistake");
  assert.deepEqual(rows(page), ["d3Mistake55%"]);
}

// An arrow to a piece stops in front of it. A mark on one square is a ring with an edge around it.
{
  const page = await start(serve(note(game("white", WHITE, [9]), 9, "Look at f7", ["", ["green c4f7", "red c4d5", "yellow e5"], "Look."])));
  await page.open();
  assert.deepEqual(marks(page), ["green c4f7", "red c4d5", "yellow e5"]);
  const [taking, going, ring] = Array.from(page.board.shapes, ({ customSvg }) => customSvg.html);
  assert.deepEqual([taking, going].map(path => Math.round(path.match(/L50 (\S+?)L/)[1])), [-338, -91]);
  assert.deepEqual(ring.match(/ring \w+/g), ["ring edge", "ring yellow"]);
}

// The arrows and the icons point along the move, whichever side is at the bottom. The mark of a move stays with its square.
{
  const page = await start(serve(game("white", WHITE, [9])), { phone: true });
  await page.open();
  const turn = words => Math.round(words.match(/rotate\((-?[\d.]+)/)[1]);
  const turned = () => Array.from(page.board.shapes, ({ customSvg }) => turn(customSvg.html));
  const icons = row => page.document.querySelectorAll(row + " path").map(path => turn(path.getAttribute("transform")));
  assert.deepEqual([turned(), icons("#compare")], [[0, -45], [0, -45]]);
  // The tip ends in the middle of an empty square (one square is 100, its middle 50), and the head stands behind it.
  const heads = Array.from(page.board.shapes, ({ customSvg }) => customSvg.html.match(/V(\S+?)H33L50 (\S+?)L/).slice(1).map(Math.round));
  assert.deepEqual(heads, [[-20, -50], [-61, -91]]);
  await page.key("f");
  assert.deepEqual([turned(), icons("#compare")], [[180, 135], [180, 135]]);

  await page.press("back");
  const badge = () => page.$("move-badge-layer").children.map(({ className, style }) => [className, style.left, style.top]);
  assert.deepEqual([icons("#compare-played"), badge()], [[135], [["move-badge good", "62.5%", "37.5%"]]]);
  await page.key("f");
  assert.deepEqual([icons("#compare-played"), badge()], [[-45], [["move-badge good", "25%", "50%"]]]);
  // An ungraded move has none, and the badge of a tried move waits for the engine.
  await page.press("back");
  assert.deepEqual(badge(), []);
  const evaluated = page.hold("/api/evaluate");
  await page.move("d2d4");
  assert.deepEqual([badge()[0][0], text(page.$("move-badge-layer"))], ["move-badge pending", "…"]);
  await evaluated();
  assert.deepEqual([badge()[0][0], text(page.$("move-badge-layer"))], ["move-badge good", "✓"]);
}

// A good move and an ungraded one. The way back is Return.
{
  const white = game("white", WHITE, [9, 15]);
  const page = await start(serve(white));
  await page.open();
  await page.press("back");
  assert.deepEqual([place(page), rows(page)[0]], ["compare", "Bc4Good47%"]);
  assert.deepEqual(row(page), RETURN);
  // The laptop has room for the word and needs no mark on the board.
  assert.equal(page.$("move-badge-layer").children.length, 0);
  // An ungraded move of the opponent has no word.
  await page.press("back");
  assert.equal(text(page.$("verdict")), "a6Win chance46%");
  assert.equal(page.document.querySelector("#verdict .grade").className, "grade ");
  await page.key("ArrowUp");
  assert.equal(text(page.$("verdict")), "StartWin chance40%");
  assert.deepEqual(row(page), ["Previous (off)", "Next", "Return"]);
  await page.press("reset");
  assert.equal(page.board.fen, at(white, 9));
  assert.deepEqual([place(page), row(page)], ["compare", NEXT_MISTAKE]);
}

// Behind a mistake of the player, the board stands after the move. The same two rows are there, and the arrow of the better move. The move
// of the game has its colour on the squares and needs none.
for (const [side, line, ply, reply] of [["white", WHITE, 9, "d7d6"], ["black", BLACK, 10, "f1d3"]]) {
  const own = game(side, line, [ply, ply + 4]), [, other] = own.session.mistakes;
  const { move_uci, best_uci } = own.nodes[ply - 1], better = "green " + best_uci;
  own.nodes[ply].win_white = side === "white" ? 7 : 93;
  own.session.compare = [{ played: "They attack.", better: "You are safe." }];
  const page = await start(serve(own));
  await page.open();
  const told = [rows(page), page.document.querySelectorAll("#compare .bar").map(bar)];
  await page.press("fwd");
  assert.deepEqual([page.board.fen, place(page), row(page)], [at(own, ply + 1), "compare", RETURN]);
  assert.deepEqual([rows(page), page.document.querySelectorAll("#compare .bar").map(bar)], told);
  assert.deepEqual([marks(page), chosen(page), page.$("best-toggle").checked], [[better], [], true]);
  for (const [id, arrow] of [["compare-played", "played " + move_uci], ["compare-better", better]]) {
    await page.press(id);
    assert.deepEqual([marks(page), chosen(page)], [[arrow], [id]]);
    await page.press(id);
    assert.deepEqual([marks(page), chosen(page)], [[better], []]);
  }

  // The next two moves have no arrows, even when they have two rows.
  for (const panel of ["verdict", "compare"]) {
    await page.press("fwd");
    assert.deepEqual([place(page), marks(page), page.$("best-toggle").checked], [panel, [], false]);
  }
  for (let step = 0; step < 2; step++) await page.press("back");
  assert.deepEqual([place(page), marks(page)], ["compare", [better]]);
  const evaluated = page.hold("/api/evaluate");
  await page.move(reply);
  assert.deepEqual([place(page), marks(page), page.$("best-toggle").checked], ["verdict", [], false]);
  await evaluated();
  assert.deepEqual([place(page), marks(page)], ["verdict", ["red h8h1"]]);
  await page.press("reset");
  assert.deepEqual([place(page), marks(page)], ["compare", [better]]);

  // The other mistake has them too, without being chosen.
  for (let step = 0; step < 4; step++) await page.press("fwd");
  assert.deepEqual([page.board.fen, place(page), row(page)], [at(own, ply + 5), "compare", RETURN]);
  assert.deepEqual(rows(page).map(words => words.match(/^(.+?)(Mistake|Better)/)[1]), [other.move_san, other.best_move_san]);
  assert.deepEqual(marks(page), ["green " + own.nodes[ply + 3].best_uci]);
}

// Opened behind a mistake, without a chosen one: the next one is ahead. When the move of the game was the best one there is no other to show.
{
  const white = game("white", WHITE, [9, 15]);
  const page = await start(serve(white));
  await page.openGameAt("game-0", "white", 9);
  await settle();
  assert.deepEqual([page.board.fen, place(page), row(page), marks(page)], [at(white, 10), "compare", NEXT_MISTAKE, ["green c4b5"]]);
  white.nodes[8].best_uci = white.nodes[8].move_uci;
  await page.press("task-back");
  await page.openGameAt("game-0", "white", 9);
  await settle();
  assert.deepEqual([place(page), rows(page).length, marks(page)], ["compare", 1, []]);
}

// The switch works there as at the mistake: turned off by hand, the green arrow stays away until it is turned on again. The engine is not
// asked for the best reply of the opponent, because a green arrow for that move would look like the better move.
{
  const white = game("white", WHITE, [9]);
  const page = await start(serve(white));
  await page.open();
  await page.press("fwd");
  for (const turn of [() => page.turn("best-toggle"), () => page.key("l")]) {
    await turn();
    assert.deepEqual([page.$("best-toggle").checked, marks(page), place(page)], [false, [], "compare"]);
    await page.press("back");
    assert.deepEqual(marks(page), ["played h2h3"]);
    await page.press("fwd");
    assert.deepEqual(marks(page), []);
    await turn();
    await page.pass(1000);
    assert.deepEqual([page.$("best-toggle").checked, marks(page)], [true, ["green c4b5"]]);
    assert.equal(engine(page)[1], 0);
  }
  await page.press("fwd");
  await page.pass(1000);
  assert.ok(engine(page)[1] > 0, "the next position has its best moves");
  await page.press("back");
  assert.deepEqual(marks(page), ["green c4b5"]);
  await page.press("back");
  await page.pass(1000);
  assert.ok(engine(page)[1] > 0, "and so has the position in front of the mistake");

  // The threats are a switch of their own.
  await page.press("fwd");
  await page.turn("threat-toggle");
  await page.pass(1000);
  assert.deepEqual(marks(page), ["green c4b5", "red a1a2"]);
  await page.turn("best-toggle");
  await page.pass(1000);
  assert.deepEqual(marks(page), ["red a1a2"]);
}

// A coach's note that is opened from there shows its own arrows, and leaves the better move when it is closed.
{
  const white = lesson();
  const page = await start(serve(white), { still: true });
  await page.open();
  const note = [place(page), box(page), marks(page), page.$("best-toggle").checked];
  await page.press("coach-close");
  await page.press("fwd");
  assert.deepEqual([page.board.fen, place(page), marks(page)], [at(white, 10), "compare", ["green c4b5"]]);
  await page.press("coach-show");
  assert.deepEqual([place(page), box(page), marks(page), page.$("best-toggle").checked], note);
  await page.press("coach-close");
  assert.deepEqual([page.board.fen, place(page), marks(page)], [at(white, 9), "compare", ["played h2h3", "green c4b5"]]);
}

// A move tried by hand: its word, the player's chance and the best answer. Back to the game leads to the mistake.
{
  const white = game("white", WHITE, [9, 15]), server = serve(white);
  const verdict = { refutation_line_san: ["Nd4", "c3"] };
  let answer = "Black's <b>knight</b> goes to d4.";
  const page = await start((url, body) => {
    const res = server(url, body);
    return url === "/api/evaluate" ? { move: { ...res.move, ...verdict }, answer, shapes: res.shapes } : res;
  });
  await page.open();
  const evaluated = page.hold("/api/evaluate");
  await page.move("e1g1");
  assert.deepEqual([place(page), text(page.$("verdict")), row(page)], ["verdict", "O-OEvaluating…", LINE]);
  await evaluated();
  assert.equal(text(page.$("verdict")), "O-OGoodWin chance52%Best reply Nd4 Black's <b>knight</b> goes to d4.");
  assert.deepEqual(bar(page.document.querySelector("#verdict .bar")), ["52", "52"]);
  assert.deepEqual(marks(page), ["red h8h1"]);

  // The sentence may name the reply itself, and an older server has no sentence.
  for (const [sentence, words] of [["Black's best answer is 5…Nd4.", "Black's best answer is 5…Nd4."], [null, "Best reply Nd4"]]) {
    await page.press("reset");
    assert.deepEqual([place(page), row(page)], ["compare", NEXT_MISTAKE]);
    answer = sentence;
    await page.move("e1g1");
    assert.equal(text(page.$("verdict")), "O-OGoodWin chance52%" + words);
  }

  // The move of the opponent: still the player's chance. One step back, the engine is asked, and it answers for Black. The arrow of the
  // reply to that move is gone with it.
  await page.move("d7d6");
  assert.equal(text(page.$("verdict")), "d6GoodWin chance48%Best reply Nd4");
  assert.deepEqual([chance(page), marks(page)], ["Win chance 48%", ["red h8h1"]]);
  const asked = page.hold("/api/best-move");
  await page.press("back");
  assert.deepEqual([text(page.$("verdict")), marks(page)], ["O-O", []]);
  await asked();
  assert.equal(text(page.$("verdict")), "O-OWin chance29%");
}

// Back at the mistake nothing of the tried move is left: not its red arrow, and no answer or failure that comes late. The switch of the
// best moves is off while the move is on the board, because their arrows are not there.
{
  const white = game("white", WHITE, [9, 15]), server = serve(white);
  let fails = false;
  const page = await start((url, body) => url === "/api/evaluate" && fails ? { error: "busy" } : server(url, body));
  const stands = () => [page.board.fen, place(page), marks(page), chance(page), page.$("best-toggle").checked];
  const mistake = [at(white, 9), "compare", ["played h2h3", "green c4b5"], "Win chance 48%", true];
  await page.open();
  assert.deepEqual(stands(), mistake);
  await page.move("e1g1");
  assert.deepEqual(stands(), [at(white, 9, "O-O"), "verdict", ["red h8h1"], "Win chance 52%", false]);
  await page.press("reset");
  assert.deepEqual(stands(), mistake);
  for (fails of [false, true]) {
    const late = page.hold("/api/evaluate");
    await page.move("e1g1");
    await page.press("reset");
    await late();
    assert.deepEqual(stands(), mistake, fails ? "a late failure" : "a late answer");
  }
}

// A tried move that leads to mate says it in the words of the moves of the game. The number of the server is that of the side that moved.
for (const [side, line, ply, tries] of [
  ["white", WHITE, 9, [
    ["e1g1", 0, -3, "Mated in 3", "Black mates in 3"], ["d7d6", 100, 4, "Mated in 4", "Black mates in 4"],
    ["f1e1", 100, 2, "Mate in 2", "White mates in 2"],
  ]],
  ["black", BLACK, 10, [
    ["g8f6", 0, -1, "Mated in 1", "White mates in 1"], ["f1d3", 0, -5, "Mate in 5", "Black mates in 5"],
    ["e8g8", 52, null, "Win chance 52%", "Win chance · White 48% · Black 52%"],
  ]],
]) {
  const server = serve(game(side, line, [ply]));
  let leads;
  const page = await start((url, body) => {
    const res = server(url, body);
    return url === "/api/evaluate" ? { move: { ...res.move, ...leads } } : res;
  });
  await page.open();
  for (const [uci, win_after, mate_after, words, both] of tries) {
    leads = { win_after, mate_after };
    await page.move(uci);
    assert.deepEqual([chance(page), text(page.$("evaluation"))], [words, both]);
    assert.equal(text(page.document.querySelector("#verdict strong")), words.replace("Win chance ", ""));
  }
}

// A move that ends the game has a sentence of its own and no best reply. Without the sentence nothing stands there.
{
  const server = serve(game("white",
    "1. e3 a5 2. Qh5 Ra6 3. Qxa5 h5 4. h4 Rah6 5. Qxc7 f6 6. Qxd7+ Kf7 7. Qxb7 Qd3 8. Qxb8 Qh7 9. Qxc8 Kg6 10. a3", [19]));
  let answer = "Stalemate: Black has no move left, so the game is a draw.";
  const page = await start((url, body) => url === "/api/evaluate" ? { ...server(url, body), answer } : server(url, body));
  await page.open();
  await page.move("c8e6");
  assert.ok(new Chess(page.board.fen).isStalemate());
  assert.equal(text(page.$("verdict")), "Qe6GoodWin chance52%" + answer);
  await page.press("reset");
  answer = null;
  await page.move("c8e6");
  assert.deepEqual([text(page.$("verdict")), page.document.querySelector("#verdict p")], ["Qe6GoodWin chance52%", null]);
}

// Back to the game leads to the place where the trying began, and from there Return leads to the mistake.
{
  const white = game("white", WHITE, [9, 15]);
  const page = await start(serve(white));
  await page.open();
  for (let step = 0; step < 3; step++) await page.press("fwd");
  await page.move("d7d6");
  await page.move("e1g1");
  assert.deepEqual([page.board.fen, row(page)], [at(white, 12, "d6 O-O"), LINE]);
  await page.press("reset");
  assert.deepEqual([page.board.fen, place(page), row(page)], [at(white, 12), "compare", RETURN]);
  await page.press("reset");
  assert.deepEqual([page.board.fen, place(page), row(page)], [at(white, 9), "compare", NEXT_MISTAKE]);
}

// Without a chosen mistake, as after a game was opened at another move, the next one is the first whose move is still ahead of the board,
// and the previous one the last before it. A way that leads nowhere is off, and its key does nothing.
{
  const white = game("white", WHITE, [5, 9, 15]);
  const page = await start(serve(white));
  const openAt = async (node, options) => {
    await page.openGameAt("game-0", "white", node, options);
    await settle();
  };
  const off = () => ["prev-mistake", "next-mistake"].map(id => page.$(id).disabled);
  for (const [node, before, ahead] of [[2, null, 5], [6, 5, 9], [12, 9, 15], [16, 15, null]]) {
    for (const [id, key, ply] of [["prev-mistake", "p", before], ["next-mistake", "n", ahead]]) {
      await openAt(node);
      assert.deepEqual([off(), row(page)], [[!before, !ahead], ahead ? NEXT_MISTAKE : LAST_MISTAKE]);
      await page.key(key);
      assert.equal(page.board.fen, at(white, ply ?? node + 1), `${key} from node ${node}`);
      if (!ply) continue;
      await openAt(node);
      await page.press(id);
      assert.deepEqual([page.board.fen, place(page)], [at(white, ply), "compare"], `${id} from node ${node}`);
    }
  }
  // The user can stand in front of the move of a mistake without having chosen it. Then it is the next one.
  for (const [key, ply] of [["n", 9], ["p", 5]]) {
    await openAt(6);
    for (let step = 0; step < 2; step++) await page.press("fwd");
    assert.deepEqual([page.board.fen, above(page)[3]], [at(white, 9), "3 mistakes"]);
    await page.key(key);
    assert.deepEqual([page.board.fen, place(page)], [at(white, ply), "compare"], key);
  }

  // From a chosen mistake they go to the ones beside it in the list, wherever the board is.
  for (const [key, ply, away, back] of [["n", 15, "ArrowDown", "ArrowUp"], ["p", 5, "ArrowUp", "ArrowDown"]]) {
    await openAt(8);
    await page.key(away);
    assert.deepEqual(off(), [false, false]);
    await page.key(key);
    assert.equal(page.board.fen, at(white, ply), key);
    await page.key(back);
    const { fen } = page.board;
    assert.notEqual(fen, at(white, ply));
    assert.deepEqual(off(), [ply === 5, ply === 15]);
    await page.key(key);
    assert.equal(page.board.fen, fen, key);
  }

  // As a puzzle there is no way to another one.
  await openAt(8, { practice: true });
  assert.deepEqual(off(), [true, true]);
  for (const key of ["n", "p"]) await page.key(key);
  assert.deepEqual([page.board.fen, place(page)], [at(white, 9), "practice"]);
}

// The line facts of a tried move stand in front of those of the game, and go away with the move.
{
  const step = (uci, san) => ({ uci, san, material: 0 });
  const facts = {
    game_move: { move_san: "h3", win_after: 49 }, best_line: [step("b7b5", "b5")], played_line: [step("d7d6", "d6"), step("e1g1", "O-O")],
  };
  const server = serve(lesson());
  const page = await start((url, body) => url === "/api/evaluate" ? { ...server(url, body), facts } : server(url, body), { still: true });
  const tried = () => text(page.$("tried-facts"));
  await page.open();
  await page.press("coach-close");
  const play = async () => {
    await page.move("h2h4");
    await page.move("d7d6");
    assert.match(tried(), /^In the game: h3 — win 49%d6 — win 55% → 52% · best was Kd7Best lineb5.*After d6d6.*O-O/);
    assert.ok(page.$("review-lines").shown);
  };
  for (const [leave, home] of [["coach-show", "coach-close"], ["back", "reset"], ["reset"]]) {
    await play();
    await page.press(leave);
    assert.equal(tried(), "", leave);
    if (home) await page.press(home);
  }
  await play();
  const evaluated = page.hold("/api/evaluate");
  await page.move("d2d4");
  assert.equal(tried(), "");
  await evaluated();
  assert.match(tried(), /^In the game: h3 — win 49%d4 — win/);

  // A step of them moves the board and leaves them there. Its number comes from the engine.
  await page.press("reset");
  await play();
  const asked = page.hold("/api/best-move");
  await page.press(page.$("tried-facts").querySelectorAll(".step")[2]);
  assert.equal(text(page.$("verdict")), "O-O");
  await asked();
  assert.equal(text(page.$("verdict")), "O-OWin chance29%");
  assert.match(tried(), /^In the game: h3/);
}

// They have their place, too, where the game has no move of the player: Black tries one from the start. Without facts it stays empty.
for (const facts of [null, { game_move: null, best_line: [], played_line: [{ uci: "e2e4", san: "e4", material: 0 }] }]) {
  const server = serve(game("black", BLACK, [10]));
  const page = await start((url, body) => url === "/api/evaluate" ? { ...server(url, body), facts } : server(url, body));
  await page.open();
  await page.key("ArrowUp");
  const shown = () => ["note", "review-lines"].filter(id => page.$(id).shown);
  assert.deepEqual(shown(), []);
  await page.move("e2e4");
  assert.deepEqual(shown(), facts ? ["review-lines"] : []);
  assert.match(text(page.$("tried-facts")), facts ? /After e4/ : /^$/);
}

// The best move is called best only when it is the engine's own.
for (const [own, word] of [[true, "Best"], [false, "Good"]]) {
  const server = serve(game("white", WHITE, [9]));
  const page = await start((url, body) => {
    const res = server(url, body);
    return url === "/api/evaluate" ? { move: { ...res.move, classification: "best", is_engine_best: own } } : res;
  });
  await page.open();
  await page.move("e1g1");
  assert.equal(text(page.$("verdict")), `O-O${word}Win chance52%`);
}

// The engine may fail on a tried move: the page says so, and the way back is there.
{
  const server = serve(game("white", WHITE, [9]));
  const page = await start((url, body) => url === "/api/evaluate" ? { error: "busy" } : server(url, body));
  await page.open();
  await page.move("e1g1");
  assert.equal(text(page.$("verdict")), "Couldn't evaluate that move — the engine may be busy or restarting. Try again.");
  assert.deepEqual([place(page), row(page), chance(page)], ["verdict", LINE, ""]);
  await page.press("reset");
  assert.equal(place(page), "compare");
  await page.press("back");
  assert.equal(rows(page)[0], "Bc4Good47%");
}

// An answer with an error status is no judgement, whatever it says.
{
  const server = serve(game("white", WHITE, [9]));
  const page = await start((url, body) => url === "/api/evaluate" ? new Failure(server(url, body)) : server(url, body));
  await page.open();
  await page.move("e1g1");
  assert.match(text(page.$("verdict")), /^Couldn't evaluate that move/);
  assert.deepEqual([marks(page), chance(page)], [[], ""]);
}

// While the analysis runs the moves can be stepped through. Then the page goes to the first mistake, or stays with the user who moved.
for (const moved of [false, true]) {
  const white = game("white", WHITE, [9, 15]), server = serve(white);
  let status = { status: "pending", done: 0, total: 18 };
  const page = await start((url, body) => {
    const res = server(url, body);
    return ["/api/analyze", "/api/analysis-status"].includes(url) ? structuredClone(status) : res;
  });
  const analysed = page.hold("/api/analyze");
  await page.open();
  const progress = () => [text(page.$("analysis-progress")), page.$("analysis-progress-fill").classList.contains("indeterminate")];
  assert.deepEqual(progress(), ["Analyzing… estimating time You can already step through the game.", true]);
  await analysed();
  assert.deepEqual([place(page), row(page)], ["analysis-progress", ["Previous (off)", "Next"]]);
  Object.assign(status, { done: 9, eta_seconds: 7 });
  await page.pass(1500);
  assert.deepEqual(progress(), ["Analyzing… 50% · ~7s left You can already step through the game.", false]);
  assert.equal(page.document.querySelector("#graph .series").getAttribute("points"), "");
  if (moved) {
    await page.press("fwd");
    assert.equal(page.board.fen, at(white, 2));
    assert.deepEqual([place(page), row(page)], ["analysis-progress", ["Previous", "Next"]]);
  }
  status = { status: "ready" };
  await page.pass(3000);
  assert.equal(page.board.fen, at(white, moved ? 2 : 9));
  assert.deepEqual([place(page), row(page)], ["compare", NEXT_MISTAKE]);
  assert.equal(rows(page)[0], moved ? "e4Good41%" : "h3Mistake49%");
}

// Where the user went while the analysis was running is the place to come back to, and Next mistake goes on from there.
{
  const white = game("white", WHITE, [5, 15]);
  const page = await start(serve(white));
  const analysed = page.hold("/api/analyze");
  await page.open();
  for (let move = 0; move < 7; move++) await page.press("fwd");
  await analysed();
  assert.deepEqual([page.board.fen, place(page), row(page)], [at(white, 8), "compare", NEXT_MISTAKE]);
  await page.press("fwd");
  await page.press("reset");
  assert.equal(page.board.fen, at(white, 8));
  await page.press("next-mistake");
  assert.equal(page.board.fen, at(white, 15));
}

// The analysis fails: the words of the server, and Retry asks once more. The moves can be stepped through.
for (const [error, words] of [["The engine <b>stopped</b>.", "The engine <b>stopped</b>."], [undefined, "Analysis failed."]]) {
  const white = game("white", WHITE, [9]), server = serve(white);
  let fails = true;
  const page = await start((url, body) => {
    const res = server(url, body);
    return url === "/api/analyze" && fails ? { status: "error", error } : res;
  });
  await page.open();
  assert.deepEqual([place(page), row(page)], ["analysis-error", ["Previous (off)", "Next", "Retry"]]);
  assert.equal(text(page.$("analysis-error")), words + " You can still step through the moves.");
  assert.equal(page.$("mistakes").children.length, 0);
  assert.deepEqual(above(page), ["Game review", "Ann vs Ben", "Start", "", ""]);
  await page.press("fwd");
  assert.deepEqual([page.board.fen, place(page)], [at(white, 2), "analysis-error"]);
  fails = false;
  await page.press("review-retry");
  assert.equal(page.board.fen, at(white, 9));
  assert.deepEqual([place(page), row(page)], ["compare", LAST_MISTAKE]);
}

// Moves can be tried while the analysis runs, and Back to the game leads to where that began. When it fails then, the error and Retry come
// first, and ‹ still takes the tried moves back.
{
  const white = game("white", WHITE, [9]), server = serve(white);
  let fails = true;
  const page = await start((url, body) => url === "/api/analyze" && fails ? { status: "error", error: "It stopped." } : server(url, body));
  const failed = page.hold("/api/analyze");
  const tryMoves = async () => { for (const uci of ["g8f6", "b1c3"]) await page.move(uci); };
  await page.open();
  await page.press("fwd");
  await tryMoves();
  assert.deepEqual([place(page), row(page)], ["verdict", LINE]);
  await page.press("reset");
  assert.deepEqual([page.board.fen, place(page), row(page)], [at(white, 2), "analysis-progress", ["Previous", "Next"]]);
  await tryMoves();
  await failed();
  assert.match(text(page.$("analysis-error")), /^It stopped\./);
  for (const [line, next] of [["Nf6 Nc3", "Next (off)"], ["Nf6", "Next (off)"], ["", "Next"]]) {
    assert.deepEqual([page.board.fen, place(page), row(page)], [at(white, 2, line), "analysis-error", ["Previous", next, "Retry"]]);
    if (line) await page.press("back");
  }
  await tryMoves();
  fails = false;
  await page.press("review-retry");
  assert.deepEqual([page.board.fen, place(page)], [at(white, 9), "compare"]);
}

// A mistake that is opened as a puzzle shows no board before the analysis is there: progress, failure and Retry stand above it.
{
  const white = game("white", WHITE, [9]), server = serve(white);
  let status = { status: "pending", done: 9, total: 18, eta_seconds: 7 };
  const page = await start((url, body) => {
    const res = server(url, body);
    return ["/api/analyze", "/api/analysis-status"].includes(url) ? structuredClone(status) : res;
  });
  await page.openGameAt("game-0", "white", 8, { practice: true });
  await page.pass(1500);
  assert.deepEqual([page.$("workspace").inert, text(page.$("route-message"))], [true, "Analyzing… 50% · ~7s left"]);
  status = { status: "error", error: "The engine <b>stopped</b>." };
  await page.pass(1500);
  assert.deepEqual([page.$("workspace").inert, text(page.$("route-message"))], [true, "The engine <b>stopped</b>. Retry"]);
  assert.deepEqual(above(page).slice(0, 2), ["Game review", "Analysis failed"]);
  status = { status: "ready" };
  await page.press(page.$("route-message").querySelector("button"));
  await page.pass(1500);
  assert.deepEqual([page.$("workspace").inert, text(page.$("route-message")), place(page)], [false, "", "practice"]);
}

// Nor can a move be made on that board before.
{
  const server = serve(game("white", WHITE, [9]));
  const page = await start((url, body) => url === "/api/analyze" ? { status: "analyzing" } : server(url, body));
  await page.openGameAt("game-0", "white", 8, { practice: true });
  await settle();
  const { fen } = page.board;
  assert.ok(page.$("workspace").inert);
  await page.move("d2d4");
  assert.deepEqual([page.board.fen, engine(page)], [fen, [0, 0, 0, 0]]);
}

// The bar shows how far the analysis is. The engine has no time for arrows until it is there or has failed: their keys do nothing, and
// their switches cannot be pressed.
for (const end of ["ready", "error"]) {
  const server = serve(game("white", WHITE, [9]));
  let status = { status: "pending", done: 9, total: 18, eta_seconds: 7 };
  const page = await start((url, body) => ["/api/analyze", "/api/analysis-status"].includes(url) ? status : server(url, body));
  const switches = name => ["best-toggle", "threat-toggle"].map(id => page.$(id)[name]);
  await page.open();
  await page.pass(1000);
  assert.equal(page.$("analysis-progress-fill").style.width, "50%");
  for (const key of ["l", "t"]) await page.key(key);
  await page.pass(1000);
  assert.deepEqual([switches("checked"), switches("disabled"), engine(page)], [[false, false], [true, true], [0, 0, 0, 0]]);
  status = { status: end };
  await page.pass(1000);
  assert.deepEqual([place(page), switches("disabled")], [end === "ready" ? "compare" : "analysis-error", [false, false]]);
}

// Several games pasted at once: the line says which of them is analysed.
{
  const white = game("white", WHITE, [9]), black = game("black", BLACK, [10]), server = serve(white, black);
  const status = { status: "pending", current_game: 1, total_games: 2, done: 9, total: 18, eta_seconds: 7 };
  const page = await start((url, body) => url === "/api/analyze-batch" ? { total_games: 2, first_pgn: white.pgn, first_side: "white" } :
    url === "/api/analysis-status" ? status : server(url, body));
  await page.press("tab-games");
  await page.press("games-add");
  page.$("paste-pgn").value = white.pgn + "\n\n" + black.pgn;
  page.$("paste-form").fire("submit");
  for (const number of [1, 2]) {
    status.current_game = number;
    await page.pass(1000);
    assert.equal(text(page.$("analysis-progress-label")), `Game ${number} of 2 · Analyzing… 50% · ~7s left`);
  }
}

// A game that was opened at a move goes there after a failure and Retry too.
{
  const white = game("white", WHITE, [9, 15]), server = serve(white);
  let fails = true;
  const page = await start((url, body) => url === "/api/analyze" && fails ? { status: "error" } : server(url, body));
  await page.openGameAt("game-0", "white", 12);
  await settle();
  assert.equal(place(page), "analysis-error");
  fails = false;
  await page.press("review-retry");
  assert.deepEqual([page.board.fen, place(page)], [at(white, 13), "verdict"]);
}

// A game without mistakes says so, and has no big button. Away from its start the move under the board has its word.
{
  const white = game("white", WHITE, []);
  const page = await start(serve(white));
  await page.open();
  assert.deepEqual([place(page), row(page)], ["no-mistakes", ["Previous (off)", "Next"]]);
  assert.match(text(page.$("no-mistakes")), /^No mistakes/);
  await page.press("fwd");
  assert.deepEqual([place(page), row(page)], ["compare", RETURN]);
}

// As a puzzle: nothing on the page tells the answer before a move or Show answer. A failed evaluation does not tell it either.
{
  const white = lesson(), server = serve(white);
  let fails = true;
  const page = await start((url, body) => url === "/api/evaluate" && fails ? { error: "busy" } : server(url, body));
  await page.openGameAt("game-0", "white", 8, { practice: true });
  await settle();
  const told = ["compare", "win-chance", "review-graph", "review-more", "review-lines", "note", "coach-lesson", "coach-show", "coach-excerpt"];
  const shownNow = () => told.filter(id => page.$(id).shown);
  for (let tries = 0; tries < 2; tries++) {
    assert.deepEqual([place(page), row(page), shownNow(), marks(page)], ["practice", ["Show answer"], [], []]);
    assert.equal(text(page.$("practice")), "You played h3 here. Find a better move.");
    assert.equal(page.document.querySelector("#graph .mark"), null);
    await page.move("e1g1");
    assert.deepEqual([place(page), row(page), shownNow()], ["verdict", LINE, []]);
    assert.match(text(page.$("verdict")), /^Couldn't evaluate that move/);
    await page.press("reset");
  }
  fails = false;
  await page.move("e1g1");
  assert.deepEqual(shownNow(), ["win-chance", "review-graph", "review-more", "review-lines", "note", "coach-lesson", "coach-show"]);
  assert.equal(page.document.querySelectorAll("#graph .mark").length, 2);
  await page.press("reset");
  assert.equal(place(page), "compare");
}

// Before the answer is there no key and no swipe leads away from the puzzle or to the other mistake, and none turns on the arrows of the
// engine. Show answer then stands at this mistake, with the arrows of its two moves.
{
  const white = game("white", WHITE, [9, 15]);
  const page = await start(serve(white));
  const switches = () => [page.$("best-toggle").checked, page.$("threat-toggle").checked];
  for (const [node, mistake, other, arrows] of [[8, 0, "n", ["played h2h3", "green c4b5"]], [14, 1, "p", ["played d2d3", "green a3a4"]]]) {
    await page.openGameAt("game-0", "white", node, { practice: true });
    await settle();
    const keys = ["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", " ", "l", "t", other].map(key => [key, () => page.key(key)]);
    for (const [name, go] of [...keys, ["back", () => page.swipe(80)], ["on", () => page.swipe(-80)]]) {
      await go();
      assert.deepEqual([page.board.fen, place(page), row(page)], [at(white, node + 1), "practice", ["Show answer"]], name);
      assert.deepEqual(switches(), [false, false], name);
    }
    await page.press("show-answer");
    await page.pass(1000);
    assert.deepEqual([page.board.fen, place(page), above(page)[3]], [at(white, node + 1), "compare", `Mistake ${mistake + 1} of 2`]);
    assert.deepEqual([marks(page), switches(), engine(page)], [arrows, [true, false], [0, 0, 0, 0]]);
    await page.press("task-back");
  }
}

// What the page hides until then does nothing either: the switches would make the engine look for the better move, and a line of the
// facts that is left from the review before would show it.
{
  const white = game("white", WHITE, [9]);
  const page = await start(serve(white));
  const line = () => page.$("note-facts").querySelector(".step");
  await page.open();
  assert.ok(line().shown);
  await page.press("task-back");
  await page.openGameAt("game-0", "white", 8, { practice: true });
  await settle();
  await page.turn("best-toggle");
  await page.turn("threat-toggle");
  await page.pass(1000);
  assert.deepEqual(engine(page), [0, 0, 0, 0]);
  assert.equal(line().shown, false);
  line().click();
  await settle();
  assert.deepEqual([page.board.fen, place(page), marks(page)], [at(white, 9), "practice", []]);
}

// One try at a time: a second move while the first one is judged is taken back, and the answer is the one to the first.
{
  const white = game("white", WHITE, [9]);
  const page = await start(serve(white));
  await page.openGameAt("game-0", "white", 8, { practice: true });
  await settle();
  const arrive = page.hold("/api/evaluate");
  await page.move("e1g1");
  // The board has moved the piece before it tells the page.
  page.board.fen = at(white, 9, "O-O d6");
  await page.move("d7d6");
  assert.deepEqual([page.board.fen, text(page.$("verdict"))], [at(white, 9, "O-O"), "O-OEvaluating…"]);
  await arrive();
  assert.equal(text(page.$("verdict")), "O-OGoodWin chance52%");
  assert.deepEqual(engine(page), [0, 0, 0, 1]);
}

// While the move in the puzzle is judged no mark stands on the board of the phone. The mark comes with the answer.
{
  const page = await start(serve(lesson()), { phone: true });
  await page.openGameAt("game-0", "white", 8, { practice: true });
  await settle();
  const arrive = page.hold("/api/evaluate");
  await page.move("e1g1");
  assert.deepEqual([place(page), page.$("move-badge-layer").children.length], ["verdict", 0]);
  await arrive();
  assert.equal(page.$("move-badge-layer").children.length, 1);
}

// --- the graph and the lists ---
// The graph is the player's own chance. The mark of a mistake stands behind its move, the guide too, and a tap goes to the move.
for (const [side, line, ply] of [["white", WHITE, 9], ["black", BLACK, 10]]) {
  const played = game(side, line, [ply, ply + 2, ply + 4]);
  ["inaccuracy", "mistake", "blunder"].forEach((name, i) => {
    played.nodes[ply - 1 + 2 * i].classification = played.session.mistakes[i].classification = name;
  });
  played.nodes[ply - 1].win_white = 50;
  played.nodes[ply].win_white = 30;
  played.nodes[ply + 1].mate_white = side === "white" ? 4 : -4;
  const page = await start(serve(played));
  await page.open();
  const own = side === "white" ? 30 : 70, graph = page.$("graph");
  assert.equal(text(page.$("graph-move")), `Move 5 · 50% → ${own}%`);
  const last = played.nodes.length - 1, x = node => (6 + 308 * node / last).toFixed(1), y = percent => (94 - .88 * percent).toFixed(1);
  const points = graph.querySelector(".series").getAttribute("points").split(" ");
  assert.equal(points.length, last + 1);
  assert.deepEqual([points[ply], points[ply + 1]], [`${x(ply)},${y(own)}`, `${x(ply + 1)},${y(100)}`]);
  assert.deepEqual(graph.querySelectorAll(".mark").map(mark => [mark.className, mark.children[0].tagName]),
    [["mark inaccuracy", "CIRCLE"], ["mark mistake", "PATH"], ["mark blunder", "RECT"]]);
  assert.equal(graph.querySelector(".mark").getAttribute("transform"), `translate(${x(ply)} ${y(own)})`);
  assert.equal(graph.querySelector(".guide").getAttribute("d"), `M${x(ply)} 0V100`);

  await page.press(graph.querySelector('[data-mi="2"]'));
  assert.equal(page.board.fen, at(played, ply + 4));
  // Beside a mark the nearest move counts.
  for (const [near, node] of [[last - 1.3, last - 1], [3.3, 3]]) {
    graph.fire("click", { clientX: 6 + 308 * near / last });
    await settle();
    assert.equal(page.board.fen, at(played, node + 1));
  }
  assert.match(text(page.$("graph-move")), /^Move 2 · \d+% → \d+%$/);
  await page.key("ArrowUp");
  assert.equal(page.$("graph-move").textContent, "");
  assert.equal(graph.querySelector(".cursor").getAttribute("cx"), "6.0");

  // The place to tap has the mark in its middle. It is 16 wide or a whole move, and never covers that of the next mistake.
  for (const [room, wide] of [[320, 308 / last], [200, 16], [120, 2 * 108 / last]]) {
    graph.clientWidth = room;
    await page.press("fwd");
    const targets = graph.querySelectorAll("rect[data-mi]").map(target => ["x", "width"].map(name => Number(target.getAttribute(name))));
    assert.deepEqual(targets.map(([left, width]) => [Math.round(left + width / 2), Math.round(width)]),
      [ply, ply + 2, ply + 4].map(node => [Math.round(6 + (room - 12) * node / last), Math.round(wide)]));
  }
  // Without room for it nothing is drawn, and nothing goes wrong.
  await page.key("ArrowUp");
  graph.clientWidth = 0;
  await page.press("fwd");
  assert.equal(graph.querySelector(".guide").getAttribute("d"), "M6.0 0V100");
}

// A game that ended before its first move has no graph.
{
  const white = game("white", WHITE, []);
  white.pgn = white.session.pgn = white.pgn.replace(WHITE, "");
  white.nodes = [{ node: 0, fen: white.nodes[0].fen, win_white: 50, color: "white", move_number: 1 }];
  const page = await start(serve(white));
  await page.open();
  assert.deepEqual([place(page), above(page).slice(2)], ["no-mistakes", ["Start", "No mistakes", "Win chance 50%"]]);
  assert.equal(page.$("graph").children.length, 0);
}

// The list of the mistakes: the move, its word and shape, and the chance before and after it.
{
  const black = game("black", BLACK, [10, 14]);
  black.nodes[9].win_white = 30;
  black.nodes[10].win_white = 82;
  black.nodes[14].mate_white = 2;
  black.session.mistakes[0].classification = "blunder";
  black.session.mistakes[1].rushed = true;
  black.session.time_view = {
    moves: [{ ply: 12, label: "Move 6 · 9.0s", seconds_spent: 9 }, { ply: 14, label: "Move 7 · 2.0s", seconds_spent: 2, rushed: true }],
    checkpoints: [], summary_text: "", bar_cap_seconds: 60, rushed_seconds: 10, legend: { scale: "", rushed: "", classes: [] },
  };
  const page = await start(serve(black));
  await page.open();
  const list = page.$("mistakes").children;
  assert.deepEqual(list.map(text), ["5…Bb7Blunder70% → 18%", `7…${black.nodes[13].move_san}Mistake${100 - 53}% → Mated in 2RUSHED Move 7 · 2.0s`]);
  assert.deepEqual(list.map(li => bar(li.querySelector(".bar"))), [["70", "18"], ["47", "0"]]);
  assert.deepEqual(list.map(li => li.querySelector(".dot").className), ["dot blunder", "dot mistake"]);
  assert.deepEqual(list.map(li => li.classList.contains("active")), [true, false]);
  assert.deepEqual(page.document.querySelectorAll(".time-bar").map(({ children }) => children.map(part => part.className)),
    [["fill"], ["dot mistake", "fill"]]);
  await page.press(list[1]);
  assert.equal(page.board.fen, at(black, 14));
  await page.openGameAt("game-0", "black", 9);
  await settle();
  assert.equal(page.document.querySelectorAll(".time-strip").length, 1);
}

// The keyboard reaches the lines of the list, and Enter and Space press them.
{
  const white = game("white", WHITE, [9, 15]);
  const page = await start(serve(white));
  await page.open();
  const list = page.$("mistakes").children;
  assert.deepEqual(list.map(line => line.tabIndex), [0, 0]);
  for (const [key, line, ply] of [["Enter", 1, 15], [" ", 0, 9]]) {
    list[line].focus();
    await page.key(key);
    assert.deepEqual([page.board.fen, place(page)], [at(white, ply), "compare"], key);
  }
}

// A count of the report leads to the first mistake of its kind, and a 0 leads nowhere.
{
  const white = game("white", WHITE, [5, 9, 15]);
  for (const mistake of white.session.mistakes.slice(1)) mistake.classification = "blunder";
  const page = await start(serve(white));
  await page.open();
  const counts = page.$("scoreboard").querySelectorAll(".chip");
  assert.deepEqual(counts.map(text), ["2 Blunders", "1 Mistakes", "0 Inaccuracies"]);
  for (const [count, ply] of [[0, 9], [2, 9], [1, 5]]) {
    await page.press(counts[count]);
    assert.deepEqual([page.board.fen, place(page)], [at(white, ply), "compare"], text(counts[count]));
  }
}

// The move list marks the best moves and the mistakes, and says the word of a shape to those who cannot see it.
{
  const white = game("white", WHITE, [9]);
  white.nodes[4].classification = "best";
  const page = await start(serve(white));
  await page.open();
  const plies = page.$("movelist").querySelectorAll(".ply").slice(4, 9);
  assert.deepEqual(plies.map(text), ["✓a3", "a6", "Bc4", "h6", "h3"]);
  assert.deepEqual(plies.map(ply => ply.querySelector(".dot")?.getAttribute("aria-label") ?? ""), ["", "", "", "", "mistake"]);
}

// On the phone the move list is one long line, and it is moved so that the move under review stands in the middle.
{
  const page = await start(serve(game("white", WHITE, [9])), { phone: true });
  await page.open();
  const strip = page.$("movelist");
  strip.querySelectorAll(".ply").forEach((ply, i) => Object.defineProperties(ply, { offsetLeft: { value: 50 * i }, offsetWidth: { value: 40 } }));
  for (const [id, move] of [["fwd", 8], ["fwd", 9], ["back", 8]]) {
    await page.press(id);
    assert.equal(strip.scrollLeft + strip.clientWidth / 2, 50 * move + 20);
  }
}
const openParts = ({ document }) =>
  document.querySelectorAll("#review-more details").filter(part => part.open).map(part => text(part.querySelector("summary")));

// On the laptop a tab shows its parts and no others. On the phone each part opens by itself.
for (const phone of [false, true]) {
  const page = await start(serve(game("white", WHITE, [9])), { phone });
  const parts = () => openParts(page);
  const pressed = () => page.$("review-tabs").children.filter(tab => tab.getAttribute("aria-pressed") === "true").map(text);
  await page.open();
  assert.deepEqual([pressed(), parts()], [["Mistakes"], phone ? [] : ["Mistakes"]]);
  for (const [tab, ...open] of phone ? [] : [
    ["All moves", "Move list", "Time used"], ["Coach", "Full summary", "Chat"], ["Tools", "Review tools"], ["Mistakes", "Mistakes"],
  ]) {
    await page.press(page.$("review-tabs").children.find(button => text(button) === tab));
    assert.deepEqual([pressed(), parts()], [[tab], open]);
  }
  // Another game starts with the mistakes, and Back finds the tab that was open.
  if (!phone) await page.press(page.$("review-tabs").children[1]);
  await page.press("task-back");
  page.history.forward();
  await page.pass(100);
  assert.deepEqual([pressed(), parts()], phone ? [["Mistakes"], []] : [["All moves"], ["Move list", "Time used"]]);
  page.navigate("games");
  await page.openGameAt("game-0", "white", 8);
  await settle();
  assert.deepEqual([pressed(), parts()], [["Mistakes"], phone ? [] : ["Mistakes"]]);
}

// A window that grows from the phone to the laptop opens the parts of the tab that is pressed, also while the analysis is running.
{
  const page = await start(serve(game("white", WHITE, [9])), { phone: true });
  const cross = phone => {
    page.PHONE_MQ.matches = phone;
    page.PHONE_MQ.fire("change");
  };
  const analysed = page.hold("/api/analyze");
  await page.open();
  assert.deepEqual([place(page), openParts(page)], ["analysis-progress", []]);
  cross(false);
  assert.deepEqual(openParts(page), ["Mistakes"]);
  await page.press(page.$("review-tabs").children[1]);
  cross(true);
  page.$("review-moves").open = false;
  cross(false);
  assert.deepEqual([place(page), openParts(page)], ["analysis-progress", ["Move list", "Time used"]]);
  await analysed();
  assert.deepEqual([place(page), openParts(page)], ["compare", ["Move list", "Time used"]]);
}

// --- the board and the keys ---
// No state of the review writes the size or the place of the board, and none makes the board draw itself anew.
{
  const white = lesson();
  const page = await start(serve(white));
  await page.open();
  await page.pass(100);
  const written = [];
  for (const el of [page.$("board"), ...page.document.querySelectorAll(".board-wrap, .board-col, #review-now, .transport")]) {
    const write = name => written.push(`${el.id || el.className} ${name}`);
    el.style = new Proxy({}, { get: () => write, set: (_, name) => write(name) });
  }
  const { placed } = page.board;
  for (const id of ["coach-close", "coach-show", "coach-next", "coach-close", "compare-played", "fwd", "reset", "coach-lesson", "coach-close"]) {
    await page.press(id);
    await page.pass(1000);
  }
  await page.move("e1g1");
  await page.pass(1000);
  await page.press("reset");
  await page.press("next-mistake");
  await page.pass(1000);
  assert.deepEqual([written, page.board.placed], [[], placed]);
}

// The keys of the review, and none of them while a note is typed.
{
  const white = game("white", WHITE, [9, 15]);
  const page = await start(serve(white));
  await page.open();
  const stands = () => white.nodes.findIndex(({ fen }) => fen === page.board.fen);
  for (const [key, node] of [
    ["ArrowRight", 9], [" ", 10], ["ArrowLeft", 9], ["n", 14], ["N", 14], ["p", 8], ["P", 8], ["ArrowDown", 18], ["ArrowUp", 0],
  ]) {
    page.document.activeElement.blur();
    await page.key(key);
    assert.equal(stands(), node, key);
  }
  const switches = () => [page.board.orientation, page.$("best-toggle").checked, page.$("threat-toggle").checked];
  assert.deepEqual(switches(), ["white", false, false]);
  for (const [key, ...now] of [["f", "black", false, false], ["l", "black", true, false], ["t", "black", true, true], ["f", "white", true, true]]) {
    await page.key(key);
    assert.deepEqual(switches(), now, key);
  }
  await page.key("n");
  page.$("note-text").focus();
  for (const key of ["ArrowRight", "ArrowLeft", "ArrowUp", "ArrowDown", " ", "n", "p", "f", "l", "t"]) await page.key(key);
  assert.deepEqual([stands(), ...switches()], [14, "white", true, true]);
}

// A review that is opened again has both switches off, and not one arrow of the engine from before comes back.
{
  const white = game("white", WHITE, [9]);
  const page = await start(serve(white));
  const switches = () => [page.$("best-toggle").checked, page.$("threat-toggle").checked];
  await page.open();
  for (let step = 0; step < 2; step++) await page.press("fwd");
  await page.key("l");
  await page.key("t");
  await page.pass(1000);
  assert.deepEqual([switches(), marks(page).map(mark => mark.split(" ")[0])], [[true, true], ["green", "red"]]);
  await page.press("task-back");
  const drawn = [];
  Object.defineProperty(page.board, "shapes", { set(shapes) { drawn.push(...shapes); } });
  page.history.forward();
  await page.pass(100);
  assert.deepEqual([page.board.fen, switches(), drawn], [at(white, 11), [false, false], []]);
}

// Previous mistake leads back, and is off at the first one.
{
  const white = game("white", WHITE, [9, 15]);
  const page = await start(serve(white));
  await page.open();
  assert.ok(page.$("prev-mistake").disabled);
  await page.press("next-mistake");
  await page.press("prev-mistake");
  assert.deepEqual([page.board.fen, page.$("prev-mistake").disabled], [at(white, 9), true]);
}

// --- the lines above the board ---
const back = ({ $ }) => [text($("task-back")), $("task-back").getAttribute("aria-label")];

// Who, how it ended, which move, which mistake, and the win chance of the player: it follows the player, not the board.
{
  const white = game("white", WHITE, [9, 15]);
  const page = await start(serve(white));
  await page.open();
  assert.deepEqual(above(page), ["Ben", "White · 10+0 rapid · Won · 80% accuracy", "Move 5", "Mistake 1 of 2", "Win chance 48%"]);
  await page.press("fwd");
  assert.deepEqual(above(page).slice(2), ["Move 5", "2 mistakes", "Win chance 49%"]);
  await page.key("f");
  assert.equal(page.board.orientation, "black");
  assert.equal(chance(page), "Win chance 49%");
  await page.press("reset");
  await page.press("next-mistake");
  assert.deepEqual(above(page).slice(2), ["Move 8", "Mistake 2 of 2", "Win chance 54%"]);
  await page.key("ArrowUp");
  assert.deepEqual(above(page).slice(2), ["Start", "2 mistakes", "Win chance 40%"]);
  // What the lines above the board leave out stands in Review tools.
  assert.equal(text(page.$("scoreboard").querySelector(".muted")), "Ann vs Ben · 1-0");
}

// A game played as Black. The numbers of the server are White's.
{
  const black = game("black", BLACK, [10]);
  black.session.review_elo = 804.4;
  black.session.game_url = "https://www.chess.com/game/live/1";
  black.nodes[9].win_white = 48;
  black.nodes[10].mate_white = -3;
  black.nodes[11].mate_white = 1;
  const page = await start(serve(black));
  await page.open();
  assert.deepEqual(above(page), ["Ann", "Black · 10+0 rapid · Lost · 70% accuracy", "Move 5", "Mistake 1 of 1", "Win chance 52%"]);
  assert.deepEqual([page.$("game-link").href, text(page.$("game-link"))], ["https://www.chess.com/game/live/1", "Open this game on chess.com"]);
  assert.equal(text(page.$("scoreboard").querySelector(".muted")), "Ann vs Ben · 1-0 · sensitivity ~804 Elo");
  await page.press("fwd");
  assert.deepEqual(above(page).slice(3), ["1 mistake", "Mate in 3"]);
  assert.equal(text(page.$("evaluation")), "Black mates in 3");
  await page.press("fwd");
  assert.equal(chance(page), "Mated in 1");
  assert.equal(text(page.$("evaluation")), "White mates in 1");
  await page.key("f");
  assert.equal(chance(page), "Mated in 1");

  // A tried move has its own number, for the player too. It says 52% for whoever made the move.
  await page.press("reset");
  await page.move("c8a6");
  assert.equal(chance(page), "Win chance 52%");
  await page.key("f");
  assert.equal(chance(page), "Win chance 52%");
}

// The same mate is lost for White.
{
  const white = game("white", WHITE, [9]);
  white.nodes[8].mate_white = -3;
  white.nodes[9].mate_white = 3;
  const page = await start(serve(white));
  await page.open();
  assert.equal(chance(page), "Mated in 3");
  await page.press("fwd");
  assert.equal(chance(page), "Mate in 3");
  // The move of the game, played on the board, leads to the same place.
  await page.press("reset");
  await page.move(white.nodes[8].move_uci);
  assert.equal(chance(page), "Mate in 3");
}

// The steps of a note have their own numbers. Back at the position itself its mate stands there again.
{
  const white = lesson();
  white.nodes[8].mate_white = 3;
  const page = await start(serve(white));
  await page.open();
  assert.equal(chance(page), "Mate in 3");
  await page.press("coach-next");
  await page.pass(3000);
  assert.match(chance(page), /^Win chance \d+%$/);
  await page.press("coach-back");
  assert.equal(chance(page), "Mate in 3");
}

// A game without a time control leaves it to the PGN. Without both, only the speed is there, and without a speed nothing.
for (const [header, speed, time] of [
  ['[TimeControl "900+10"]\n', "rapid", "15+10 rapid · "], ["", "blitz", "Blitz · "], ["", "unknown", ""],
]) {
  const white = game("white", WHITE, []);
  white.pgn = header + white.pgn;
  Object.assign(white.session, { pgn: white.pgn, time_control: null, speed, result: "1/2-1/2" });
  const page = await start(serve(white));
  await page.open();
  assert.equal(above(page)[1], `White · ${time}Draw · 80% accuracy`);
}

// No answer for a position: the number on the page belongs to the one before it and goes away. A late one changes nothing.
for (const answer of [new Error("offline"), { error: "Invalid FEN" }]) {
  const server = serve(lesson());
  const page = await start((url, body) => url === "/api/best-move" ? answer : server(url, body));
  await page.open();
  assert.equal(chance(page), "Win chance 48%");
  await page.press("coach-next");
  await page.pass(3000);
  assert.deepEqual([chance(page), text(page.$("evaluation"))], ["", ""]);
  await page.press("coach-back");
  assert.equal(chance(page), "Win chance 48%");
  const late = page.hold("/api/best-move");
  await page.press("coach-next");
  await page.pass(3000);
  await page.press("coach-back");
  await late();
  assert.equal(chance(page), "Win chance 48%");
}

// The moves of the Line facts have no number until the engine has looked at them. Then it is the player's, in whole percent.
{
  const black = game("black", BLACK, [10]);
  const server = serve(black);
  const page = await start((url, body) => url === "/api/best-move" ? { ...server(url, body), win_percent: 71.4 } : server(url, body));
  await page.open();
  const numbers = () => page.$("note-facts").querySelectorAll(".step-win").map(el => text(el));
  assert.deepEqual(numbers(), ["", ""]);
  await page.press(page.$("note-facts").querySelector(".step"));
  assert.deepEqual([numbers()[0], chance(page)], ["29%", "Win chance 29%"]);
  await page.press("reset");
  for (const button of ["fwd", "fwd"]) await page.press(button);
  assert.deepEqual(numbers(), []);
  for (const button of ["back", "back"]) await page.press(button);
  assert.deepEqual([numbers()[0], chance(page)], ["29%", "Win chance 51%"]);
}

// Nothing above the board tells how good the answer is while a mistake is played as a puzzle, or in an exercise after a review.
{
  const white = game("white", WHITE, [9, 15]);
  const page = await start(serve(white));
  await page.openGameAt("game-0", "white", 8, { practice: true });
  await settle();
  assert.deepEqual(above(page).slice(2), ["Move 5", "Mistake 1 of 2", null]);
  await page.press("show-answer");
  assert.equal(chance(page), "Win chance 48%");
  page.navigate("solve", { source: "lichess" });
  assert.deepEqual(above(page), ["Tactics", null, "", "", ""]);
  assert.equal(page.document.body.dataset.source, "lichess");
  page.navigate("home");
  assert.equal(page.document.body.dataset.source, "");
}

// Nor does it name the coach there, whether the note was open or not.
for (const id of ["coach-mark", "coach-show"]) {
  const page = await start(serve(lesson()));
  await page.open();
  if (id === "coach-show") await page.press("coach-close");
  assert.ok(page.$(id).shown);
  page.navigate("solve", { source: "lichess" });
  assert.ok(!page.$(id).shown, id);
}

// Before the analysis is there the lines name the game and the move. The engine has no number yet.
{
  const white = game("white", WHITE, []);
  white.pgn = white.session.pgn = `[Link "https://www.chess.com/game/live/1"]\n` + white.pgn;
  white.session.game_url = "javascript:alert(1)";
  const page = await start(serve(white));
  const analysed = page.hold("/api/analyze");
  await page.open();
  await page.press("fwd");
  assert.deepEqual(above(page), ["Game review", "Ann vs Ben", "Move 1", "", ""]);
  const link = page.$("game-link");
  assert.deepEqual([link.hidden, link.href, text(link)], [false, "https://www.chess.com/game/live/1", "Open this game on chess.com"]);
  await analysed();
  assert.ok(link.hidden, "only a web address is a link");
  assert.deepEqual(above(page), ["Ben", "White · 10+0 rapid · Won · 80% accuracy", "Move 1", "No mistakes", "Win chance 41%"]);
}

// A note belongs to a move and not to the count of the mistakes: its lines name the coach and the move, and never "n of 9".
{
  const white = lesson();
  const page = await start(serve(white));
  const mark = () => page.$("coach-mark").shown && text(page.$("coach-mark"));
  await page.open();
  assert.deepEqual([mark(), above(page).slice(2)], ["Coach ·", ["Move 5", "", "Win chance 48%"]]);
  for (let step = 1; step < 6; step++) {
    await page.press("coach-next");
    await page.pass(9000);
    assert.deepEqual([mark(), ...above(page).slice(2, 4)], ["Coach ·", step < 5 ? "Move 5" : "Move 7", ""]);
  }
  await page.press("coach-close");
  assert.deepEqual([mark(), above(page).slice(2)], [false, ["Move 6", "2 mistakes", "Win chance 52%"]]);
  await page.press("coach-show");
  await page.press("coach-next");
  assert.deepEqual([mark(), ...above(page).slice(2, 4)], ["Coach ·", "Move 8", ""]);
  await page.press("coach-close");
  assert.deepEqual([mark(), ...above(page).slice(2, 4)], [false, "Move 8", "Mistake 2 of 2"]);
}
{
  const black = note(game("black", BLACK, [10]), 10, "The long diagonal", ["", ["yellow b7"], "The bishop sees e4."]);
  const page = await start(serve(black));
  await page.open();
  assert.deepEqual([place(page), ...above(page).slice(2, 4)], ["coach-excerpt", "Move 5", ""]);
}

// Back names Today when it leads there.
{
  const page = await start(serve(game("white", WHITE, [9])));
  await page.press("today-review");
  assert.deepEqual(back(page), ["Today", "Back to Today"]);
  const reloaded = await start(serve(game("white", WHITE, [9])), { entry: page.history.state });
  assert.deepEqual(back(reloaded), ["Today", "Back to Today"]);
  await page.press("task-back");
  page.navigate("solve", { source: "lichess" });
  assert.deepEqual(back(page), ["Today", "Back to Today"]);
  await page.openGameAt("game-0", "white", 8);
  await settle();
  assert.deepEqual(back(page), ["Back", "Back"]);
  await page.press("task-back");
  assert.equal(text(page.$("task-title")), "Tactics");
  assert.deepEqual(back(page), ["Today", "Back to Today"]);
  page.navigate("games");
  await page.openGameAt("game-0", "white", 8);
  assert.deepEqual(back(page), ["Back", "Back"]);
  const alone = await start(serve(game("white", WHITE, [9])), { entry: page.history.state });
  assert.deepEqual(back(alone), ["Back", "Back"]);
}

// An entry can name places that the page does not have: a box without an id, or one that is gone. The others are restored, and
// the page goes on as before.
{
  const white = game("white", WHITE, [9, 15]);
  const page = await start(serve(white));
  await page.open();
  const { $, history, entries } = page, { id } = history.state;
  await page.press("task-back");
  entries.get(id).offsets = [["", 0, 0], ["gone", 0, 0], ["mistakes", 0, 70], ["note-text", 0, 12]];
  history.forward();
  await page.pass(100);
  assert.equal(history.state.id, id);
  assert.deepEqual([$("mistakes").scrollTop, $("note-text").scrollTop], [70, 12]);
  await page.press("fwd");
  assert.equal(page.board.fen, white.nodes[9].fen);
  $("mistakes").scrollTop = 30;
  await page.press("task-back");
  $("mistakes").scrollTop = 0;
  history.forward();
  await page.pass(100);
  assert.equal($("mistakes").scrollTop, 30);
}

// The page only watches the board's own size. Each change puts the pieces on their squares again, once for each picture.
{
  const page = await start(serve(lesson()));
  assert.deepEqual(page.watched.map(([el]) => el.id), ["board"]);
  const [[, changed]] = page.watched;
  await page.open();
  await page.pass(100);
  Object.assign(page.board, { placed: 0, measured: 0 });
  changed();
  changed();
  assert.equal(page.board.placed, 0);
  await page.pass(20);
  assert.deepEqual([page.board.placed, page.board.measured > 0], [1, true]);
  changed();
  await page.pass(20);
  assert.equal(page.board.placed, 2);
  await page.press("task-back");
  changed();
  await page.pass(20);
  assert.equal(page.board.placed, 2);
}
