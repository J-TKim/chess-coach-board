import { Chess, validateFen } from "/vendor/chess.min.js";
import { photoRow } from "/photos.js";
import {
  $,
  addChatMsg,
  arrowShape,
  chess,
  clearBoardShapes,
  closeModal,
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
  navigate,
  openGameAt,
  orient,
  personalizeHistory,
  reducedMotion,
  refreshDrillProgress,
  renderMarkdown,
  setOrient,
  setRoute,
  shortGameDate,
  showModal,
  sleep,
  squareXY,
  themeName,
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
let puzzleData = null; // current puzzle {id, fen, ahead (the answers to its right moves, kept nowhere else), side_to_move, ...}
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
// Bumped every time a new puzzle is loaded/resumed, and when moves that were shown go back because they are not
// on record. An in-flight move/solution handler captures it and bails after each await if it changed, so a stale
// callback from before can never leak its result (or a forced reply) onto the puzzle now on the board.
export let puzzleGen = 0;
let statGen = 0;
let quizDayGen = 0;
let chapterGen = 0;
let cardQueue = Promise.resolve();
let droppedGen = null;
let lastSent = 0;
let unrecorded = [];
let savedMoves = [];
let cardMessage = "";
let stormStarting = false;

function queueCard(request, fresh = () => true) {
  const result = cardQueue.then(() => fresh() ? request() : null);
  cardQueue = result.catch(() => {});
  return result;
}

function cardRequest(url, data, fresh) {
  const gen = puzzleGen;
  return queueCard(async () => {
    await sendSaved();
    return await fetch(url, data ? {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    } : url.startsWith("/api/puzzle/next?") ? {
      signal: AbortSignal.timeout(15000),
    } : undefined).then((r) => r.json());
  }, fresh ?? (() => gen === puzzleGen));
}

function setUnrecorded(moves) {
  unrecorded = moves;
  keepMoves();
}

function awaitRecord(body, right) {
  const waiting = { body, right };
  setUnrecorded([...unrecorded, waiting]);
  return () => setUnrecorded(unrecorded.filter((one) => one !== waiting));
}

function numbered(data, sent = Math.max(Date.now(), lastSent + 1)) {
  lastSent = Math.max(lastSent, sent);
  return { ...data, sent };
}

function nextPageShow() {
  return new Promise((resolve) => { window.addEventListener("pageshow", () => resolve(), { once: true }); });
}

function sending(url, data, fresh, shown) {
  const card = puzzleData;
  const body = numbered(data, card._unanswered);
  delete card._unanswered;
  if ($("pz-status").textContent === card._message) pzStatus("");
  const settled = awaitRecord(body, shown?.correct);
  return async () => {
    const status = $("pz-status").textContent;
    let trouble;
    for (const wait of [200, 1000, 2000, 4000, 8000, 0]) {
      let r;
      try {
        r = await Promise.race([nextPageShow(), fetch(url, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
          keepalive: !!shown,
        })]);
        if (r && !(r.status >= 500)) {
          const res = await r.json();
          settled();
          if (!r.ok) card._unanswered = body.sent;
          if ($("pz-status").textContent === trouble) pzStatus(status);
          if (!puzzleMode) refreshDrillProgress();
          return r.ok || !shown ? res : { error: res.error, elsewhere: res.elsewhere };
        }
      } catch (_) {}
      if (!wait) break;
      trouble = r?.status >= 500 ? "Couldn't save your answer. Trying again…" : "No connection. Trying again…";
      if (!shown && wait > 200 && fresh()) pzStatus(trouble);
      await sleep(wait);
      if (!fresh()) break;
    }
    settled();
    card._unanswered = body.sent;
    throw new Error("No answer");
  };
}

function sendMove(url, data) {
  const gen = puzzleGen;
  return queueCard(sending(url, data, () => gen === puzzleGen), () => gen !== droppedGen);
}

function sendTogether(moves, options) {
  return fetch("/api/puzzle/moves", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ moves }),
    ...options,
  });
}

function saveMoves(moves) {
  try {
    if (moves.length) sessionStorage.setItem("pzMoves", JSON.stringify(moves));
    else sessionStorage.removeItem("pzMoves");
  } catch (_) {}
}

function waitingMoves() {
  return [...savedMoves, ...unrecorded.map(({ body }) => body).filter(({ call }) => !call)];
}

function keepMoves() {
  saveMoves(document.hidden ? waitingMoves() : savedMoves);
}

function sendUnrecorded() {
  const moves = waitingMoves();
  saveMoves(moves);
  if (moves.length) sendTogether(moves, { keepalive: true }).catch(() => {});
}

async function sendSaved() {
  if (!savedMoves.length) return;
  const { ok } = await sendTogether(savedMoves, { signal: AbortSignal.timeout(15000) });
  savedMoves = [];
  saveMoves(savedMoves);
  if (!ok) tellNextCard("Your last move may not be on record.");
  if (!puzzleMode) refreshDrillProgress();
}

function tellNextCard(message) {
  if (puzzleMode && !stormShown) cardMessage = message;
  else $("route-message").textContent = message;
}

function showCardMessage(otherwise = "") {
  puzzleData._message = cardMessage;
  pzStatus(cardMessage || otherwise);
  cardMessage = "";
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
let bookChapter = null;
// Follow-up chat after "Explain why": only exists once explain has run. Threads onto the
// explanation's claude session so questions have its context.
let puzzleChatSession = null; // claude -p session id from the explanation, for --resume
let puzzleChatFen = null; // the position the follow-up chat grounds on (the puzzle solve position)
let puzzleChatBusy = false;
let scanPhase = null;
let answerPhase = null;
let pendingAnswer = null;
const OUTCOMES = { ok: "solved_first_try", part: "solved_with_hints", bad: "failed" };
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
let stormReviews = [];
let stormReviewReturn = null;
// Shared solution step-through (Storm review AND the normal Solve trainer, once a puzzle is finished).
export let solutionPlay = null;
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
  if (n < 1) { el.hidden = true; return; }
  el.classList.toggle("hot", n >= 2);
  $("pz-daily-days").innerHTML = `<b>${n}</b> day${n === 1 ? "" : "s"}`;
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
    `<span class="pz-progress-title">Rating <b>${current}</b></span></button>` +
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

export const checkMark = `<svg class="icon done" viewBox="0 0 24 24" aria-hidden="true">` +
  `<circle cx="12" cy="12" r="11.5" fill="currentColor" stroke="none"/><path d="m6.7 12 3.6 3.7 7.2-7.4"/></svg>`;

export const exercises = [
  { source: "scan", day: "scan", title: "Tactic or not?", kind: "drill", engine: false },
  { source: "safety", day: "safety", title: "Safety", kind: "drill", engine: false },
  { source: "lines", day: "lines", title: "Line vision", kind: "drill", engine: false },
  { source: "lichess", day: "tactics", title: "Tactics", kind: "solve", engine: false },
  { source: "your_games", day: "your_games", title: "From your games", kind: "solve", engine: true },
  { source: "endgame", day: "endgame", title: "Endgames", kind: "solve", engine: true },
];

export function trainingChoice(source) {
  if (source === "books") return { source, known: true, available: !!puzzleConfigCache?.books, title: "Books", kind: "solve" };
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
  return { id: puzzleData?.id, result, previous };
}

function lockCardInput(locked) {
  if (locked) $("board").style.visibility = "hidden";
  $("board").inert = locked;
  $("pz-solve").inert = locked;
  $("solve-difficulty").inert = locked;
  $("book-chapters").inert = locked;
  $("pz-prev").inert = locked;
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

function waitForConfirm({ button, squares, san, cancel, question }) {
  if (pendingAnswer) {
    const same = button && pendingAnswer.button === button;
    finishConfirmation();
    if (same) return false;
  }
  if (question) {
    $("pz-sure-text").textContent = question;
    $("pz-sure-yes").textContent = button.textContent.trim();
    $("pz-ghosts").hidden = true;
    $("pz-sure").hidden = false;
  } else {
    const confirm = $("pz-confirm");
    confirm.textContent = "Confirm " + (button ? button.textContent : san || squares.join(" → "));
    confirm.disabled = false;
    button?.setAttribute("aria-pressed", "true");
    $("pz-undo").hidden = !san && squares?.length !== 2;
  }
  if (squares) ground.set({ lastMove: squares });
  $("board").inert = true;
  return new Promise(resolve => { pendingAnswer = { button, squares, cancel, question, resolve }; });
}

function finishConfirmation(send = false) {
  if (!pendingAnswer) return;
  const { button, squares, cancel, question, resolve } = pendingAnswer;
  pendingAnswer = null;
  $("pz-confirm").textContent = "Confirm";
  $("pz-confirm").disabled = true;
  $("pz-undo").hidden = true;
  if (question) {
    $("pz-sure").hidden = true;
    $("pz-ghosts").hidden = false;
  }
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
  $("pz-repeat").textContent = "";
  $("pz-rating-change").textContent = "";
  $("pz-status").textContent = "";
  $("pz-step").textContent = "";
  $("pz-moves").replaceChildren();
  $("solve-difficulty").open = false;
  $("book-chapters").open = false;
  $("solve-stats").open = false;
  if (!isQuizSource() && puzzleSource !== "endgame") $("pz-quiz-stats").hidden = true;
  $("board").classList.remove("shake");
  renderPuzzleBadge(null);
  for (const id of ["solve-difficulty", "pz-source", "pz-result", "pz-ghosts", "pz-prompt", "pz-safety", "pz-scan", "pz-lines",
    "pz-endgame-help",
    "pz-quiz-result", "pz-game-source", "pz-position", "pz-retry", "pz-home", "pz-import"]) $(id).hidden = true;
  clearSolutionPlayback();
  renderNextCard();
  puzzleChatReset();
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
  $("book-chapters").hidden = true;
  renderChapter(null);
  clearPrevPuzzle();
  if (stormShown) setStormMode(false);
  document.body.classList.remove("puzzle-unrated");
  if (on && opts.kind !== "storm") {
    cardMessage ||= $("route-message").textContent;
    $("route-message").textContent = "";
  } else if (cardMessage) {
    $("route-message").textContent = cardMessage;
    cardMessage = "";
  }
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
async function resumeCurrentPuzzle(expectedId, reloaded) {
  const myGen = puzzleGen;
  lockCardInput(true);
  pzStatus("Checking your puzzle…");
  let cur;
  try {
    cur = await cardRequest("/api/puzzle/current");
    if (typeof cur?.active !== "boolean") throw new Error();
  } catch (_) {
    if (myGen !== puzzleGen) return true;
    if (expectedId != null || !reloaded) return false;
    lockCardInput(false);
    $("route-message").textContent = cardMessage;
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
  if (["your_games", "books"].includes(puzzleSource) && cur.source !== puzzleSource) return false;
  const isMine = cur.source === "your_games";
  if (cur.source && !isMine && cur.source !== "lichess" && puzzleSource !== "books") return false;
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
    chapter: cur.chapter,
    dates: cur.dates,
    badge: cur.badge,
    game_url: cur.game_url,
    fen: cur.fen,
    solve_fen: cur.fen,
    setup_san: cur.setup_san,
    played_uci: cur.played_uci,
    played_san: cur.played_san,
    ahead: cur.ahead,
  };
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
  updatePrevPuzzleButton();
  $("pz-result").hidden = true;
  $("pz-explain-out").hidden = true;
  $("pz-explain").disabled = false;
  $("pz-prompt").hidden = false;
  $("pz-ghosts").hidden = false;
  renderPositionInfo(puzzleData);
  renderSolveControls(puzzleData);
  renderDeckStatus(deckStatus);
  refreshQuizDay();
  askForMove(puzzleData);
  renderPuzzleBadge(isMine ? puzzleData : null);
  setGhosts(null);
  updatePuzzleStats(cur.your_rating, puzzleStreak);
  chess.load(cur.fen);
  lockCardInput(false);
  renderPuzzleBoard(true, false);
  showCardMessage(puzzleFailed ? "Resumed — keep trying, or press Show solution." : "Resumed your puzzle.");
  showCardBoard();
  return true;
}

async function loadNextPuzzle(open) {
  if (!puzzleMode || stormShown) return;
  if (!trainingChoice(puzzleSource).available) {
    pzStatus($("train-engine").textContent + " Go back to choose another activity.");
    return;
  }
  // Remember the puzzle we're leaving so "‹ Previous" can bring it back — but only if it was
  // finished (a solve or a shown solution is worth revisiting; a skipped, unsolved one isn't, and
  // can't be re-rendered in review mode anyway, so leaving it just drops any stale snapshot).
  if (puzzleDone || (puzzleData && !isQuizSource())) window.scrollTo(0, 0);
  $("route-message").textContent = "";
  if (puzzleDone) capturePrevPuzzle();
  else if (puzzleData) clearPrevPuzzle();
  clearCard();
  if (isQuizSource() || puzzleSource === "endgame") renderQuizDay(null);
  const myGen = ++puzzleGen; // cancel any in-flight handler from the puzzle we're leaving
  puzzleBusy = true; // lock the board until the new puzzle is in place
  lockCardInput(true);
  if (open != null && await resumeCurrentPuzzle(open)) return;
  pzStatus("Loading…");
  const q = new URLSearchParams();
  const src = puzzleSource;
  if (src && src !== "lichess") q.set("source", src);
  if (puzzleDifficulty && src === "lichess") q.set("difficulty", puzzleDifficulty);
  if (puzzleWeakness && src === "lichess") q.set("weakness", "1");
  if (bookChapter) q.set("chapter", bookChapter.id);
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
    $("pz-retry").onclick = () => loadNextPuzzle(open);
    $("pz-retry").hidden = !!p?.empty;
    $("pz-home").hidden = !p?.empty || !!branchRun;
    if (p?.day) renderQuizDay(p.day);
    refreshQuizDay();
    const emptyDrill = src === "scan" ? p?.day?.total === 0 : src === "safety" && !!p?.day;
    $("pz-import").hidden = !emptyDrill && p?.deck?.cards !== 0;
    $("route-message").textContent = cardMessage;
    pzStatus(p?.empty || p?.error || "No puzzles available.");
    return;
  }
  applyPuzzle(p);
  showCardMessage();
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
    $("pz-lines").innerHTML = movesToRead(p);
    $("pz-lines").hidden = false;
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
  askForMove(p);
  renderPuzzleBadge(isMine || scan || safety ? p : null);
  $("pz-scan").hidden = !scan;
  $("pz-safety").hidden = !safety;
  $("pz-quiz-result").hidden = true;
  $("pz-quiz-result").innerHTML = "";
  if (scan) applyScan(p);
  else if (safety) applySafety(p);
  else if (endgame) {
    const opponent = opponentOf(p);
    renderQuizDay(p.day);
    $("pz-prompt-line").textContent = p.goal === "win" ? "Win it" : "Hold the draw";
    $("pz-prompt-sub").textContent = `From your game${opponent && " vs " + opponent} · move ${p.move_number}`;
    renderEndgameMove(p);
    if (p.tip) {
      const help = $("pz-endgame-help");
      const [label, win, draw = win] = ENDGAME_TIPS[p.tip];
      help.querySelector("b").textContent = label;
      help.querySelector("span").textContent = p.goal === "win" ? win : draw;
      help.open = false;
      help.hidden = false;
    }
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
  }, p.setup_move ? 150 : 0);
  updatePrevPuzzleButton(); // show "‹ Previous" if we just auto-advanced off a finished puzzle
}

// Grey "you played" arrow for a mistake puzzle: the move the player actually made in that game, so
// they can see what to beat. Curated tactics (or a puzzle missing the data) get no arrow -> [].
function mistakePlayedShape(p) {
  return p?.source === "your_games" && p.played_uci ? [arrowShape(p.played_uci, "played")] : [];
}

function askForMove({ source, played_san, win_drop }) {
  const mine = source === "your_games";
  const cost = win_drop >= 1 ? ` It cost ${Math.round(win_drop)}% win chance.` : "";
  $("pz-prompt-line").textContent = mine ? "Find a better move than you played" : "Find the best move";
  $("pz-prompt-sub").textContent = played_san ? `You played ${played_san}.${cost}` : "";
}

function showTry(number) {
  puzzleData._try = number;
  $("pz-step").textContent = number > 1 ? `Try ${number}` : "";
}

function isScan(p = puzzleData) {
  return !!p && p.source === "scan";
}

function refutationShapes(ucis) {
  const theirs = (ucis || []).slice(0, 3).filter((_, i) => i % 2 === 0);
  return theirs.map((uci) => arrowShape(uci, "red"));
}

async function playLine(ucis, myGen) {
  for (const [at, uci] of ucis.entries()) {
    if (at) await sleep(480);
    if (myGen !== puzzleGen) return;
    if (!chess.moves({ verbose: true }).some(({ lan }) => lan === uci)) return;
    chess.move({ from: uci.slice(0, 2), to: uci.slice(2, 4), promotion: uci.slice(4) || undefined });
    puzzleLastMove = [uci.slice(0, 2), uci.slice(2, 4)];
    renderPuzzleBoard(false);
  }
}

function wordsList(words) {
  if (!words || !words.length) return "";
  return `<ol class="pz-scan-words">${words.map((w) => `<li>${escapeHtml(w)}</li>`).join("")}</ol>`;
}

function movesToRead({ fen, words }) {
  const first = fen.split(" ")[1] === "w" ? 0 : 1;
  return `<ol>${words.map((word, i) => {
    const [who, san] = word.split(": ");
    return `<li><span class="disk${(first + i) % 2 ? "" : " white"}" aria-hidden="true"></span> ${escapeHtml(who)} <b>${escapeHtml(san)}</b></li>`;
  }).join("")}</ol>`;
}

function renderPositionInfo(p) {
  const reading = isLines(p);
  const picking = answerPhase === "pick";
  const [, turn, , , , number] = (reading ? p.fen : p.solve_fen || "").split(" ");
  const side = reading ? { w: "white", b: "black" }[turn] : p.side_to_move || p.reviewed_side;
  const white = side === "white";
  const last = !reading && p.source !== "endgame" && p.setup_san;
  const info = $("pz-position");
  info.hidden = !side && !last;
  info.querySelector(".disk").classList.toggle("white", white);
  $("pz-side").parentElement.hidden = !side || picking;
  $("pz-side").textContent = white ? "White to move" : "Black to move";
  $("pz-last-line").hidden = !reading && !picking && !last;
  $("pz-last-label").textContent = reading ? "Play these in your head." : picking ? "Proposed move" : "Last move";
  $("pz-last").textContent = picking ? p.move_san : !last ? "" : (!number ? "" : turn === "w" ? `${number - 1}…` : `${number}.`) + last;
  $("pz-change").hidden = !picking;
}

function renderLastMove(san) {
  renderPositionInfo({ side_to_move: turnColor(), setup_san: san, solve_fen: chess.fen() });
}

function renderSolveControls(p) {
  const personal = isUnratedSource();
  document.body.classList.toggle("puzzle-unrated", personal);
  if (["endgame", "books"].includes(p.source)) return;
  $("pz-source").hidden = false;
  const menu = $("solve-difficulty");
  menu.hidden = personal;
  menu.open = false;
  const level = Number.isFinite(p.rating) ? p.rating : "–";
  $("solve-level").textContent = level;
  menu.querySelector("summary").setAttribute("aria-label", "Difficulty " + level);
  renderQuizStats({ deck: deckStats });
}

function renderCells(el, done, count) {
  el.innerHTML = Array.from({ length: count }, (_, i) => `<span${i < done ? ' class="done"' : ""}></span>`).join("");
}

function renderEndgameMove({ move_index, move_limit }) {
  $("pz-step").textContent = `Move ${move_index} of ${move_limit}`;
  renderCells($("pz-moves"), move_index - 1, move_limit);
}

function dayTarget(day) {
  return day.goal ?? day.total;
}

function firstTry(day) {
  return day?.clean == null ? "First try" : `First try ${day.clean}/${day.done}`;
}

function renderQuizDay(day) {
  const { text = "", done, goal = day?.total, clean } = (!stormShown && day) || {};
  const card = done + (puzzleFailed && !branchRun ? 0 : 1);
  const cells = Math.min(goal || 0, 20);
  const el = $("pz-quiz-day");
  const of = (n) => n > goal ? n : `${n}/${goal}`;
  if (bookChapter && done >= goal) el.innerHTML = checkMark + text;
  else if (!puzzleData) el.textContent = text.split(/ done| · /)[0];
  else if (done == null || bookChapter) el.textContent = text;
  else el.textContent = puzzleDone ? `${of(done)} done` : `Card ${of(card)}`;
  el.hidden = !el.textContent;
  $("pz-first-try").textContent = done && clean != null ? firstTry(day) : "";
  renderCells($("pz-track"), Math.floor(done / goal * cells), cells);
}

function renderChapter(chapter) {
  bookChapter = chapter;
  const { title = "Chapters", done, total } = chapter ?? {};
  $("book-chapter").textContent = title;
  $("book-chapters").querySelector("summary").setAttribute("aria-label", chapter ? "Chapter " + title : title);
  renderQuizDay(total && { done, total, text: `${done} of ${total}` });
}

function settleChapter({ chapter, books, next_chapter }) {
  if (!chapter) return;
  puzzleData.chapter = chapter;
  puzzleConfigCache.books = books;
  if (next_chapter) puzzleData._onward = { kind: "chapter", ...next_chapter };
  else if (next_chapter === null) puzzleData._onward = { kind: "home", title: "Today" };
}

function chapterButton(chapter) {
  const { id, title, done, total } = chapter;
  const button = document.createElement("button");
  button.type = "button";
  button.innerHTML = `<span>${escapeHtml(title)}</span> ` + (done >= total ? checkMark : `<small>${done} of ${total}</small>`);
  if (done >= total) button.setAttribute("aria-label", title + ", done");
  if (id === bookChapter?.id) button.setAttribute("aria-current", "true");
  button.addEventListener("click", () => {
    if (!puzzleData || id !== bookChapter?.id) return openChapter(chapter);
    $("book-chapters").open = false;
    $("book-chapters").querySelector("summary").focus();
  });
  return button;
}

async function loadChapters() {
  const gen = ++chapterGen;
  const { books = [], photos } = await fetch("/api/puzzle/books").then((r) => r.json()).catch(() => ({}));
  if (gen !== chapterGen) return;
  const list = $("book-chapters").querySelector(".group");
  list.innerHTML = books.length ? "" : "<p>Couldn't load the chapters.</p>";
  const missed = "Missed book problems";
  if (photos === true && books.length && !books.some(book => book.title === missed)) books.push({ title: missed, chapters: [] });
  for (const { title, chapters } of books) {
    const heading = document.createElement("h2");
    heading.textContent = title;
    list.append(heading, ...chapters.map(chapterButton));
    if (photos === true && title === missed) list.append(photoRow());
  }
  list.querySelector("[aria-current]")?.scrollIntoView({ block: "nearest" });
}

function openChapter(chapter) {
  renderChapter(chapter);
  $("task-title").focus({ preventScroll: true });
  loadNextPuzzle();
}

function settleDay(day, days) {
  const before = puzzleData.day;
  puzzleData._day = day;
  renderQuizDay(day);
  const line = $("pz-verdict-line");
  if (line.textContent === firstTry()) line.textContent = firstTry(day);
  if (before && before.done < dayTarget(before) && day.done >= dayTarget(day)) lookAhead(days);
}

function renderNextCard() {
  const { kind, title = "Next card", cards, more } = (puzzleDone && puzzleData?._onward) || {};
  const count = cards ? `${cards} ${cards === 1 ? "card" : "cards"}` : "";
  $("pz-next-label").textContent = title;
  $("pz-next-count").textContent = count && "Next · " + count;
  if (count) $("pz-next").setAttribute("aria-label", `Next ${kind === "chapter" ? kind : "exercise"}, ${title}, ${count}`);
  else $("pz-next").removeAttribute("aria-label");
  $("pz-more").hidden = !more;
  $("task-header").classList.toggle("last-card", !!kind && kind !== "openings" && puzzleSource !== "books");
}

async function lookAhead(days) {
  const gen = puzzleGen;
  const card = puzzleData;
  const source = puzzleSource;
  const ask = (url) => fetch(url).then((r) => r.ok ? r.json() : null).catch(() => null);
  const preview = (source) => ask("/api/puzzle/preview?source=" + source);
  days ??= await ask("/api/puzzle/day");
  if (gen !== puzzleGen || !days) return;
  const empty = new Set([source]);
  let next = nextExercise(days, empty);
  const offer = () => {
    const place = next
      ? { kind: next.kind, source: next.source, title: next.title, cards: next.target - (next.day?.done ?? 0) }
      : { kind: "home", title: "Today" };
    card._onward = { ...place, more: card._onward?.more };
    renderNextCard();
  };
  offer();
  preview(source).then((another) => {
    if (!another?.fen && source !== "lichess") return;
    card._onward.more = true;
    renderNextCard();
  });
  while (next && (await preview(next.source))?.empty) {
    if (gen !== puzzleGen) return;
    empty.add(next.source);
    next = nextExercise(days, empty);
    offer();
  }
}

function goOn() {
  const onward = puzzleData._onward;
  if (!onward) return loadNextPuzzle(puzzleData._open);
  if (onward.kind === "chapter") return openChapter(onward);
  navigate(onward.kind, { source: onward.source, replace: !!onward.source });
}

function showOutcome(kind, line, word = kind === "bad" ? "Wrong" : "Right") {
  finishConfirmation();
  puzzleDone = true;
  delete puzzleData.ahead;
  for (const id of ["pz-prompt", "pz-ghosts", "pz-scan", "pz-safety", "pz-lines", "pz-endgame-help", "pz-retry",
    "pz-endgame-retry", "pz-endgame-show", "pz-lesson", "pz-quiz-result", "pz-replay", "pz-explain"]) $(id).hidden = true;
  $("pz-theme").textContent = "";
  $("pz-verdict").className = "pz-verdict " + kind;
  $("pz-verdict-word").textContent = word;
  $("pz-verdict-line").textContent = line;
  $("pz-result").hidden = false;
  renderNextCard();
  refreshDrillSource();
  updatePrevPuzzleButton();
}

function tellAnswer(heading, story = []) {
  $("pz-answer").textContent = heading;
  $("pz-sentences").innerHTML = story.map((sentence) => `<span>${escapeHtml(sentence)}</span>`).join(" ");
}

function offerLesson(title) {
  puzzleData._lesson = title;
  $("pz-lesson-title").textContent = title || "";
  $("pz-lesson").hidden = !title;
}

function lineParts(sans) {
  return [`<button type="button" class="pz-ghost" data-answer-play>Play line</button>`, `<p>Moves: ${escapeHtml(sans.join(" "))}</p>`];
}

function renderRest(parts) {
  $("pz-quiz-result").innerHTML = parts.join("");
  $("pz-quiz-result").hidden = false;
}

function setGhosts(scanStep) {
  $("pz-confirm").hidden = !isCoarsePointer();
  $("pz-hint").hidden = !!scanStep;
  $("pz-solution").hidden = !!scanStep && !["line", "prove"].includes(scanStep);
  $("pz-skip").hidden = !!scanStep || !trainingChoice(puzzleSource).available;
  $("pz-solution-label").textContent = scanStep === "prove" ? "Show it" : scanStep ? "Show line" : "Show solution";
}

function setQuizPrompt(full, fallback = "") {
  const text = full || fallback;
  const [first] = text.match(/^.*?[.?!]/) ?? [text];
  $("pz-prompt-line").textContent = first;
  $("pz-prompt-sub").textContent = text.slice(first.length).trim();
}

function applyScan(p) {
  scanPhase = "call";
  setQuizPrompt("Do you have a tactic?");
  setGhosts("call");
  renderQuizDay(p.day);
}

async function scanCall(call) {
  if (!isScan() || scanPhase !== "call" || puzzleBusy || puzzleDone) return;
  const myGen = puzzleGen;
  if (isCoarsePointer()) {
    const button = $(call === "tactic" ? "pz-scan-yes" : "pz-scan-no");
    if (!await waitForConfirm({ button }) || myGen !== puzzleGen) return;
  }
  puzzleBusy = true;
  let res;
  try {
    res = await sendMove("/api/puzzle/answer", { id: puzzleData.id, call });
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
    puzzleData.ahead = res.ahead;
    $("pz-scan").hidden = true;
    setQuizPrompt("Play it. Every move until it wins.");
    setGhosts("line");
    pzStatus("");
    renderPuzzleBoard(true);
    return;
  }
  if (res.phase === "prove") {
    scanPhase = "prove";
    $("pz-scan").hidden = true;
    $("pz-prev").hidden = true;
    setQuizPrompt(res.prompt);
    pzStatus("");
    askForReply(res);
    return;
  }
  finishScan(res);
}

function scanMissText({ headline, refutation }) {
  return headline + (refutation?.why ? ` ${refutation.san}: ${refutation.why}.` : "");
}

function pauseBeforeReply() {
  return isCoarsePointer() ? null : sleep(100);
}

function playReply(reply) {
  const move = chess.move({ from: reply.slice(0, 2), to: reply.slice(2, 4), promotion: reply.slice(4) || undefined });
  puzzleLastMove = [reply.slice(0, 2), reply.slice(2, 4)];
  puzzleShapes = [];
  return move;
}

async function scanMoveResult(res, dest, myGen) {
  if (res.correct && !res.is_complete) {
    await pauseBeforeReply();
    if (myGen !== puzzleGen) return;
    const move = playReply(res.opponent_reply_uci);
    renderLastMove(move?.san);
    renderPuzzleBoard(true);
    pzStatus(res.verdict === "keeps" ? "That works too. Keep going." : "");
    puzzleBusy = false;
    return;
  }
  if (res.correct) {
    const kind = res.recorded ? solvedKind() : res.result.ok ? "ok" : "part";
    blinkSquare(dest, kind);
    renderPuzzleBoard(false);
    if (res.recorded) {
      pzStatus("Right");
      res = await res.recorded;
      if (!res) return;
    }
    puzzleBusy = false;
    finishScan(res.result, { found: true });
    return;
  }
  if (res.false_alarm) pzStatus("");
  else pzStatus(scanMissText(res) + (res.can_retry ? " One more try." : ""));
  blinkSquare(dest, "bad");
  shakeBoard();
  await sleep(440);
  if (myGen !== puzzleGen) return;
  const { san } = chess.undo();
  puzzleLastMove = null;
  if (res.can_retry) {
    puzzleData._spoiled = true;
    puzzleShapes = refutationShapes(res.refutation_uci);
    renderPuzzleBoard(true);
    puzzleBusy = false;
    return;
  }
  puzzleShapes = [];
  renderPuzzleBoard(false);
  if (!res.false_alarm) {
    await sleep(700);
    if (myGen !== puzzleGen) return;
    await playLine(res.solution_uci || [], myGen);
    if (myGen !== puzzleGen) return;
  }
  puzzleBusy = false;
  const tried = res.verdict === "slower" ? "You played " + san : "Two wrong tries";
  finishScan(res.result, { headline: res.headline, refutation: res.refutation, tried });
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
  solutionPlay = puzzleData._play ?? null;
  if (solutionPlay) solutionGotoStep(0);
  else chess.load(puzzleData.solve_fen);
  puzzleShapes = chipShapes(chip);
  renderPuzzleBoard(false);
  $("board").scrollIntoView({ block: "nearest" });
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
  if (which === "line" && puzzleData._play) return playAgain();
  const line = result && scanLine(result, which);
  if (!line) return;
  playSteps(solutionSteps(line, { punished: which !== "line" && !(which === "yours" && result.your_move.best) }));
  $("board").scrollIntoView({ block: "nearest" });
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
  const parts = extra.missed ? [`<p class="pz-scan-reveal">${escapeHtml(result.headline)}</p>`] : [];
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
      `<button type="button" class="pz-ghost" data-scan-play="line">Play line</button>`);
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
  renderRest(parts);
}

function finishScan(result, extra = {}) {
  scanPhase = "done";
  pzStatus("");
  const tactic = result.expected === "tactic";
  const kind = result.ok ? "ok" : extra.found ? "part" : "bad";
  const failure = result.outcome === "hit" ? extra.tried : tactic ? "You chose No tactic" : "You chose Tactic";
  puzzleData._scanResult = result;
  puzzleData._outcome = OUTCOMES[kind];
  puzzleData._yourMove = null;
  showOutcome(kind, { ok: firstTry(result.day), part: "after a miss", bad: failure }[kind]);
  $("pz-repeat").textContent = result.repeat ?? "";
  tellAnswer(!tactic ? "No tactic" : result.motif ? "Tactic · " + result.motif : "Tactic", result.show?.story);
  renderScanResult(result, { ...extra, missed: kind === "part" });
  $("pz-replay").hidden = !puzzleData.game_id;
  $("pz-explain").hidden = !(puzzleConfigCache && puzzleConfigCache.has_llm && tactic);
  settleDay(result.day);
  presentResult();
  loadPuzzleStatCard();
  const which = result.line ? "line" : result.your_move ? "yours" : result.best ? "best" : "0";
  playAnswer(result.show ?? scanLine(result, which), { punished: !tactic });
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
      `${escapeHtml(kind === "drill" ? title + " stats" : title)}</button>` +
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
  if (!stormShown && (puzzleData?.source === "your_games" || ["endgame", "books"].includes(puzzleSource))) return true;
  return isQuizSource() || (!stormShown && puzzleSource === "your_games");
}

function answerShapes(marks) {
  const shapes = [];
  if (marks.move) shapes.push(arrowShape(marks.move, "blue"));
  if (marks.threat) shapes.push(arrowShape(marks.threat, "red"));
  for (const square of marks.squares) shapes.push({ orig: square, brush: "red" });
  if (marks.pick) shapes.push({ orig: marks.pick, brush: marks.pick_ok ? "green" : "yellow" });
  return shapes;
}

function askSafety() {
  answerPhase = "ask";
  $("pz-safety").hidden = false;
  setQuizPrompt(puzzleData.question, `Is ${puzzleData.move_san} safe?`);
  renderPositionInfo(puzzleData);
  pzStatus("");
}

function applySafety(p) {
  askSafety();
  setGhosts("call");
  renderQuizDay(p.day);
}

function safetyUnsafe() {
  if (!isSafety() || answerPhase !== "ask" || puzzleBusy || puzzleDone) return;
  answerPhase = "pick";
  $("pz-safety").hidden = true;
  setQuizPrompt("What do you lose? Tap that piece, or your king if it's mate.");
  renderPositionInfo(puzzleData);
  pzStatus("");
}

function setLineOrigin(square) {
  puzzleData._from = square;
  puzzleShapes = square ? [{ orig: square, brush: "blue" }] : [];
  drawArrows();
  setQuizPrompt(puzzleData.question);
  if (square) $("pz-prompt-sub").textContent = `From ${square}. Tap ${square} again to clear.`;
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
  if (isCoarsePointer()) {
    const squares = call === "reply" ? [puzzleData._from, square] : [square];
    if (!await waitForConfirm(call === "safe" ? { button: $("pz-safety-safe") } : { squares }) || myGen !== puzzleGen) return;
  }
  puzzleBusy = true;
  let res;
  try {
    res = await sendMove("/api/puzzle/answer",
      call === "reply" ? { id: puzzleData.id, call, uci: puzzleData._from + square } : { id: puzzleData.id, call, square });
    if (myGen !== puzzleGen) return;
    if (res?.phase === "prove" && isSafety() && !res.error) {
      if (!res.prompt || !Array.isArray(res.legal_moves) || !res.legal_moves.length) throw new Error("Incomplete reply position");
      chess.load(res.fen);
    } else if (!res?.error && res?.phase !== "done") {
      throw new Error("Missing answer");
    } else if (isLines() && !res.error) {
      if (res.line?.base !== puzzleData.fen || !res.line.ucis?.length || !res.marks) throw new Error();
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
      $("pz-retry").onclick = () => loadNextPuzzle();
      $("pz-retry").hidden = false;
    }
    pzStatus(res.error);
    return;
  }
  pzStatus("");
  if (isSafety() && res.phase === "prove") {
    $("pz-safety").hidden = true;
    $("pz-prev").hidden = true;
    setQuizPrompt(res.prompt);
    puzzleLastMove = [puzzleData.move.slice(0, 2), puzzleData.move.slice(2, 4)];
    askForReply(res, puzzleData.move_san);
    return;
  }
  answerPhase = res.phase;
  renderPositionInfo(puzzleData);
  finishAnswer(res);
}

function askForReply(res, san) {
  answerPhase = "prove";
  puzzleData._legalReplies = res.legal_moves;
  puzzleShapes = [];
  setGhosts("prove");
  if (san) renderLastMove(san);
  renderPuzzleBoard(true);
}

function renderAnswerResult(result, missed) {
  const parts = missed ? [`<p class="pz-scan-reveal">${escapeHtml(result.headline)}</p>`] : [];
  if (isLines()) parts.push(wordsList(puzzleData.words));
  if (result.title) {
    parts.push(`<p class="pz-scan-reveal">${escapeHtml(result.title)}</p>`);
    if (result.show?.story?.length) parts.push(`<p>${escapeHtml(result.explain)}</p>`);
    if (result.steps.length) parts.push(`<div class="pz-scan-h">${escapeHtml(result.steps_lead)}</div>` + wordsList(result.steps));
    if (result.why.length) {
      parts.push(`<button type="button" class="pz-statcard-toggle" data-answer-why aria-expanded="false">` +
        `Explain why</button><div hidden>${wordsList(result.why)}</div>`);
    }
  }
  parts.push(...lineParts(result.line.sans));
  if (result.note) parts.push(`<p class="pz-scan-time">${escapeHtml(result.note)}</p>`);
  if (result.times && result.times.text) parts.push(`<p class="pz-scan-time">${escapeHtml(result.times.text)}</p>`);
  renderRest(parts);
}

function chosenAnswer(result) {
  if (!isLines()) {
    return { missed: "You chose Safe", wrong_piece: "You tapped " + result.answer }[result.outcome] ?? "You chose Unsafe";
  }
  const board = new Chess(puzzleData.fen);
  for (const uci of result.line.ucis.slice(0, puzzleData.words.length)) board.move(uciMove(uci));
  const move = board.moves({ verbose: true }).find(({ lan }) => lan.startsWith(result.answer));
  return move ? "You played " + move.san : `You chose ${result.answer.slice(0, 2)} → ${result.answer.slice(2, 4)}`;
}

function finishAnswer(result, tried) {
  answerPhase = "done";
  const kind = result.found ? "part" : result.ok ? "ok" : "bad";
  puzzleData._answerResult = result;
  puzzleData._outcome = OUTCOMES[kind];
  puzzleData._yourMove = null;
  showOutcome(kind, kind === "ok" ? firstTry(result.day) : kind === "part" ? "after a miss" : tried ?? chosenAnswer(result));
  const story = result.show?.story?.length || isLines() ? result.show?.story : [result.explain];
  tellAnswer(isLines() ? "Best move: " + result.line.sans[puzzleData.words.length]
    : `${result.expected === "safe" ? "Safe" : "Unsafe"}: ${puzzleData.move_san}`, story);
  $("pz-theme").innerHTML = result.tags?.length ? `<b>${escapeHtml(result.tags.join(" · "))}</b>` : "";
  renderAnswerResult(result, kind === "part");
  $("pz-replay").hidden = !puzzleData.game_id;
  settleDay(result.day);
  presentResult();
  loadPuzzleStatCard();
  playAnswer(result.show ?? result.line, isLines()
    ? { rest: puzzleData.words.length + 1 }
    : { start: answerShapes(result.marks), punished: result.expected !== "safe" });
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

function finishEndgame({ result, can_retry, opponent_reply_uci }, before) {
  const { ok, goal, outcome, slip, moves, line, counted = true } = result;
  const known = puzzleData._slip?.before === before;
  const held = ["win", goal].includes(outcome);
  const kept = !held ? "No mistake" : goal === "win" ? "Kept the win" : "Held the draw";
  if (ok) {
    showOutcome(counted ? "ok" : "part", counted ? firstTry(result.day) : "after a miss");
    tellAnswer(counted ? `${kept} ${held ? "for" : "in"} ${moves.length} ${moves.length === 1 ? "move" : "moves"}.` : `${kept} this time.`, [
      ...(held ? [] : [`The engine now sees a ${outcome === "draw" ? "draw" : "lost position"} here, but none of your moves gave the ${goal} away.`]),
      ...(counted ? [] : ["Your first try still counts as a miss."]),
    ]);
    renderEndgameDetails(result);
    renderPuzzleBoard(false);
  } else {
    const lost = { base: before, ucis: [moves.at(-1).uci, ...(opponent_reply_uci ? [opponent_reply_uci] : line.ucis)] };
    puzzleData._slip = { result, before, lost };
    showOutcome("bad", counted ? `Move ${moves.length} of ${puzzleData.move_limit}` : "Unscored");
    tellAnswer(`Move ${slip.move_number}: ${slip.san} lost the ${goal}.`, result.show?.story);
    $("pz-endgame-retry").hidden = !can_retry;
    $("pz-endgame-show").hidden = false;
    if (line.ucis.length > 1) renderRest(lineParts([slip.san, ...line.sans]));
    playAnswer(result.show ?? lost, { punished: true });
    if (known) showBetterMove();
  }
  $("pz-replay").hidden = !puzzleData.game_id;
  settleDay(result.day);
  presentResult();
  loadPuzzleStatCard();
}

function renderEndgameDetails({ slip, line, moves, median_secs, game_slip }) {
  const parts = line?.ucis.length > 1 ? lineParts([slip.san, ...line.sans]) : [];
  if (game_slip) {
    const move = `${game_slip.move_number}${puzzleSolveColor === "white" ? "." : "..."} ${game_slip.san}`;
    parts.push(`<p>At the start of this card, your game went ${escapeHtml(move)}.</p>`);
  }
  const times = moves.map((move) => move.secs + "s").join(" · ");
  renderRest([...parts, `<p>Your moves: ${escapeHtml(times)} (median ${escapeHtml(String(median_secs))}s)</p>`]);
}

function showBetterMove() {
  const { result } = puzzleData._slip;
  const { better_san, better_uci } = result.slip;
  const holds = result.goal === "win" ? "This keeps the win." : "This holds the draw.";
  ++solutionGen;
  tellAnswer($("pz-answer").textContent, [`Better was ${better_san}. ${holds}`, ...(result.show?.story ?? [])]);
  $("pz-endgame-show").hidden = true;
  renderEndgameDetails(result);
  solutionPlay = Object.assign(puzzleData._play, { rest: 0 });
  solutionPlay.arrows[0] = [arrowShape(better_uci, "green")];
  solutionGotoStep(0);
}

async function endgameMoveResult(res, before, myGen) {
  if (res.is_complete) {
    if (res.result?.moves?.length !== puzzleData.move_index) throw new Error();
  } else if (!res.opponent_reply_uci || res.move_index !== puzzleData.move_index + 1) {
    throw new Error();
  }
  if (res.opponent_reply_uci) {
    await pauseBeforeReply();
    if (myGen !== puzzleGen) return;
    if (!playReply(res.opponent_reply_uci)) throw new Error();
    if (res.is_complete) {
      renderPuzzleBoard(false);
      await pauseBeforeReply();
      if (myGen !== puzzleGen) return;
    }
  }
  pzStatus("");
  puzzleBusy = false;
  if (res.is_complete) return finishEndgame(res, before);
  puzzleData.move_index = res.move_index;
  renderEndgameMove(puzzleData);
  renderPuzzleBoard(true);
}

function fetchRefutation(uci) {
  const query = new URLSearchParams({ id: puzzleData.id, uci });
  return fetch("/api/puzzle/refutation?" + query).then((r) => r.json()).catch(() => null);
}

function nextTap() {
  return new Promise((resolve) => {
    document.addEventListener("pointerdown", () => document.addEventListener("pointerup", () => resolve(), { once: true }), { once: true });
  });
}

async function showRefutation({ uci, text }, tapped, myGen) {
  const shapes = puzzleShapes;
  if (uci) {
    playReply(uci);
    puzzleShapes = refutationShapes([uci]);
    renderPuzzleBoard(false);
  }
  const sentence = "Not quite. " + text;
  pzStatus(sentence);
  const { offsetHeight } = $("pz-ask");
  pzStatus(sentence + " Tap to go on.");
  if ($("pz-ask").offsetHeight > offsetHeight) pzStatus(sentence);
  await Promise.race([tapped, sleep(1500 + 50 * text.length)]);
  if (!uci || myGen !== puzzleGen) return;
  chess.undo();
  puzzleShapes = shapes;
}

function missText(res, lead = res.repeat) {
  return lead
    ? `${lead} Try another move.`
    : res.source === "your_games"
    ? "Still drops too much — try another move."
    : res.clue
    ? `Not quite. Clue: ${res.clue}.`
    : "Not quite — try again.";
}

function takeBackTry(res, lead) {
  if (answerPhase === "prove") {
    answerPhase = null;
    askForMove(puzzleData);
    setGhosts(null);
    renderPositionInfo(puzzleData);
  }
  showTry((puzzleData._try ?? 1) + 1);
  chess.undo();
  puzzleLastMove = null;
  // Mistake puzzles: show the engine's refutation of the move they tried, as red arrows.
  if (res.source === "your_games" && (res.refutation_uci || []).length) {
    puzzleShapes = refutationShapes(res.refutation_uci);
  }
  renderPuzzleBoard(true);
  pzStatus(missText(res, lead));
  puzzleBusy = false;
}

function solvedKind() {
  return puzzleFailed || puzzleHinted || puzzleData._spoiled ? "part" : "ok";
}

function boardPlace() {
  return {
    fen: chess.fen(), last: chess.history().at(-1) ?? puzzleData.setup_san, lastMove: puzzleLastMove, shapes: puzzleShapes,
    ahead: puzzleData.ahead, tries: puzzleData._try ?? 1,
  };
}

function returnTo({ fen, last, lastMove, shapes, ahead, tries }) {
  while (chess.fen() !== fen && chess.undo());
  renderLastMove(last);
  puzzleLastMove = lastMove;
  puzzleShapes = shapes;
  puzzleData.ahead = ahead;
  showTry(tries);
  puzzleBusy = false;
  renderPuzzleBoard(true);
}

function knownAnswer(uci, place, judge) {
  const step = answerPhase !== "prove" && puzzleData.ahead?.[0];
  const answer = step && (step.moves[uci] ?? step.others);
  return answer && { ...answer, recorded: recordMove(uci, answer, place, judge) };
}

function tellDropped(uci) {
  if (!["your_games", "scan", "safety", "endgame"].includes(puzzleData.source)) return;
  fetch("/api/puzzle/dropped", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id: puzzleData.id, uci }),
  }).catch(() => {});
}

function goOnElsewhere(message) {
  cardMessage = message;
  loadNextPuzzle(puzzleData.id);
}

function recordMove(uci, shown, place, judge) {
  const gen = puzzleGen;
  const fresh = () => gen !== droppedGen;
  const send = sending("/api/puzzle/move", { id: puzzleData.id, uci, fen: place.fen }, fresh, shown);
  return queueCard(async () => {
    const res = await send().catch(() => ({}));
    const left = gen !== puzzleGen;
    const same = ["correct", "is_complete", "opponent_reply_uci", "still_wins"].every((key) => res[key] == shown[key]);
    if (same) return left ? null : res;
    const missing = (shown.correct && !res.correct) || unrecorded.some(({ right }) => right);
    droppedGen = gen;
    setUnrecorded([]);
    if (left) {
      if (missing) {
        tellNextCard(typeof res.correct === "boolean" ? "Your last move was not recorded as right." :
          "Your last move may not be on record.");
      }
      return null;
    }
    if (res.elsewhere) {
      goOnElsewhere(res.error);
      return null;
    }
    finishConfirmation();
    puzzleGen++;
    returnTo(place);
    if (typeof res.correct === "boolean") {
      delete puzzleData.ahead;
      judge(res);
    } else pzStatus(res.error || "Move check failed — try again.");
    return null;
  }, fresh);
}

export async function onPuzzleMove(orig, dest, judged) {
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
  const place = boardPlace();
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
  if (!judged && isCoarsePointer()) {
    const movableAt = puzzleData.movableAt;
    const status = endgame && $("pz-status").textContent;
    if (endgame) pzStatus("");
    ground.set({ check: false });
    tellDropped(uci);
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
  let res = judged || knownAnswer(uci, place, (answer) => onPuzzleMove(orig, dest, answer));
  if (endgame) pzStatus("Thinking…");
  else if (proving || (isScan() && !res)) pzStatus("Checking…");
  try {
    res ||= await sendMove("/api/puzzle/move",
      { id: puzzleData.id, uci, fen: place.fen, ...(proving && !isQuizSource() ? { reply: true } : { secs }) });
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

  if (res.elsewhere) return goOnElsewhere(res.error);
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
      renderLastMove(mv.san);
    } else {
      chess.undo();
      puzzleLastMove = previousMove;
    }
    pzStatus("");
    puzzleBusy = false;
    finishAnswer(res, res.found === false ? "You played " + mv.san : undefined);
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

  if (res.correct && !res.is_complete) puzzleData.ahead = res.recorded ? puzzleData.ahead.slice(1) : res.ahead;
  if (isScan()) return scanMoveResult(res, dest, myGen);

  if (res.still_wins) {
    pzStatus(res.still_wins);
    blinkSquare(dest, "part");
    await sleep(440);
    if (myGen !== puzzleGen) return;
    chess.undo();
    puzzleLastMove = previousMove;
    renderPuzzleBoard(true);
    puzzleBusy = false;
    return;
  }

  if (!res.correct) {
    // Wrong move: flash red and take it back, but DON'T reveal the solution — let them try again.
    // The first miss already cost the rating server-side; reflect that, but keep the board live.
    const curated = puzzleData.source !== "your_games";
    const tapped = nextTap();
    if (curated) pzStatus("Not quite.");
    else pzStatus(res.phase === "prove" ? res.repeat || "Still drops too much." : missText(res));
    blinkSquare(dest, "bad");
    shakeBoard();
    const marked = sleep(440);
    if (res.recorded) res = await res.recorded;
    if (!res) return;
    const refutation = curated && Promise.race([fetchRefutation(uci), sleep(1000)]);
    await marked;
    if (myGen !== puzzleGen) return;
    puzzleFailed = true;
    if (res.rating && !isUnratedSource()) {
      puzzleMissRating = res.rating; // remember the applied loss for the final card
      updatePuzzleStats(res.rating.rating_after, res.rating.streak);
    }
    const theirs = await Promise.race([tapped, refutation]);
    if (myGen === puzzleGen && theirs?.text) await showRefutation(theirs, tapped, myGen);
    if (myGen !== puzzleGen) return;
    if (res.phase !== "prove") return takeBackTry(res);
    puzzleData._wrongTry = res;
    setQuizPrompt(res.prompt);
    askForReply(res, mv.san);
    puzzleBusy = false;
    return;
  }

  if (res.is_complete) {
    pzStatus("");
    blinkSquare(dest, solvedKind());
    if (res.recorded) pzStatus("Right");
    if (res.opponent_reply_uci) {
      await pauseBeforeReply();
      if (myGen !== puzzleGen) return;
      playReply(res.opponent_reply_uci);
    }
    if (res.recorded) {
      renderPuzzleBoard(false);
      res = await res.recorded;
      if (!res) return;
    }
    settleChapter(res);
    puzzleDone = true;
    renderPuzzleBoard(false);
    const revealedLine = puzzleData.source === "your_games" ? {
      base: puzzleData.solve_fen,
      ucis: [uci],
      sans: [mv.san],
      turned: res.turned,
      story: res.story,
    } : null;
    finishPuzzle(solvedKind(), res.rating, null, revealedLine, res.repeat);
    offerLesson(res.lesson);
    puzzleBusy = false;
    return;
  }

  // Correct, more to come: play the forced reply, then hand the move back.
  await pauseBeforeReply();
  if (myGen !== puzzleGen) return;
  const reply = res.opponent_reply_uci;
  if (reply) {
    const move = playReply(reply);
    renderLastMove(move?.san);
  }
  showTry(1);
  pzStatus("");
  renderPuzzleBoard(true);
  puzzleBusy = false;
}

// --- puzzle storm (timed rush) -----------------------------------------------------------------

function setStormMode(on) {
  if (on === stormShown) return;
  cancelAutoAdvance();
  clearStormReview();
  stormShown = on;
  $("pz-solve").hidden = on;
  $("pz-storm").hidden = !on;
  if (on) $("pz-solve").before($("pz-message"));
  else document.querySelector(".question").append($("pz-message"));
  document.body.classList.toggle("puzzle-unrated", isUnratedSource());
  if (on) stormShowStart();
  else endStormRun();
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

function showStorm(part) {
  for (const name of ["intro", "run", "result"]) $("pz-storm-" + name).hidden = name !== part;
  $("pz-storm-info").hidden = $("pz-storm-hint").hidden = part !== "run";
  $("pz-storm-bonus").replaceChildren();
  renderStormStart();
}

function renderStormStart() {
  for (const [id, label] of [["pz-storm-start", "Start"], ["pz-storm-again", "Play again"]]) {
    $(id).disabled = stormStarting;
    $(id).querySelector("span").textContent = stormStarting ? "Starting…" : label;
  }
}

function setStormRunning(on) {
  stormRunning = on;
  labelBack();
}

function stormShowStart() {
  const { storm_duration } = puzzleConfigCache;
  const minutes = storm_duration / 60;
  const time = storm_duration % 60 ? fmtClock(storm_duration) : `${minutes} ${minutes === 1 ? "minute" : "minutes"}`;
  $("pz-storm-goal").innerHTML = "Solve as many as you can" + (storm_duration ? ` <span>in ${time}.</span>` : ".");
  showStorm("intro");
  renderStormBests();
  stormResetBoard();
}

function renderStormBests() {
  const { storm_high, storm_best_combo } = puzzleConfigCache;
  const bests = [["Personal best", storm_high, " solved"], ["Best combo", storm_best_combo, ""]].filter(([, best]) => best);
  $("pz-storm-bests").innerHTML = bests.map(([label, best, unit]) => `<div><dt>${label}</dt><dd>${best}${unit}</dd></div>`).join("");
  $("pz-storm-bests").hidden = !bests.length;
}

function showStormResult({ score, misses, best_combo, new_high, previous_high }) {
  const best = puzzleConfigCache.storm_high;
  $("pz-storm-outcome").classList.toggle("best", new_high);
  $("pz-storm-outcome").querySelector("span").textContent = new_high ? "New best" : "Run complete";
  const before = new_high ? previous_high && `Previous best ${previous_high}` : best && `Best ${best}`;
  $("pz-storm-record").textContent = before || "";
  $("pz-storm-solved").textContent = score;
  $("pz-storm-best-combo").textContent = best_combo;
  $("pz-storm-misses").textContent = misses;
  showStorm("result");
}

async function startStorm() {
  if (stormStarting || stormRunning || !stormShown) return;
  stormStarting = true;
  const gen = ++stormGen;
  renderStormStart();
  clearStormReview();
  populateStormReview([]);
  $("pz-retry").hidden = true;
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
    $("pz-storm-start").focus({ preventScroll: true });
    return;
  }
  setStormRunning(true);
  showStorm("run");
  applyStormState(view);
  applyStormPuzzle(view.puzzle);
  startStormClock();
  window.scrollTo(0, 0);
  $("task-title").focus({ preventScroll: true });
  loadPuzzleStatCard();
}

function startStormClock() {
  stopStormClock();
  stormTimerId = setInterval(() => {
    if (updateStormClock() > 0) return;
    closeModal();
    if (!stormBusy) stormServeNext();
  }, 250);
}

function updateStormClock() {
  const remaining = (stormDeadline - Date.now()) / 1000;
  const el = $("pz-storm-clock");
  const time = fmtClock(remaining);
  if (el.textContent !== time) el.textContent = time;
  el.classList.toggle("low", remaining <= 10);
  $("pz-storm-bar").style.width = Math.max(0, Math.min(1, remaining / puzzleConfigCache.storm_duration)) * 100 + "%";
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
    const marks = view.results.slice(-6).map((solved) => `<li>${stormMark(solved)}</li>`).join("");
    for (const list of document.querySelectorAll(".pz-storm-marks")) list.innerHTML = marks;
  }
  updateStormClock();
}

function stormMark(solved) {
  const [name, cross] = solved ? ["Solved", "M12 22l7 7 13-14"] : ["Missed", "M15 15l14 14M29 15L15 29"];
  return `<svg class="icon pz-storm-mark ${solved ? "ok" : "bad"}" viewBox="0 0 44 44" role="img" aria-label="${name}">` +
    `<circle cx="22" cy="22" r="22"/><path d="${cross}"/></svg>`;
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

async function goOnStorm(request, trouble, retry, waiting) {
  if (!stormRunning) return;
  const gen = stormGen;
  stormBusy = true;
  ground.cancelMove();
  ground.stop();
  $("pz-retry").hidden = true;
  pzStatus(waiting);
  const view = await stormRequest(() => request().then((r) => r.json())).catch(() => null);
  if (gen !== stormGen || !stormRunning) return;
  pzStatus("");
  if (view?.ended) return finishStorm(view);
  if (!view?.puzzle?.fen || view.error || !Number.isFinite(view.remaining)) {
    pzStatus(view?.error || trouble);
    $("pz-retry").onclick = retry;
    $("pz-retry").hidden = false;
    return;
  }
  applyStormState(view);
  applyStormPuzzle(view.puzzle);
}

function stormServeNext() {
  return goOnStorm(() => fetch("/api/puzzle/storm/next"), "Couldn't load Storm. Retry to continue.", stormServeNext);
}

function endStorm() {
  closeModal();
  stormGen++;
  return goOnStorm(
    () => fetch("/api/puzzle/storm/end", { method: "POST" }), "Couldn't end the run. Retry to see the result.", endStorm, "Ending the run…",
  );
}

export function leaveStorm() {
  if (updateStormClock() > 0) showModal($("storm-exit"));
  else endStorm();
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

  if (Number.isFinite(res?.score) && res.ended) return finishStorm(res);
  if (!res || res.error || res.ended) return endStorm();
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
    // bonus still floats beside the clock, which is off-board and doesn't delay anything.
    if (res.time_bonus) floatBonus("+" + Math.round(res.time_bonus) + " s");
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

function floatBonus(text) {
  const b = document.createElement("span");
  b.className = "pz-storm-bonus";
  b.textContent = text;
  $("pz-storm-bonus").replaceChildren(b);
  setTimeout(() => b.remove(), 900);
}

function finishStorm(view) {
  const gen = ++stormGen;
  stormBusy = false;
  stopStormClock();
  closeModal();
  setStormRunning(false);
  window.scrollTo(0, 0);
  if (!Number.isFinite(view.score)) {
    stormShowStart();
    pzStatus("This run is no longer active. Start again.");
    return;
  }
  stormResetBoard();
  updateStormBests(view.high ?? view.score, view.best_combo);
  showStormResult(view);
  if (Array.isArray(view.log)) populateStormReview(view.log);
  else fetchStormReview(gen);
  $("pz-storm-outcome").focus({ preventScroll: true });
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

function populateStormReview(log) {
  stormReviews = [...log].sort((a, b) => a.solved - b.solved).map((entry, at) => ({ entry, row: stormReviewRow(entry, at) }));
  $("pz-storm-review-list").replaceChildren(...stormReviews.map(({ row }) => row));
  $("pz-storm-order").hidden = new Set(log.map(({ solved }) => solved)).size < 2;
  $("pz-storm-summary-btn").hidden = !puzzleConfigCache?.has_llm;
  $("pz-storm-summary-btn").disabled = false;
  $("pz-storm-summary-out").hidden = true;
  $("pz-storm-summary-out").innerHTML = "";
  $("pz-storm-review").hidden = $("pz-storm-summary").hidden = !log.length;
  if (log.length && !isPhone()) openStormReview(0);
}

function stormReviewRow({ solved, themes, rating }, at) {
  const row = document.createElement("button");
  row.type = "button";
  row.className = "pz-storm-review-row";
  row.innerHTML = stormMark(solved) +
    `<span class="pz-rr-theme">${escapeHtml(motifThemes(themes).slice(0, 2).map(themeName).join(", ") || "tactic")}</span>` +
    `<span class="pz-rr-rating">${Number.isFinite(rating) ? rating : ""}</span>` +
    '<svg class="icon ahead" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 5l7 7-7 7"/></svg>';
  row.addEventListener("click", () => openStormReview(at));
  return row;
}

function openStormReview(at) {
  const scroll = stormReviewReturn?.scroll ?? window.scrollY;
  const { id, fen, last_move, side_to_move, themes, solved, your_move, ply_index } = stormReviews[at].entry;
  const missed = !solved && your_move ? { step: ply_index - 1, shape: arrowShape(your_move, "played") } : null;
  clearStormReview();
  stormReviewReturn = { at, scroll };
  puzzleBusy = false;
  puzzleData = {
    id,
    fen,
    solve_fen: fen,
    setup_move: last_move,
    themes: themes || [],
    source: "lichess",
    side_to_move: side_to_move || "white",
    _outcome: solved ? "solved_first_try" : "failed",
    _yourMove: solved ? null : your_move || null,
    _plyIndex: ply_index,
  };
  puzzleFailed = !solved;
  puzzleHinted = false;
  puzzleMissRating = null;
  puzzleSolveColor = side_to_move || "white";
  setOrient(puzzleSolveColor);
  puzzleLastMove = last_move && [last_move.slice(0, 2), last_move.slice(2, 4)];
  puzzleShapes = missed?.step === 0 ? [missed.shape] : [];

  $("pz-solve").hidden = $("pz-storm-browse").hidden = false;
  renderPositionInfo(puzzleData);
  showOutcome(solved ? "ok" : "bad", puzzleSolveColor === "white" ? "You played White" : "You played Black", solved ? "Solved" : "Missed");
  tellAnswer("");
  const names = motifThemes(themes);
  $("pz-theme").innerHTML = names.length ? "Theme: <b>" + escapeHtml(names.slice(0, 3).map(themeName).join(", ")) + "</b>" : "";
  $("pz-explain").hidden = !puzzleConfigCache?.has_llm;
  $("pz-explain").disabled = false;
  layStormReview();
  if (isPhone()) window.scrollTo(0, 0);
  focusStormReview();

  chess.load(fen);
  ground.state.dom.bounds.clear();
  renderPuzzleBoard(false);
  const gen = puzzleGen;
  fetchSolution(id).then((solution) => {
    if (gen !== puzzleGen) return;
    if (!solution) return pzStatus("Solution unavailable. Reopen this puzzle to try again.");
    renderRest(lineParts(solution.sans));
    playAnswer(solution, { missed });
  });
}

function stormGroup() {
  return stormReviewReturn.at - stormReviewReturn.at % 6;
}

function layStormReview() {
  const alone = isPhone();
  const first = stormGroup();
  const last = stormReviews.length - 1;
  $("pz-storm").hidden = $("pz-storm-review").hidden = $("pz-storm-summary").hidden = alone;
  if (alone) labelBack(false);
  else labelBack();
  stormReviews.forEach(({ row }, at) => {
    row.hidden = !alone && (at < first || at >= first + 6);
    row.setAttribute("aria-pressed", String(at === stormReviewReturn.at));
    if (alone) row.removeAttribute("aria-pressed");
  });
  $("pz-storm-prev").disabled = stormReviewReturn.at === 0;
  $("pz-storm-next").disabled = stormReviewReturn.at === last;
  $("pz-storm-earlier").hidden = $("pz-storm-later").hidden = alone || last < 6;
  $("pz-storm-earlier").disabled = first === 0;
  $("pz-storm-later").disabled = first + 6 > last;
}

function focusStormReview() {
  const { activeElement } = document;
  if (isPhone()) {
    if ($("pz-storm-browse").contains(activeElement) && !activeElement.disabled) return;
    [$("pz-storm-next"), $("pz-storm-prev"), $("task-title")].find((el) => !el.disabled).focus({ preventScroll: true });
  } else if (activeElement.disabled) {
    stormReviews[stormReviewReturn.at].row.focus({ preventScroll: true });
  }
}

export function fitStormReview() {
  if (stormReviewReturn) layStormReview();
  else if (stormReviews.length) openStormReview(0);
}

async function fetchSolution(id) {
  const solution = await fetch("/api/puzzle/solution?id=" + encodeURIComponent(id)).then((r) => r.json()).catch(() => null);
  const { solve_fen, solution_uci, solution_san, show } = solution ?? {};
  return solve_fen && solution_uci?.length ? { base: solve_fen, ucis: solution_uci, sans: solution_san, show } : null;
}

function uciMove(uci) {
  return { from: uci.slice(0, 2), to: uci.slice(2, 4), promotion: uci.slice(4) || undefined };
}

function solutionSteps({ base, ucis, scenes, apart, played }, { start = [], missed, punished = false, rest } = {}) {
  const setup = base === puzzleData.solve_fen && puzzleData.setup_move;
  const steps = { fens: [base], lastMoves: [setup ? [setup.slice(0, 2), setup.slice(2, 4)] : null], arrows: [start], idx: 0, apart };
  const board = new Chess(base);
  for (const uci of ucis) {
    if (apart) board.load(base);
    const theirs = board.turn() !== puzzleSolveColor[0];
    try {
      board.move(uciMove(uci));
    } catch (_) {
      break;
    }
    steps.fens.push(board.fen());
    steps.lastMoves.push([uci.slice(0, 2), uci.slice(2, 4)]);
    steps.arrows.push([arrowShape(uci, uci === played ? "played" : punished && theirs ? "red" : "green")]);
  }
  if (missed) steps.arrows[missed.step]?.push(missed.shape);
  steps.rest = Math.min(scenes?.at(-1).plies ?? rest ?? ucis.length, steps.fens.length - 1);
  steps.scenes = scenes?.length > 1 ? [{ label: "Before", plies: 0 }, ...scenes] : null;
  return steps;
}

function playAnswer(line, look) {
  if (!line?.ucis?.length) {
    renderPuzzleBoard(false);
    return;
  }
  const play = solutionSteps(line, look);
  puzzleData._play = play;
  renderScenes();
  const here = chess.fen().split(" ")[0];
  playSteps(play, Math.min(play.rest, Math.max(0, play.fens.findIndex((fen) => fen.split(" ")[0] === here))), play.rest);
}

function playAgain() {
  playSteps(puzzleData._slip ? solutionSteps(puzzleData._slip.lost, { punished: true }) : puzzleData._play);
  $("board").scrollIntoView({ block: "nearest" });
}

async function playSteps(steps, from = 0, to = steps.fens.length - 1) {
  const myGen = ++solutionGen;
  solutionPlay = steps;
  solutionGotoStep(reducedMotion.matches ? to : from);
  if (steps.idx === to) return;
  await sleep(650);
  if (myGen === solutionGen) playSolution(to);
}

async function playSolution(to, target) {
  const myGen = ++solutionGen;
  if (to <= solutionPlay.idx || solutionPlay.apart || reducedMotion.matches) return solutionGotoStep(to);
  while (myGen === solutionGen && solutionPlay.idx < to) {
    solutionGotoStep(solutionPlay.idx + 1, target);
    await sleep(650);
  }
}

function solutionGotoStep(i, target = i) {
  const p = solutionPlay;
  p.idx = Math.max(0, Math.min(p.fens.length - 1, i));
  chess.load(p.fens[p.idx]);
  puzzleLastMove = p.lastMoves[p.idx];
  puzzleShapes = p.arrows[p.idx];
  renderPuzzleBoard(false);
  updateSolutionNav(target);
}

export function solutionStep(delta) {
  if (!solutionPlay) return;
  cancelAutoAdvance();
  ++solutionGen;
  solutionGotoStep(solutionPlay.idx + delta);
}

function showAnswerLine() {
  ++solutionGen;
  solutionPlay = puzzleData._play;
  solutionGotoStep(solutionPlay.rest);
}

function renderScenes() {
  $("pz-scenes").innerHTML = (puzzleData?._play?.scenes ?? []).map(({ label, plies }) =>
    `<button type="button" data-plies="${plies}" aria-pressed="false">${escapeHtml(label)}</button>`).join("");
}

function updateSolutionNav(target) {
  const p = solutionPlay;
  const scenes = p && puzzleData._play?.scenes;
  const aside = !!scenes && p !== puzzleData._play;
  $("pz-scenes").hidden = !scenes || aside;
  $("pz-review-nav").hidden = !p || !$("pz-scenes").hidden;
  $("pz-review-close").hidden = !aside;
  if (!p) return;
  const open = scenes?.findLast(({ plies }) => plies <= target);
  for (const tab of $("pz-scenes").children) {
    tab.setAttribute("aria-pressed", String(Number(tab.dataset.plies) === open?.plies));
  }
  $("pz-review-prev").disabled = p.idx <= 0;
  $("pz-review-next").disabled = p.idx >= p.fens.length - 1;
  $("pz-review-label").textContent = p.idx ? `Move ${p.idx} of ${p.fens.length - 1}` : "Before";
}

// Tear down any active solution playback (new puzzle, leaving, mode switch).
function clearSolutionPlayback() {
  ++solutionGen;
  solutionPlay = null;
  updateSolutionNav();
}

function clearStormReview() {
  ++puzzleGen;
  stormReviewReturn = null;
  puzzleData = null;
  puzzleDone = false;
  clearSolutionPlayback();
  puzzleChatReset();
  for (const id of ["pz-solve", "pz-result", "pz-explain-out", "pz-position", "pz-storm-browse"]) $(id).hidden = true;
  $("pz-explain-out").innerHTML = "";
  pzStatus("");
}

export function closeStormReview() {
  if (!stormReviewReturn || !isPhone()) return false;
  const { at, scroll } = stormReviewReturn;
  const { row } = stormReviews[at];
  clearStormReview();
  $("pz-storm").hidden = $("pz-storm-review").hidden = $("pz-storm-summary").hidden = false;
  labelBack();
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

function endStormRun() {
  stopStormClock();
  stormGen++;
  if (stormStarting || stormRunning) bankStormRun();
  stormStarting = stormBusy = false;
  setStormRunning(false);
  showStorm(null);
  populateStormReview([]);
}

function opponentOf({ reviewed_side, badge }) {
  return (reviewed_side === "white" ? badge?.black : reviewed_side === "black" ? badge?.white : "") || "";
}

export function refreshDrillSource() {
  const p = puzzleData;
  const own = !isQuizSource();
  if (!p || (own && !puzzleDone)) return;
  const el = $("pz-game-source");
  const badge = p.badge || {};
  const side = p.reviewed_side;
  const opponent = opponentOf(p);
  const speed = badge.speed && badge.speed !== "unknown" ? badge.speed : "";
  const time = p.game_id && side ? historyTimeControl(p.game_id, side) : "";
  const meta = [speed && speed[0].toUpperCase() + speed.slice(1), time,
    side === "white" ? "White" : side === "black" ? "Black" : "", own && badge.date, own && p.move_number && `move ${p.move_number}`,
    own && p.win_drop >= 1 && `cost −${Math.round(p.win_drop)}% win chance`,
    own && p.games >= 2 && `same mistake in ${p.games} games` + (p.dates?.length ? ": " + p.dates.join(", ") : "")].filter(Boolean);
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

function renderPuzzleBadge(p) {
  if (p && isQuizSource()) return refreshDrillSource();
  const mine = p?.source === "your_games";
  const opponent = mine && opponentOf(p);
  const el = $("pz-source-badge");
  el.textContent = branchRun ? branchRun.label
    : mine ? [opponent && "vs " + opponent, shortGameDate(p.badge?.date)].filter(Boolean).join(" · ") : "";
  el.hidden = !el.textContent;
  const repeats = $("pz-game-source");
  repeats.hidden = !(p?.games >= 2);
  repeats.textContent = repeats.hidden ? "" : `Same mistake in ${p.games} games` + (p.dates?.length ? ": " + p.dates.join(", ") : "");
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

function updatePrevPuzzleButton() {
  const btn = $("pz-prev");
  if (btn) btn.hidden = !prevPuzzleSnapshot || puzzleDone;
}

function clearPrevPuzzle() {
  prevPuzzleSnapshot = null;
  updatePrevPuzzleButton();
}

function capturePrevPuzzle() {
  if (!puzzleDone || !puzzleData) return;
  prevPuzzleSnapshot = {
    data: puzzleData,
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
    verdict: $("pz-verdict-word").textContent,
    verdictLine: $("pz-verdict-line").textContent,
    verdictClass: $("pz-verdict").className,
    answer: $("pz-answer").textContent,
    sentencesHTML: $("pz-sentences").innerHTML,
    betterHidden: $("pz-endgame-show").hidden,
    repeat: $("pz-repeat").textContent,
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
}

// Bring back the last finished puzzle in review mode: the board (locked) + its result card, so the
// player can still press Explain / ask a follow-up about a puzzle auto-advance already moved past.
function restorePrevPuzzle() {
  const s = prevPuzzleSnapshot;
  if (!s) return;
  finishConfirmation();
  cancelAutoAdvance();
  clearSolutionPlayback();
  ++puzzleGen; // become the current puzzle; supersede any in-flight handler
  prevPuzzleSnapshot = null; // single-level back; a later Next re-captures this one
  puzzleBusy = false;
  if (puzzleData) {
    s.data._open = puzzleData.id;
    if (puzzleSource === "books") s.data._onward = null;
  }
  puzzleDone = true;
  puzzleData = s.data;
  renderQuizDay(puzzleData._day);
  if (!puzzleData._day) refreshQuizDay();
  renderPositionInfo(puzzleData);
  if (!isQuizSource()) {
    renderSolveControls(puzzleData);
    renderDeckStatus(deckStatus);
    renderPuzzleBadge(puzzleData);
  }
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

  showOutcome("", s.verdictLine, s.verdict);
  $("pz-verdict").className = s.verdictClass;
  $("pz-answer").textContent = s.answer;
  $("pz-sentences").innerHTML = s.sentencesHTML;
  offerLesson(puzzleData._lesson);
  $("pz-endgame-show").hidden = s.betterHidden;
  $("pz-repeat").textContent = s.repeat;
  $("pz-rating-change").textContent = s.ratingChange;
  $("pz-theme").innerHTML = s.themeHTML;
  $("pz-replay").hidden = s.replayHidden;
  $("pz-explain").hidden = s.explainHidden;
  $("pz-explain").disabled = s.explainDisabled;
  $("pz-explain-out").hidden = s.explainOutHidden;
  $("pz-explain-out").innerHTML = s.explainOutHTML;
  $("pz-chat").hidden = s.chatHidden;
  $("pz-chat-messages").innerHTML = s.chatHTML;
  $("pz-quiz-result").innerHTML = s.quizResultHTML;
  $("pz-quiz-result").hidden = s.quizResultHidden;

  if (puzzleData._play) {
    renderScenes();
    showAnswerLine();
  } else renderPuzzleBoard(false);
  pzStatus(isQuizSource() ? "Reviewing your previous card." :
    "Reviewing your previous puzzle — press Explain or ask below, then Next to continue.");
  presentResult();
}

function saveResult() {
  const { result, previous } = trainingSnapshot();
  try {
    if (result) sessionStorage.setItem("pzResult", JSON.stringify({ source: puzzleSource, result, previous }));
    else sessionStorage.removeItem("pzResult");
  } catch (_) {}
}

function takeSavedResult(source) {
  try {
    const saved = JSON.parse(sessionStorage.getItem("pzResult"));
    sessionStorage.removeItem("pzResult");
    return saved?.source === source ? saved : undefined;
  } catch (_) {}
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
    if (!puzzleData._onward) loadNextPuzzle();
  }, delay);
}

function presentResult() {
  const gen = puzzleGen;
  requestAnimationFrame(() => {
    if (gen !== puzzleGen || !puzzleDone || document.querySelector('[role="dialog"]:not([hidden])')) return;
    if (puzzleAdvanceTimer === null) $("pz-next").focus({ preventScroll: true });
  });
}

function focusNextAfterPointer(event) {
  if (event.detail) $("pz-next").focus({ preventScroll: true });
}

function finishPuzzle(kind, ratingSummary, yourMove, revealedLine, repeat) {
  pzStatus("");
  $("solve-difficulty").open = false;
  $("book-chapters").open = false;
  if (branchRun) {
    branchRun = { ...branchRun, done: branchRun.done + 1 };
    setRoute({ branch: branchRun });
  }
  if (puzzleData.source === "your_games") refreshDeckStatus();

  const solved = kind !== "bad";
  const isMine = puzzleData.source === "your_games";
  const ratingChange = $("pz-rating-change");
  ratingChange.textContent = "";
  showOutcome(kind, { ok: firstTry(), part: puzzleFailed ? "after a miss" : "with a hint", bad: "Solution shown" }[kind]);
  refreshQuizDay();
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
      if (!repeat) ratingChange.textContent = "(unrated)";
      updatePuzzleStats(su.rating_after, su.streak);
    }
  }
  $("pz-repeat").textContent = repeat ?? "";

  // Session pips track curated-tactic outcomes only (mistake puzzles are unrated practice).
  if (!isUnratedSource()) recordPuzzleResult(solved && !puzzleFailed);

  if (isMine) {
    $("pz-theme").innerHTML = escapeHtml(revealedLine?.turned || "");
    $("pz-replay").hidden = !puzzleData.game_id;
    tellAnswer(revealedLine ? "Better move: " + revealedLine.sans[0] : "", revealedLine?.story);
  } else {
    tellAnswer("The solution");
    const themes = (puzzleData.themes || []).filter((t) => !/^mateIn\d|^oneMove$|^short$|^long$/.test(t));
    $("pz-theme").innerHTML = themes.length ? "Theme: <b>" + escapeHtml(themes.slice(0, 3).map(themeName).join(", ")) + "</b>" : "";
  }

  // Stash for the Explain call.
  puzzleData._outcome = OUTCOMES[kind];
  puzzleData._yourMove = yourMove || null;
  $("pz-explain").hidden = !(puzzleConfigCache && puzzleConfigCache.has_llm);
  loadPuzzleStatCard();

  if (isMine) playAnswer(revealedLine && ownMoves(revealedLine));
  else showSolution();

  // Flow-state grinding: on a solve, roll straight into the next puzzle after the animation plays
  // (opt-out in Settings). Never on "Show solution" (outcome "failed") — that's a study moment.
  if (solved && trainingChoice(puzzleSource).available) scheduleAutoAdvance();
  presentResult();
}

function ownMoves({ base, ucis }) {
  const { played_uci } = puzzleData;
  return {
    base,
    ucis: [...(played_uci ? [played_uci] : []), ucis[0]],
    apart: true,
    played: played_uci,
    scenes: [...(played_uci ? [{ label: "Your game move", plies: 1 }] : []), { label: "Better move", plies: played_uci ? 2 : 1 }],
  };
}

async function showSolution() {
  const gen = puzzleGen;
  const solution = await fetchSolution(puzzleData.id);
  if (gen !== puzzleGen || !solution) return;
  tellAnswer("The solution", solution.show?.story);
  renderRest(lineParts(solution.sans));
  playAnswer(solution.show ?? solution);
}

export function refreshCatalogue() {
  if (!puzzleConfigCache?.enabled) return;
  const { storm_high, storm_duration, books } = puzzleConfigCache;
  $("storm-time").textContent = !Number.isFinite(storm_duration) ? "" :
    storm_duration % 60 ? fmtClock(storm_duration) : storm_duration / 60 + " min";
  $("train-bests").textContent = storm_high ? `Best ${storm_high} solved` : "";
  $("books-done").textContent = books ? `${books.done} of ${books.total}` : "";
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
  section("Work on", (st.weak_themes || []).map(x => `${themeName(x.theme)} · ${Math.round(x.rate * 100)}%`));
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
      `Work on</button>` +
    `<div class="pz-statcard-body"${open ? "" : " hidden"}>` +
      weak
        .map((x) => `<span class="pz-weak-theme">${escapeHtml(themeName(x.theme))} <b>${Math.round(x.rate * 100)}%</b></span>`)
        .join("") +
    `</div>`;
  card.hidden = false;
}

function solutionCost() {
  if (isQuizSource()) return " This ends the card.";
  if (answerPhase === "prove") return "";
  const { source, played_san } = puzzleData;
  if (source === "your_games") return played_san ? ` This will reveal a better move than ${played_san}.` : "";
  return puzzleFailed ? "" : " This card will count as a miss.";
}

// "Show solution": reveal + play out the remaining solution line, then end the puzzle.
async function puzzleShowSolution() {
  if (!puzzleData || puzzleDone || puzzleBusy) return;
  const myGen = puzzleGen;
  if (isCoarsePointer()) {
    const question = $("pz-solution-label").textContent + "?" + solutionCost();
    if (!await waitForConfirm({ button: $("pz-solution"), question }) || myGen !== puzzleGen || puzzleDone || puzzleBusy) return;
  }
  if (answerPhase === "prove" && !isQuizSource()) return takeBackTry(puzzleData._wrongTry);
  puzzleBusy = true;
  renderPuzzleBoard(false);
  let res;
  try {
    res = await cardRequest("/api/puzzle/giveup", { id: puzzleData.id }, () => myGen !== droppedGen);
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
    finishScan(res.result, { headline: res.headline, tried: "Solution shown" });
    return;
  }
  if (isSafety()) {
    const su = puzzleData.setup_move;
    chess.load(puzzleData.solve_fen);
    puzzleLastMove = su && [su.slice(0, 2), su.slice(2, 4)];
    renderPositionInfo(puzzleData);
    pzStatus("");
    finishAnswer(res, "Solution shown");
    return;
  }
  // Own-game puzzles have no stored line on the server, but the giveup response carries the
  // revealed move — use it so the step-through still works (curated ones fetch their own line).
  const revealedLine =
    puzzleData.source === "your_games" && line.length
      ? { base: puzzleData.solve_fen, ucis: line, sans: res.solution_san || [], turned: res.turned, story: res.story }
      : null;
  settleChapter(res);
  finishPuzzle("bad", null, null, revealedLine, res.repeat);
  offerLesson(res.lesson);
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
        ply_index: puzzleData._plyIndex,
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
  const unrated = isUnratedSource();
  const counted = puzzleFailed || puzzleHinted;
  if (isCoarsePointer()) {
    const question = "Show a hint?" + (counted ? "" : unrated ? " This card will count as a miss." : " This card will be unrated.");
    if (!await waitForConfirm({ button: $("pz-hint"), question }) || gen !== puzzleGen || puzzleDone || puzzleBusy) return;
  }
  const card = puzzleData;
  const fen = chess.fen();
  const asked = numbered({ id: card.id }), settled = awaitRecord(asked);
  card._spoiled = true;
  let res;
  try {
    res = await cardRequest("/api/puzzle/hint", asked, () => gen !== droppedGen);
  } catch (_) {
    res = null;
  }
  card._spoiled = false;
  settled();
  if (gen !== puzzleGen || puzzleDone) return;
  if (res?.from_square) {
    puzzleHinted = true;
    if (puzzleBusy || fen !== chess.fen()) return;
    puzzleShapes = [{ orig: res.from_square, brush: "blue" }];
    drawArrows();
    pzStatus(`Move the piece on ${res.from_square}.` + (counted || unrated ? "" : " This card is now unrated."));
  } else if (!puzzleBusy) {
    pzStatus(res?.error || "Could not load a hint. Try again.");
  }
}

async function skipCard() {
  if (isCoarsePointer() && !await waitForConfirm({ button: $("pz-skip"), question: "Skip this card?" })) return;
  loadNextPuzzle();
}

function syncSourceUI() {
  const mine = puzzleSource === "your_games" || puzzleSource === "endgame";
  const scan = puzzleSource === "scan";
  const safety = puzzleSource === "safety";
  $("pz-controls").style.display = mine || scan || safety ? "none" : "";
  $("book-chapters").hidden = puzzleSource !== "books";
  renderQuizDay(null);
  $("pz-quiz-stats").hidden = true;
  document.body.classList.toggle("puzzle-unrated", isUnratedSource());
}

function renderDeckStatus(deck) {
  deckStatus = deck || deckStatus;
  const el = $("pz-deck");
  const show = !branchRun && (puzzleSource === "your_games" || puzzleData?.source === "your_games") &&
    deckStatus?.due + deckStatus?.new > 0;
  el.hidden = !show;
  el.textContent = show ? `${deckStatus.due} due · ${deckStatus.new} new` : "";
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
  if (puzzleSource === "books") return renderChapter(puzzleData?.chapter ?? bookChapter);
  if (puzzleSource === "lichess" && puzzleData?.source === "your_games" && !puzzleDone) return renderQuizDay({ text: "From your games" });
  if (branchRun) {
    const { done, total } = branchRun;
    const day = { done, total, text: `${done} of ${total}` };
    if (!puzzleDone) return renderQuizDay(day);
    settleDay(day);
    if (done >= total) puzzleData._onward = { kind: "openings", title: "Openings" };
    return renderNextCard();
  }
  if (puzzleDone && (puzzleData.source || "lichess") !== puzzleSource) return settleDay({ text: "From your games" });
  const key = exercises.find(item => item.source === puzzleSource).day;
  const days = await fetch("/api/puzzle/day").then((r) => r.ok ? r.json() : null).catch(() => null);
  if (gen !== quizDayGen || !days) return;
  const goal = days.goals?.[key];
  const day = days[key] || (goal != null ? { done: 0, goal, text: `Today 0/${goal}` } : null);
  if (day && puzzleDone) return settleDay(day, days);
  if (puzzleData) puzzleData.day = day;
  renderQuizDay(day);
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
  const snapshot = opts.snapshot ?? (opts.resume && !opts.traverse ? takeSavedResult(src) : undefined);
  if (!snapshot?.result && (opts.resume || !branchRun)) {
    const servedAgain = isQuizSource() || src === "endgame";
    if (opts.traverse && !servedAgain && snapshot?.id == null) return false;
    const gen = puzzleGen;
    const resumed = !servedAgain && (await resumeCurrentPuzzle(snapshot?.id, opts.resume));
    if (gen !== puzzleGen) return;
    if (resumed) {
      loadPuzzleStatCard();
      return;
    }
    if ((opts.traverse && !servedAgain) || !puzzleMode) return false;
    if (!choice.available) return false;
  }
  loadPuzzleStatCard();
  if (snapshot?.result) {
    prevPuzzleSnapshot = snapshot.result;
    restorePrevPuzzle();
    prevPuzzleSnapshot = snapshot.previous;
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
  const shown = exercises.map((exercise, i) => ({ ...exercise, id: "pz-src-" + exercise.day, ...modes[i] }));
  const finished = next ? shown.filter(exercise => exercise.complete) : [];
  const names = finished.map(({ source, id, title }) =>
    `<button type="button" id="${id}" data-source="${source}" aria-label="${escapeHtml(title)}, done">${checkMark}${escapeHtml(title)}</button>`
  ).join("");
  const head = finished.length ? `<h2>Other exercises</h2><div class="finished">${names}</div>`
    : !next && total ? `<h2>Practise more</h2><span>First try</span>` : "";
  const tiles = shown.filter(({ source }) => source !== next?.source && !finished.some(exercise => exercise.source === source))
    .map(({ source, id, title, available, day, target, complete }) => {
      const off = available ? "" : ` disabled aria-describedby="train-engine" title="${escapeHtml($("train-engine").textContent)}"`;
      const label = complete ? ` aria-label="${escapeHtml(title)}, done, first try ${day.clean}/${day.done}"` : "";
      const count = !available ? "No Stockfish" : complete ? `${checkMark}${day.clean}/${day.done}` :
        target == null ? "" : cardCount({ source, day, target }, empty);
      return `<button type="button" id="${id}" class="tile" data-source="${source}"${off}${label}>` +
        `<svg class="cover" aria-hidden="true"><use href="#cover-${source}"/></svg>` +
        `<span class="name">${escapeHtml(title)}</span><span class="count">${count}</span></button>`;
    }).join("");
  box.innerHTML = (head && `<div class="shelf-head">${head}</div>`) + (tiles && `<div class="shelf">${tiles}</div>`);
  if (focused) (next?.source === focused ? $("today-continue") : box.querySelector(`[data-source="${focused}"]`)).focus({ preventScroll: true });
}

export function closeFromOutside(menu) {
  for (const event of ["pointerdown", "focusin"]) {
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
}

export function initTraining() {
  COARSE_MQ.addEventListener("change", e => {
    finishConfirmation();
    $("pz-confirm").hidden = !e.matches;
  });
  for (const id of ["pz-confirm", "pz-sure-yes"]) $(id).addEventListener("click", () => finishConfirmation(true));
  const wrap = $("board").parentElement;
  document.addEventListener("click", e => {
    if (pendingAnswer && ![$("pz-confirm"), $("pz-sure-yes"), pendingAnswer.button].includes(e.target) &&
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
  $("pz-endgame-retry").addEventListener("click", () => {
    puzzleDone = false;
    puzzleShapes = puzzleData._play.arrows[0];
    puzzleData._play = null;
    clearSolutionPlayback();
    chess.load(puzzleData._slip.before);
    puzzleLastMove = null;
    $("pz-result").hidden = true;
    $("pz-prompt").hidden = $("pz-ghosts").hidden = false;
    $("pz-endgame-help").hidden = !puzzleData.tip;
    renderPuzzleBadge(puzzleData);
    renderQuizDay(puzzleData.day);
    renderNextCard();
    pzStatus("Try again from here. This try doesn't count.");
    window.scrollTo(0, 0);
    renderPuzzleBoard(true, false);
  });
  $("pz-endgame-show").addEventListener("click", () => {
    showBetterMove();
    $("pz-next").focus({ preventScroll: true });
  });
  $("pz-next").addEventListener("click", goOn);
  $("pz-more").addEventListener("click", () => loadNextPuzzle(puzzleData._open));
  $("pz-scenes").addEventListener("click", (e) => {
    const tab = e.target.closest("button");
    if (!tab) return;
    cancelAutoAdvance();
    const plies = Number(tab.dataset.plies);
    playSolution(plies, plies);
    focusNextAfterPointer(e);
  });
  $("pz-replay").addEventListener("click", (e) => { e.preventDefault(); replayMistake(puzzleData); });
  $("pz-lesson").addEventListener("click", () => replayMistake(puzzleData));
  $("pz-skip").addEventListener("click", skipCard);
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
  $("pz-change").addEventListener("click", () => { if (!puzzleBusy) askSafety(); });
  $("pz-scan-yes").addEventListener("click", () => scanCall("tactic"));
  $("pz-scan-no").addEventListener("click", () => scanCall("no_tactic"));
  for (const [id, key] of [["pz-quiz-stats", "pzQuizStatsOpen"], ["pz-statcard", "pzWorkOnOpen"]]) {
    $(id).addEventListener("click", (e) => {
      const button = e.target.closest(".pz-statcard-toggle");
      if (!button) return;
      const body = button.nextElementSibling;
      const nowOpen = body.hidden;
      body.hidden = !nowOpen;
      button.setAttribute("aria-expanded", String(nowOpen));
      lsSet(key, nowOpen ? "1" : "0");
    });
  }
  $("pz-quiz-result").addEventListener("click", (e) => {
    cancelAutoAdvance();
    if (e.target.closest("[data-scan-chip], [data-scan-play], [data-answer-play]")) focusNextAfterPointer(e);
    const chip = e.target.closest("[data-scan-chip]");
    if (chip) return showScanChip(chip.dataset.scanChip);
    const play = e.target.closest("[data-scan-play]");
    if (play) return playScanLine(play.dataset.scanPlay);
    if (e.target.closest("[data-answer-play]")) return playAgain();
    const why = e.target.closest("[data-answer-why]");
    if (why) {
      const open = why.getAttribute("aria-expanded") !== "true";
      why.setAttribute("aria-expanded", String(open));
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
  const chapters = $("book-chapters");
  for (const details of [menu, chapters, $("solve-stats")]) {
    details.addEventListener("toggle", () => { if (details.open) cancelAutoAdvance(); });
  }
  chapters.addEventListener("toggle", () => { if (chapters.open) loadChapters(); });
  for (const details of [menu, chapters, $("pz-endgame-help")]) closeFromOutside(details);
  $("pz-easier").addEventListener("click", () => setPuzzleDifficulty("easier"));
  $("pz-harder").addEventListener("click", () => setPuzzleDifficulty("harder"));
  for (const id of ["pz-storm-start", "pz-storm-again"]) $(id).addEventListener("click", startStorm);
  $("storm-exit-end").addEventListener("click", endStorm);
  $("pz-storm-prev").addEventListener("click", () => openStormReview(stormReviewReturn.at - 1));
  $("pz-storm-next").addEventListener("click", () => openStormReview(stormReviewReturn.at + 1));
  $("pz-storm-earlier").addEventListener("click", () => openStormReview(stormGroup() - 6));
  $("pz-storm-later").addEventListener("click", () => openStormReview(stormGroup() + 6));
  $("pz-storm-summary-btn").addEventListener("click", summarizeStormRun);
  for (const [id, delta] of [["pz-review-prev", -1], ["pz-review-next", 1]]) {
    $(id).addEventListener("click", (e) => {
      solutionStep(delta);
      focusNextAfterPointer(e);
    });
  }
  $("pz-review-close").addEventListener("click", (e) => {
    showAnswerLine();
    const tab = $("pz-scenes").querySelector('[aria-pressed="true"]');
    (e.detail ? $("pz-next") : tab).focus({ preventScroll: true });
  });
  window.addEventListener("pagehide", saveResult);
  window.addEventListener("pagehide", sendUnrecorded);
  document.addEventListener("visibilitychange", keepMoves);
  try {
    savedMoves = JSON.parse(sessionStorage.getItem("pzMoves")) ?? [];
  } catch (_) {}
  queueCard(sendSaved);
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
