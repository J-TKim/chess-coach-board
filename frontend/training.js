import { Chess, validateFen } from "/vendor/chess.min.js";
import {
  $,
  addChatMsg,
  chess,
  clearBoardShapes,
  COARSE_MQ,
  computeDests,
  drawArrows,
  escapeHtml,
  ground,
  historyTimeControl,
  isCoarsePointer,
  isPhone,
  isPromotion,
  labelBack,
  lsGet,
  lsSet,
  motifThemes,
  openGameAt,
  updateTrainingRoute,
  orient,
  personalizeHistory,
  reducedMotion,
  renderMarkdown,
  setOrient,
  setRoute,
  sleep,
  squareXY,
  turnColor,
} from "/main.js";

// --- puzzle mode ---------------------------------------------------------
// A focused tactical trainer that reuses the same chessground board + chess.js instance. When
// `puzzleMode` is on the analysis layout is hidden (body.puzzle-mode) and onUserMove routes to the
// puzzle handler. `puzzleData` is the active puzzle from /api/puzzle/next; `puzzleSolveColor` is the
// side the user plays; `puzzleShapes` are the post-solve solution/refutation arrows.
export let puzzleMode = false;
let deckStatus = null; // {due, new, cards, retired, next_due} for the "N due · M new" readout
let deckStats = null;
let puzzleConfigCache = null; // /api/puzzle/config result (rating, has_engine, has_llm)
let puzzleData = null; // current puzzle {id, fen, moves(not sent), side_to_move, ...}
let puzzleSolveColor = "white";
let puzzleDone = false; // true once solved/failed/given-up (board locked, result shown)
let puzzleFailed = false; // user played a wrong move
let puzzleHinted = false;
let puzzleAnimations = true; // Settings toggle: play the board solve/miss animations vs. text only
let puzzleAutoAdvance = false; // Settings toggle: auto-load the next puzzle a beat after a solve (default off)
let puzzleAdvanceTimer = null; // pending auto-advance timeout handle (cancelled on any nav/interaction)
// The rating summary from the FIRST wrong move (which already applied the Glicko loss). Kept so the
// final "Solved (after a miss)" card can surface that the rating already moved, rather than looking
// like nothing happened. Reset on each new puzzle.
let puzzleMissRating = null;
let puzzleBusy = false; // true while animating a forced reply (ignore input)
export let puzzleShapes = []; // solution/refutation arrows shown after the fact
let puzzleLastMove = null; // [from, to] of the last move, for the square-blink
let puzzleStreak = 0; // server streak number (clean solves in a row)
let puzzleDailyStreak = 0; // consecutive days practiced (from the server)
let puzzleBestDaily = 0;
// Last few puzzle outcomes THIS session (true = solved clean/green, false = missed/red), shown as
// colour-coded pips beside the streak. Mirrored to sessionStorage so a reload keeps them.
let puzzleResults = [];
// Bumped every time a new puzzle is loaded/resumed. An in-flight move/solution handler captures it
// and bails after each await if it changed, so a stale callback from the PREVIOUS puzzle can never
// leak its result (or a forced reply) onto the puzzle now on the board.
export let puzzleGen = 0;
let statGen = 0;
let quizDayGen = 0;
let cardQueue = Promise.resolve();
let stormStarting = false;

function queueCard(request, fresh = () => true) {
  const result = cardQueue.then(() => fresh() ? request() : null);
  cardQueue = result.catch(() => {});
  return result;
}

function cardRequest(url, data) {
  const gen = puzzleGen;
  return queueCard(async () => await fetch(url, data ? {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data()),
  } : url.startsWith("/api/puzzle/next?") ? {
    signal: AbortSignal.timeout(15000),
  } : undefined).then((r) => r.json()), () => gen === puzzleGen);
}

function stormRequest(request) {
  const gen = stormGen;
  return queueCard(request, () => gen === stormGen);
}
// Snapshot of the last FINISHED puzzle (solved or solution-shown), so a "‹ Previous" button can
// restore it in review mode. This exists because auto-advance yanks you onto the next puzzle a beat
// after a solve, which otherwise strands you: the finished puzzle (and any "why?" you'd want to ask
// about it) is gone. Single-level: restoring clears it; skipping an UNSOLVED puzzle clears it too.
let prevPuzzleSnapshot = null;
// P3/P3.5 selection prefs. `puzzleSource` + the puzzle/analyze mode are persisted in localStorage
// (keyed to this host:port origin), so closing the app and reopening it via ANY launcher
// (.app/.command/.bat) returns to where you left off — the mode AND the sub-tab.
const PZ_SOURCE_KEY = "pzSource"; // "lichess" | "your_games"
let puzzleSource = lsGet(PZ_SOURCE_KEY) || "lichess"; // "lichess" curated tactics | "your_games" own-game mistakes
let branchRun = null;
let puzzleDifficulty = null; // null | "easier" | "harder"
let puzzleWeakness = false; // bias curated tactics toward the player's weak themes
// Follow-up chat after "Explain why": only exists once explain has run. Threads onto the
// explanation's claude session so questions have its context.
let puzzleChatSession = null; // claude -p session id from the explanation, for --resume
let puzzleChatFen = null; // the position the follow-up chat grounds on (the puzzle solve position)
let puzzleChatBusy = false;
let scanPhase = null;
let answerPhase = null;
let pendingAnswer = null;
const ENDGAME_TIPS = {
  pawns: [
    "Pawns only",
    "Put your king in front of your pawn, and take the opposition: kings face each other with one square between, and the other side has to give way.",
    "Put your king in front of their passed pawn and keep it there. Take the opposition: kings face each other with one square between, and the other side has to give way.",
  ],
  rook: [
    "Rook endings",
    "Rooks belong behind passed pawns, yours or theirs. Bring your king up, and use your rook to cut their king off along a rank or file. To hold a draw, keep your rook active and check from a distance.",
  ],
  queen: [
    "Queen endings",
    "Centralize your queen, keep your king sheltered from checks, and look for perpetual check when you are worse.",
  ],
  rook_minor: [
    "Rook vs minor piece",
    "Use your rook to cut off their king and go after loose pawns. Minor pieces are slow to defend both sides of the board.",
    "Keep your rook active and behind passed pawns, keep your king close to your own pawns, and trade pawns when you can: fewer pawns means more drawing chances.",
  ],
};

// --- puzzle storm (timed rush) ---
// A sub-mode of puzzle mode: `stormShown` = the storm scoreboard is on screen (vs the Solve
// trainer); `stormRunning` = a run is live (routes board moves to onStormMove + ticks the clock).
let stormShown = false;
export let stormRunning = false;
let stormBusy = false; // true while validating a move / animating a reply
let stormGen = 0; // bumped per storm puzzle, so a stale async handler bails
let stormTimerId = null;
let stormDeadline = 0; // client-side ms wall-clock the run ends at (server remaining is authoritative)
let stormReviewReturn = null;
// Shared solution step-through (Storm review AND the normal Solve trainer, once a puzzle is finished).
export let solutionPlay = null; // {fens, ucis, sans, lastMoves, idx, yourMove, solved}
let solutionGen = 0; // bumped to cancel an in-flight fetch/animation (leaving, new puzzle, manual scrub)

// --- puzzle mode ---------------------------------------------------------

// Pulse a square in the decoupled overlay (survives chessground redraws). kind: ok|part|bad.
// A solve (ok/part) also gets a soft expanding ripple ring, which reads cleaner than a scaling fill.
function blinkSquare(square, kind) {
  if (!puzzleAnimations || reducedMotion.matches) return; // animations off -> result shown by verdict text colour only
  const overlay = $("board-overlay");
  if (!overlay || !square) return;
  const xy = squareXY(square, orient);
  const cell = document.createElement("div");
  cell.className = "sq-blink " + kind;
  cell.style.left = xy.left;
  cell.style.top = xy.top;
  overlay.appendChild(cell);
  setTimeout(() => cell.remove(), kind === "bad" ? 520 : 900);
  if (kind === "ok" || kind === "part") {
    const ring = document.createElement("div");
    ring.className = "sq-ring " + kind;
    ring.style.left = xy.left;
    ring.style.top = xy.top;
    overlay.appendChild(ring);
    setTimeout(() => ring.remove(), 720);
    spawnConfetti(overlay, xy, kind);
  }
}

// A little confetti burst from the solved square. Multicoloured green/gold for a clean solve,
// a smaller warmer amber puff when the solve came after a miss (still a win, but calmer).
function spawnConfetti(overlay, xy, kind) {
  const cx = parseFloat(xy.left) + 6.25 + "%"; // square centre
  const cy = parseFloat(xy.top) + 6.25 + "%";
  const colors =
    kind === "part"
      ? ["var(--ink)", "var(--wash)", "var(--surface)"]
      : ["var(--action)", "var(--wash)", "var(--surface)", "var(--ink)"];
  const n = kind === "part" ? 10 : 18;
  for (let i = 0; i < n; i++) {
    const p = document.createElement("div");
    p.className = "confetti";
    const angle = Math.random() * Math.PI * 2;
    const dist = 26 + Math.random() * 48;
    const dx = Math.cos(angle) * dist;
    const dy = Math.sin(angle) * dist + 22; // gravity bias so pieces drift down as they fly
    p.style.left = cx;
    p.style.top = cy;
    p.style.background = colors[i % colors.length];
    p.style.setProperty("--dx", dx.toFixed(1) + "px");
    p.style.setProperty("--dy", dy.toFixed(1) + "px");
    p.style.setProperty("--rot", (Math.random() * 540 - 270).toFixed(0) + "deg");
    p.style.animationDelay = Math.floor(Math.random() * 70) + "ms";
    const s = 4 + Math.random() * 4;
    p.style.width = s.toFixed(1) + "px";
    p.style.height = (s * (0.55 + Math.random() * 0.7)).toFixed(1) + "px";
    overlay.appendChild(p);
    setTimeout(() => p.remove(), 1050);
  }
}

function shakeBoard() {
  if (!puzzleAnimations || reducedMotion.matches) return;
  const b = $("board");
  if (!b) return;
  b.classList.remove("shake");
  void b.offsetWidth; // restart the animation
  b.classList.add("shake");
  const gen = puzzleGen;
  setTimeout(() => { if (gen === puzzleGen) b.classList.remove("shake"); }, 400);
}

// Set the board to the current `chess` position for puzzle solving. `movable` gates whether the
// solver can move (locked while a forced reply animates or after the puzzle is done).
function renderPuzzleBoard(movable, animate = true) {
  const color = turnColor();
  ground.set({
    fen: chess.fen(),
    orientation: orient,
    turnColor: color,
    check: chess.inCheck(),
    // Explicitly drive the yellow last-move highlight: because we set the FEN directly (rather than
    // via ground.move), chessground doesn't infer it, so without this it flickered on and off.
    lastMove: puzzleLastMove || undefined,
    movable: {
      color: movable ? color : undefined,
      dests: movable ? computeDests() : new Map(),
      free: false,
      showDests: true,
    },
    animation: { enabled: animate && !reducedMotion.matches },
  });
  drawArrows(); // draws puzzleShapes in puzzle mode
  if (movable && puzzleData?.source === "endgame") puzzleData.movableAt = performance.now();
}

function pzStatus(msg) {
  $("pz-status").textContent = msg || "";
}

function updatePuzzleStats(rating, streak) {
  if (Number.isFinite(rating)) {
    $("pz-rating").querySelector("b").textContent = rating;
    $("pz-rating").hidden = false;
  }
  if (streak != null) puzzleStreak = streak;
  if (puzzleConfigCache) {
    puzzleConfigCache.your_rating = rating ?? puzzleConfigCache.your_rating;
    puzzleConfigCache.streak = puzzleStreak;
  }
  renderPuzzlePips();
}

// Colour-coded pips for the last 5 outcomes THIS session (green = solved clean, red = missed),
// plus the running streak number.
function renderPuzzlePips() {
  const el = $("pz-streak");
  if (!el) return;
  const last = puzzleResults.slice(-5);
  let html = last.map((ok) => `<span class="pz-pip ${ok ? "ok" : "bad"}" role="img" aria-label="${ok ? "Solved" : "Missed"}"></span>`).join("");
  if (puzzleStreak) html += `<span class="pz-streak-n">streak ${puzzleStreak}</span>`;
  el.innerHTML = html;
}

// Day-over-day practice streak, shown as a quiet flame chip (brightens past a day).
export function renderDailyStreak(streak, best) {
  if (Number.isFinite(streak)) {
    puzzleDailyStreak = streak;
    $("today-streak").hidden = streak === 0;
    for (const id of ["today-streak", "week-streak"]) $(id).querySelector("strong").textContent = streak + "-day streak";
    if (puzzleConfigCache) puzzleConfigCache.daily_streak = streak;
  }
  if (best != null) puzzleBestDaily = best;
  $("week-best").textContent = puzzleBestDaily ? `Best ${puzzleBestDaily} day${puzzleBestDaily === 1 ? "" : "s"}` : "";
  const el = $("pz-daily");
  if (!el) return;
  const n = puzzleDailyStreak || 0;
  if (n < 1) { el.hidden = true; el.textContent = ""; return; }
  el.classList.toggle("hot", n >= 2);
  el.innerHTML = `🔥 <b>${n}</b> day${n === 1 ? "" : "s"}`;
  el.title = `Practised ${n} day${n === 1 ? "" : "s"} in a row` +
    (puzzleBestDaily > n ? ` · best ${puzzleBestDaily}` : "");
  el.hidden = false;
}

// The rating progress is COLLAPSED by default: the rail shows only "Rating" + your current number.
// Pressing the header expands a quiet white line curve (styled like the analysis win% plot) of your
// recent rated attempts — no colour-coding, just the trend line at the top of where the bars were.
let ratingCurveExpanded = false;

export function ratingCurveSvg(win, dots = false) {
  const min = Math.min(...win), max = Math.max(...win);
  const span = Math.max(1, max - min);
  const W = 260, H = 48, PAD = 4;
  const inset = dots ? PAD : 0;
  const xAt = (i) => win.length === 1 ? W / 2 : inset + (i / (win.length - 1)) * (W - 2 * inset);
  const yAt = (r) => H - PAD - ((r - min) / span) * (H - 2 * PAD);
  const seq = win.map((r, i) => `${xAt(i).toFixed(1)},${yAt(r).toFixed(1)}`);
  const line = seq.map((p, i) => `${i === 0 ? "M" : "L"}${p}`).join(" ");
  const area = `M${xAt(0)},${H} L${seq.join(" L")} L${xAt(win.length - 1)},${H} Z`;
  return `<svg class="pz-curve" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" aria-hidden="true">` +
    `<rect x="0" y="0" width="${W}" height="${H}" fill="var(--surface)"/>` +
    `<path d="${area}" fill="var(--wash)"/>` +
    `<path d="${line}" fill="none" stroke="var(--action)" stroke-width="1.5" vector-effect="non-scaling-stroke"/>` +
    (dots ? win.map((r, i) => `<circle cx="${xAt(i)}" cy="${yAt(r)}" r="2.5" fill="var(--action)"/>`).join("") : "") +
    `</svg>`;
}

function renderRatingCurve(history) {
  const el = $("pz-progress");
  if (!el) return;
  const pts = (history || [])
    .filter((h) => h && h.rated && typeof h.rating_after === "number")
    .map((h) => h.rating_after);
  if (pts.length < 2) { el.hidden = true; el.innerHTML = ""; return; }
  const win = pts.slice(-24);
  const current = Math.round(win[win.length - 1]);
  const net = Math.round(win[win.length - 1] - win[0]);
  const netCls = net > 0 ? "up" : net < 0 ? "down" : "flat";
  const netStr = (net > 0 ? "+" : "") + net;

  el.classList.toggle("open", ratingCurveExpanded);
  el.innerHTML =
    `<button type="button" class="pz-progress-head" aria-expanded="${ratingCurveExpanded}">` +
    `<span class="pz-progress-title">Rating <b>${current}</b></span>` +
    `<span class="pz-progress-caret">▸</span></button>` +
    `<div class="pz-progress-body">` +
    `<div class="pz-progress-sub"><span class="pz-progress-net ${netCls}">${netStr} · last ${win.length}</span></div>` +
    ratingCurveSvg(win) +
    `</div>`;
  el.hidden = false;
  const head = el.querySelector(".pz-progress-head");
  if (head) head.onclick = () => {
    ratingCurveExpanded = !ratingCurveExpanded;
    el.classList.toggle("open", ratingCurveExpanded);
    head.setAttribute("aria-expanded", String(ratingCurveExpanded));
  };
}

function loadPuzzleResults() {
  try {
    puzzleResults = JSON.parse(sessionStorage.getItem("pzResults") || "[]");
  } catch (_) {
    puzzleResults = [];
  }
}

function recordPuzzleResult(ok) {
  puzzleResults.push(!!ok);
  if (puzzleResults.length > 20) puzzleResults = puzzleResults.slice(-20);
  try {
    sessionStorage.setItem("pzResults", JSON.stringify(puzzleResults));
  } catch (_) {}
  renderPuzzlePips();
}

export const exercises = [
  { source: "scan", day: "scan", title: "Tactic or not?", kind: "drill", engine: false },
  { source: "safety", day: "safety", title: "Safety", kind: "drill", engine: false },
  { source: "lines", day: "lines", title: "Line vision", kind: "drill", engine: false },
  { source: "lichess", day: "tactics", title: "Tactics", kind: "solve", engine: false },
  { source: "your_games", day: "your_games", title: "From your games", kind: "solve", engine: true },
  { source: "endgame", day: "endgame", title: "Endgames", kind: "solve", engine: true },
];

export function trainingChoice(source) {
  const exercise = exercises.find(item => item.source === source);
  const available = !!exercise && (!exercise.engine || !!puzzleConfigCache?.has_engine);
  return { source, known: !!exercise, available, title: exercise?.title || "Exercise", kind: exercise?.kind || "solve" };
}

export function drillProgress(days) {
  let done = 0, total = 0;
  const modes = [];
  for (const { source, day: key } of exercises) {
    const { available } = trainingChoice(source);
    const day = days[key];
    const target = day ? day.goal ?? day.total : days.goals?.[key];
    const enabled = available && target > 0;
    const complete = enabled && day?.done >= target;
    if (enabled) total++;
    if (complete) done++;
    modes.push({ source, available, day, target, complete });
  }
  return { done, total, modes };
}

export function nextExercise(days, empty = new Set()) {
  const open = drillProgress(days).modes.filter(({ source, available, target, complete }) =>
    available && target > 0 && !complete && !empty.has(source));
  const next = open.find(({ day }) => day?.done > 0) ?? open[0];
  return next ? { ...next, ...trainingChoice(next.source) } : null;
}

export function trainingSnapshot() {
  const previous = prevPuzzleSnapshot;
  if (puzzleDone && !stormShown) capturePrevPuzzle();
  const result = puzzleDone && !stormShown ? prevPuzzleSnapshot : null;
  prevPuzzleSnapshot = previous;
  updatePrevPuzzleButton();
  return { id: puzzleData?.id, result, previous };
}

function lockCardInput(locked) {
  if (locked) $("board").style.visibility = "hidden";
  $("board").inert = locked;
  $("pz-solve").inert = locked;
  $("solve-difficulty").inert = locked;
}

function showCardBoard() {
  const gen = puzzleGen;
  requestAnimationFrame(() => {
    if (gen !== puzzleGen) return;
    const board = $("board");
    if (board.offsetWidth) ground.redrawAll();
    board.style.visibility = "";
  });
}

function waitForConfirm({ button, squares, san, cancel }) {
  if (pendingAnswer) {
    const same = button && pendingAnswer.button === button;
    finishConfirmation();
    if (same) return false;
  }
  const confirm = $("pz-confirm");
  confirm.textContent = "Confirm " + (button ? button.textContent : san || squares.join(" → "));
  confirm.disabled = false;
  button?.setAttribute("aria-pressed", "true");
  if (squares) ground.set({ lastMove: squares });
  $("board").inert = true;
  return new Promise(resolve => { pendingAnswer = { button, squares, cancel, resolve }; });
}

function finishConfirmation(send = false) {
  if (!pendingAnswer) return;
  const { button, squares, cancel, resolve } = pendingAnswer;
  pendingAnswer = null;
  $("pz-confirm").textContent = "Confirm";
  $("pz-confirm").disabled = true;
  $("board").inert = false;
  button?.removeAttribute("aria-pressed");
  if (squares) {
    ground.set({ lastMove: puzzleLastMove || undefined });
    if (!send && isLines()) setLineOrigin(null);
  }
  if (!send) cancel?.();
  resolve(send);
}

function clearCard() {
  finishConfirmation();
  cancelAutoAdvance();
  if (isLines()) {
    ground.set({ blockTouchScroll: false, drawable: { enabled: true }, animation: { enabled: !reducedMotion.matches } });
  }
  puzzleBusy = true;
  puzzleDone = false;
  puzzleData = null;
  puzzleShapes = [];
  puzzleLastMove = null;
  answerPhase = scanPhase = null;
  ground.cancelMove();
  ground.stop();
  ground.setShapes([]);
  ground.setAutoShapes([]);
  $("board-overlay").replaceChildren();
  $("pz-quiz-result").replaceChildren();
  $("pz-verdict").textContent = "";
  $("pz-rating-change").textContent = "";
  $("pz-status").textContent = "";
  $("pz-prompt").classList.remove("endgame");
  $("solve-difficulty").open = false;
  $("solve-stats").open = false;
  if (!isQuizSource() && puzzleSource !== "endgame") $("pz-quiz-stats").hidden = true;
  $("board").classList.remove("shake");
  renderPuzzleBadge(null);
  for (const id of ["solve-difficulty", "pz-source", "pz-result", "pz-ghosts", "pz-prompt", "pz-safety", "pz-scan", "pz-lines",
    "pz-endgame-help", "pz-endgame-retry",
    "pz-quiz-result", "pz-game-source", "pz-position", "pz-retry", "pz-home", "pz-import"]) $(id).hidden = true;
  clearSolutionPlayback();
  puzzleChatReset();
  syncSafetyPick();
}

export async function setPuzzleMode(on, opts = {}) {
  if (!on && !puzzleMode) return;
  puzzleGen++;
  quizDayGen++;
  puzzleMode = on;
  branchRun = opts.branch || null;
  $("board").style.visibility = "";
  lockCardInput(false);
  document.body.classList.toggle("puzzle-mode", on);
  clearCard();
  renderQuizDay(null);
  clearPrevPuzzle();
  if (stormShown) setStormMode(false);
  syncSafetyPick();
  document.body.classList.remove("puzzle-unrated");
  if (!on) return;
  if (!puzzleConfigCache?.enabled) return false;
  statGen++;
  clearBoardShapes();
  loadPuzzleResults();
  if (opts.kind === "storm") {
    setStormMode(true);
    return;
  }
  return setPuzzleSource(opts.source, opts);
}

// Resume the puzzle the server still has in progress (after a browser reload). Returns false if
// there's nothing to resume (e.g. the server restarted), so the caller loads a fresh puzzle.
async function resumeCurrentPuzzle(expectedId) {
  if (puzzleSource === "endgame") return false;
  const myGen = puzzleGen;
  lockCardInput(true);
  pzStatus("Checking your puzzle…");
  let cur;
  try {
    cur = await cardRequest("/api/puzzle/current");
    if (typeof cur?.active !== "boolean") throw new Error();
  } catch (_) {
    if (myGen !== puzzleGen) return true;
    if (expectedId != null) return false;
    pzStatus("Could not check your puzzle. Retry to resume.");
    $("pz-retry").onclick = async () => {
      const retry = setPuzzleMode(true, { kind: "solve", source: puzzleSource, resume: true, branch: branchRun });
      const gen = puzzleGen;
      if ((await retry) === false && gen === puzzleGen) pzStatus($("train-engine").textContent);
    };
    $("pz-retry").hidden = false;
    return true;
  }
  if (myGen !== puzzleGen) return true; // superseded; caller should not load another
  if (!cur?.active || cur.finished || !cur.fen || !cur.id) return false;
  if (expectedId != null && expectedId !== cur.id) return false;
  if (puzzleSource === "your_games" && cur.source !== "your_games") return false;
  const isMine = cur.source === "your_games";
  if (cur.source && !isMine && cur.source !== "lichess") return false;
  puzzleData = {
    id: cur.id,
    source: cur.source || "lichess",
    side_to_move: cur.side_to_move,
    themes: cur.themes || [],
    rating: cur.rating,
    your_rating: cur.your_rating,
    game_id: cur.game_id,
    reviewed_side: cur.reviewed_side,
    ply: cur.ply,
    win_drop: cur.win_drop,
    games: cur.games,
    dates: cur.dates,
    badge: cur.badge,
    game_url: cur.game_url,
    fen: cur.fen,
    solve_fen: cur.fen,
    setup_san: cur.setup_san,
    played_uci: cur.played_uci,
    played_san: cur.played_san,
  };
  const requested = puzzleSource;
  puzzleSource = puzzleData.source;
  if (requested !== puzzleSource) {
    lsSet(PZ_SOURCE_KEY, puzzleSource);
    updateTrainingRoute(puzzleSource);
    syncSourceUI();
  }
  puzzleDone = false;
  puzzleFailed = !!cur.failed;
  puzzleHinted = !!cur.hinted;
  puzzleMissRating = null;
  puzzleBusy = false;
  puzzleChatReset();
  clearSolutionPlayback();
  puzzleShapes = mistakePlayedShape(puzzleData); // grey "you played" arrow for mistake puzzles
  const su = cur.setup_move;
  puzzleLastMove = su && [su.slice(0, 2), su.slice(2, 4)];
  puzzleSolveColor = cur.side_to_move || "white";
  setOrient(puzzleSolveColor);
  $("pz-result").hidden = true;
  $("pz-explain-out").hidden = true;
  $("pz-explain").disabled = false;
  $("pz-prompt").hidden = false;
  $("pz-ghosts").hidden = false;
  renderPositionInfo(puzzleData);
  renderSolveControls(puzzleData);
  renderDeckStatus(deckStatus);
  refreshQuizDay();
  $("pz-prompt-sub").textContent = puzzlePrompt(isMine);
  renderPuzzleBadge(isMine ? puzzleData : null);
  $("pz-next").textContent = "Next puzzle →";
  setGhosts(null);
  updatePuzzleStats(cur.your_rating, puzzleStreak);
  chess.load(cur.fen);
  lockCardInput(false);
  renderPuzzleBoard(true, false);
  pzStatus(puzzleFailed ? "Resumed — keep trying, or press Show solution." : "Resumed your puzzle.");
  showCardBoard();
  return true;
}

async function loadNextPuzzle() {
  if (!puzzleMode || stormShown) return;
  if (!trainingChoice(puzzleSource).available) {
    pzStatus($("train-engine").textContent + " Go back to choose another activity.");
    return;
  }
  // Remember the puzzle we're leaving so "‹ Previous" can bring it back — but only if it was
  // finished (a solve or a shown solution is worth revisiting; a skipped, unsolved one isn't, and
  // can't be re-rendered in review mode anyway, so leaving it just drops any stale snapshot).
  if (puzzleDone || (puzzleData && !isQuizSource())) window.scrollTo(0, 0);
  if (puzzleDone) capturePrevPuzzle();
  else clearPrevPuzzle();
  clearCard();
  if (isQuizSource() || puzzleSource === "endgame") renderQuizDay(null);
  const myGen = ++puzzleGen; // cancel any in-flight handler from the puzzle we're leaving
  puzzleBusy = true; // lock the board until the new puzzle is in place
  syncSafetyPick();
  lockCardInput(true);
  pzStatus("Loading…");
  const q = new URLSearchParams();
  const src = puzzleSource;
  if (src && src !== "lichess") q.set("source", src);
  if (puzzleDifficulty && src === "lichess") q.set("difficulty", puzzleDifficulty);
  if (puzzleWeakness && src === "lichess") q.set("weakness", "1");
  if (branchRun) {
    q.set("side", branchRun.side);
    q.set("moves", branchRun.moves);
  }
  const complete = !!branchRun && branchRun.done >= branchRun.total;
  let p;
  try {
    p = complete ? { empty: "This run is finished.", deck: deckStatus } :
      await cardRequest("/api/puzzle/next?" + q.toString());
    if (src === "lines" && p && !p.empty && !p.error && (
      !p.id || !validateFen(p.fen).ok || p.kind !== "reply" ||
      !Array.isArray(p.words) || ![3, 4, 5, 6, 7].includes(p.words.length) || !p.question
    )) throw new Error();
  } catch (_) {
    p = { error: "Couldn't load a puzzle." };
  }
  if (myGen !== puzzleGen) return; // superseded by another load
  const served = p?.source || "lichess";
  const matches = served === src || (src === "lichess" && served === "your_games");
  if (!p?.fen || p.error || !matches) {
    if (src === "lines") puzzleBusy = false;
    lockCardInput(false);
    if (p?.deck && src === "your_games") {
      $("pz-source").hidden = false;
      renderDeckStatus(p.deck);
    }
    $("pz-retry").onclick = loadNextPuzzle;
    $("pz-retry").hidden = !!p?.empty;
    $("pz-home").hidden = !p?.empty || !!branchRun;
    if (p?.day) renderQuizDay(p.day);
    refreshQuizDay();
    const emptyDrill = src === "scan" ? p?.day?.total === 0 : src === "safety" && !!p?.day;
    $("pz-import").hidden = !emptyDrill && p?.deck?.cards !== 0;
    pzStatus(p?.empty || p?.error || "No puzzles available.");
    return;
  }
  applyPuzzle(p);
  showCardBoard();
}

function applyPuzzle(p) {
  const myGen = ++puzzleGen; // this is now the current puzzle; older handlers are superseded
  puzzleData = p;
  puzzleDone = false;
  puzzleFailed = false;
  puzzleHinted = false;
  puzzleMissRating = null;
  puzzleBusy = true;
  // Mistake puzzles: seed with a grey "you played" arrow of the move the player actually made in
  // that game, so they can see what to improve on (curated tactics have no such move to show).
  puzzleShapes = mistakePlayedShape(p);
  puzzleLastMove = null; // no carry-over highlight from the previous puzzle
  puzzleChatReset(); // a new puzzle drops any follow-up chat thread
  clearSolutionPlayback(); // a new puzzle supersedes the previous puzzle's solution step-through
  puzzleSolveColor = p.side_to_move || "white";
  setOrient(puzzleSolveColor);
  pzStatus("");

  // Reset the result/prompt cards.
  $("pz-result").hidden = true;
  $("pz-explain-out").hidden = true;
  $("pz-explain-out").innerHTML = "";
  $("pz-prompt").hidden = false;
  $("pz-ghosts").hidden = false;
  $("pz-explain").disabled = false;
  renderPositionInfo(p);
  if (isLines()) {
    answerPhase = "ask";
    $("pz-next").textContent = "Next card →";
    setQuizPrompt(p.question);
    setGhosts("call");
    renderQuizDay(p.day);
    chess.load(p.fen);
    ground.set({ blockTouchScroll: true, drawable: { enabled: false } });
    renderPuzzleBoard(false, false);
    setLineOrigin(null);
    puzzleBusy = false;
    lockCardInput(false);
    updatePrevPuzzleButton();
    return;
  }
  const endgame = p.source === "endgame";
  const isMine = p.source === "your_games" || endgame;
  const scan = isScan(p);
  const safety = isSafety(p);
  if (!isQuizSource()) {
    renderSolveControls(p);
    renderDeckStatus(p.deck);
    refreshQuizDay();
  }
  $("pz-prompt-sub").textContent = puzzlePrompt(isMine);
  renderPuzzleBadge(isMine || scan || safety ? p : null);
  $("pz-scan").hidden = !scan;
  $("pz-safety").hidden = !safety;
  $("pz-quiz-result").hidden = true;
  $("pz-quiz-result").innerHTML = "";
  $("pz-next").textContent = scan || safety ? "Next card →" : "Next puzzle →";
  if (scan) applyScan(p);
  else if (safety) applySafety(p);
  else if (endgame) {
    renderQuizDay(p.day);
    $("pz-prompt").classList.add("endgame");
    $("pz-prompt-line").textContent = p.goal === "win" ? "Win it" : "Hold the draw";
    $("pz-prompt-sub").textContent = `Move ${p.move_index} of ${p.move_limit}`;
    if (p.tip) {
      const help = $("pz-endgame-help");
      const [label, win, draw = win] = ENDGAME_TIPS[p.tip];
      help.querySelector("summary").textContent = "Tip: " + label;
      help.querySelector("li").textContent = p.goal === "win" ? win : draw;
      help.open = true;
      help.hidden = false;
    }
    $("pz-next").textContent = "Next →";
    setGhosts("play");
  } else setGhosts(null);
  if (puzzleConfigCache) updatePuzzleStats(p.your_rating, puzzleConfigCache.streak);
  else updatePuzzleStats(p.your_rating, null);

  // Show the position BEFORE the setup move, then play it in with a short animation.
  chess.load(p.fen);
  renderPuzzleBoard(false, false);

  setTimeout(() => {
    if (myGen !== puzzleGen) return; // a newer puzzle loaded while we waited
    const su = p.setup_move;
    if (su) {
      const setup = chess.move({ from: su.slice(0, 2), to: su.slice(2, 4), promotion: su.slice(4) || undefined });
      if (setup?.san && (!isQuizSource() || !p.setup_san)) {
        p.setup_san = setup.san;
        renderPositionInfo(p);
      }
      puzzleLastMove = [su.slice(0, 2), su.slice(2, 4)];
    }
    if (safety) puzzleShapes = answerShapes({ move: p.move, squares: [] });
    renderPuzzleBoard(!safety && (!scan || scanPhase === "line"));
    puzzleBusy = false;
    lockCardInput(false);
  }, endgame ? 0 : 430);
  updatePrevPuzzleButton(); // show "‹ Previous" if we just auto-advanced off a finished puzzle
}

// Grey "you played" arrow for a mistake puzzle: the move the player actually made in that game, so
// they can see what to beat. Curated tactics (or a puzzle missing the data) get no arrow -> [].
function mistakePlayedShape(p) {
  if (!p || p.source !== "your_games" || !p.played_uci) return [];
  const u = p.played_uci;
  return [{ orig: u.slice(0, 2), dest: u.slice(2, 4), brush: "grey" }];
}

function puzzlePrompt(isMine) {
  return isMine ? "Find a better move than you played" : "Find the best move";
}

function isScan(p = puzzleData) {
  return !!p && p.source === "scan";
}

function refutationShapes(ucis) {
  return (ucis || []).slice(0, 3).map((u) => ({ orig: u.slice(0, 2), dest: u.slice(2, 4), brush: "red" }));
}

async function playLine(ucis, myGen) {
  for (const uci of ucis) {
    chess.move({ from: uci.slice(0, 2), to: uci.slice(2, 4), promotion: uci.slice(4) || undefined });
    puzzleLastMove = [uci.slice(0, 2), uci.slice(2, 4)];
    renderPuzzleBoard(false);
    await sleep(480);
    if (myGen !== puzzleGen) return;
  }
}

function wordsList(words) {
  if (!words || !words.length) return "";
  return `<ol class="pz-scan-words">${words.map((w) => `<li>${escapeHtml(w)}</li>`).join("")}</ol>`;
}

function renderPositionInfo(p) {
  const info = $("pz-position");
  if (isLines(p)) {
    info.hidden = true;
    $("pz-lines").innerHTML = wordsList(p.words);
    $("pz-lines").hidden = false;
    return;
  }
  const side = p.side_to_move || p.reviewed_side;
  info.hidden = !side && !p.setup_san;
  const white = side === "white";
  info.querySelector(".disk").classList.toggle("white", white);
  $("pz-side").parentElement.hidden = !side;
  $("pz-side").textContent = white ? "White to move" : "Black to move";
  const last = $("pz-last");
  last.parentElement.hidden = !p.setup_san;
  const ply = p.ply - 1;
  const number = isQuizSource() && side && Number.isInteger(ply) && ply > 0 ? Math.ceil(ply / 2) + (white ? "…" : ".") : "";
  last.textContent = p.setup_san ? number + p.setup_san : "";
}

function renderSolveControls(p) {
  const personal = isUnratedSource();
  document.body.classList.toggle("puzzle-unrated", personal);
  if (p.source === "endgame") return;
  $("pz-source").hidden = false;
  $("pz-prompt-line").textContent = "";
  const menu = $("solve-difficulty");
  menu.hidden = personal;
  menu.open = false;
  const level = Number.isFinite(p.rating) ? p.rating : "–";
  $("solve-level").textContent = level;
  menu.querySelector("summary").setAttribute("aria-label", "Difficulty " + level);
  renderQuizStats({ deck: deckStats });
}

function renderQuizDay(day) {
  const el = $("pz-quiz-day");
  const show = !stormShown && !!day?.text;
  el.hidden = !show;
  el.textContent = show ? day.text : "";
}

function setGhosts(scanStep) {
  $("pz-confirm").hidden = !isCoarsePointer();
  $("pz-hint").hidden = !!scanStep;
  $("pz-solution").hidden = !!scanStep && !["line", "prove"].includes(scanStep);
  $("pz-skip").hidden = !!scanStep || !trainingChoice(puzzleSource).available;
  $("pz-solution").textContent = scanStep === "prove" ? "Show it" : scanStep ? "Show line" : "Show solution";
}

function setQuizPrompt(full, fallback = "") {
  const text = full || fallback;
  const split = text.indexOf("?") + 1 || text.length;
  $("pz-prompt-line").textContent = text.slice(0, split);
  $("pz-prompt-sub").textContent = text.slice(split).trim();
}

function applyScan(p) {
  scanPhase = "call";
  $("pz-scan-note").hidden = true;
  $("pz-scan-note").innerHTML = "";
  $("pz-scan-call").hidden = false;
  $("pz-scan-yes").setAttribute("aria-pressed", "false");
  setQuizPrompt("Do you have a tactic?");
  setGhosts("call");
  renderQuizDay(p.day);
}

async function scanCall(call) {
  if (!isScan() || scanPhase !== "call" || puzzleBusy || puzzleDone) return;
  const myGen = puzzleGen;
  if (call === "tactic" && isCoarsePointer()) {
    if (!await waitForConfirm({ button: $("pz-scan-yes") }) || myGen !== puzzleGen) return;
  }
  puzzleBusy = true;
  let res;
  try {
    res = await cardRequest("/api/puzzle/answer", () => ({ id: puzzleData.id, call }));
  } catch (_) {
    if (myGen !== puzzleGen) return;
    puzzleBusy = false;
    pzStatus("Couldn't send your call. Try again.");
    return;
  }
  if (myGen !== puzzleGen) return;
  puzzleBusy = false;
  if (res.error) {
    pzStatus(res.error);
    return;
  }
  if (res.phase === "line") {
    scanPhase = "line";
    $("pz-scan-call").hidden = true;
    const result = $("pz-quiz-result");
    result.innerHTML = `<p class="pz-scan-odds" id="pz-scan-odds" role="status">${escapeHtml(res.odds)}</p>`;
    result.hidden = false;
    $("pz-result").hidden = false;
    setQuizPrompt("Play it: every move until it wins.");
    setGhosts("line");
    pzStatus("");
    renderPuzzleBoard(true);
    return;
  }
  if (res.phase === "prove") {
    scanPhase = "prove";
    $("pz-scan-call").hidden = true;
    $("pz-prev").hidden = true;
    setQuizPrompt(res.prompt);
    pzStatus("");
    askForReply(res);
    return;
  }
  finishScan(res);
}

function showScanNote(head, refutation, tail) {
  const note = $("pz-scan-note");
  const why = refutation && refutation.why ? ` ${refutation.san}: ${refutation.why}.` : "";
  note.innerHTML = `<div><b>${escapeHtml(head)}</b>${escapeHtml(why)}</div>` + wordsList(refutation && refutation.words) +
    (tail ? `<p class="pz-scan-retry">${escapeHtml(tail)}</p>` : "");
  note.classList.toggle("safe", !refutation);
  note.hidden = false;
}

function playReply(reply) {
  const move = chess.move({ from: reply.slice(0, 2), to: reply.slice(2, 4), promotion: reply.slice(4) || undefined });
  puzzleLastMove = [reply.slice(0, 2), reply.slice(2, 4)];
  puzzleShapes = [];
  return move;
}

async function scanMoveResult(res, dest, myGen) {
  if (res.correct && !res.is_complete) {
    await sleep(280);
    if (myGen !== puzzleGen) return;
    playReply(res.opponent_reply_uci);
    $("pz-scan-note").hidden = true;
    renderPuzzleBoard(true);
    pzStatus(res.verdict === "keeps" ? "That works too. Keep going." : "");
    puzzleBusy = false;
    return;
  }
  if (res.correct) {
    const kind = res.result.ok ? "ok" : "part";
    blinkSquare(dest, kind);
    renderPuzzleBoard(false);
    puzzleBusy = false;
    finishScan(res.result);
    return;
  }
  blinkSquare(dest, "bad");
  shakeBoard();
  await sleep(440);
  if (myGen !== puzzleGen) return;
  chess.undo();
  puzzleLastMove = null;
  if (res.can_retry) {
    puzzleShapes = refutationShapes(res.refutation_uci);
    renderPuzzleBoard(true);
    showScanNote(res.headline, res.refutation, "One more try: play another move on the board, or tap Show line.");
    $("board").scrollIntoView({ block: "nearest" });
    pzStatus("");
    puzzleBusy = false;
    return;
  }
  puzzleShapes = [];
  renderPuzzleBoard(false);
  if (!res.false_alarm) {
    showScanNote(res.headline, res.refutation);
    await sleep(700);
    if (myGen !== puzzleGen) return;
    await playLine(res.solution_uci || [], myGen);
    if (myGen !== puzzleGen) return;
  }
  puzzleBusy = false;
  finishScan(res.result, { headline: res.headline, refutation: res.refutation });
}

function chipShapes(chip) {
  const shapes = [];
  for (const find of chip.finds || []) {
    if (chip.name === "line") {
      shapes.push({ orig: find[0], dest: find[1], brush: "yellow" });
      for (const sq of find.slice(2)) shapes.push({ orig: sq, brush: "yellow" });
    } else if (chip.name === "overloaded") {
      shapes.push({ orig: find[0], brush: "yellow" });
      for (const sq of find.slice(1)) shapes.push({ orig: find[0], dest: sq, brush: "yellow" });
    } else {
      for (const sq of find) shapes.push({ orig: sq, brush: "yellow" });
    }
  }
  return shapes;
}

function showScanChip(name) {
  const result = puzzleData && puzzleData._scanResult;
  const chip = result && result.chips.find((c) => c.name === name);
  if (!chip) return;
  ++solutionGen;
  if (solutionPlay) solutionGotoStep(0);
  else chess.load(puzzleData.solve_fen);
  puzzleLastMove = null;
  puzzleShapes = chipShapes(chip);
  renderPuzzleBoard(false);
  for (const row of document.querySelectorAll("#pz-quiz-result [data-scan-chip]")) {
    row.classList.toggle("shown", row.dataset.scanChip === name);
  }
}

function scanLine(result, which) {
  if (which === "line" && result.line) return result.line;
  const played = { yours: result.your_move, best: result.best }[which] || result.tries[Number(which)];
  return played ? { base: puzzleData.solve_fen, ucis: played.ucis, sans: played.sans } : null;
}

function playScanLine(which) {
  const result = puzzleData && puzzleData._scanResult;
  const line = result && scanLine(result, which);
  if (line) startSolutionPlayback({ solved: result.ok, animate: true, line });
}

function chipRows(chips) {
  return chips
    .filter((c) => c.detector)
    .map((c) =>
      `<button type="button" class="pz-scan-cmp" data-scan-chip="${escapeHtml(c.name)}">` +
        `<span class="pz-scan-cmp-label">${escapeHtml(c.label)}</span>` +
        `<span class="pz-scan-cmp-text">${escapeHtml(c.text)}</span>` +
      `</button>`)
    .join("");
}

function renderScanResult(result, extra) {
  const parts = [];
  if (result.proof_note) parts.push(`<p class="pz-scan-reveal">${escapeHtml(result.proof_note)}</p>`);
  if (extra.headline) parts.push(`<p class="pz-scan-reveal">${escapeHtml(extra.headline)}</p>`);
  if (extra.refutation) {
    const wrong = extra.refutation;
    const why = wrong.why ? `: ${wrong.why}` : "";
    parts.push(`<div class="pz-scan-try"><b>${escapeHtml(`Your move ${wrong.san}${why}.`)}</b>${wordsList(wrong.words)}</div>`);
  }
  if (result.credit) parts.push(`<p>${escapeHtml(result.credit.text)}</p>`);
  if (result.free) parts.push(`<p>${escapeHtml(result.free)}</p>`);
  if (result.your_move) {
    const yours = result.your_move;
    const head = yours.best ? `${yours.san} is the best move here, but it is not a tactic.` : `Your move ${yours.san}: ${yours.why}.`;
    parts.push(`<button type="button" class="pz-scan-try" data-scan-play="yours"><b>${escapeHtml(head)}</b>${wordsList(yours.words)}</button>`);
  }
  if (result.note) parts.push(`<p>${escapeHtml(result.note)}</p>`);
  if (result.line) {
    parts.push(`<div class="pz-scan-h">The tactic</div>` + wordsList(result.line.words) +
      `<button type="button" class="pz-ghost" data-scan-play="line">▶ Play line</button>`);
  }
  if (result.tries.length || result.tries_note) {
    const row = (t, i) => `<button type="button" class="pz-scan-try" data-scan-play="${i}"><b>${escapeHtml(t.text)}</b>${wordsList(t.words)}</button>`;
    const shown = result.tries.slice(0, result.tries_shown).map(row).join("");
    const rest = result.tries.slice(result.tries_shown).map((t, i) => row(t, i + result.tries_shown)).join("");
    parts.push(`<div class="pz-scan-h">Why nothing works</div>` + shown +
      (result.tries_more ? `<div class="pz-scan-more" hidden>${rest}</div><button type="button" class="pz-ghost" data-scan-more>${escapeHtml(result.tries_more)}</button>` : "") +
      (result.tries_note ? `<p>${escapeHtml(result.tries_note)}</p>` : ""));
  }
  const chips = chipRows(result.chips);
  parts.push(chips ? `<div class="pz-scan-h">Conditions in their position</div>` + chips : "<p>No conditions detected.</p>");
  parts.push(`<p class="pz-scan-odds">${escapeHtml(result.odds)}</p>`);
  if (result.times && result.times.text) parts.push(`<p class="pz-scan-time">${escapeHtml(result.times.text)}</p>`);
  const el = $("pz-quiz-result");
  el.innerHTML = parts.join("");
  el.hidden = false;
}

function finishScan(result, extra = {}) {
  puzzleDone = true;
  scanPhase = "done";
  pzStatus("");
  puzzleData._scanResult = result;
  puzzleData._outcome = result.ok ? "solved_first_try" : result.outcome === "hit" ? "solved_with_hints" : "failed";
  puzzleData._yourMove = null;
  $("pz-prompt").hidden = true;
  $("pz-ghosts").hidden = true;
  $("pz-scan").hidden = true;
  $("pz-result").hidden = false;
  const verdict = $("pz-verdict");
  verdict.className = "pz-verdict " + (result.ok ? "ok" : result.outcome === "hit" ? "part" : "bad");
  verdict.textContent = result.headline;
  $("pz-theme").innerHTML = result.motif ? `Motif: <b>${escapeHtml(result.motif)}</b>` : "";
  renderScanResult(result, extra);
  $("pz-replay").hidden = !puzzleData.game_id;
  $("pz-explain").hidden = !(puzzleConfigCache && puzzleConfigCache.has_llm && result.expected === "tactic");
  renderQuizDay(result.day);
  presentResult();
  loadPuzzleStatCard();
  const which = result.line ? "line" : result.your_move ? "yours" : result.best ? "best" : "0";
  const line = scanLine(result, which);
  if (line && line.ucis && line.ucis.length) {
    startSolutionPlayback({ solved: result.ok, animate: result.outcome !== "hit", line });
  } else {
    clearSolutionPlayback();
  }
}

function renderQuizStats(st) {
  const card = $("pz-quiz-stats");
  const mine = puzzleSource === "your_games" || puzzleData?.source === "your_games";
  const { title, kind } = trainingChoice(mine ? "your_games" : puzzleSource);
  const block = st && st[mine ? "deck" : puzzleSource];
  if (!block || !block.n) {
    card.hidden = true;
    card.innerHTML = "";
    return;
  }
  const open = lsGet("pzQuizStatsOpen") === "1";
  const lines = block.lines.concat(block.motifs ? [block.motifs] : []);
  card.innerHTML =
    `<button type="button" class="pz-statcard-toggle" aria-expanded="${open}">` +
      `${escapeHtml(kind === "drill" ? title + " stats" : title)} <span class="pz-statcard-caret">${open ? "▾" : "▸"}</span></button>` +
    `<div class="pz-scan-stats-body"${open ? "" : " hidden"}>` +
      lines.map((line) => `<p>${escapeHtml(line)}</p>`).join("") +
    `</div>`;
  card.hidden = false;
}

function isSafety(p = puzzleData) {
  return !!p && p.source === "safety";
}

function isLines(p = puzzleData) {
  return p?.source === "lines";
}

function isQuizSource() {
  return !stormShown && trainingChoice(puzzleSource).kind === "drill";
}

function isUnratedSource() {
  if (!stormShown && (puzzleData?.source === "your_games" || puzzleSource === "endgame")) return true;
  return isQuizSource() || (!stormShown && puzzleSource === "your_games");
}

function answerShapes(marks) {
  const shapes = [];
  if (marks.move) shapes.push({ orig: marks.move.slice(0, 2), dest: marks.move.slice(2, 4), brush: "blue" });
  if (marks.threat) shapes.push({ orig: marks.threat.slice(0, 2), dest: marks.threat.slice(2, 4), brush: "red" });
  for (const square of marks.squares) shapes.push({ orig: square, brush: "red" });
  if (marks.pick) shapes.push({ orig: marks.pick, brush: marks.pick_ok ? "green" : "yellow" });
  return shapes;
}

function applySafety(p) {
  answerPhase = "ask";
  $("pz-safety-safe").disabled = false;
  $("pz-safety-unsafe").disabled = false;
  $("pz-safety-unsafe").setAttribute("aria-pressed", "false");
  setQuizPrompt(p.question, `Is ${p.move_san} safe?`);
  setGhosts("call");
  renderQuizDay(p.day);
}

function syncSafetyPick() {
  const waiting = puzzleMode && !stormShown && isSafety() && answerPhase === "pick" && !puzzleBusy && !puzzleDone;
  $("board").classList.toggle("safety-pick", waiting);
  if (isSafety() && answerPhase === "pick") {
    setQuizPrompt(waiting ? "What do you lose? Tap that piece, or your king if it's mate." : puzzleData.question);
  }
}

function safetyUnsafe() {
  if (!isSafety() || answerPhase !== "ask" || puzzleBusy || puzzleDone) return;
  answerPhase = "pick";
  $("pz-safety-safe").disabled = true;
  $("pz-prev").hidden = true;
  $("pz-safety-unsafe").setAttribute("aria-pressed", "true");
  $("pz-safety-instruction").textContent = "↑ Tap the piece you lose on the board (your king if it's mate)";
  syncSafetyPick();
  pzStatus("");
}

function setLineOrigin(square) {
  puzzleData._from = square;
  puzzleShapes = square ? [{ orig: square, brush: "blue" }] : [];
  drawArrows();
  $("pz-prompt-sub").textContent =
    square ? `From ${square}. Tap ${square} again to clear.` : "Tap the start square, then the destination.";
  pzStatus("");
}

export function onPuzzleSquare(square) {
  if (pendingAnswer) return finishConfirmation();
  if (!puzzleMode || stormShown || puzzleBusy || puzzleDone) return;
  if (isLines() && answerPhase === "ask") {
    $("pz-retry").hidden = true;
    if (!puzzleData._from) return setLineOrigin(square);
    if (square === puzzleData._from) return setLineOrigin(null);
    return sendAnswer(puzzleData.kind, square);
  } else if (isSafety()) {
    if (answerPhase === "pick") sendAnswer("unsafe", square);
    else if (answerPhase === "ask") pzStatus("Tap Safe or Unsafe first.");
  }
}

async function sendAnswer(call, square = null) {
  if (puzzleBusy || puzzleDone) return;
  if (isLines()) {
    if (call !== puzzleData.kind || answerPhase !== "ask") return;
  } else if (!isSafety() || answerPhase !== (call === "safe" ? "ask" : "pick")) return;
  const myGen = puzzleGen;
  if (square && isCoarsePointer()) {
    const squares = call === "reply" ? [puzzleData._from, square] : [square];
    if (!await waitForConfirm({ squares }) || myGen !== puzzleGen) return;
  }
  puzzleBusy = true;
  syncSafetyPick();
  let res;
  try {
    res = await cardRequest("/api/puzzle/answer", () =>
      call === "reply" ? { id: puzzleData.id, call, uci: puzzleData._from + square } : { id: puzzleData.id, call, square });
    if (myGen !== puzzleGen) return;
    if (res?.phase === "prove" && isSafety() && !res.error) {
      if (!res.prompt || !Array.isArray(res.legal_moves) || !res.legal_moves.length) throw new Error("Incomplete reply position");
      chess.load(res.fen);
    } else if (!res?.error && res?.phase !== "done") {
      throw new Error("Missing answer");
    } else if (isLines() && !res.error) {
      if (res.line?.base !== puzzleData.fen || !res.line.ucis?.length || !res.marks) throw new Error();
      puzzleData._answerResult = res;
      pzStatus("Playing the line…");
      await playAnswerLine(answerStep());
    }
  } catch (_) {
    res = { error: "Couldn't send your answer. Try again." };
  }
  if (myGen !== puzzleGen) return;
  puzzleBusy = false;
  if (res.error) {
    if (isLines()) {
      clearSolutionPlayback();
      chess.load(puzzleData.fen);
      setLineOrigin(null);
      renderPuzzleBoard(false, false);
      $("pz-retry").onclick = loadNextPuzzle;
      $("pz-retry").hidden = false;
    }
    syncSafetyPick();
    pzStatus(res.error);
    return;
  }
  pzStatus("");
  if (isSafety() && res.phase === "prove") {
    $("pz-safety-unsafe").disabled = true;
    $("pz-prev").hidden = true;
    setQuizPrompt(res.prompt);
    puzzleLastMove = [puzzleData.move.slice(0, 2), puzzleData.move.slice(2, 4)];
    askForReply(res, puzzleData.move_san);
    return;
  }
  finishAnswer(res);
}

function askForReply(res, san) {
  answerPhase = "prove";
  puzzleData._legalReplies = res.legal_moves;
  puzzleShapes = [];
  setGhosts("prove");
  if (san) renderPositionInfo({ side_to_move: turnColor(), setup_san: san, ply: puzzleData.ply + 1 });
  renderPuzzleBoard(true);
}

function renderAnswerResult(result) {
  const parts = [];
  if (result.title) {
    parts.push(`<p class="pz-scan-reveal">${escapeHtml(result.title)}</p>`, `<p>${escapeHtml(result.explain)}</p>`);
    if (result.steps.length) parts.push(`<div class="pz-scan-h">${escapeHtml(result.steps_lead)}</div>` + wordsList(result.steps));
    if (result.why.length) {
      parts.push(`<button type="button" class="pz-statcard-toggle" data-answer-why aria-expanded="false">` +
        `Explain why <span class="pz-statcard-caret">▸</span></button><div hidden>${wordsList(result.why)}</div>`);
    }
  }
  parts.push(`<button type="button" class="pz-ghost" data-answer-play>▶ Play line</button>`);
  if (result.note) parts.push(`<p class="pz-scan-time">${escapeHtml(result.note)}</p>`);
  if (result.times && result.times.text) parts.push(`<p class="pz-scan-time">${escapeHtml(result.times.text)}</p>`);
  const el = $("pz-quiz-result");
  el.innerHTML = parts.join("");
  el.hidden = false;
}

function finishAnswer(result) {
  puzzleDone = true;
  answerPhase = "done";
  puzzleData._answerResult = result;
  puzzleData._outcome = result.ok ? "solved_first_try" : "failed";
  puzzleData._yourMove = null;
  $("pz-prompt").hidden = true;
  $("pz-ghosts").hidden = true;
  $("pz-safety").hidden = true;
  $("pz-result").hidden = false;
  const verdict = $("pz-verdict");
  const grade = result.ok ? "ok" : result.outcome === "wrong_piece" ? "part" : "bad";
  verdict.className = "pz-verdict " + (result.found ? "part" : result.found === false ? "bad" : grade);
  verdict.textContent = result.headline;
  $("pz-theme").innerHTML = result.tags?.length ? `<b>${escapeHtml(result.tags.join(" · "))}</b>` : "";
  renderAnswerResult(result);
  $("pz-replay").hidden = !puzzleData.game_id;
  $("pz-explain").hidden = true;
  renderQuizDay(result.day);
  presentResult();
  loadPuzzleStatCard();
  if (isLines()) {
    updateSolutionNav();
    return;
  }
  clearSolutionPlayback();
  if (result.found === false) puzzleShapes = refutationShapes([result.expected_uci]);
  else if (result.found) puzzleShapes = [];
  else puzzleShapes = answerShapes(result.marks);
  renderPuzzleBoard(false);
}

function answerStep() {
  return puzzleData.words.length + 1;
}

function playAnswerLine(restAt) {
  const result = puzzleData && puzzleData._answerResult;
  if (result) return startSolutionPlayback({ solved: result.ok, animate: true, line: result.line, restAt });
}

// --- puzzle follow-up chat (revealed only after "Explain why") -----------------------------------

// Drop any follow-up chat thread + hide the panel (called on each new/resumed puzzle).
function puzzleChatReset() {
  puzzleChatBusy = false;
  $("pz-chat-send").disabled = false;
  puzzleChatSession = null;
  puzzleChatFen = null;
  const box = $("pz-chat-messages");
  if (box) box.innerHTML = "";
  const chat = $("pz-chat");
  if (chat) chat.hidden = true;
  const input = $("pz-chat-input");
  if (input) input.value = "";
}

async function sendPuzzleChat(ev) {
  const gen = puzzleGen;
  ev.preventDefault();
  if (puzzleChatBusy || !puzzleData) return;
  cancelAutoAdvance(); // engaging with the coach means stay on this puzzle
  const input = $("pz-chat-input");
  const q = input.value.trim() || "Can you explain that a bit more?";
  input.value = "";
  addChatMsg("user", q, "pz-chat-messages");
  puzzleChatBusy = true;
  $("pz-chat-send").disabled = true;
  const pending = addChatMsg("bot pending", "Coach is looking into it (thinking)", "pz-chat-messages");
  // The move to reason about: for a mistake puzzle it's the move played in the game; for a tactic
  // it's whatever wrong move they tried (if any). The chat grounds on the puzzle's solve position.
  const moveInQuestion =
    puzzleData.source === "your_games" ? puzzleData.played_uci : puzzleData._yourMove || null;
  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        question: q,
        fen: puzzleChatFen || puzzleData.solve_fen || puzzleData.fen || null,
        last_move: moveInQuestion,
        session_id: puzzleChatSession,
        use_profile: personalizeHistory,
      }),
    }).then((r) => r.json());
    if (gen !== puzzleGen) return;
    pending.remove();
    if (res.error) {
      addChatMsg("bot err", res.error, "pz-chat-messages");
    } else {
      addChatMsg("bot", res.answer || "(no answer)", "pz-chat-messages");
      if (res.session_id) puzzleChatSession = res.session_id;
    }
  } catch (e) {
    if (gen !== puzzleGen) return;
    pending.remove();
    addChatMsg("bot err", "Request failed: " + e, "pz-chat-messages");
  } finally {
    if (gen !== puzzleGen) return;
    puzzleChatBusy = false;
    $("pz-chat-send").disabled = false;
    input.focus();
  }
}

function finishEndgame({ result, can_retry }, before) {
  const { ok, goal, slip, moves, median_secs, counted = true, game_slip } = result;
  const times = moves.map(move => move.secs + "s").join(" · ");
  const verdict = $("pz-verdict");
  const played = moves.at(-1).uci;
  const firstSlip = !ok && puzzleData._slip?.before !== before;
  let details = "";
  if (ok) {
    const kept = goal === "win" ? "Kept the win" : "Held the draw";
    verdict.textContent = counted
      ? `${kept} for ${moves.length} ${moves.length === 1 ? "move" : "moves"}.`
      : `${kept} this time. Your first try still counts as a miss.`;
  } else if (firstSlip) {
    puzzleShapes = refutationShapes([played]);
    verdict.textContent = `Move ${slip.move_number}: ${slip.san} lost the ${goal}.`;
  } else {
    const better = slip.better_uci;
    clearSolutionPlayback();
    chess.load(before);
    puzzleLastMove = null;
    puzzleShapes = [{ orig: better.slice(0, 2), dest: better.slice(2, 4), brush: "green" }];
    verdict.textContent = `Move ${slip.move_number}: ${slip.san} lost the ${goal}. Better was ${slip.better_san}.`;
    details = goal === "win" ? "<p>This keeps the win.</p>" : "<p>This holds the draw.</p>";
  }
  if (game_slip) {
    const move = `${game_slip.move_number}${puzzleSolveColor === "white" ? "." : "..."} ${game_slip.san}`;
    details += `<p>At the start of this card, your game went ${escapeHtml(move)}.</p>`;
  }
  verdict.className = "pz-verdict " + (!ok ? "bad" : counted ? "ok" : "part");
  $("pz-quiz-result").innerHTML = firstSlip
    ? `<button type="button" class="pz-ghost" data-endgame-show>Show the move</button>`
    : details + `<p class="endgame-times">Your moves: ${escapeHtml(times)} (median ${escapeHtml(String(median_secs))}s)</p>`;
  $("pz-quiz-result").hidden = false;
  $("pz-theme").textContent = "";
  $("pz-prompt").hidden = $("pz-ghosts").hidden = $("pz-explain").hidden = true;
  $("pz-endgame-help").hidden = true;
  $("pz-endgame-retry").hidden = !can_retry;
  $("pz-result").hidden = false;
  $("pz-replay").hidden = !puzzleData.game_id;
  puzzleDone = true;
  renderQuizDay(result.day);
  renderPuzzleBoard(false);
  if (!ok) puzzleData._slip = { result, before, firstSlip };
  if (firstSlip) {
    startSolutionPlayback({ yourMove: played, solved: false, line: { base: chess.fen(), ...result.line }, restAt: 0 });
  }
  presentResult();
  loadPuzzleStatCard();
}

async function endgameMoveResult(res, before, myGen) {
  if (res.is_complete) {
    if (res.result?.moves?.length !== puzzleData.move_index) throw new Error();
  } else if (!res.opponent_reply_uci || res.move_index !== puzzleData.move_index + 1) {
    throw new Error();
  }
  if (res.opponent_reply_uci) {
    await sleep(280);
    if (myGen !== puzzleGen) return;
    if (!playReply(res.opponent_reply_uci)) throw new Error();
    if (res.is_complete) {
      renderPuzzleBoard(false);
      await sleep(280);
      if (myGen !== puzzleGen) return;
    }
  }
  pzStatus("");
  puzzleBusy = false;
  if (res.is_complete) return finishEndgame(res, before);
  puzzleData.move_index = res.move_index;
  puzzleData.setup_san = res.opponent_reply_san;
  renderPositionInfo(puzzleData);
  $("pz-prompt-sub").textContent = `Move ${res.move_index} of ${puzzleData.move_limit}`;
  renderPuzzleBoard(true);
}

function takeBackTry(res, lead = res.repeat) {
  if (answerPhase === "prove") {
    answerPhase = null;
    $("pz-prompt-sub").textContent = puzzleData._question;
    setGhosts(null);
    renderPositionInfo(puzzleData);
  }
  chess.undo();
  puzzleLastMove = null;
  // Mistake puzzles: show the engine's refutation of the move they tried, as red arrows.
  if (res.source === "your_games" && (res.refutation_uci || []).length) {
    puzzleShapes = refutationShapes(res.refutation_uci);
  }
  renderPuzzleBoard(true);
  pzStatus(
    lead
      ? `${lead} Try another move.`
      : res.source === "your_games"
      ? "Still drops too much — try another move."
      : res.clue
      ? `Not quite. Clue: ${res.clue}.`
      : "Not quite — try again."
  );
  puzzleBusy = false;
}

export async function onPuzzleMove(orig, dest) {
  if (!puzzleData || puzzleDone || puzzleBusy || isLines()) {
    renderPuzzleBoard(false); // snap the piece back; chessground already moved it visually
    return;
  }
  const endgame = puzzleData.source === "endgame";
  const proving = answerPhase === "prove";
  const secs = endgame ? Math.round((performance.now() - puzzleData.movableAt) / 100) / 10 : undefined;
  const before = endgame && chess.fen();
  const promo = isPromotion(orig, dest) ? "q" : undefined;
  const uci = orig + dest + (promo ?? "");
  if (proving ? !puzzleData._legalReplies.includes(uci) : isSafety()) {
    renderPuzzleBoard(proving);
    return;
  }
  const mv = chess.move({ from: orig, to: dest, promotion: promo });
  if (!mv) {
    renderPuzzleBoard(true);
    return;
  }
  const previousMove = puzzleLastMove;
  const previousShapes = puzzleShapes;
  if (endgame) puzzleShapes = [];
  puzzleLastMove = [orig, dest];
  puzzleBusy = true;
  const myGen = puzzleGen;
  renderPuzzleBoard(false);
  if (isCoarsePointer()) {
    const movableAt = puzzleData.movableAt;
    const status = endgame && $("pz-status").textContent;
    if (endgame) pzStatus("");
    ground.set({ check: false });
    const confirmed = await waitForConfirm({
      san: mv.san.replace(/[+#]$/, ""),
      cancel() {
        chess.undo();
        puzzleLastMove = previousMove;
        if (endgame) {
          puzzleShapes = previousShapes;
          pzStatus(status);
        }
        puzzleBusy = false;
        renderPuzzleBoard(true, false);
        if (endgame) puzzleData.movableAt = movableAt;
      },
    });
    if (!confirmed || myGen !== puzzleGen) return;
    ground.set({ check: chess.inCheck() });
  }
  if (endgame) pzStatus("Thinking…");
  else if (proving) pzStatus("Checking…");

  let res;
  try {
    res = await cardRequest("/api/puzzle/move", () =>
      proving && !isQuizSource() ? { id: puzzleData.id, uci, reply: true } : { id: puzzleData.id, uci, secs });
    if (myGen !== puzzleGen) return;
    if (endgame && !res.error) return await endgameMoveResult(res, before, myGen);
    if (proving && !res?.error &&
        ((!isScan() && typeof res?.found !== "boolean") || (isQuizSource() && res?.phase !== "done"))) {
      throw new Error();
    }
  } catch (_) {
    res = { error: "Move check failed — try again." };
  }
  if (myGen !== puzzleGen) return; // a new puzzle loaded while the server was validating

  if (res.error) {
    if (endgame) {
      chess.load(before);
      puzzleLastMove = null;
    } else {
      chess.undo();
      if (proving) puzzleLastMove = previousMove;
    }
    renderPuzzleBoard(true);
    puzzleBusy = false;
    pzStatus(res.error);
    return;
  }

  if (isSafety()) {
    if (res.found) {
      renderPositionInfo({ side_to_move: turnColor(), setup_san: mv.san, ply: puzzleData.ply + 2 });
    } else {
      chess.undo();
      puzzleLastMove = previousMove;
    }
    pzStatus("");
    puzzleBusy = false;
    finishAnswer(res);
    return;
  }

  if (proving && isScan()) {
    chess.undo();
    puzzleLastMove = previousMove;
    renderPuzzleBoard(false);
    puzzleBusy = false;
    finishScan(res);
    return;
  }

  if (proving) {
    chess.undo();
    return takeBackTry(puzzleData._wrongTry, res.headline);
  }

  if (isScan()) return scanMoveResult(res, dest, myGen);

  if (!res.correct) {
    // Wrong move: flash red and take it back, but DON'T reveal the solution — let them try again.
    // The first miss already cost the rating server-side; reflect that, but keep the board live.
    blinkSquare(dest, "bad");
    shakeBoard();
    await sleep(440);
    if (myGen !== puzzleGen) return;
    puzzleFailed = true;
    if (res.rating && !isUnratedSource()) {
      puzzleMissRating = res.rating; // remember the applied loss for the final card
      updatePuzzleStats(res.rating.rating_after, res.rating.streak);
    }
    if (res.phase !== "prove") return takeBackTry(res);
    puzzleData._wrongTry = res;
    puzzleData._question = $("pz-prompt-sub").textContent;
    $("pz-prompt-sub").textContent = res.prompt;
    askForReply(res, mv.san);
    pzStatus(res.repeat || "Still drops too much.");
    puzzleBusy = false;
    return;
  }

  if (res.is_complete) {
    pzStatus("");
    // Celebratory green for a clean solve, calmer amber when it took a miss — matches the verdict
    // colour so the board and the text tell the same story, and a little confetti off the piece.
    const kind = puzzleFailed ? "part" : "ok";
    blinkSquare(dest, kind);
    puzzleDone = true;
    renderPuzzleBoard(false);
    const outcome = puzzleFailed || puzzleHinted ? "solved_with_hints" : "solved_first_try";
    const revealedLine = puzzleData.source === "your_games" ? {
      base: puzzleData.solve_fen,
      ucis: [uci],
      sans: [mv.san],
      turned: res.turned,
    } : null;
    finishPuzzle(outcome, res.rating, null, revealedLine);
    puzzleBusy = false;
    return;
  }

  // Correct, more to come: play the forced reply, then hand the move back.
  await sleep(280);
  if (myGen !== puzzleGen) return;
  const reply = res.opponent_reply_uci;
  if (reply) {
    const move = playReply(reply);
    renderPositionInfo({ side_to_move: puzzleSolveColor, setup_san: move?.san });
  }
  pzStatus("");
  renderPuzzleBoard(true);
  puzzleBusy = false;
}

// --- puzzle storm (timed rush) -----------------------------------------------------------------

// Switch the rail between the per-puzzle "Solve" trainer and the "Storm" scoreboard. Ending an
// in-progress run when we leave storm is handled by the caller (setStormMode(false)).
function setStormMode(on) {
  if (on === stormShown) return;
  cancelAutoAdvance(); // a solve-trainer auto-advance must not fire into the storm sub-mode
  stormReviewReturn = null;
  clearSolutionPlayback();
  $("pz-next").textContent = "Next puzzle →"; // undo the "‹ Back to results" repurposing
  stormShown = on;
  $("pz-solve").hidden = on;
  $("pz-storm").hidden = !on;
  $("pz-storm-info").hidden = !on;
  document.body.classList.toggle("puzzle-unrated", isUnratedSource());
  if (on) {
    // Leaving the Solve trainer: cancel any in-flight puzzle handler + clear its board state.
    puzzleGen++;
    puzzleData = null;
    syncSafetyPick();
    puzzleShapes = [];
    puzzleDone = false;
    pzStatus("");
    stormResetBoard();
    stormShowStart();
  } else {
    endStormRun({ abandon: true });
  }
}

// A calm, empty board with the run stats reset — the between-runs resting state.
function stormResetBoard() {
  ground.cancelMove();
  chess.reset();
  puzzleLastMove = null;
  puzzleShapes = [];
  ground.set({
    fen: chess.fen(),
    orientation: orient,
    check: false,
    lastMove: undefined,
    movable: { color: undefined, dests: new Map() },
    animation: { enabled: false },
  });
  drawArrows();
}

function fmtClock(secs) {
  secs = Math.max(0, Math.ceil(secs));
  const m = Math.floor(secs / 60);
  const s = secs % 60;
  return m + ":" + String(s).padStart(2, "0");
}

// Show the "start / play again" button + the intro/game-over message (vs the live clock).
function stormShowStart(view) {
  const btn = $("pz-storm-start");
  btn.hidden = false;
  btn.disabled = false;
  btn.textContent = view ? "Play again" : "Start storm";
  setStormSide(null); // no live puzzle on the start / game-over screen
  const clockEl = $("pz-storm-clock");
  $("pz-storm-bonus").replaceChildren();
  clockEl.classList.remove("low");
  const msg = $("pz-storm-msg");
  if (view) {
    clockEl.textContent = "0:00";
    const results = [`${view.score} solved`];
    if (Number.isFinite(view.misses)) results.push(`${view.misses} missed`);
    if (Number.isFinite(view.best_combo)) results.push(`Best combo ${view.best_combo}`);
    msg.textContent = (view.new_high ? "New best! " : "Run complete. ") + results.join(" · ");
  } else {
    const duration = puzzleConfigCache?.storm_duration;
    clockEl.textContent = Number.isFinite(duration) ? fmtClock(duration) : "–";
    $("pz-storm-score").textContent = "0";
    $("pz-storm-combo").textContent = "0";
    $("pz-storm-results").replaceChildren();
    msg.textContent = "Solve as many as you can before time runs out. Combos earn extra time. A wrong move costs time.";
    $("pz-storm-review").hidden = true; // no run to review on the intro screen
  }
  renderStormBests();
}

function renderStormBests() {
  const el = $("pz-storm-bests");
  const { storm_high, storm_best_combo } = puzzleConfigCache;
  el.innerHTML = [["Best score", storm_high], ["Best combo", storm_best_combo]]
    .filter(([, value]) => Number.isFinite(value))
    .map(([label, value]) => `<div><dt>${label}</dt><dd>${value}</dd></div>`)
    .join("");
}

async function startStorm() {
  if (stormStarting || stormRunning || !stormShown || stormReviewReturn) return;
  stormStarting = true;
  const gen = ++stormGen;
  const btn = $("pz-storm-start");
  btn.disabled = true;
  btn.textContent = "Starting…";
  clearSolutionPlayback();
  populateStormReview([]);
  $("pz-retry").hidden = true;
  $("pz-next").textContent = "Next puzzle →";
  pzStatus("");
  let view;
  try {
    view = await stormRequest(async () => await fetch("/api/puzzle/storm/start", { method: "POST" }).then((r) => r.json()));
  } catch (_) {
    view = { error: "Couldn't start Storm. Try again." };
  }
  if (gen !== stormGen) return;
  stormStarting = false;
  if (!view?.puzzle?.fen || view.error || !Number.isFinite(view.remaining)) {
    if (view?.active) bankStormRun();
    stormShowStart();
    pzStatus(view?.error || "No puzzles available.");
    return;
  }
  btn.hidden = true;
  $("pz-storm-msg").textContent = "";
  stormRunning = true;
  applyStormState(view);
  applyStormPuzzle(view.puzzle);
  startStormClock();
  window.scrollTo(0, 0);
  loadPuzzleStatCard();
}

function startStormClock() {
  stopStormClock();
  stormTimerId = setInterval(() => {
    if (updateStormClock() <= 0 && !stormBusy) stormServeNext();
  }, 250);
}

function updateStormClock() {
  const remaining = (stormDeadline - Date.now()) / 1000;
  const el = $("pz-storm-clock");
  const time = fmtClock(remaining);
  if (el.textContent !== time) el.textContent = time;
  el.classList.toggle("low", remaining <= 10);
  return remaining;
}

function stopStormClock() {
  if (stormTimerId) {
    clearInterval(stormTimerId);
    stormTimerId = null;
  }
}

// Update the live scoreboard from a server view (authoritative remaining/score/combo).
function applyStormState(view) {
  if (Number.isFinite(view.remaining)) stormDeadline = Date.now() + view.remaining * 1000;
  if (Number.isFinite(view.score)) $("pz-storm-score").textContent = view.score;
  if (Number.isFinite(view.combo)) $("pz-storm-combo").textContent = view.combo;
  if (Array.isArray(view.results)) {
    $("pz-storm-results").innerHTML = view.results
      .slice(-16)
      .map(ok => `<span class="pz-pip ${ok ? "ok" : "bad"}" role="img" aria-label="${ok ? "Solved" : "Missed"}"></span>`)
      .join("");
  }
  updateStormClock();
}

// Load a storm puzzle onto the board. Storm serves the solve position directly (no setup-move
// animation), so we just render it and hand the move to the solver.
function applyStormPuzzle(pz) {
  stormGen++;
  stormBusy = false;
  $("board-overlay").replaceChildren();
  $("board").classList.remove("shake");
  puzzleShapes = [];
  puzzleLastMove = null;
  puzzleSolveColor = pz.side_to_move || "white";
  setOrient(puzzleSolveColor);
  chess.load(pz.fen);
  setStormSide(puzzleSolveColor);
  ground.state.dom.bounds.clear();
  renderPuzzleBoard(true);
}

// Show which side the solver plays for the current storm puzzle (the board also flips to it, but
// the explicit label removes any doubt in a fast-paced run). Hidden when no puzzle is on the board.
function setStormSide(color) {
  const el = $("pz-storm-side");
  if (!el) return;
  if (!color) {
    el.hidden = true;
    return;
  }
  const white = color === "white";
  el.innerHTML = `<span class="disk${white ? " white" : ""}" aria-hidden="true"></span>${white ? "White" : "Black"} to move`;
  el.hidden = false;
}

async function stormServeNext() {
  if (!stormRunning) return;
  const gen = stormGen;
  stormBusy = true;
  ground.cancelMove();
  ground.stop();
  $("pz-retry").hidden = true;
  pzStatus("");
  let view;
  try {
    view = await stormRequest(async () => await fetch("/api/puzzle/storm/next").then((r) => r.json()));
  } catch (_) {
    view = null;
  }
  if (gen !== stormGen || !stormRunning) return;
  if (view?.ended) {
    finishStorm(view);
    return;
  }
  if (!view?.puzzle?.fen || view.error || !Number.isFinite(view.remaining)) {
    pzStatus(view?.error || "Couldn't load Storm. Retry to continue.");
    $("pz-retry").onclick = stormServeNext;
    $("pz-retry").hidden = false;
    return;
  }
  applyStormState(view);
  applyStormPuzzle(view.puzzle);
}

export async function onStormMove(orig, dest) {
  if (!stormRunning) return;
  if (stormBusy || Date.now() >= stormDeadline) {
    renderPuzzleBoard(false);
    return;
  }
  pzStatus("");
  const promo = isPromotion(orig, dest) ? "q" : undefined;
  const uci = orig + dest + (promo ?? "");
  const mv = chess.move({ from: orig, to: dest, promotion: promo });
  if (!mv) {
    renderPuzzleBoard(true);
    return;
  }
  const previousMove = puzzleLastMove;
  puzzleLastMove = [orig, dest];
  stormBusy = true;
  const myGen = stormGen;
  renderPuzzleBoard(false);

  let res;
  try {
    res = await stormRequest(async () => await fetch("/api/puzzle/storm/move", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ uci }),
    }).then((r) => r.json()));
  } catch (_) {
    if (myGen !== stormGen) return;
    chess.undo();
    puzzleLastMove = previousMove;
    renderPuzzleBoard(true);
    stormBusy = false;
    pzStatus("Couldn't check your move. Try again.");
    return;
  }
  if (myGen !== stormGen || !stormRunning) return;

  if (!res || res.error || res.ended) {
    finishStorm(res || { error: "Storm unavailable. Start again." });
    return;
  }
  applyStormState(res);

  if (!res.correct) {
    // Wrong move: red flash, undo, and move straight on to the next puzzle (storm never retries).
    blinkSquare(dest, "bad");
    shakeBoard();
    await sleep(360);
    if (myGen !== stormGen || !stormRunning) return;
    chess.undo();
    puzzleLastMove = null;
    return stormServeNext();
  }

  if (res.puzzle_done && res.solved) {
    // Storm is a race, so a clean solve jumps straight to the next puzzle — no green-tile blink or
    // pause (they'd bleed onto the puzzle that's already replaced them, looking janky). The clock
    // bonus still floats over the clock, which is off-board and doesn't delay anything.
    if (res.time_bonus) floatBonus("+" + Math.round(res.time_bonus) + "s");
    return stormServeNext();
  }

  // Correct but more to come: play the forced reply, keep the same puzzle.
  await sleep(220);
  if (myGen !== stormGen || !stormRunning) return;
  const reply = res.opponent_reply_uci;
  if (reply) {
    chess.move({ from: reply.slice(0, 2), to: reply.slice(2, 4), promotion: reply.slice(4) || undefined });
    puzzleLastMove = [reply.slice(0, 2), reply.slice(2, 4)];
  }
  renderPuzzleBoard(true);
  stormBusy = false;
}

// A brief floating "+5s" over the clock when a combo grants bonus time.
function floatBonus(text) {
  const b = document.createElement("span");
  b.className = "pz-storm-bonus";
  b.textContent = text;
  $("pz-storm-bonus").replaceChildren(b);
  setTimeout(() => b.remove(), 900);
}

// The run ended (time up or server-finished). Show the game-over card + refresh personal bests.
function finishStorm(view) {
  if (!stormRunning) return;
  const gen = ++stormGen;
  stormRunning = false;
  stormBusy = false;
  stopStormClock();
  stormResetBoard();
  if (view.error || !Number.isFinite(view.score)) {
    if (!view.ended) bankStormRun();
    stormShowStart();
    pzStatus(view.error || "This run is no longer active. Start again.");
    return;
  }
  applyStormState(view);
  updateStormBests(view.high ?? view.score, view.best_combo);
  stormShowStart(view);
  // Turn the finished rush into study time: list every puzzle for AI review. The finish view
  // usually carries the log inline; fall back to a fetch (refresh-safe while the run lingers).
  if (Array.isArray(view.log)) {
    populateStormReview(view.log);
  } else {
    fetchStormReview(gen);
  }
}

function updateStormBests(score, combo) {
  const cfg = puzzleConfigCache;
  if (Number.isFinite(score)) cfg.storm_high = Math.max(cfg.storm_high ?? 0, score);
  if (Number.isFinite(combo)) cfg.storm_best_combo = Math.max(cfg.storm_best_combo ?? 0, combo);
}

// --- post-run review: study the puzzles from a finished storm with the AI coach -----------------

async function fetchStormReview(gen) {
  if (gen !== stormGen) return;
  $("pz-retry").hidden = true;
  pzStatus("Loading run review…");
  const data = await fetch("/api/puzzle/storm/review").then(r => r.json()).catch(() => null);
  if (gen !== stormGen) return;
  if (!Array.isArray(data?.log)) {
    pzStatus(data?.error || "Couldn't load the run review.");
    $("pz-retry").onclick = () => fetchStormReview(gen);
    $("pz-retry").hidden = false;
    return;
  }
  pzStatus("");
  populateStormReview(data.log);
}

// Show the review list on the game-over card (misses pinned first). `has_llm` gates the AI bits.
function populateStormReview(log) {
  const wrap = $("pz-storm-review");
  const list = $("pz-storm-review-list");
  const summaryBtn = $("pz-storm-summary-btn");
  list.replaceChildren();
  $("pz-storm-summary-out").hidden = true;
  $("pz-storm-summary-out").innerHTML = "";
  if (!log.length) {
    wrap.hidden = true;
    return;
  }
  summaryBtn.hidden = !puzzleConfigCache?.has_llm;
  summaryBtn.disabled = false;
  // Misses first (that's where the learning is), then solves; stable within each group.
  const rows = log
    .map((e, i) => ({ e, i }))
    .sort((a, b) => (a.e.solved === b.e.solved ? a.i - b.i : a.e.solved ? 1 : -1));
  rows.forEach(({ e }) => {
    const row = document.createElement("button");
    row.type = "button";
    row.className = "pz-storm-review-row " + (e.solved ? "ok" : "bad");
    const label = motifThemes(e.themes).slice(0, 2).join(", ") || "tactic";
    row.innerHTML =
      `<span class="pz-rr-mark">${e.solved ? "Solved" : "Missed"}</span>` +
      `<span class="pz-rr-theme">${escapeHtml(label)}</span>` +
      `<span class="pz-rr-rating">${Number.isFinite(e.rating) ? e.rating : ""}</span>` +
      '<span class="chevron" aria-hidden="true">›</span>';
    row.addEventListener("click", () => openStormReview(e, row));
    list.appendChild(row);
  });
  wrap.hidden = false;
}

// Open one finished storm puzzle on the board for review, reusing the Solve rail's result card so
// the existing "Explain why" + follow-up chat work unchanged (they ground on puzzleData.id + fen).
function openStormReview(entry, row) {
  if (!stormShown || stormRunning || stormStarting || stormReviewReturn) return;
  stormReviewReturn = { row, scroll: window.scrollY };
  $("pz-rating-change").textContent = "";
  $("pz-quiz-result").replaceChildren();
  $("pz-quiz-result").hidden = true;
  ++puzzleGen; // become the current puzzle; supersede any in-flight Solve-trainer handler
  puzzleBusy = false;
  puzzleDone = true;
  puzzleData = {
    id: entry.id,
    fen: entry.fen,
    solve_fen: entry.fen,
    themes: entry.themes || [],
    source: "lichess",
    side_to_move: entry.side_to_move || "white",
    _outcome: entry.solved ? "solved_first_try" : "failed",
    _yourMove: entry.your_move || null,
  };
  puzzleFailed = !entry.solved;
  puzzleHinted = false;
  puzzleMissRating = null;
  puzzleChatReset();
  puzzleSolveColor = entry.side_to_move || "white";
  setOrient(puzzleSolveColor);
  // A miss shows the move the solver played, in red, so the review has a concrete starting point.
  puzzleShapes = !entry.solved && entry.your_move
    ? [{ orig: entry.your_move.slice(0, 2), dest: entry.your_move.slice(2, 4), brush: "red" }]
    : [];

  // Swap the storm scoreboard for the Solve result card (we stay in the storm sub-mode).
  $("pz-storm").hidden = true;
  $("pz-storm-info").hidden = true;
  $("pz-solve").hidden = false;
  renderPositionInfo(puzzleData);
  $("pz-side").textContent = puzzleSolveColor === "white" ? "You played White" : "You played Black";
  labelBack(false);
  $("pz-prompt").hidden = true;
  $("pz-ghosts").hidden = true;
  $("pz-progress").hidden = true;
  $("pz-statcard").hidden = true;
  renderPuzzleBadge(null);
  $("pz-result").hidden = false;

  const verdict = $("pz-verdict");
  verdict.className = "pz-verdict " + (entry.solved ? "ok" : "bad");
  verdict.textContent = entry.solved ? "✓ You solved this" : "✗ You missed this";
  const themes = motifThemes(entry.themes);
  $("pz-theme").innerHTML = themes.length ? "Theme: <b>" + escapeHtml(themes.slice(0, 3).join(", ")) + "</b>" : "";
  $("pz-replay").hidden = true;
  $("pz-explain-out").hidden = true;
  $("pz-explain-out").innerHTML = "";
  $("pz-explain").hidden = !(puzzleConfigCache && puzzleConfigCache.has_llm);
  $("pz-explain").disabled = false;
  $("pz-chat").hidden = true;
  $("pz-chat-messages").innerHTML = "";
  $("pz-next").textContent = "‹ Back to results"; // repurposed while reviewing (routed in the handler)
  window.scrollTo(0, 0);
  presentResult();

  chess.load(entry.fen);
  ground.state.dom.bounds.clear();
  renderPuzzleBoard(false); // locked review board; draws the played-move arrow at the solve position
  pzStatus("");
  // Fetch + animate the solution, then leave the step-nav for scrubbing (storm review starts at the
  // solve position and plays forward).
  const gen = puzzleGen;
  startSolutionPlayback({
    id: entry.id, yourMove: entry.your_move, solved: entry.solved, animate: true,
  }).then(() => {
    if (gen === puzzleGen && !solutionPlay) pzStatus("Solution unavailable. Reopen this puzzle to try again.");
  });
}

// Fetch a curated puzzle's solution line and set up the step-through nav below the board. Shared by
// Storm review and the normal Solve trainer. `animate` plays the line forward once (storm review);
// otherwise the board goes straight to where the replay rests. That is step `restAt`, or without it
// the final position (the Solve board has already played the moves out).
// `line` ({base, ucis, sans}) supplies the line directly, skipping the fetch — used for own-game
// mistake puzzles, which have no stored line: the giveup/solve response already carries it.
// Cancels cleanly (via `solutionGen`) if the user leaves or loads another puzzle mid-fetch.
async function startSolutionPlayback({ id, yourMove = null, solved = true, animate = false, line = null, restAt = null }) {
  const myGen = ++solutionGen;
  solutionPlay = null;
  updateSolutionNav();
  let base, ucis, sans;
  if (line) {
    base = line.base;
    ucis = line.ucis || [];
    sans = line.sans || [];
  } else {
    if (!id) return;
    let sol;
    try {
      sol = await fetch("/api/puzzle/solution?id=" + encodeURIComponent(id)).then((r) => r.json());
    } catch (_) {
      return; // no solution available (e.g. a mistake puzzle) -> the card still works, just no playback
    }
    if (myGen !== solutionGen) return;
    base = (sol && sol.solve_fen) || null;
    ucis = (sol && sol.solution_uci) || [];
    sans = (sol && sol.solution_san) || [];
  }
  if (!base || !ucis.length) {
    updateSolutionNav();
    return;
  }
  // Build the board position at each step of the solution, starting from the solve position.
  const fens = [base];
  const lastMoves = [null];
  const tmp = new Chess(base);
  for (const u of ucis) {
    const mv = tmp.move({ from: u.slice(0, 2), to: u.slice(2, 4), promotion: u.slice(4) || undefined });
    if (!mv) break; // defensive: a bad line just stops the playback where it is
    fens.push(tmp.fen());
    lastMoves.push([u.slice(0, 2), u.slice(2, 4)]);
  }
  solutionPlay = {
    fens, ucis: ucis.slice(0, fens.length - 1), sans, lastMoves,
    idx: 0, yourMove, solved,
  };
  const rest = restAt ?? fens.length - 1;
  if (animate && !reducedMotion.matches) {
    solutionGotoStep(0);
    for (let i = 1; i <= rest; i++) {
      await sleep(650);
      if (myGen !== solutionGen) return;
      solutionGotoStep(i);
    }
  } else {
    solutionGotoStep(rest);
  }
}

// Show a specific step of the solution on the board (idx 0 = the solve position).
function solutionGotoStep(i) {
  const p = solutionPlay;
  if (!p) return;
  p.idx = Math.max(0, Math.min(p.fens.length - 1, i));
  chess.load(p.fens[p.idx]);
  puzzleLastMove = p.lastMoves[p.idx] || null;
  if (isLines() && p.idx === answerStep()) {
    puzzleShapes = answerShapes(puzzleData._answerResult.marks);
  } else if (p.idx === 0) {
    // At the start, a miss shows the move the solver actually played (red); a clean solve shows nothing.
    puzzleShapes = !p.solved && p.yourMove
      ? [{ orig: p.yourMove.slice(0, 2), dest: p.yourMove.slice(2, 4), brush: "red" }]
      : [];
  } else {
    const u = p.ucis[p.idx - 1];
    puzzleShapes = [{ orig: u.slice(0, 2), dest: u.slice(2, 4), brush: "green" }];
  }
  renderPuzzleBoard(false);
  updateSolutionNav();
}

// Manual scrub: cancel any running auto-animation, then step one move.
export function solutionStep(delta) {
  if (!solutionPlay || (isLines() && !puzzleDone)) return;
  cancelAutoAdvance();
  ++solutionGen;
  solutionGotoStep(solutionPlay.idx + delta);
}

function updateSolutionNav() {
  const nav = $("pz-review-nav");
  const p = isLines() && !puzzleDone ? null : solutionPlay;
  if (!p) {
    nav.hidden = true;
    if (!puzzleMode || isQuizSource()) {
      return;
    }
    $("pz-review-prev").disabled = true;
    $("pz-review-next").disabled = true;
    $("pz-review-label").textContent = "";
    return;
  }
  nav.hidden = false;
  $("pz-review-prev").disabled = p.idx <= 0;
  $("pz-review-next").disabled = p.idx >= p.fens.length - 1;
  const total = p.fens.length - 1;
  const start = puzzleData?.source === "endgame" ? "See why" : "Start position";
  $("pz-review-label").textContent =
    p.idx === 0 ? start : `Move ${p.idx} / ${total}: ${p.sans[p.idx - 1] || ""}`;
}

// Tear down any active solution playback (new puzzle, leaving, mode switch).
function clearSolutionPlayback() {
  ++solutionGen;
  solutionPlay = null;
  updateSolutionNav();
}

// Leave the single-puzzle review and return to the game-over card + review list.
export function closeStormReview() {
  if (!stormReviewReturn) return false;
  const { row, scroll } = stormReviewReturn;
  ++puzzleGen;
  stormReviewReturn = null;
  puzzleData = null;
  puzzleDone = false;
  clearSolutionPlayback();
  puzzleChatReset();
  $("pz-next").textContent = "Next puzzle →";
  $("pz-result").hidden = true;
  $("pz-explain-out").hidden = true;
  $("pz-explain-out").innerHTML = "";
  $("pz-solve").hidden = true;
  $("pz-position").hidden = true;
  $("pz-storm").hidden = false;
  $("pz-storm-info").hidden = false;
  labelBack();
  pzStatus("");
  stormResetBoard();
  window.scrollTo(0, scroll);
  row.focus({ preventScroll: true });
  row.scrollIntoView({ block: "nearest" });
  return true;
}

async function summarizeStormRun() {
  const gen = stormGen;
  const btn = $("pz-storm-summary-btn");
  const out = $("pz-storm-summary-out");
  if (!stormShown || stormRunning || stormStarting || btn.disabled || !puzzleConfigCache?.has_llm) return;
  btn.disabled = true;
  out.hidden = false;
  out.innerHTML = '<p class="muted">Coach is reviewing your run (thinking)</p>';
  let res;
  try {
    res = await fetch("/api/puzzle/storm/summary", { method: "POST" }).then((r) => r.json());
  } catch (_) {
    if (gen !== stormGen) return;
    out.innerHTML = '<p class="muted">Summary failed — try again.</p>';
    btn.disabled = false;
    return;
  }
  if (gen !== stormGen) return;
  out.innerHTML = renderMarkdown(res?.error || res?.answer || "Summary failed. Try again.");
  btn.disabled = false;
}

function bankStormRun() {
  const gen = stormGen;
  queueCard(() => fetch("/api/puzzle/storm/end", { method: "POST" }))
    .then(async response => {
      if (!response.ok || gen !== stormGen) return;
      const state = await fetch("/api/puzzle/storm/state").then(r => r.json());
      if (gen !== stormGen || !state) return;
      updateStormBests(state.high, state.best_combo_ever);
      if (stormShown) renderStormBests();
      else refreshCatalogue();
    })
    .catch(() => {});
}

// End the run when leaving storm mode entirely (tell the server so the highscore is banked).
function endStormRun({ abandon } = {}) {
  stopStormClock();
  stormGen++;
  if ((stormStarting || stormRunning) && abandon) bankStormRun();
  stormStarting = false;
  stormRunning = false;
  stormBusy = false;
  populateStormReview([]);
}

export function refreshDrillSource() {
  const p = puzzleData;
  if (!p || !isQuizSource()) return;
  const el = $("pz-game-source");
  const badge = p.badge || {};
  const side = p.reviewed_side;
  const opponent = side === "white" ? badge.black : side === "black" ? badge.white : "";
  const speed = badge.speed && badge.speed !== "unknown" ? badge.speed : "";
  const time = p.game_id && side ? historyTimeControl(p.game_id, side) : "";
  const meta = [speed && speed[0].toUpperCase() + speed.slice(1), time,
    side === "white" ? "White" : side === "black" ? "Black" : ""].filter(Boolean);
  el.hidden = !p.game_id && !opponent;
  el.replaceChildren();
  if (el.hidden) return;
  const title = document.createElement("span");
  title.textContent = "From your game";
  if (opponent) {
    const name = document.createElement("strong");
    name.textContent = opponent;
    title.append(" vs ", name);
  }
  el.append(title);
  if (meta.length) {
    const details = document.createElement("span");
    details.textContent = meta.join(" · ");
    el.append(details);
  }
}

// The amber "From your game" badge for a mistake puzzle (null hides it for curated tactics).
function renderPuzzleBadge(p) {
  const el = $("pz-source-badge");
  el.classList.remove("expanded");
  el.setAttribute("aria-expanded", "false");
  if (p && isQuizSource()) {
    refreshDrillSource();
    return;
  }
  if (!p) { el.hidden = true; el.textContent = ""; return; }
  const b = p.badge || {};
  const opp = p.reviewed_side === "white" ? b.black : b.white;
  if (p.source === "endgame") {
    el.textContent = `From your game${opp ? " vs " + opp : ""} · move ${p.move_number}`;
    el.hidden = false;
    return;
  }
  const bits = [];
  if (opp) bits.push("vs " + opp);
  if (b.date) bits.push(b.date);
  // How much win% the original move threw away — small context on the cost of the miss.
  if (p.win_drop != null && p.win_drop >= 1) bits.push("cost −" + Math.round(p.win_drop) + "% win chance");
  if (p.games >= 2) bits.push(`same mistake in ${p.games} games` + (p.dates?.length ? ": " + p.dates.join(", ") : ""));
  el.textContent = bits.join(" · ");
  if (puzzleSource !== "your_games") {
    const title = document.createElement("strong");
    title.textContent = "From your game";
    el.prepend(title, " ");
  }
  el.hidden = !el.textContent;
}

// "Replay in full game": leave puzzle mode and open the source game at the mistake position. Needs
// the game's PGN, which the history list carries; falls back to the external game link if absent.
async function replayMistake(p) {
  cancelAutoAdvance();
  const gen = puzzleGen;
  const opened = await openGameAt(p.game_id, p.reviewed_side, p.ply != null ? p.ply - 1 : null);
  if (gen !== puzzleGen || opened) return;
  if (p.game_url) window.open(p.game_url, "_blank", "noopener");
  else pzStatus("Could not open that game. Try replay again.");
}

// Cancel a pending auto-advance (manual nav, leaving puzzle mode, or the user chose to Explain/chat
// about this puzzle — in which case yanking them to the next one would be rude).
function cancelAutoAdvance() {
  if (puzzleAdvanceTimer !== null) {
    clearTimeout(puzzleAdvanceTimer);
    puzzleAdvanceTimer = null;
  }
}

// Show/hide the "‹ Previous" ghost button (only meaningful while a restorable snapshot exists).
function updatePrevPuzzleButton() {
  const btn = $("pz-prev");
  if (btn) btn.hidden = !prevPuzzleSnapshot;
}

function clearPrevPuzzle() {
  prevPuzzleSnapshot = null;
  updatePrevPuzzleButton();
}

// Snapshot the current FINISHED puzzle (board + fully-rendered result card, incl. any Explain text
// and follow-up chat) so restorePrevPuzzle can bring it back verbatim for review; only a Line vision
// board goes back to the best move. Called as we leave a done puzzle. Restoring is review-only (board
// stays locked), so we don't need server puzzle state; Explain/chat re-ground on puzzleData.id + the
// stored fen.
function capturePrevPuzzle() {
  if (!puzzleDone || !puzzleData) return;
  prevPuzzleSnapshot = {
    data: puzzleData,
    playback: solutionPlay,
    next: $("pz-next").textContent,
    day: $("pz-quiz-day").textContent,
    dayHidden: $("pz-quiz-day").hidden,
    shapes: puzzleShapes,
    failed: puzzleFailed,
    hinted: puzzleHinted,
    solveColor: puzzleSolveColor,
    missRating: puzzleMissRating,
    fen: chess.fen(),
    lastMove: puzzleLastMove,
    chatSession: puzzleChatSession,
    chatFen: puzzleChatFen,
    // Rendered result-card DOM so the verdict / theme / explanation / chat all survive intact.
    verdictText: $("pz-verdict").textContent,
    verdictClass: $("pz-verdict").className,
    ratingChange: $("pz-rating-change").textContent,
    themeHTML: $("pz-theme").innerHTML,
    replayHidden: $("pz-replay").hidden,
    explainHidden: $("pz-explain").hidden,
    explainDisabled: $("pz-explain").disabled,
    explainOutHTML: $("pz-explain-out").innerHTML,
    explainOutHidden: $("pz-explain-out").hidden,
    chatHTML: $("pz-chat-messages").innerHTML,
    chatHidden: $("pz-chat").hidden,
    quizResultHTML: $("pz-quiz-result").innerHTML,
    quizResultHidden: $("pz-quiz-result").hidden,
  };
  updatePrevPuzzleButton();
}

// Bring back the last finished puzzle in review mode: the board (locked) + its result card, so the
// player can still press Explain / ask a follow-up about a puzzle auto-advance already moved past.
function restorePrevPuzzle({ returning = false } = {}) {
  const s = prevPuzzleSnapshot;
  if (!s) return;
  finishConfirmation();
  cancelAutoAdvance();
  clearSolutionPlayback(); // restored review shows the snapshot board, not a live step-through
  ++puzzleGen; // become the current puzzle; supersede any in-flight handler
  prevPuzzleSnapshot = null; // single-level back; a later Next re-captures this one
  puzzleBusy = false;
  puzzleDone = true;
  puzzleData = s.data;
  solutionPlay = s.playback;
  updateSolutionNav();
  $("pz-next").textContent = s.next;
  renderQuizDay(s.dayHidden ? null : { text: s.day });
  refreshQuizDay();
  renderPositionInfo(puzzleData);
  if (!isQuizSource()) {
    renderSolveControls(puzzleData);
    renderDeckStatus(deckStatus);
  }
  renderPuzzleBadge(isUnratedSource() ? puzzleData : null);
  puzzleShapes = s.shapes;
  puzzleFailed = s.failed;
  puzzleHinted = s.hinted;
  puzzleSolveColor = s.solveColor;
  puzzleMissRating = s.missRating;
  puzzleLastMove = s.lastMove;
  puzzleChatSession = s.chatSession;
  puzzleChatFen = s.chatFen;
  setOrient(puzzleSolveColor);
  chess.load(s.fen);

  // Restore the result card verbatim; hide the prompt/ghosts (it's a finished puzzle).
  $("pz-prompt").hidden = true;
  $("pz-ghosts").hidden = true;
  $("pz-endgame-help").hidden = true;
  $("pz-endgame-retry").hidden = true;
  $("pz-result").hidden = false;
  $("pz-verdict").textContent = s.verdictText;
  $("pz-verdict").className = s.verdictClass;
  $("pz-rating-change").textContent = s.ratingChange;
  $("pz-theme").innerHTML = s.themeHTML;
  $("pz-replay").hidden = s.replayHidden;
  $("pz-explain").hidden = s.explainHidden;
  $("pz-explain").disabled = s.explainDisabled;
  $("pz-explain-out").hidden = s.explainOutHidden;
  $("pz-explain-out").innerHTML = s.explainOutHTML;
  $("pz-chat").hidden = s.chatHidden;
  $("pz-chat-messages").innerHTML = s.chatHTML;
  $("pz-scan").hidden = true;
  $("pz-safety").hidden = true;
  $("pz-quiz-result").innerHTML = s.quizResultHTML;
  $("pz-quiz-result").hidden = s.quizResultHidden;

  if (isLines()) solutionGotoStep(answerStep());
  else renderPuzzleBoard(false); // locked (done): draws the stored solution/refutation arrows
  pzStatus(isQuizSource() ? "Reviewing your previous card." :
    "Reviewing your previous puzzle — press Explain or ask below, then Next to continue.");
  updatePrevPuzzleButton();
  if (!returning) presentResult();
}

// After a solve, queue the next puzzle — but only once the solve animation has had time to play out,
// per the §7A "let the green pulse be the reward" feel. Delay comfortably exceeds the confetti/ripple
// (~1.1s); with animations off, a shorter beat so the result text is still readable first.
function scheduleAutoAdvance() {
  cancelAutoAdvance();
  if (!puzzleAutoAdvance) return;
  const myGen = puzzleGen;
  const delay = puzzleAnimations ? 1900 : 1000;
  puzzleAdvanceTimer = setTimeout(() => {
    puzzleAdvanceTimer = null;
    if (!puzzleMode || stormShown) return; // left the trainer while waiting
    if (myGen !== puzzleGen) return; // a newer puzzle/nav superseded this one
    if (!puzzleDone) return; // defensive: only advance from a finished puzzle
    loadNextPuzzle();
  }, delay);
}

function presentResult() {
  const gen = puzzleGen;
  requestAnimationFrame(() => {
    if (gen !== puzzleGen || !puzzleDone || document.querySelector('[role="dialog"]:not([hidden])')) return;
    const next = $("pz-endgame-retry").hidden ? $("pz-next") : $("pz-endgame-retry");
    if (puzzleAdvanceTimer === null) next.focus({ preventScroll: true });
    const top = $("pz-verdict").getBoundingClientRect().top;
    const bottom = next.getBoundingClientRect().bottom;
    const end = window.innerHeight - (isPhone() && !stormShown
      ? parseFloat(getComputedStyle(document.documentElement).scrollPaddingBottom) : 12);
    if (isPhone()) {
      const hidden = bottom + 4 - window.innerHeight;
      const room = $("board").getBoundingClientRect().top;
      const fits = window.scrollY + hidden <= 0;
      window.scrollBy(0, fits ? -window.scrollY : Math.max(hidden, Math.min(bottom - end, room)));
    } else if (top < 8) window.scrollBy(0, top - 8);
    else if (bottom > end) window.scrollBy(0, bottom - end);
  });
}

function finishPuzzle(outcome, ratingSummary, yourMove, revealedLine) {
  puzzleDone = true;
  pzStatus("");
  $("solve-difficulty").open = false;
  if (branchRun) {
    branchRun = { ...branchRun, done: branchRun.done + 1 };
    setRoute({ branch: branchRun });
  }
  if (puzzleData.source === "your_games") refreshDeckStatus();
  refreshQuizDay();
  $("pz-prompt").hidden = true;
  $("pz-ghosts").hidden = true;
  $("pz-result").hidden = false;

  const solved = outcome !== "failed";
  const clean = solved && !puzzleFailed; // green only when solved with no wrong move
  const isMine = puzzleData.source === "your_games";
  const verdict = $("pz-verdict");
  const ratingChange = $("pz-rating-change");
  ratingChange.textContent = "";
  // Three states, so a correct final attempt never wears the same red as a genuine failure:
  //   green  = solved first try, orange = solved after a miss (still a win!), red = solution shown.
  verdict.className = "pz-verdict " + (!solved ? "bad" : clean ? "ok" : "part");
  let head = solved ? (clean ? "✓ Solved!" : "✓ Solved (after a miss)") : "Solution shown";
  if (isMine && solved) {
    head = clean ? "✓ Better than your game move!" : "✓ Better move found (after a try)";
  }
  if (!isMine) {
    // The rating may have been applied on the FIRST wrong move (Lichess-style), so the completion
    // itself returns no fresh summary. Fall back to that stored miss summary so a solve-after-miss
    // still shows the rating already moved — otherwise it looks like the miss cost nothing.
    const applied =
      ratingSummary && ratingSummary.rated
        ? ratingSummary
        : puzzleMissRating && puzzleMissRating.rated
        ? puzzleMissRating
        : null;
    if (applied) {
      const sign = applied.delta >= 0 ? "+" : "";
      ratingChange.textContent = `${applied.rating_before} → ${applied.rating_after} (${sign}${applied.delta})`;
      updatePuzzleStats(applied.rating_after, applied.streak);
    } else if (ratingSummary || puzzleMissRating) {
      const su = ratingSummary || puzzleMissRating;
      ratingChange.textContent = "(unrated)";
      updatePuzzleStats(su.rating_after, su.streak);
    }
  }
  verdict.textContent = head;

  // Session pips track curated-tactic outcomes only (mistake puzzles are unrated practice).
  if (!isMine) recordPuzzleResult(clean);

  if (isMine) {
    $("pz-theme").innerHTML = escapeHtml(revealedLine?.turned || "");
    $("pz-replay").hidden = !puzzleData.game_id;
  } else {
    const themes = (puzzleData.themes || []).filter((t) => !/^mateIn\d|^oneMove$|^short$|^long$/.test(t));
    $("pz-theme").innerHTML = themes.length ? "Theme: <b>" + escapeHtml(themes.slice(0, 3).join(", ")) + "</b>" : "";
    $("pz-replay").hidden = true;
  }

  // Stash for the Explain call.
  puzzleData._outcome = outcome;
  puzzleData._yourMove = yourMove || null;
  $("pz-explain").hidden = !(puzzleConfigCache && puzzleConfigCache.has_llm);
  loadPuzzleStatCard();

  // Let the player walk the solution move-by-move with the step-nav below the board. Curated tactics
  // fetch their forced line on demand; own-game mistakes have no stored line, but the response that
  // finished the puzzle already carries one (the engine's best move on a shown solution, the player's
  // own move on a solve), so we hand it over directly — same step-through, no server line to fetch.
  if (!isMine) {
    startSolutionPlayback({ id: puzzleData.id, solved, animate: false });
  } else if (revealedLine) {
    startSolutionPlayback({ solved, line: revealedLine });
  } else {
    clearSolutionPlayback();
  }

  // Flow-state grinding: on a solve, roll straight into the next puzzle after the animation plays
  // (opt-out in Settings). Never on "Show solution" (outcome "failed") — that's a study moment.
  if (solved && trainingChoice(puzzleSource).available) scheduleAutoAdvance();
  presentResult();
}

export function refreshCatalogue() {
  if (!puzzleConfigCache?.enabled) return;
  const { storm_high, storm_duration } = puzzleConfigCache;
  $("storm-time").textContent = !Number.isFinite(storm_duration) ? "" :
    storm_duration % 60 ? fmtClock(storm_duration) : storm_duration / 60 + " min";
  $("train-bests").textContent = storm_high ? `Best ${storm_high} solved` : "";
  if (!$("week-view").hidden) loadPuzzleStatCard(true);
}

function renderTrainStats(st) {
  const body = $("train-stats-body");
  body.replaceChildren();
  function section(title, lines) {
    if (!lines.length) return;
    const group = document.createElement("section");
    const heading = document.createElement("h3");
    heading.textContent = title;
    group.append(heading);
    for (const line of lines) {
      const p = document.createElement("p");
      p.textContent = line;
      group.append(p);
    }
    body.append(group);
  }
  const scores = [];
  if (Number.isFinite(st.rating)) scores.push(`Puzzle rating: ${st.rating}`);
  if (Number.isFinite(st.best_streak)) scores.push(`Best solve streak: ${st.best_streak}`);
  if (Number.isFinite(st.best_daily_streak)) scores.push(`Best daily streak: ${st.best_daily_streak} days`);
  section("Solve", scores);
  const { storm_high, storm_best_combo } = puzzleConfigCache;
  section("Storm", [["Best score", storm_high], ["Best combo", storm_best_combo]]
    .filter(([, value]) => Number.isFinite(value)).map(line => line.join(": ")));
  section("Work on", (st.weak_themes || []).map(x => `${x.theme} · ${Math.round(x.rate * 100)}%`));
  for (const { source, title } of exercises) {
    const block = st[source === "your_games" ? "deck" : source];
    if (!block?.n) continue;
    const lines = [...block.lines];
    if (block.motifs) lines.push(block.motifs);
    section(title, lines);
  }
  if (!body.childElementCount) body.textContent = "No training stats yet.";
}

async function loadPuzzleStatCard(catalogue = false) {
  const gen = ++statGen;
  const card = $("pz-statcard");
  if (catalogue) {
    $("train-stats-retry").hidden = true;
    if (!$("train-stats-body").childElementCount) $("train-stats-body").textContent = "Loading stats…";
  }
  await cardQueue;
  if (gen !== statGen) return;
  const st = await fetch("/api/puzzle/state").then(r => r.json()).catch(() => null);
  if (gen !== statGen) return;
  if (!st || st.error) {
    if (catalogue) {
      $("train-stats-body").textContent = st?.error || "Could not load stats.";
      $("train-stats-retry").hidden = false;
    } else if (puzzleMode && !stormShown && !isQuizSource()) {
      $("solve-stats-status").textContent = "Could not refresh puzzle stats.";
      $("solve-stats-status").hidden = false;
    }
    return;
  }
  if (catalogue) {
    renderTrainStats(st);
    $("week-rating").hidden = !Number.isFinite(st.rating);
    $("week-rating").querySelector("strong").textContent = st.rating;
  }
  // Daily streak + the discrete rating curve ride on the same state fetch.
  renderDailyStreak(st && st.daily_streak, st && st.best_daily_streak);
  if (!puzzleMode || stormShown) return;
  renderRatingCurve(st && st.history);
  $("solve-stats-status").textContent = "Rating history appears after two rated attempts.";
  $("solve-stats-status").hidden = !$("pz-progress").hidden;
  deckStats = st.deck;
  renderQuizStats(st);
  // The server already filters to trainable motifs (no metadata tags like master/oneMove) and
  // ranks them worst-first, so the card just renders what it's given.
  const weak = (st && st.weak_themes) || [];
  if (!weak.length) { card.hidden = true; card.innerHTML = ""; return; }
  // Collapsed by default to keep the rail quiet: just a "Work on" toggle. Click reveals the themes
  // (the open/closed choice is remembered).
  const open = lsGet("pzWorkOnOpen") === "1";
  card.innerHTML =
    `<button type="button" class="pz-statcard-toggle" aria-expanded="${open}">` +
      `Work on <span class="pz-statcard-caret">${open ? "▾" : "▸"}</span></button>` +
    `<div class="pz-statcard-body"${open ? "" : " hidden"}>` +
      weak
        .map((x) => `<span class="pz-weak-theme">${escapeHtml(x.theme)} <b>${Math.round(x.rate * 100)}%</b></span>`)
        .join("") +
    `</div>`;
  card.hidden = false;
}

// "Show solution": reveal + play out the remaining solution line, then end the puzzle.
async function puzzleShowSolution() {
  if (!puzzleData || puzzleDone || puzzleBusy) return;
  const myGen = puzzleGen;
  if (isCoarsePointer()) {
    if (!await waitForConfirm({ button: $("pz-solution") }) || myGen !== puzzleGen || puzzleDone || puzzleBusy) return;
  }
  if (answerPhase === "prove" && !isQuizSource()) return takeBackTry(puzzleData._wrongTry);
  puzzleBusy = true;
  renderPuzzleBoard(false);
  let res;
  try {
    res = await cardRequest("/api/puzzle/giveup", () => ({ id: puzzleData.id }));
  } catch (_) {
    if (myGen !== puzzleGen) return;
    puzzleBusy = false;
    renderPuzzleBoard(true);
    pzStatus("Could not show the solution. Try again.");
    return;
  }
  if (myGen !== puzzleGen) return;
  if (res?.error) {
    puzzleBusy = false;
    renderPuzzleBoard(true);
    pzStatus(res.error);
    return;
  }
  const line = (res && res.solution_uci) || [];
  // Play the solution out move by move so the user sees the idea.
  await playLine(line, myGen);
  if (myGen !== puzzleGen) return;
  puzzleBusy = false;
  if (isScan()) {
    finishScan(res.result, { headline: res.headline });
    return;
  }
  if (isSafety()) {
    const su = puzzleData.setup_move;
    chess.load(puzzleData.solve_fen);
    puzzleLastMove = su && [su.slice(0, 2), su.slice(2, 4)];
    renderPositionInfo(puzzleData);
    pzStatus("");
    finishAnswer(res);
    return;
  }
  // Own-game puzzles have no stored line on the server, but the giveup response carries the
  // revealed move — use it so the step-through still works (curated ones fetch their own line).
  const revealedLine =
    puzzleData.source === "your_games" && line.length
      ? { base: puzzleData.solve_fen, ucis: line, sans: res.solution_san || [], turned: res.turned }
      : null;
  finishPuzzle("failed", null, null, revealedLine);
}

async function puzzleExplain() {
  const gen = puzzleGen;
  cancelAutoAdvance(); // the user wants to study this one — don't yank them to the next puzzle
  const btn = $("pz-explain");
  const out = $("pz-explain-out");
  btn.disabled = true;
  out.hidden = false;
  out.innerHTML = '<p class="muted">Coach is looking into it (thinking)</p>';
  let res;
  try {
    res = await fetch("/api/puzzle/explain", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: puzzleData.id,
        outcome: puzzleData._outcome,
        your_move: puzzleData._yourMove,
      }),
    }).then((r) => r.json());
  } catch (_) {
    if (gen !== puzzleGen) return;
    out.innerHTML = '<p class="muted">Explanation failed — try again.</p>';
    btn.disabled = false;
    return;
  }
  if (gen !== puzzleGen) return;
  if (res.error) {
    out.innerHTML = renderMarkdown(res.error);
  } else {
    out.innerHTML = renderMarkdown(res.answer || "");
    // Reveal the follow-up chat, threaded onto this explanation so questions have its context.
    puzzleChatSession = res.session_id || null;
    puzzleChatFen = res.chat_fen || puzzleData.solve_fen || puzzleData.fen || null;
    $("pz-chat").hidden = false;
  }
  btn.disabled = false;
}

async function puzzleHint() {
  if (!puzzleData || puzzleDone || puzzleBusy) return;
  const gen = puzzleGen;
  if (isCoarsePointer()) {
    if (!await waitForConfirm({ button: $("pz-hint") }) || gen !== puzzleGen || puzzleDone || puzzleBusy) return;
  }
  let res;
  try {
    res = await cardRequest("/api/puzzle/hint", () => ({ id: puzzleData.id }));
  } catch (_) {
    res = null;
  }
  if (gen !== puzzleGen || puzzleDone) return;
  if (res?.from_square) {
    puzzleHinted = true;
    if (puzzleBusy) return;
    puzzleShapes = [{ orig: res.from_square, brush: "blue" }];
    drawArrows();
    pzStatus("Hint: move the piece on " + res.from_square + (isUnratedSource() ? "." : " (now unrated)."));
  } else if (!puzzleBusy) {
    pzStatus(res?.error || "Could not load a hint. Try again.");
  }
}

function syncSourceUI() {
  const mine = puzzleSource === "your_games" || puzzleSource === "endgame";
  const scan = puzzleSource === "scan";
  const safety = puzzleSource === "safety";
  $("pz-controls").style.display = mine || scan || safety ? "none" : "";
  renderQuizDay(null);
  $("pz-quiz-stats").hidden = true;
  document.body.classList.toggle("puzzle-unrated", isUnratedSource());
}

function renderDeckStatus(deck) {
  deckStatus = deck || deckStatus;
  const el = $("pz-deck");
  const show = (puzzleSource === "your_games" || puzzleData?.source === "your_games") &&
    deckStatus?.due + deckStatus?.new > 0;
  el.hidden = !show && !branchRun;
  el.textContent = branchRun ? `Branch: ${branchRun.label}` : show ? `${deckStatus.due} due · ${deckStatus.new} new` : "";
  $("pz-full-deck").hidden = !branchRun;
}

async function refreshDeckStatus() {
  const gen = puzzleGen;
  const cfg = await fetch("/api/puzzle/config").then((r) => r.json()).catch(() => null);
  if (gen === puzzleGen && cfg && cfg.deck) renderDeckStatus(cfg.deck);
}

async function refreshQuizDay() {
  if (isQuizSource() || puzzleSource === "endgame") return;
  const gen = ++quizDayGen;
  if (branchRun) {
    const { done, total } = branchRun;
    renderQuizDay({ text: `${Math.min(total, done + (puzzleData && !puzzleDone ? 1 : 0))} of ${total}` });
    return;
  }
  const key = exercises.find(item => item.source === puzzleSource).day;
  const days = await fetch("/api/puzzle/day").then((r) => r.ok ? r.json() : null).catch(() => null);
  if (gen !== quizDayGen || !days) return;
  renderQuizDay(days[key] || (days.goals?.[key] != null ? { text: `Today 0/${days.goals[key]}` } : null));
}

async function setPuzzleSource(src, opts) {
  const choice = trainingChoice(src);
  if (!src || !choice.known || choice.kind !== opts.kind || (!choice.available && !opts.resume)) return false;
  puzzleSource = src;
  deckStats = null;
  $("pz-progress").hidden = true;
  $("pz-statcard").hidden = true;
  $("solve-stats-status").hidden = true;
  lsSet(PZ_SOURCE_KEY, src);
  syncSourceUI();
  updatePuzzleStats(puzzleConfigCache.your_rating, puzzleConfigCache.streak);
  renderDailyStreak(puzzleConfigCache.daily_streak, puzzleConfigCache.best_daily_streak);
  if (opts.resume && !opts.snapshot?.result) {
    if (opts.traverse && opts.snapshot?.id == null) return false;
    const gen = puzzleGen;
    const resumed = !isQuizSource() && (await resumeCurrentPuzzle(opts.snapshot?.id));
    if (gen !== puzzleGen) return;
    if (resumed) {
      loadPuzzleStatCard();
      return;
    }
    if (opts.traverse || !puzzleMode) return false;
    if (!choice.available) return false;
  }
  loadPuzzleStatCard();
  if (opts.snapshot?.result) {
    prevPuzzleSnapshot = opts.snapshot.result;
    restorePrevPuzzle({ returning: true });
    prevPuzzleSnapshot = opts.snapshot.previous;
    updatePrevPuzzleButton();
    return;
  }
  await loadNextPuzzle();
}

function setPuzzleDifficulty(which) {
  const menu = $("solve-difficulty");
  if (menu.hidden || menu.inert || !menu.open) return;
  puzzleDifficulty = puzzleDifficulty === which ? null : which; // click again to clear
  $("pz-easier").setAttribute("aria-pressed", String(puzzleDifficulty === "easier"));
  $("pz-harder").setAttribute("aria-pressed", String(puzzleDifficulty === "harder"));
  $("task-title").focus({ preventScroll: true });
  loadNextPuzzle();
}

export function cardCount({ source, day, target }, empty) {
  if (!target || empty.has(source)) return ["your_games", "endgame"].includes(source) ? "No cards due" : "No cards";
  return day?.done ? `${day.done} of ${target}` : `${target} card${target === 1 ? "" : "s"}`;
}

export function renderExercises(days, next, empty = new Set()) {
  const box = $("today-train");
  const { total, modes } = drillProgress(days);
  const focused = box.contains(document.activeElement) && document.activeElement.dataset.source;
  const check = `<svg class="icon done" viewBox="0 0 24 24" aria-hidden="true">` +
    `<circle cx="12" cy="12" r="11.5" fill="currentColor" stroke="none"/><path d="m6.7 12 3.6 3.7 7.2-7.4"/></svg>`;
  const shown = exercises.map((exercise, i) => ({ ...exercise, id: "pz-src-" + exercise.day, ...modes[i] }));
  const finished = next ? shown.filter(exercise => exercise.complete) : [];
  const names = finished.map(({ source, id, title }) =>
    `<button type="button" id="${id}" data-source="${source}" aria-label="${escapeHtml(title)}, done">${check}${escapeHtml(title)}</button>`
  ).join("");
  const head = finished.length ? `<h2>Other exercises</h2><div class="finished">${names}</div>`
    : !next && total ? `<h2>Practise more</h2><span>First try</span>` : "";
  const tiles = shown.filter(({ source }) => source !== next?.source && !finished.some(exercise => exercise.source === source))
    .map(({ source, id, title, available, day, target, complete }) => {
      const off = available ? "" : ` disabled aria-describedby="train-engine" title="${escapeHtml($("train-engine").textContent)}"`;
      const label = complete ? ` aria-label="${escapeHtml(title)}, done, first try ${day.clean}/${day.done}"` : "";
      const count = !available ? "No Stockfish" : complete ? `${check}${day.clean}/${day.done}` :
        target == null ? "" : cardCount({ source, day, target }, empty);
      return `<button type="button" id="${id}" class="tile" data-source="${source}"${off}${label}>` +
        `<svg class="cover" aria-hidden="true"><use href="#cover-${source}"/></svg>` +
        `<span class="name">${escapeHtml(title)}</span><span class="count">${count}</span></button>`;
    }).join("");
  box.innerHTML = (head && `<div class="shelf-head">${head}</div>`) + (tiles && `<div class="shelf">${tiles}</div>`);
  if (focused) (next?.source === focused ? $("today-continue") : box.querySelector(`[data-source="${focused}"]`)).focus({ preventScroll: true });
}

export function initTraining() {
  COARSE_MQ.addEventListener("change", e => {
    finishConfirmation();
    $("pz-confirm").hidden = !e.matches;
  });
  $("pz-confirm").addEventListener("click", () => finishConfirmation(true));
  const wrap = $("board").parentElement;
  document.addEventListener("click", e => {
    if (pendingAnswer && e.target !== $("pz-confirm") && e.target !== pendingAnswer.button &&
      !(pendingAnswer.squares && wrap.contains(e.target))) finishConfirmation();
  }, true);
  wrap.addEventListener("click", e => {
    const squares = pendingAnswer?.squares;
    if (!squares) return;
    ground.state.dom.bounds.clear();
    const square = ground.getKeyAtDomPos([e.clientX, e.clientY]);
    finishConfirmation();
    if (!square || squares.includes(square)) return;
    if (puzzleData.kind === "reply") setLineOrigin(squares[0]);
    onPuzzleSquare(square);
  });
  const badge = $("pz-source-badge");
  badge.addEventListener("click", () => {
    const expanded = badge.classList.toggle("expanded");
    badge.setAttribute("aria-expanded", String(expanded));
  });
  $("pz-endgame-retry").addEventListener("click", () => {
    puzzleDone = false;
    if (puzzleData._slip.firstSlip) {
      clearSolutionPlayback();
      chess.load(puzzleData._slip.before);
      puzzleLastMove = null;
      puzzleShapes = [];
      $("pz-quiz-result").innerHTML = "";
    }
    $("pz-result").hidden = $("pz-endgame-retry").hidden = true;
    $("pz-prompt").hidden = $("pz-ghosts").hidden = false;
    $("pz-endgame-help").hidden = !puzzleData.tip;
    pzStatus("Try again from here. This try doesn't count.");
    window.scrollTo(0, 0);
    renderPuzzleBoard(true, false);
  });
  $("pz-next").addEventListener("click", () => (stormShown ? closeStormReview() : loadNextPuzzle()));
  $("pz-replay").addEventListener("click", (e) => { e.preventDefault(); replayMistake(puzzleData); });
  $("pz-skip").addEventListener("click", () => loadNextPuzzle());
  $("pz-full-deck").addEventListener("click", () => {
    branchRun = null;
    setRoute({ branch: null });
    loadNextPuzzle();
  });
  $("pz-prev").addEventListener("click", restorePrevPuzzle);
  $("pz-hint").addEventListener("click", puzzleHint);
  $("pz-solution").addEventListener("click", puzzleShowSolution);
  $("pz-explain").addEventListener("click", puzzleExplain);
  $("pz-chat-form").addEventListener("submit", sendPuzzleChat);
  $("train-stats-retry").addEventListener("click", refreshCatalogue);
  $("pz-safety-safe").addEventListener("click", () => sendAnswer("safe"));
  $("pz-safety-unsafe").addEventListener("click", safetyUnsafe);
  $("pz-scan-yes").addEventListener("click", () => scanCall("tactic"));
  $("pz-scan-no").addEventListener("click", () => scanCall("no_tactic"));
  for (const [id, key] of [["pz-quiz-stats", "pzQuizStatsOpen"], ["pz-statcard", "pzWorkOnOpen"]]) {
    $(id).addEventListener("click", (e) => {
      const button = e.target.closest(".pz-statcard-toggle");
      if (!button) return;
      const body = button.nextElementSibling;
      const nowOpen = body.hidden;
      body.hidden = !nowOpen;
      button.querySelector(".pz-statcard-caret").textContent = nowOpen ? "▾" : "▸";
      button.setAttribute("aria-expanded", String(nowOpen));
      lsSet(key, nowOpen ? "1" : "0");
    });
  }
  $("pz-quiz-result").addEventListener("click", (e) => {
    const chip = e.target.closest("[data-scan-chip]");
    if (chip) return showScanChip(chip.dataset.scanChip);
    const play = e.target.closest("[data-scan-play]");
    if (play) return playScanLine(play.dataset.scanPlay);
    if (e.target.closest("[data-answer-play]")) return playAnswerLine();
    if (e.target.closest("[data-endgame-show]")) {
      const { result, before } = puzzleData._slip;
      window.scrollTo(0, 0);
      return finishEndgame({ result, can_retry: !$("pz-endgame-retry").hidden }, before);
    }
    const why = e.target.closest("[data-answer-why]");
    if (why) {
      const open = why.getAttribute("aria-expanded") !== "true";
      why.setAttribute("aria-expanded", String(open));
      why.querySelector(".pz-statcard-caret").textContent = open ? "▾" : "▸";
      why.nextElementSibling.hidden = !open;
      return;
    }
    const more = e.target.closest("[data-scan-more]");
    if (more) {
      $("pz-quiz-result").querySelector(".pz-scan-more").hidden = false;
      more.hidden = true;
    }
  });
  $("pz-weakness").addEventListener("change", (e) => { puzzleWeakness = e.target.checked; loadNextPuzzle(); });
  const menu = $("solve-difficulty");
  for (const details of [menu, $("solve-stats")]) {
    details.addEventListener("toggle", () => { if (details.open) cancelAutoAdvance(); });
  }
  for (const event of ["click", "focusin"]) {
    document.addEventListener(event, e => {
      if (menu.open && !menu.contains(e.target)) menu.open = false;
    });
  }
  menu.addEventListener("keydown", e => {
    if (e.key !== "Escape" || !menu.open) return;
    menu.open = false;
    menu.querySelector("summary").focus();
    e.preventDefault();
  });
  $("pz-easier").addEventListener("click", () => setPuzzleDifficulty("easier"));
  $("pz-harder").addEventListener("click", () => setPuzzleDifficulty("harder"));
  $("pz-storm-start").addEventListener("click", startStorm);
  $("pz-storm-summary-btn").addEventListener("click", summarizeStormRun);
  $("pz-review-prev").addEventListener("click", () => solutionStep(-1));
  $("pz-review-next").addEventListener("click", () => solutionStep(1));
  $("pz-review-label").addEventListener("click", () => { if (solutionPlay?.idx === 0) solutionStep(1); });
}

export function setPuzzleSettings(s) {
  puzzleAnimations = s.puzzle_animations !== false;
  puzzleAutoAdvance = s.puzzle_auto_advance === true;
}

export function setPuzzleConfig(cfg) {
  puzzleConfigCache = cfg;
  $("train-engine").hidden = exercises.every(({ source }) => trainingChoice(source).available);
  $("today-streak").hidden = !Number.isFinite(cfg.daily_streak);
  renderDailyStreak(cfg.daily_streak, cfg.best_daily_streak);
  deckStatus = cfg.deck || null;
}
