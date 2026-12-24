// Vendored locally (frontend/vendor) so the board works fully offline — no CDN dependency.
import { Chessground } from "/vendor/chessground.min.js";
import { Chess } from "/vendor/chess.min.js";
import { renderTodayProgress, reportState, restoreInsights } from "/insights.js";
import { initInsights, loadInsights, openingsMode, setOpeningsMode } from "/insights.js";
import {
  coachNoteHere,
  coachNotes,
  hiddenAnswerNode,
  hideAnswerAt,
  initNotes,
  invalidateNotes,
  laterCoachNote,
  loadNotes,
  recordTriedLine,
  renderCoachNote,
  renderComment,
  renderMoveBadge,
  renderVerdict,
  revealAnswer,
  updateStatus,
} from "/notes.js";
import {
  initTraining,
  refreshCatalogue,
  refreshDrillSource,
  closeStormReview,
  trainingChoice,
  trainingSnapshot,
  onPuzzleMove,
  onPuzzleSquare,
  onStormMove,
  puzzleGen,
  puzzleMode,
  puzzleShapes,
  renderDailyStreak,
  setPuzzleConfig,
  setPuzzleMode,
  setPuzzleSettings,
  solutionPlay,
  solutionStep,
  stormRunning,
} from "/training.js";

// --- state ---------------------------------------------------------------
export const chess = new Chess();
export let ground = null;

export let timeline = []; // nodes 0..N for the whole game
export let mistakes = [];
let player = "white"; // the reviewed side (drives the header label)
export let orient = "white"; // board orientation; starts at `player` but the `f` hotkey flips it
// Current game's PGN + player names, so "Review other side" can re-open the same game reviewing
// the opponent without a refetch. Set when a game is opened (provisional) and on /session.
let currentPgn = null;
let gameWhite = "";
let gameBlack = "";
// URL of the current game on Lichess/Chess.com (from the PGN's Site/Link header), for the ↗ link
// in the board header. Null when the PGN carried no such URL (e.g. an offline/local PGN).
let currentGameUrl = null;

export let cur = 0; // current timeline node (valid when !exploring)
export let anchorNode = 0; // the review (mistake) node we started from
let currentMistake = -1;
export let currentPrompt = "";

export let exploring = false; // off the game line, free-playing variations
let exploreBaseNode = 0; // node we left the timeline from
let exploreUcis = [];
// Verdict for the move just tried in explore mode, surfaced in the (always-visible) status
// banner under the board — the full #verdict panel lives far down the scrolling side column,
// so without this you'd never see "good / mistake / blunder" for a variation you played.
// null = none, "pending" = evaluating, move dict = result, {error:true} = failed.
export let exploreVerdict = null;

let bestArrowOn = null;
let provisionalMoved = false;
// Live best-move arrows: progressively deepen and refine while you sit on a position,
// cancelled the moment the position changes, with a hard time cap so it never runs forever.
let bestArrows = [];
// Threat arrows (yellow): what the side that just moved is threatening to play next
// (a null-move engine search server-side). Toggled like the best-move arrows.
let threatArrowOn = false;
let threatArrows = [];
const THREAT_DEPTH = 16; // one fixed-depth probe is enough for "what's the threat?"
let searchGen = 0; // bumped on every position change to invalidate in-flight searches
const SEARCH_DEPTHS = [14, 18, 22]; // escalating precision; arrows update after each
const SEARCH_MAX_MS = 5000; // stop deepening after this, even if more depth is available
const SEARCH_DEBOUNCE_MS = 120; // coalesce rapid navigation before hitting the engine
let evalShapes = []; // extra board shapes from the last /api/evaluate (e.g. red refutation arrow)
// Chat context: always the position BEFORE the move in question + that move's SAN, so Claude
// can ground "why is this bad?" on the exact move regardless of timeline vs. explore mode.
export let chatFen = null;
let chatMove = null;
export let chatSession = null; // claude -p session id, threaded across questions
let chatGen = 0; // bumped on each game open; invalidates an in-flight restoreChat for the old game

// History panel + progressive (navigate-while-analyzing) open.
export let analyzing = false; // true during phase 1: provisional PGN timeline, no engine evals yet
let historyMode = "normal"; // "normal" (local games) | "lichess" | "chesscom" | "paste"
let myPlayerId = ""; // configured user's id, for inferring side on lichess lookups
let pollTimer = null; // analysis-status poller
let batchInfo = null; // {total, self_handle, lastDone} while a multi-game upload is analyzing
const LICHESS_PAGE = 5; // initial count + how many more each "Load more"
let historyMessage = "Loading…";
let sourceMessage = "";
let historyGames = []; // all rows from the last /api/history fetch
let historyCount = 10; // how many to show now ("Show more" grows it)
const HISTORY_PAGE = 10; // initial count + how many more each "Show more"
let supabaseGames = [];
let supabaseTotal = 0;
const SUPABASE_PAGE = 20;
const SUPABASE_FILTERS = [
  ["time_class", "supabase-time-class"],
  ["color", "supabase-color"],
  ["result", "supabase-result"],
  ["from", "supabase-from"],
  ["to", "supabase-to"],
  ["opening", "supabase-opening"],
];

// App mode (double-click launcher): on open, auto-load the user's most recent game.
// `appUsername` is the Lichess handle (config.LICHESS_USERNAME); it drives "open my latest game"
// and the Lichess panel placeholder. `chesscomUsername` is the configured chess.com handle — it
// drives the automatic chess.com sync on launch (new games are fetched + analyzed into My games)
// and the chess.com autoload for users without a Lichess handle.
let appMode = false;
let appUsername = "";
let chesscomUsername = "";
// Auto-sync the configured chess.com user's newest games on launch (a Settings option, default on):
let chesscomSync = true;
// Rapid-refresh detection: if the user hammers Load/Sync on the Chess.com tab (a fresh game not
// showing yet), surface a small "chess.com is slow to publish — upload the PGN instead" hint.
let chesscomRefreshTimes = [];
const CHESSCOM_REFRESH_WINDOW_MS = 20000;
const CHESSCOM_REFRESH_TRIGGER = 3;
// On-demand Claude-written end-of-game summary: generated when the user presses the button, or
// automatically per game when `coachAiAuto` is on (a Settings option). `coachAiToken` invalidates
// an in-flight request when a new game is opened so a stale summary never lands on the wrong game.
let coachAiAuto = false;
let coachAiToken = 0;
// Whether chat questions inject the cross-game coaching profile (a Settings option, default on).
export let personalizeHistory = true;
// Network-access checkbox state when the Settings panel was opened, so Save can tell whether it
// changed and warn that a restart is needed for a bind-address change to actually take effect.
let initialLanAccess = false;
let settingsWebPort = 8765; // last-known port, for the LAN-access hint text
// True when a custom-model API key is saved but was withheld from this device (see openSettings).
let llmKeyHidden = false;
// Same for the Anthropic API key: saved on the host, blanked for anyone on the network.
let anthropicKeyHidden = false;
let settingsLanIp = null; // this computer's LAN address (from /api/settings), for the same hint

export function lsGet(k) { try { return localStorage.getItem(k); } catch (_) { return null; } }
export function lsSet(k, v) { try { localStorage.setItem(k, v); } catch (_) {} }
// When set, the next analysis to become ready jumps to this timeline node (a "replay in full game"
// from a mistake puzzle). Consumed once in onAnalysisReady.
let pendingGotoPly = null;
let pendingPractice = false;
let practicing = false;
const ACTIVITY_KEY = "pzLastMode";
const ACTIVITIES = ["analyze", "puzzles", "openings"];


export const $ = (id) => document.getElementById(id);
export function setOrient(side) { orient = side; }
export function clearBoardShapes() {
  evalShapes = [];
  bestArrows = [];
}
const clamp = (n, lo, hi) => Math.max(lo, Math.min(hi, n));
export const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
// Phone layout (the "Phone layout" block at the end of styles.css). Only for behaviour CSS can't
// express; it's false at desktop widths, so every desktop code path stays exactly as it was.
const PHONE_MQ = window.matchMedia("(width < 960px)");
export const isPhone = () => PHONE_MQ.matches;
export const COARSE_MQ = window.matchMedia("(pointer: coarse)");
export const isCoarsePointer = () => COARSE_MQ.matches;

// --- chess helpers -------------------------------------------------------
export function computeDests() {
  const dests = new Map();
  for (const m of chess.moves({ verbose: true })) {
    if (!dests.has(m.from)) dests.set(m.from, []);
    dests.get(m.from).push(m.to);
  }
  return dests;
}
export function turnColor() {
  return chess.turn() === "w" ? "white" : "black";
}
export function isPromotion(from, to) {
  return chess
    .moves({ verbose: true })
    .some((m) => m.from === from && m.to === to && m.flags.includes("p"));
}
function samePosition(fenA, fenB) {
  // compare board + side-to-move + castling + ep, ignore clocks
  return fenA.split(" ").slice(0, 4).join(" ") === fenB.split(" ").slice(0, 4).join(" ");
}
function pieceGlyph(san) {
  if (san.startsWith("O-O")) return "♚";
  return { N: "♞", B: "♝", R: "♜", Q: "♛", K: "♚" }[san[0]] || "♟";
}

// --- board rendering -----------------------------------------------------
export function renderBoard() {
  const color = turnColor();
  const last = exploreUcis.at(-1) ?? timeline[cur - 1]?.move_uci;
  ground.set({
    lastMove: last ? [last.slice(0, 2), last.slice(2, 4)] : undefined,
    fen: chess.fen(),
    orientation: orient,
    turnColor: color,
    check: chess.inCheck(),
    movable: { color: practicing && exploring ? undefined : color, dests: computeDests(), free: false, showDests: true },
  });
  drawArrows();
}

function arrowShape(uci, brush) {
  return { orig: uci.slice(0, 2), dest: uci.slice(2, 4), brush };
}
// True when we're parked on a selected mistake's anchor: the position BEFORE your move, with you
// to move. Free browsing (no mistake selected, or scrubbed away) sits AFTER the last move instead.
export function atMistakeAnchor() {
  return currentMistake >= 0 && cur === anchorNode;
}

// The timeline node whose move is "under review" at the cursor: at a mistake anchor it's this
// node's own OUTGOING move (you're before it, playing it back); while browsing it's the move that
// just landed us here (cur - 1). Returns -1 at the very start (no move to show).
export function reviewedMoveNode() {
  return atMistakeAnchor() ? cur : cur - 1;
}

export function drawArrows() {
  if (!$("board").offsetWidth || (!puzzleMode && !reviewReady && !openingsMode)) return;
  ground.state.dom.bounds.clear();
  if (puzzleMode) {
    ground.setAutoShapes(puzzleShapes);
    return;
  }
  if (openingsMode) {
    ground.setAutoShapes([]);
    return;
  }
  if (hiddenAnswerNode >= 0) {
    ground.setAutoShapes([]);
    return;
  }
  if (coachNoteOpen()) {
    ground.setAutoShapes(coachShapes());
    return;
  }
  const shapes = [];
  if (!practicing && !exploring && !analyzing && atMistakeAnchor() && timeline[cur] && timeline[cur].move_uci) {
    shapes.push(arrowShape(timeline[cur].move_uci, "red"));
    const best = timeline[cur].best_uci || mistakes[currentMistake]?.explain?.best_line?.[0]?.uci;
    if (best && bestArrowOn !== false && !bestArrows.length) shapes.push(arrowShape(best, "green"));
  }
  if (bestArrowOn) for (const a of bestArrows) shapes.push(a);
  if (threatArrowOn) for (const a of threatArrows) shapes.push(a);
  for (const s of evalShapes) shapes.push(s);
  // autoShapes (not setShapes): app-managed annotations that survive piece press/drag and
  // only change when we redraw — so the played-move arrow stays until you actually move.
  ground.setAutoShapes(shapes);
}

export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// 'e4' -> {left,top} as board-percent, respecting orientation (the board flips for Black).
export function squareXY(square, orientation) {
  let f = square.charCodeAt(0) - 97; // file a..h -> 0..7
  let r = 8 - parseInt(square[1], 10); // rank 8..1 -> 0..7 (row from top)
  if (orientation === "black") {
    f = 7 - f;
    r = 7 - r;
  }
  return { left: f * 12.5 + "%", top: r * 12.5 + "%" };
}

// Map top engine moves → arrows. The best move is a bold arrow; alternatives are
// clearly thinner (with proportionally smaller heads, since chessground scales the arrowhead
// with stroke width) so the recommendation stands out at a glance.
function movesToArrows(moves, brush = "green", boldWidth = 13) {
  if (!moves.length) return [];
  const best = moves[0].win_percent;
  const out = [];
  for (let i = 0; i < moves.length; i++) {
    const delta = best - moves[i].win_percent;
    if (i > 0 && delta > 12) break; // only surface genuinely good alternatives
    // best = bold; alternatives start much thinner (≤7) and taper with how much worse.
    const lineWidth = i === 0 ? boldWidth : Math.max(4, 7 - delta);
    out.push({
      orig: moves[i].uci.slice(0, 2),
      dest: moves[i].uci.slice(2, 4),
      brush,
      modifiers: { lineWidth },
    });
  }
  return out;
}

// Refresh the engine-driven arrows (best moves + threats) for the current position. Bumps
// searchGen so any in-flight search for a previous position cancels itself; each enabled
// arrow kind then fetches independently.
function refreshBestMoves() {
  searchGen += 1; // cancel any in-flight search
  bestArrows = [];
  threatArrows = [];
  drawArrows();
  if (hiddenAnswerNode >= 0 || coachNoteOpen()) return;
  const myGen = searchGen;
  const fen = chess.fen();
  if (bestArrowOn) deepenBestMoves(fen, myGen);
  if (threatArrowOn) fetchThreats(fen, myGen);
}

// Run an escalating-depth best-move search; cancels itself on any position change (searchGen)
// and stops after SEARCH_MAX_MS.
async function deepenBestMoves(fen, myGen) {
  await sleep(SEARCH_DEBOUNCE_MS); // coalesce rapid arrow-key scrubbing
  if (myGen !== searchGen) return;
  const t0 = performance.now();
  for (const depth of SEARCH_DEPTHS) {
    if (myGen !== searchGen) return;
    let res;
    try {
      res = await fetch("/api/best-moves", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ fen, depth, multipv: 3 }),
      }).then((r) => r.json());
    } catch (_) {
      return;
    }
    if (myGen !== searchGen) return; // superseded while the engine was thinking
    if (res && res.moves && res.moves.length) {
      bestArrows = movesToArrows(res.moves);
      drawArrows();
    }
    if (performance.now() - t0 > SEARCH_MAX_MS) break; // time cap
  }
}

// One fixed-depth null-move probe: what does the side that just moved threaten to play next?
// Drawn as yellow arrows, slightly thinner than the green best-move arrows.
async function fetchThreats(fen, myGen) {
  await sleep(SEARCH_DEBOUNCE_MS);
  if (myGen !== searchGen) return;
  let res;
  try {
    res = await fetch("/api/threats", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ fen, depth: THREAT_DEPTH, multipv: 3 }),
    }).then((r) => r.json());
  } catch (_) {
    return;
  }
  if (myGen !== searchGen) return;
  if (res && res.moves) {
    threatArrows = movesToArrows(res.moves, "yellow", 11);
    drawArrows();
  }
}

// The eval bar matches board orientation: the side at the BOTTOM of the board fills from
// the bottom. White-at-bottom (reviewing white) → white fills up; black-at-bottom → black.
function applyEvalBarTheme() {
  const light = "var(--surface)";
  const dark = "var(--ink)";
  const fill = $("evalbar-fill");
  const bar = $("evalbar");
  if (orient === "white") {
    fill.style.background = light;
    bar.style.background = dark;
  } else {
    fill.style.background = dark;
    bar.style.background = light;
  }
}
function setEvalBar(winWhite, mateWhite = null) {
  const w = winWhite == null ? 50 : winWhite; // phase-1 (no eval yet) -> neutral
  const bottomShare = orient === "white" ? w : 100 - w;
  $("evalbar-fill").style.height = `${clamp(bottomShare, 0, 100)}%`;
  setEvalBarMate(mateWhite);
  $("evaluation").textContent = mateWhite
    ? `${mateWhite > 0 ? "White" : "Black"} mates in ${Math.abs(mateWhite)}`
    : winWhite == null ? "" : `Win chance · White ${Math.round(w)}% · Black ${Math.round(100 - w)}%`;
}

// Show a Lichess-style "M5" at the winning side's end of the eval bar (or clear it).
// `mateWhite`: signed mate distance from White's view (+ = White mates, - = White gets mated).
function setEvalBarMate(mateWhite) {
  const el = $("evalbar-mate");
  if (!el) return;
  if (mateWhite == null || mateWhite === 0) {
    el.className = "";
    el.textContent = "";
    return;
  }
  const winnerIsWhite = mateWhite > 0;
  const winnerIsBottom = winnerIsWhite === (orient === "white"); // bottom = the oriented player
  // Contrast with the winner's fill colour: White's fill is light (dark text), Black's is dark.
  el.style.color = winnerIsWhite ? "var(--ink)" : "var(--surface)";
  el.textContent = `M${Math.abs(mateWhite)}`;
  el.className = `show ${winnerIsBottom ? "bottom" : "top"}`;
}

// Parse a mate distance out of an eval string like "#5" / "#-3" (from /best-move, side-to-move
// perspective) into White's perspective. Returns null when there's no forced mate.
function mateWhiteFromEval(evalStr, sideToMove) {
  if (!evalStr || evalStr[0] !== "#") return null;
  const n = parseInt(evalStr.slice(1), 10);
  if (!Number.isFinite(n) || n === 0) return null;
  return sideToMove === "white" ? n : -n;
}

// --- navigation ----------------------------------------------------------
export function gotoNode(n) {
  if (route?.kind !== "review" || !timeline.length) return;
  if (hiddenAnswerNode >= 0 && n !== hiddenAnswerNode) return;
  if (analyzing) provisionalMoved = true;
  positionGen++;
  exploring = false;
  exploreUcis = [];
  cur = clamp(n, 0, timeline.length - 1);
  evalShapes = [];
  // chat context: the "move in question" is the reviewed move for this cursor (the mistake's own
  // move at an anchor, else the move that just landed us here). chatFen is where it was played from.
  const mv = reviewedMoveNode();
  if (mv >= 0 && timeline[mv] && timeline[mv].move_san) {
    chatFen = timeline[mv].fen;
    chatMove = timeline[mv].move_san;
  } else {
    chatFen = timeline[cur] ? timeline[cur].fen : null;
    chatMove = null;
  }
  chess.load(timeline[cur].fen);
  renderBoard();
  setEvalBar(timeline[cur].win_white, timeline[cur].mate_white);
  renderVerdict(null);
  updateStatus();
  updateNav();
  renderGraph();
  highlightCurrentMove();
  refreshBestMoves();
}

export function returnToReview() {
  gotoNode(anchorNode);
}

// Flip the board (hotkey `f`). The eval bar + win graph follow `orient`, so flip them too.
function flipBoard() {
  orient = orient === "white" ? "black" : "white";
  applyEvalBarTheme();
  renderBoard();
  renderMoveBadge();
  setEvalBar(
    timeline[cur] ? timeline[cur].win_white : 50,
    timeline[cur] ? timeline[cur].mate_white : null,
  );
  renderGraph();
}

// Toggle the "Show best move" arrows from the keyboard (hotkey `l`), keeping the checkbox in sync.
function toggleBestArrows() {
  if (analyzing || practicing) return;
  const box = $("best-toggle");
  box.checked = !box.checked;
  bestArrowOn = box.checked;
  refreshBestMoves();
}

// Toggle the yellow "Show threats" arrows from the keyboard (hotkey `t`), keeping the checkbox in sync.
function toggleThreatArrows() {
  if (analyzing || practicing) return;
  const box = $("threat-toggle");
  box.checked = !box.checked;
  threatArrowOn = box.checked;
  refreshBestMoves();
}

function stepBack() {
  if (coachNoteOpen()) previousCoachStep();
  else if (exploring) undoOne();
  else if (practicing) return;
  else if (cur > 0) gotoNode(cur - 1);
}
function stepForward() {
  if (coachNoteOpen()) nextCoachStep();
  else if (!practicing && !exploring && cur < timeline.length - 1) gotoNode(cur + 1);
}

function undoOne() {
  positionGen++;
  chess.undo();
  exploreUcis.pop();
  if (samePosition(chess.fen(), timeline[exploreBaseNode].fen)) {
    gotoNode(exploreBaseNode); // rejoined the game line
    return;
  }
  chatFen = chess.fen(); // backed up mid-line: ask about the position, no single move
  chatMove = null;
  exploreVerdict = null; // no specific move under judgement at the backed-up position
  renderBoard();
  renderVerdict(null);
  updateStatus();
  updateNav();
  renderGraph();
  syncExplore(); // refresh the eval bar for the new explored position
  refreshBestMoves(); // and the best-move arrows
}

async function syncExplore() {
  const gen = positionGen;
  try {
    const info = await fetch("/api/best-move", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ fen: chess.fen() }),
    }).then((r) => r.json());
    if (gen !== positionGen) return;
    setEvalBar(
      info.side_to_move === "white" ? info.win_percent : 100 - info.win_percent,
      mateWhiteFromEval(info.eval, info.side_to_move),
    );
    return info;
  } catch (_) {
    return null;
  }
}

function showLine(node, ucis) {
  positionGen++;
  exploring = true;
  exploreBaseNode = node;
  cur = node;
  exploreUcis = ucis.slice();
  chess.load(timeline[node].fen);
  for (const uci of ucis) chess.move({ from: uci.slice(0, 2), to: uci.slice(2, 4), promotion: uci[4] });
  const last = chess.history({ verbose: true }).pop();
  chatFen = last ? last.before : chess.fen();
  chatMove = last ? last.san : null;
  exploreVerdict = null;
  evalShapes = [];
  renderBoard();
  updateStatus();
  updateNav();
  renderGraph();
  highlightCurrentMove();
  refreshBestMoves();
}

export function exploreLine(node, ucis) {
  if (practicing) return;
  showLine(node, ucis);
  if (ucis.length) return syncExplore();
  setEvalBar(timeline[node].win_white, timeline[node].mate_white);
}

let coachGen = -1;

export function coachNoteOpen() {
  return coachGen === positionGen;
}

function coachShapes() {
  const note = coachNoteHere();
  const { moves, marks } = note.steps[note.step];
  if (exploreUcis.length < moves.length) return [];
  return marks.map(({ from, to = "", color }) => arrowShape(from + to, color));
}

function drawCoachStep(note, played = Infinity) {
  const ucis = note.steps[note.step].moves.map((move) => move.uci);
  const show = played < ucis.length ? showLine : exploreLine;
  coachGen = positionGen + 1;
  show(note.ply - 1, ucis.slice(0, played));
}

async function playCoachStep(note, from) {
  const end = note.steps[note.step].moves.length;
  for (let played = reducedMotion.matches ? end : from; played < end; played++) {
    drawCoachStep(note, played);
    const gen = positionGen;
    await sleep(500);
    if (gen !== positionGen) return;
  }
  drawCoachStep(note);
}

function openCoachNote(step = 0) {
  const note = coachNoteHere();
  if (!note) return;
  note.step = step;
  renderVerdict(null);
  drawCoachStep(note);
  if (isPhone()) window.scrollTo(0, 0);
}

function visitCoachNote(note) {
  const node = note.ply - 1;
  if (timeline[node].mistake_index != null) return selectMistake(timeline[node].mistake_index);
  gotoNode(node);
  openCoachNote();
}

function toggleCoachNote() {
  const note = coachNoteHere();
  if (coachNoteOpen()) gotoNode(note.ply - 1);
  else openCoachNote(note.step);
}

function nextCoachStep() {
  const note = coachNoteHere();
  const { moves } = note.steps[note.step];
  if (exploreUcis.length < moves.length) {
    drawCoachStep(note);
  } else if (note.step < note.steps.length - 1) {
    note.step++;
    const next = note.steps[note.step].moves;
    let shared = 0;
    while (shared < next.length && next[shared].uci === moves[shared]?.uci) shared++;
    playCoachStep(note, shared === moves.length ? shared + 1 : shared);
  } else {
    note.step = 0;
    const later = laterCoachNote(note);
    if (later) visitCoachNote(later);
    else gotoNode(note.ply - 1);
  }
}

function previousCoachStep() {
  const note = coachNoteHere();
  if (!note.step) return;
  note.step--;
  drawCoachStep(note);
}

// --- user moves ----------------------------------------------------------
async function onUserMove(orig, dest) {
  if (stormRunning) return onStormMove(orig, dest);
  if (puzzleMode) return onPuzzleMove(orig, dest);
  if (route.kind !== "review" || $("workspace").inert || !timeline.length) return;
  if (practicing && exploring) return renderBoard();
  if (analyzing) provisionalMoved = true;
  const gen = ++positionGen;
  const moverColor = turnColor();
  const fenBefore = chess.fen();
  const promo = isPromotion(orig, dest) ? "q" : undefined;
  const uci = orig + dest + (promo ?? "");

  // Following the actual game move while on the timeline → just advance.
  if (!exploring && cur !== hiddenAnswerNode && timeline[cur] && timeline[cur].move_uci === uci) {
    const fm = chess.move({ from: orig, to: dest, promotion: promo });
    chatFen = fenBefore;
    chatMove = (fm && fm.san) || null;
    cur += 1;
    renderBoard();
    setEvalBar(timeline[cur].win_white, timeline[cur].mate_white);
    renderVerdict(null);
    updateStatus();
    updateNav();
    renderGraph();
    highlightCurrentMove();
    refreshBestMoves();
    return;
  }

  // Otherwise we're exploring a variation.
  if (!exploring) {
    exploring = true;
    exploreBaseNode = cur;
    exploreUcis = [];
  }
  const moveObj = chess.move({ from: orig, to: dest, promotion: promo });
  exploreUcis.push(uci);
  recordTriedLine(timeline[exploreBaseNode].fen, exploreUcis);
  const line = { node: exploreBaseNode, prefix: exploreUcis.slice(0, -1), color: moverColor };
  const played = line.prefix.length ? null : timeline[exploreBaseNode].move_uci || null;
  chatFen = fenBefore; // position before the move in question (consistent in explore mode)
  chatMove = (moveObj && moveObj.san) || null;
  evalShapes = [];
  exploreVerdict = "pending"; // banner shows "evaluating…" until the engine replies
  renderBoard();
  updateStatus();
  updateNav();
  renderGraph();
  refreshBestMoves(); // live best-move arrows for the new position

  $("verdict").innerHTML = `<span class="line">Evaluating…</span>`;
  $("verdict").dataset.cls = "pending";
  let res;
  try {
    const r = await fetch("/api/evaluate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ fen: fenBefore, move: uci, played }),
    });
    if (!r.ok) throw new Error(`engine error (${r.status})`);
    res = await r.json();
    if (!res?.move || res.error) throw new Error("Missing evaluation");
  } catch (err) {
    if (gen !== positionGen) return;
    // Never leave the verdict stuck on "Evaluating…": surface the failure so the user
    // can retry instead of thinking the board froze.
    exploreVerdict = { error: true };
    updateStatus();
    renderVerdict({ error: "Couldn't evaluate that move — the engine may be busy or restarting. Try again." });
    return;
  }
  if (gen !== positionGen) return;
  exploreVerdict = res.move;
  updateStatus();
  renderVerdict(res, line);
  if (line.node === hiddenAnswerNode) revealAnswer();
  stampCursor();
  setEvalBar(moverColor === "white" ? res.move.win_after : 100 - res.move.win_after);
  evalShapes = res.shapes || []; // red refutation arrow drawn on the resulting position
  drawArrows();
}

// --- win graph -----------------------------------------------------------
function renderGraph() {
  const svg = $("graph");
  if (hiddenAnswerNode >= 0 || !$("review-graph").open) return;
  const GW = svg.clientWidth;
  const GH = svg.clientHeight;
  if (!GW || !GH) return;
  const n = timeline.length;
  if (n < 2) {
    svg.innerHTML = "";
    return;
  }
  svg.setAttribute("viewBox", `0 0 ${GW} ${GH}`);
  const x = (i) => (i / (n - 1)) * GW;
  const y = (w) => GH - (w / 100) * GH;
  // Plot from the reviewed player's perspective, matching the eval bar: the filled area
  // grows from the bottom as YOUR side does better, so for black it reads black-on-bottom.
  // During phase-1 (analysing) nodes have no win_white yet -> treat as 50 (flat baseline).
  const hasEval = timeline.some((nd) => nd.win_white != null);
  const val = (nd) => {
    const w = nd.win_white == null ? 50 : nd.win_white;
    return orient === "white" ? w : 100 - w;
  };

  // Two-tone fill split at the eval curve, mirroring the eval bar: each side keeps its own
  // colour (light = White, dark = Black) and the reviewed player's side sits on the bottom.
  const pts = timeline.map((nd, i) => `${x(i).toFixed(1)},${y(val(nd)).toFixed(1)}`).join(" L");
  const belowArea = `M0,${GH} L${pts} L${GW},${GH} Z`; // bottom = the player's side
  const aboveArea = `M0,0 L${pts} L${GW},0 Z`; // top = the opponent's side
  const LIGHT = "var(--surface)"; // White
  const DARK = "color-mix(in srgb, var(--ink) 22%, var(--wash))"; // Black
  const bottomFill = orient === "white" ? LIGHT : DARK;
  const topFill = orient === "white" ? DARK : LIGHT;

  const line = timeline
    .map((nd, i) => `${i === 0 ? "M" : "L"}${x(i).toFixed(1)},${y(val(nd)).toFixed(1)}`)
    .join(" ");

  const flagged = timeline.filter((nd) => nd.mistake_index != null);
  const mistakeDots = flagged
    .map(
      (nd) =>
        `<circle cx="${x(nd.node).toFixed(1)}" cy="${y(val(nd)).toFixed(1)}" r="5" stroke="var(--surface)" stroke-width="1" ` +
        `fill="${classColor(nd.classification)}" vector-effect="non-scaling-stroke"/>`
    )
    .join("");

  // Transparent, full-height click targets over each mistake (a ply-wide band) so clicking a dot
  // reliably opens it via real SVG hit-testing — no fragile pixel math — while clicks elsewhere on
  // the graph hit nothing. `data-mi` is the index into the mistakes array (see onGraphClick).
  const half = GW / (n - 1) / 2;
  const mistakeHits = flagged
    .map(
      (nd) =>
        `<rect class="mdot-hit" data-mi="${nd.mistake_index}" pointer-events="all" ` +
        `x="${(x(nd.node) - half).toFixed(1)}" y="0" width="${(half * 2).toFixed(1)}" ` +
        `height="${GH}" fill="transparent"/>`
    )
    .join("");

  const cx = x(cur).toFixed(1);
  const cy = y(val(timeline[cur])).toFixed(1);
  const marker =
    `<line x1="${cx}" y1="0" x2="${cx}" y2="${GH}" stroke="var(--action)" stroke-width="1" vector-effect="non-scaling-stroke"/>` +
    `<circle cx="${cx}" cy="${cy}" r="6" fill="var(--action)" stroke="var(--surface)" stroke-width="1" vector-effect="non-scaling-stroke"/>`;

  const analyzingNote = hasEval
    ? ""
    : `<text x="${GW / 2}" y="${GH / 2 - 10}" fill="var(--ink)" font-size="16" text-anchor="middle" ` +
      `vector-effect="non-scaling-stroke">analyzing… moves are navigable now</text>`;

  svg.innerHTML =
    `<rect x="0" y="0" width="${GW}" height="${GH}" fill="var(--surface)"/>` +
    `<path d="${aboveArea}" fill="${topFill}"/>` +
    `<path d="${belowArea}" fill="${bottomFill}"/>` +
    `<line x1="0" y1="${GH / 2}" x2="${GW}" y2="${GH / 2}" stroke="var(--muted)" stroke-width="1" stroke-dasharray="4 4" vector-effect="non-scaling-stroke"/>` +
    (hasEval
      ? `<path d="${line}" fill="none" stroke="var(--ink)" stroke-width="1.5" vector-effect="non-scaling-stroke"/>`
      : "") +
    mistakeDots +
    marker +
    analyzingNote +
    mistakeHits; // last = on top, so the transparent bands reliably catch clicks
}

function classColor(cls) {
  return (
    { inaccuracy: "var(--inaccuracy)", mistake: "var(--mistake)", blunder: "var(--blunder)" }[cls] ||
    "var(--action)"
  );
}

// A small graded badge for a move's classification (only the reviewed player's moves carry one).
// `good` and opponent moves (null) get no glyph so the notation stays readable.
const GLYPHS = { blunder: "??", mistake: "?", inaccuracy: "?!", best: "✓" };
export function classGlyph(cls) {
  const g = GLYPHS[cls];
  return g ? `<span class="glyph ${cls}">${g}</span>` : "";
}

// Clicking a flagged-mistake dot opens that mistake (same as the mistakes tab, via selectMistake) —
// detected by real SVG hit-testing of the transparent bands drawn in renderGraph (robust to the
// stretched viewBox). Clicking anywhere else on the graph scrubs to that ply (plain gotoNode jump).
function onGraphClick(ev) {
  const target = ev.target && ev.target.closest && ev.target.closest("[data-mi]");
  if (target) {
    selectMistake(Number(target.getAttribute("data-mi")));
    return;
  }
  const n = timeline.length;
  if (n < 2) return;
  const rect = $("graph").getBoundingClientRect();
  const frac = (ev.clientX - rect.left) / rect.width;
  gotoNode(Math.round(frac * (n - 1))); // gotoNode clamps to a valid node
}

function renderTimeUsage(usage) {
  const block = $("time-usage");
  block.hidden = false;
  if (!usage) {
    block.textContent = "This game has no clock data.";
    return;
  }
  block.innerHTML = "<h2>Time</h2>";
  for (const checkpoint of usage.checkpoints) {
    const line = document.createElement("div");
    if (checkpoint.status) {
      line.textContent = checkpoint.text.slice(0, -checkpoint.status.length);
      const status = document.createElement("strong");
      status.dataset.status = checkpoint.status;
      status.textContent = checkpoint.status;
      line.append(status);
    } else {
      line.textContent = checkpoint.text;
    }
    block.append(line);
  }
  const summary = document.createElement("p");
  summary.textContent = usage.summary_text;
  const strip = document.createElement("div");
  strip.className = "time-strip";
  const cap = usage.bar_cap_seconds;
  strip.style.setProperty("--rush-line", `${100 * usage.rushed_seconds / cap}%`);
  const classes = new Map(mistakes.map((m) => [m.ply, m.classification]));
  for (const move of usage.moves) {
    const bar = document.createElement("button");
    bar.type = "button";
    bar.className = "time-bar";
    bar.classList.toggle("rushed", move.rushed);
    bar.title = move.label;
    bar.setAttribute("aria-label", move.label);
    const seconds = Math.min(move.seconds_spent ?? 0, cap);
    bar.style.setProperty("--bar-height", `${100 * seconds / cap}%`);
    const fill = document.createElement("span");
    fill.className = "dot";
    if (classes.has(move.ply)) fill.classList.add(classes.get(move.ply));
    bar.append(fill);
    bar.addEventListener("click", () => onMoveClick(move.ply - 1));
    strip.append(bar);
  }
  const legend = document.createElement("p");
  legend.className = "time-legend";
  legend.textContent = usage.legend.scale;
  for (const classification of usage.legend.classes) {
    const label = document.createElement("span");
    const swatch = document.createElement("span");
    swatch.classList.add("dot", classification);
    label.append(swatch, ` ${classification}`);
    legend.append(" · ", label);
  }
  legend.append(" · ", usage.legend.rushed);
  block.append(summary, strip, legend);
}

// --- mistakes list -------------------------------------------------------
function renderMistakeList(timeMoves = []) {
  const ol = $("mistakes");
  ol.innerHTML = "";
  if (!mistakes.length) {
    const li = document.createElement("li");
    li.className = "ph";
    li.textContent = analyzing ? "Analyzing… mistakes will appear here when the engine finishes." : "No flagged mistakes.";
    ol.appendChild(li);
    return;
  }
  const labels = new Map(timeMoves.map((move) => [move.ply, move.label]));
  mistakes.forEach((m, i) => {
    const li = document.createElement("li");
    li.dataset.index = i;
    li.tabIndex = 0;
    li.setAttribute("role", "button");
    const num = `${m.move_number}${m.color === "white" ? "." : "…"}`;
    li.innerHTML =
      `<span class="move"><span class="dot ${m.classification}"></span>` +
      `<span class="piece-glyph">${pieceGlyph(m.move_san)}</span>${num} ${m.move_san}</span>` +
      `<span class="muted">${m.classification} −${m.win_swing}</span>`;
    if (m.rushed) {
      li.classList.add("rushed");
      const time = document.createElement("div");
      time.className = "mistake-time";
      time.innerHTML = '<b class="rushed-badge">RUSHED</b> ';
      time.append(labels.get(m.ply) || "");
      li.append(time);
    }
    li.addEventListener("click", () => selectMistake(i));
    ol.appendChild(li);
  });
}

async function selectMistake(i) {
  if (!mistakes[i] || (practicing && mistakes[i].node_index !== hiddenAnswerNode)) return;
  currentMistake = i;
  currentPrompt = "";
  anchorNode = mistakes[i].node_index;
  [...$("mistakes").children].forEach((li) =>
    li.classList.toggle("active", Number(li.dataset.index) === i)
  );
  gotoNode(anchorNode);
  renderComment(mistakes[i]);
  openCoachNote();
  const gen = positionGen;
  const pos = await fetch(`/api/position/${i}`).then((r) => r.json()).catch(() => ({ error: true }));
  if (gen !== positionGen || !pos || pos.error) return;
  currentPrompt = pos.prompt;
  updateStatus();
}

// --- scoreboard (game report header) -------------------------------------
// Headline stats for the reviewed side, derived entirely from the /session payload: opening,
// per-side accuracy, and counts of blunders / mistakes / inaccuracies (the `mistakes` array is
// exactly the reviewed player's flagged moves). Clicking a count chip jumps to the first of that
// class. Rendered from applySession (phase-2), so it only ever shows real numbers.
function renderScoreboard(session) {
  const board = $("scoreboard");
  if (!board) return;
  const reviewed = session.player === "black" ? "black" : "white";
  const sideLabel = reviewed === "white" ? "White" : "Black";
  const myAcc = reviewed === "white" ? session.accuracy_white : session.accuracy_black;
  const oppAcc = reviewed === "white" ? session.accuracy_black : session.accuracy_white;
  const counts = { blunder: 0, mistake: 0, inaccuracy: 0 };
  (session.mistakes || []).forEach((m) => {
    if (counts[m.classification] != null) counts[m.classification] += 1;
  });
  board.innerHTML =
    `<div class="sb-opening" title="Opening">${escapeHtml(session.opening || "—")}</div>` +
    `<div class="sb-acc">` +
    `<span class="sb-acc-main"><b>${myAcc}</b><span class="sb-acc-lbl">accuracy (${sideLabel})</span></span>` +
    `<span class="sb-acc-opp">opponent ${oppAcc}</span>` +
    `</div>` +
    `<div class="sb-counts">` +
    scoreboardChip("blunder", counts.blunder, "Blunders") +
    scoreboardChip("mistake", counts.mistake, "Mistakes") +
    scoreboardChip("inaccuracy", counts.inaccuracy, "Inaccuracies") +
    `</div>`;
  board.hidden = false;
  board.querySelectorAll(".chip[data-cls]").forEach((el) =>
    el.addEventListener("click", () => jumpToClass(el.dataset.cls))
  );
}

function scoreboardChip(cls, n, label) {
  return (
    `<button type="button" class="chip ${cls}" data-cls="${cls}" title="${label}">` +
    `<span class="chip-n">${n}</span> <span class="chip-lbl">${label}</span></button>`
  );
}

function jumpToClass(cls) {
  const i = mistakes.findIndex((m) => m.classification === cls);
  if (i >= 0) selectMistake(i);
}

// --- move list (clickable notation) --------------------------------------
// The full game as a compact, scrollable two-column notation panel. Built from the same `timeline`
// the graph/arrows use, so it works on the provisional (phase-1) timeline too — glyphs just fill in
// when engine analysis lands. Clicking a flagged move routes through selectMistake (surfacing its
// comment + anchor); any other move is a plain gotoNode jump.
function renderMoveList() {
  const ol = $("movelist");
  if (!ol) return;
  ol.innerHTML = "";
  const plies = timeline.filter((nd) => nd.move_san); // skip the final (terminal) node
  if (!plies.length) return;
  const rows = new Map(); // move_number -> {w, b}
  for (const nd of plies) {
    if (!rows.has(nd.move_number)) rows.set(nd.move_number, { w: null, b: null });
    rows.get(nd.move_number)[nd.color === "white" ? "w" : "b"] = nd;
  }
  for (const [num, pair] of rows) {
    const li = document.createElement("li");
    li.className = "move-row";
    li.innerHTML = `<span class="moveno">${num}.</span>${plyCell(pair.w)}${plyCell(pair.b)}`;
    ol.appendChild(li);
  }
  ol.querySelectorAll(".ply[data-node]").forEach((el) =>
    el.addEventListener("click", () => onMoveClick(Number(el.dataset.node)))
  );
  highlightCurrentMove();
}

function plyCell(nd) {
  if (!nd) return `<span class="ply empty"></span>`;
  return `<button class="ply" data-node="${nd.node}">${classGlyph(nd.classification)}${escapeHtml(nd.move_san)}</button>`;
}

function onMoveClick(i) {
  const nd = timeline[i];
  if (nd && nd.mistake_index != null) selectMistake(nd.mistake_index);
  else gotoNode(i + 1); // show the position with the clicked move just completed
}

// Highlight the move at the current node and keep it scrolled into view (works in compact mode).
function highlightCurrentMove() {
  const ol = $("movelist");
  if (!ol) return;
  let active = null;
  ol.querySelectorAll(".ply[data-node]").forEach((el) => {
    // Highlight the move under review: the mistake's own move at an anchor, else the last move.
    const on = Number(el.dataset.node) === reviewedMoveNode();
    el.classList.toggle("active", on);
    if (on) active = el;
  });
  if (active && isPhone()) {
    // Phone: the move list is a horizontal strip; scroll just the strip, never the page.
    ol.scrollLeft = active.offsetLeft - (ol.clientWidth - active.offsetWidth) / 2;
  } else if (active && !ol.classList.contains("expanded")) {
    ol.scrollTop += active.getBoundingClientRect().top - ol.getBoundingClientRect().top - ol.clientHeight / 2;
  }
}

// Compact (a few rows, scrollable) <-> expanded (whole game). Default is compact.
function toggleMoveList() {
  const ol = $("movelist");
  if (!ol) return;
  const expanded = ol.classList.toggle("expanded");
  ol.classList.toggle("compact", !expanded);
  $("movelist-expand").textContent = expanded ? "Collapse ▴" : "Show all ▾";
  highlightCurrentMove();
}

function updateNav() {
  stampCursor();
  const away = exploring || cur !== anchorNode;
  const inNote = coachNoteOpen();
  $("move-steps").hidden = inNote;
  $("coach-steps").hidden = $("coach-next").hidden = !inNote;
  $("reset").hidden = inNote || !away;
  $("next-mistake").hidden = away;
  $("flag-index").textContent = analyzing ? "" : !mistakes.length ? "No flags" :
    currentMistake < 0 ? `${mistakes.length} flagged` : `${currentMistake + 1} of ${mistakes.length}`;
  $("best-toggle").checked = bestArrowOn ?? ((!exploring || inNote) && atMistakeAnchor());
  syncCoachExcerpt();
  $("back").disabled = !exploring && (practicing || cur <= 0);
  $("fwd").disabled = practicing || exploring || cur >= timeline.length - 1;
  $("prev-mistake").disabled = currentMistake <= 0;
  $("next-mistake").disabled = practicing || currentMistake >= mistakes.length - 1;
}

export function finishPractice() {
  if (!practicing) return;
  practicing = false;
  bestArrowOn = null;
  renderBoard();
  updateStatus();
  updateNav();
  refreshBestMoves();
}

// --- chat ("why?") -------------------------------------------------------
export const escapeHtml = (s) =>
  s.replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));

// Themes that describe a puzzle's length/format/phase/outcome, not a tactical motif — mirrors
// `_STORM_NON_MOTIF_THEMES` in claude_bridge.py so a review row labels the real motif (fork/pin/…)
// rather than "middlegame". Falls back to the raw themes when nothing tactical is tagged.
const NON_MOTIF_THEMES = new Set([
  "oneMove", "short", "long", "veryLong", "master", "masterVsMaster", "superGM",
  "opening", "middlegame", "endgame",
  "rookEndgame", "bishopEndgame", "knightEndgame", "pawnEndgame", "queenEndgame", "queenRookEndgame",
  "crushing", "advantage", "equality", "mate",
]);
export function motifThemes(themes) {
  const t = (themes || []).filter((x) => x && !NON_MOTIF_THEMES.has(x) && !/^mateIn\d/.test(x));
  return t.length ? t : (themes || []).filter((x) => x && !/^mateIn\d/.test(x));
}

// Minimal, safe markdown → HTML: escape first, then bold / italic / code / lists / paragraphs.
export function renderMarkdown(text) {
  const lines = escapeHtml(text).split("\n");
  let html = "";
  let inList = false;
  const inline = (s) =>
    s
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
  for (const raw of lines) {
    const line = raw.trim();
    const li = line.match(/^[-*]\s+(.*)/);
    if (li) {
      if (!inList) {
        html += "<ul>";
        inList = true;
      }
      html += `<li>${inline(li[1])}</li>`;
    } else {
      if (inList) {
        html += "</ul>";
        inList = false;
      }
      if (line) html += `<p>${inline(line)}</p>`;
    }
  }
  if (inList) html += "</ul>";
  return html || "<p></p>";
}

export function addChatMsg(cls, text, id = "chat-messages") {
  const d = document.createElement("div");
  d.className = `chat-msg ${cls}`;
  if (cls === "bot") d.innerHTML = renderMarkdown(text); // only the final answer is markdown
  else d.textContent = text;
  const box = $(id);
  box.appendChild(d);
  box.scrollTop = box.scrollHeight;
  return d;
}

// Repopulate the chat panel from the server's in-memory transcript for the current game, so
// switching to another game and back shows the conversation you'd had. Best-effort: a failure
// just leaves the (already-cleared) panel empty.
async function restoreChat() {
  const myGen = chatGen;
  let hist;
  try {
    hist = await fetch("/api/chat-history").then((r) => r.json());
  } catch (_) {
    return;
  }
  if (myGen !== chatGen) return; // a newer game opened while we were fetching — don't clobber it
  const msgs = (hist && hist.messages) || [];
  $("chat-messages").innerHTML = "";
  for (const m of msgs) addChatMsg(m.role === "bot" ? "bot" : "user", m.text);
  chatSession = (hist && hist.session_id) || null;
}

export function setChatSession(sessionId) {
  chatSession = sessionId;
}

async function sendChat(ev) {
  const gen = chatGen;
  ev.preventDefault();
  const input = $("chat-input");
  // Empty box → context-aware default (the placeholder becomes a one-click question).
  const typed = input.value.trim();
  const q =
    typed ||
    (chatMove
      ? `Why is ${chatMove} bad here?`
      : "What's the best move in this position, and why?");
  input.value = "";
  addChatMsg("user", q);
  $("chat-send").disabled = true;
  const pending = addChatMsg("bot pending", "Coach is thinking… (a few seconds)");
  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        question: q,
        fen: chess.fen(), // the exact board on screen → "what should I do here?"
        last_move: chatMove, // the move in question → "why is this bad?"
        move_fen: chatFen, // the position that move was played from
        session_id: chatSession,
        use_profile: personalizeHistory, // personalize with cross-game history (Settings toggle)
      }),
    }).then((r) => r.json());
    if (gen !== chatGen) return;
    pending.remove();
    if (res.error) {
      addChatMsg("bot err", res.error);
    } else {
      addChatMsg("bot", res.answer || "(no answer)");
      if (res.session_id) chatSession = res.session_id;
    }
  } catch (e) {
    if (gen !== chatGen) return;
    pending.remove();
    addChatMsg("bot err", "Request failed: " + e);
  } finally {
    if (gen !== chatGen) return;
    $("chat-send").disabled = false;
    input.focus();
  }
}

// --- init ----------------------------------------------------------------
function applySession(session) {
  const sens = session.review_elo
    ? ` · sensitivity ~${Math.round(session.review_elo)} Elo`
    : "";
  const opponent = session.player === "white" ? session.black : session.white;
  const capitalize = value => value && value[0].toUpperCase() + value.slice(1);
  const speed = session.speed !== "unknown" && session.speed;
  $("task-title").textContent = opponent && opponent !== "?" ? opponent : "Game review";
  $("review-meta").textContent = [
    capitalize(speed), formatTimeControl(session.time_control) || timeControl(session.pgn),
    capitalize(session.player), capitalize(remoteResult(session.result, session.player)),
  ].filter(Boolean).join(" · ");
  currentGameUrl = session.game_url || null;
  setGameMeta(
    session.white,
    session.black,
    currentGameUrl,
    ` — ${session.result} · reviewing ${session.player} ` +
      `(acc W ${session.accuracy_white} / B ${session.accuracy_black}) · ${session.num_mistakes} mistakes${sens}`
  );
  mistakes = session.mistakes.map((m, i) => ({ ...m, explain: (session.explain || [])[i] }));
  // Remember the game (PGN + names) so "Review other side" can re-open it for the opponent.
  if (session.pgn) currentPgn = session.pgn;
  gameWhite = session.white || "";
  gameBlack = session.black || "";
  updateFlipReviewButton();
  renderMistakeList(session.time_view?.moves);
  renderScoreboard(session);
  renderTimeUsage(session.time_view);
  renderCoach(session);
  // NB: prepareCoachAI() is intentionally NOT called here — it's run by the caller AFTER
  // applyTimeline(), so it sees the new game's timeline (applySession runs before applyTimeline).
}

// Free, engine-grounded templated blurb (rides on /api/session) — always shown when present.
// The templated quick summary + whether the user has manually expanded it while an AI summary is up.
let quickSummaryHasText = false;
let quickSummaryUserExpanded = false;
let coachAiReady = false;
let coachAiText = "";

function renderCoach(session) {
  const el = $("coach");
  if (!el) return;
  const text = (session && session.coach_summary) || "";
  el.textContent = text;
  quickSummaryHasText = !!text;
  quickSummaryUserExpanded = false;
  syncQuickSummary();
}

// Collapse the templated quick summary behind a toggle once the fuller AI coach summary is on
// screen — the AI one is the richer version, so the quick summary is redundant but kept one click
// away. With no AI summary the quick summary shows outright (no toggle).
export function syncQuickSummary() {
  const el = $("coach");
  const toggle = $("coach-toggle");
  if (!el || !toggle) return;
  if (!quickSummaryHasText || hiddenAnswerNode >= 0) {
    el.hidden = true;
    toggle.hidden = true;
    return;
  }
  if (!coachAiReady) {
    el.hidden = false;
    toggle.hidden = true;
    return;
  }
  // AI summary present: default to collapsed, expandable on demand.
  toggle.hidden = false;
  el.hidden = !quickSummaryUserExpanded;
  toggle.textContent = quickSummaryUserExpanded ? "▾ Hide quick summary" : "▸ Show quick summary";
}

// Claude-written summary (board column, bottom). The card shows its state; the button offers
// on-demand generation. Server caches per game, so re-requests don't spend Claude again.
function showCoachButton(show) {
  const btn = $("coach-ai-btn");
  if (btn) btn.hidden = !show;
}

function syncCoachExcerpt() {
  const note = coachNoteHere();
  if (note) renderCoachNote(note);
  else renderCoachExcerpt(coachAiText);
  $("coach-show").hidden = !note;
  $("coach-excerpt").hidden = hiddenAnswerNode >= 0 || (!note && (!coachAiReady || currentMistake !== 0 ||
    !atMistakeAnchor() || exploring || !$("coach-opening").textContent));
}

function renderCoachExcerpt(text) {
  const lines = text.trim().split(/\r?\n/);
  const heading = lines[0].match(/^(?:\*\*(.+?)\*\*|#{1,6}\s+(.+))$/);
  if (heading) lines.shift();
  const [opening] = lines.join("\n").trim().split(/\n\s*\n/);
  $("coach-heading").textContent = heading ? heading[1] || heading[2] : "";
  $("coach-opening").innerHTML = renderMarkdown(opening);
}

function setCoachAI(state, text) {
  const el = $("coach-ai");
  if (!el) return;
  if (state === "hidden") {
    el.hidden = true;
    el.className = "coach-ai";
    el.textContent = "";
  } else if (state === "pending") {
    el.hidden = false;
    el.className = "coach-ai pending";
    el.textContent = "Coach is writing up a full game summary…";
  } else if (state === "error") {
    el.hidden = false;
    el.className = "coach-ai err";
    el.textContent = text || "Couldn't generate the summary.";
  } else {
    el.hidden = false;
    el.className = "coach-ai";
    // Render bold / italics / lists / paragraphs (same safe markdown as the chat answers). The ⟳
    // button re-runs the summary on demand (spends Claude) — handy if it's a stale saved one.
    el.innerHTML =
      `<span class="coach-ai-tag">AI coach` +
      `<button id="coach-ai-refresh" class="coach-ai-refresh" type="button" ` +
      `title="Regenerate this summary (uses your Claude subscription)" aria-label="Regenerate summary">⟳</button>` +
      `</span>${renderMarkdown(text)}`;
    const rb = $("coach-ai-refresh");
    if (rb) rb.addEventListener("click", () => fetchCoachAI(true));
  }
  // Only a finished AI summary supersedes the templated quick one; while it's pending/errored the
  // quick summary stays visible so there's never a gap with no overview.
  coachAiReady = state === "ready";
  coachAiText = coachAiReady ? text : "";
  syncCoachExcerpt();
  syncQuickSummary();
}

// Set up the AI-summary UI for the freshly-loaded game: show an already-saved summary outright,
// else auto-generate (if enabled), else just offer the button.
function prepareCoachAI(session) {
  coachAiToken++; // any earlier in-flight request is now stale
  setCoachAI("hidden");
  if (!timeline.length) { showCoachButton(false); return; }
  // Already generated for this game (this session, or restored from the cache on reopen) → show it
  // immediately, no button press and no second Claude call.
  if (session && session.coach_ai_text) {
    setCoachAI("ready", session.coach_ai_text);
    showCoachButton(false);
    return;
  }
  if (coachAiAuto && !practicing) fetchCoachAI();
  else showCoachButton(true);
}

// Actually request the summary (button press, or the auto path). Always allowed — it only ever
// runs from an explicit user choice, so it spends Claude only when asked.
async function fetchCoachAI(force = false) {
  if (practicing) return;
  const tok = ++coachAiToken;
  showCoachButton(false);
  setCoachAI("pending");
  let res;
  try {
    res = await fetch("/api/coach", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ force: !!force }),
    }).then((r) => r.json());
  } catch (_) {
    if (tok === coachAiToken) { setCoachAI("error", "Couldn't reach the summary service."); showCoachButton(true); }
    return;
  }
  if (tok !== coachAiToken) return; // a newer game superseded this request
  if (res && res.summary) {
    setCoachAI("ready", res.summary);
  } else {
    setCoachAI(res && res.error ? "error" : "hidden", res && res.error);
    showCoachButton(true); // let the user retry
  }
}

function applyTimeline(tl) {
  timeline = tl.nodes || [];
  player = tl.player || "white";
  orient = player; // orientation follows the reviewed side until the user flips (f)
  applyEvalBarTheme();
  renderMoveList();
  // Re-check "Review other side" now that the timeline exists: applySession() runs first and checks
  // it too early (with an empty timeline), which used to leave the button hidden for every game.
  updateFlipReviewButton();
}

const roots = { home: "today-view", train: "train-view", games: "history-col", openings: "openings-view" };
const titles = { home: "Today", train: "Train", games: "Games", openings: "Openings", review: "Game review", storm: "Storm" };
const entries = new Map();
const lastRoot = new Map();
let route;
let navGen = 0;
let positionGen = 0;
let historyGen = 0;
let sessionQueue = Promise.resolve();
let sessionGen = 0;
let liveReview = null;
let reviewReady = false;
let trainingEnabled = false;
let configGen = 0;
let drillProgressGen = 0;
let weekGen = 0;
let dayStaleAt = 0;
let userActions = 0;
let focusKey = "";
let pendingLanding = false;
let restoring = false;

function descriptor(kind, opts = {}) {
  const task = !Object.hasOwn(roots, kind);
  return {
    version: 1, id: Date.now().toString(36) + Math.random().toString(36).slice(2),
    parent: opts.replace ? null : route?.id || null,
    root: task ? opts.root || route?.root || (kind === "review" ? "games" : "train") : kind,
    kind, source: opts.source, game: opts.game, side: opts.side, node: opts.node,
    practice: !!opts.practice, branch: opts.branch, returnKey: focusKey,
  };
}

function validRoute(value) {
  return value?.version === 1 && typeof value.id === "string" && Object.hasOwn(roots, value.root) &&
    (value.kind === value.root || ["solve", "drill", "storm", "review"].includes(value.kind));
}

export function setRoute(changes) {
  route = { ...route, ...changes };
  history.replaceState(route, "", "/");
}

function reviewId(pgn, moves) {
  if (!moves) {
    try { moves = buildProvisionalTimeline(pgn); } catch {}
  }
  const key = moves ? moves.map(n => n.move_uci).join("") : pgn.trim();
  let a = 2166136261, b = 5381;
  for (const c of key) {
    a = Math.imul(a ^ c.charCodeAt(0), 16777619);
    b = Math.imul(b, 33) ^ c.charCodeAt(0);
  }
  return (a >>> 0).toString(36) + "-" + (b >>> 0).toString(36);
}

export function reviewKey() {
  return route.game + ":" + route.side;
}

function stampCursor() {
  if (route?.kind !== "review" || !reviewReady || history.state?.id !== route.id) return;
  setRoute({ node: hiddenAnswerNode >= 0 ? hiddenAnswerNode : cur, practice: hiddenAnswerNode >= 0 });
}

function controlKey(target) {
  const control = target?.closest?.("[data-key],button,a,input,textarea,select,summary,[tabindex]");
  return control?.dataset.key || control?.id || "";
}

function captureOffsets() {
  if (!route || restoring) return;
  const state = entries.get(route.id);
  state.y = window.scrollY;
  const host = $(roots[route.kind] || "workspace");
  state.offsets = [...host.querySelectorAll(".board-col, .chat-messages, #movelist, #mistakes, #paste-pgn, #note-text")]
    .map(el => [el.id, el.scrollLeft, el.scrollTop]);
}

function remember() {
  if (!route) return;
  captureOffsets();
  const state = entries.get(route.id);
  state.focus = focusKey || state.focus;
  if (route.kind === route.root && $("week-view").hidden) lastRoot.set(route.root, state);
  if (route.kind === "train") state.statsOpen = $("train-stats").open;
  if (route.kind === "games") {
    state.games = { mode: historyMode, count: historyCount,
      filters: [...$("history-col").querySelectorAll("form input:not([type=file]), form select")].map(el => [el.id, el.value]),
      supabaseGames, supabaseTotal, remote: remoteRows, status: sourceMessage,
      chesscomHint: !$("chesscom-hint").hidden };
  }
  if (route.kind === "openings" || route.kind === "games") state.report = reportState(route.kind);
  if (puzzleMode && route.kind !== "storm") state.snapshot = trainingSnapshot();
  if (route.kind === "review" && reviewReady) {
    state.cursor = {
      cur, currentMistake, anchorNode, orient, hidden: hiddenAnswerNode,
      expanded: $("movelist").classList.contains("expanded"),
      disclosures: [...document.querySelectorAll(".reading details")].map(el => el.open),
    };
    liveReview = { game: route.game, side: player, node: cur, practice: hiddenAnswerNode >= 0, cursor: state.cursor };
    $("today-return").hidden = false;
  }
}

function restoreGames(saved) {
  if (!saved) return;
  activateTab(saved.mode);
  for (const [id, value] of saved.filters) $(id).value = value;
  historyCount = saved.count;
  if (historyMode === "normal") {
    renderMyGames();
    return;
  }
  if (historyMode === "paste") {
    updatePasteHint();
    return;
  }
  if (historyMode === "supabase") {
    supabaseGames = saved.supabaseGames;
    supabaseTotal = saved.supabaseTotal;
    renderSupabaseGames();
  } else if (saved.remote) {
    renderRemote(saved.remote);
  }
  if (historyMode === "lichess") reflectSetAsMe();
  if (historyMode === "chesscom") $("chesscom-hint").hidden = !saved.chesscomHint;
  sourceFeedback(saved.status || ($("history-list").childElementCount ? "" : "Select Load to see matching games."));
}

function finishEntry(gen, state, actions = userActions, anchor) {
  requestAnimationFrame(() => requestAnimationFrame(() => {
    if (gen !== navGen) return;
    if (actions !== userActions) {
      restoring = false;
      return;
    }
    for (const [id, left, top] of state.offsets || []) {
      const el = id ? $(id) : document.querySelector(".board-col");
      el?.scrollTo(left, top);
    }
    window.scrollTo(0, state.y || 0);
    const target = anchor ? $(anchor) :
      [...document.querySelectorAll("[data-key]")].find(el => el.dataset.key === state.focus && el.getClientRects().length) ||
      (state.focus && $(state.focus));
    if (anchor) target.scrollIntoView({ block: "start" });
    const heading = $(route.kind === route.root ? "root-title" : "task-title");
    if (!modal() && $("phone-pop").hidden) {
      (target && target.getClientRects().length && !target.disabled ? target : heading).focus({ preventScroll: true });
    }
    restoring = false;
    applyBoardSize();
    if ($("board").offsetWidth) {
      ground.state.dom.bounds.clear();
      if (puzzleMode || reviewReady) drawArrows();
    }
  }));
}

function showRoute() {
  const { kind, root, source } = route;
  const task = kind !== root;
  const week = kind === "home" && source === "progress";
  document.body.dataset.view = kind;
  const selected = task ? (kind === "review" ? "games" : "train") : root;
  for (const tab of document.querySelectorAll(".tabs button")) {
    if (tab.dataset.root === selected) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  }
  for (const [key, id] of Object.entries(roots)) $(id).hidden = kind !== key || week;
  $("root-header").hidden = task;
  $("week-back").hidden = $("week-view").hidden = !week;
  $("today-date").hidden = kind !== "home" || week;
  $("task-header").hidden = !task;
  $("workspace").hidden = !task;
  $("puzzle-rail").hidden = kind === "review" || !task;
  document.querySelector(".question").hidden = $("puzzle-rail").hidden || kind === "storm";
  document.querySelector(".side-col").hidden = kind !== "review";
  $("game-meta").hidden = kind !== "review";
  const title = week ? "Progress" : titles[kind] || trainingChoice(source).title;
  $(task ? "task-title" : "root-title").textContent = title;
  document.title = title + " · Chess Coach Board";
}

export function updateTrainingRoute(source) {
  const choice = trainingChoice(source);
  if (!puzzleMode || route.kind === "storm") return;
  setRoute({ source, kind: choice.kind });
  showRoute();
  entries.get(route.id).snapshot = null;
}

function goBack() {
  if (closeStormReview()) return;
  if (entries.has(route.parent)) history.back();
  else navigate(route.root, { replace: true });
}

export function navigate(kind, opts = {}) {
  if (!opts.entry && !opts.replace && kind === route?.kind && Object.hasOwn(roots, kind)) {
    closePhonePop();
    if (!$("week-view").hidden) goBack();
    else if (kind === "home") refreshDrillProgress();
    return;
  }
  const gen = ++navGen;
  if (!opts.prepared) remember();
  closePhonePop();
  closeModal();
  const leavingWeek = !$("week-view").hidden;
  const withinHome = kind === "home" && route.kind === "home" && (leavingWeek || opts.entry?.source === "progress");
  if (leavingWeek) weekGen++;
  if (!withinHome) {
    chatGen++;
    coachAiToken++;
    searchGen++;
    positionGen++;
    reviewReady = false;
    invalidateNotes();
    $("analysis-progress").hidden = true;
    $("flag-index").textContent = "";
    $("review-meta").textContent = "";
    ground.cancelMove();
    ground.stop();
    ground.setShapes([]);
    ground.setAutoShapes([]);
  }
  const outgoing = route;
  route = opts.entry || descriptor(kind, opts);
  if (!opts.pop) history[opts.replace ? "replaceState" : "pushState"](route, "", "/");
  const state = entries.get(route.id) || (kind === route.root && !opts.reset ? { ...lastRoot.get(kind) } : {});
  const actions = userActions;
  entries.set(route.id, state);
  if (opts.pop && outgoing?.parent === route.id && outgoing.returnKey) state.focus = outgoing.returnKey;
  focusKey = "";
  restoring = true;
  $("route-message").textContent = opts.message || "";
  showRoute();
  if (!$("week-view").hidden) {
    state.focus = "root-title";
    state.y = 0;
    renderWeek($("today-date").dateTime);
  }
  if (withinHome) {
    if (leavingWeek) {
      state.focus = "week-link";
      const link = $("week-link");
      if (link.disabled) {
        link.setAttribute("aria-disabled", "true");
        link.disabled = false;
      }
    }
    finishEntry(gen, state, actions);
    return gen;
  }
  if (kind === "games") restoreGames(state.games);
  if (kind === "home") {
    if (!opts.resume) refreshDrillProgress();
  }
  if (kind === "review") {
    $("workspace").inert = true;
    $("workspace").style.visibility = "hidden";
    $("game-meta").textContent = "Opening game…";
    setCoachAI("hidden");
    showCoachButton(false);
    document.querySelectorAll(".reading details").forEach(el => { el.open = false; });
    if ($("movelist").classList.contains("expanded")) toggleMoveList();
  } else {
    $("workspace").inert = false;
    $("workspace").style.visibility = "";
  }
  const activity = kind === "openings" ? "openings" : ["solve", "drill", "storm"].includes(kind) ? "puzzles" : "analyze";
  const ready = opts.prepared ? Promise.resolve() : setActivity(activity, {
    kind, source: route.source, resume: opts.resume || opts.pop, traverse: opts.pop, snapshot: state.snapshot,
    report: state.report, branch: route.branch,
  });
  if (kind === "home" || kind === "train") renderTrain(state.statsOpen);
  applyBoardSize();
  if (kind !== route.root) {
    window.scrollTo(0, 0);
    document.querySelector(".board-col").scrollTop = 0;
    $("task-title").focus({ preventScroll: true });
  } else if (!opts.pop) {
    if (opts.anchor) $(opts.anchor).scrollIntoView({ block: "start" });
    else window.scrollTo(0, 0);
    $(opts.anchor || "root-title").focus({ preventScroll: true });
  }
  if (kind !== route.root && !opts.pop && !opts.resume && (kind !== "review" || opts.open)) restoring = false;
  if (kind === "review" && !opts.open) {
    pendingGotoPly = route.node;
    pendingPractice = route.practice;
    batchInfo = null;
    onAnalysisReady(gen, state.cursor || opts.cursor, true);
  } else {
    ready.then(ok => {
      if (gen !== navGen) return;
      if (ok === false) {
        navigate("train", { replace: true, message: "This puzzle is no longer active. Start again below." });
      } else if (restoring) finishEntry(gen, state, actions, opts.anchor);
    });
  }
  return gen;
}

function renderTrain(statsOpen = $("train-stats").open) {
  $("train-start").hidden = $("pz-mode-storm").hidden = !trainingEnabled;
  $("today-train").hidden = !trainingEnabled;
  if (trainingEnabled) {
    $("train-status").textContent = "";
    if ($("train-stats").open !== statsOpen) $("train-stats").open = statsOpen;
    else if (route.kind === "train") refreshCatalogue();
  }
  $("today-training-status").textContent = $("train-status").textContent;
}

async function configureTraining() {
  const gen = ++configGen;
  const cfg = await fetch("/api/puzzle/config").then(r => r.ok ? r.json() : null).catch(() => null);
  if (gen !== configGen) return;
  const failed = !!cfg?.error || typeof cfg?.enabled !== "boolean";
  trainingEnabled = !!cfg?.enabled && !failed;
  if (trainingEnabled) setPuzzleConfig(cfg);
  else $("today-streak").hidden = true;
  $("train-retry").hidden = $("today-training-retry").hidden = !failed;
  if (!trainingEnabled) {
    setTodayDate();
    $("train-status").textContent = failed ? "Could not load training." : "Training is disabled.";
  }
  renderTrain();
  if (route.kind === "home") refreshDrillProgress();
}

async function refreshDrillProgress() {
  const gen = ++drillProgressGen;
  const picker = $("today-train");
  const summary = $("today-summary");
  $("week-link").disabled = true;
  for (const el of picker.querySelectorAll(".drill-status, .drill-progress")) el.remove();
  summary.textContent = trainingEnabled ? "Loading…" : "";
  if (!trainingEnabled) return;
  const started = Date.now();
  const days = await fetch("/api/puzzle/day").then(r => r.ok ? r.json() : null).catch(() => null);
  if (gen !== drillProgressGen || route.kind !== "home") return;
  const valid = setTodayDate(days?.day);
  $("today-training-retry").hidden = valid;
  summary.textContent = "";
  if (!valid) return;
  renderDailyStreak(days.daily_streak, days.best_daily_streak);
  dayStaleAt = nextDayHint(started);
  const { done, total, modes } = drillProgress(days);
  for (const { row, day, target, complete } of modes) {
    if (row.disabled || target == null) continue;
    const label = row.querySelector("strong") || row;
    const line = document.createElement("span");
    line.className = "drill-status";
    if (target > 0) {
      line.textContent = day ? day.text : `Today 0/${target}`;
      if (complete) {
        const badge = document.createElement("span");
        badge.className = "drill-progress";
        badge.textContent = "✓ Done";
        label.append(badge);
      }
    } else {
      line.textContent = ["your_games", "endgame"].includes(row.dataset.source) ? "No cards due" : "No cards";
    }
    label.append(line);
  }
  summary.textContent = total ? `${done} of ${total} done` : "No goals due";
  $("week-link").disabled = false;
  $("week-link").removeAttribute("aria-disabled");
  if (!$("week-view").hidden && days.day > $("week-table").querySelector("th:last-child time").dateTime) {
    renderWeek(days.day);
  }
}

function drillProgress(days) {
  let done = 0, total = 0;
  const modes = [];
  for (const row of $("today-train").querySelectorAll("button[data-source]")) {
    const source = row.dataset.source;
    const key = source === "lichess" ? "tactics" : source;
    const day = days[key];
    const target = day ? day.goal ?? day.total : days.goals?.[key];
    const enabled = !row.disabled && target > 0;
    const complete = enabled && day?.done >= target;
    if (enabled) total++;
    if (complete) done++;
    modes.push({ row, day, target, complete });
  }
  return { done, total, modes };
}

function validWeekDay(days) {
  const count = n => Number.isSafeInteger(n) && n >= 0;
  const valid = day => day && count(day.done) && count(day.goal ?? day.total) && count(day.clean) && typeof day.text === "string";
  return days.goals && typeof days.goals === "object" && !Array.isArray(days.goals) &&
    Object.values(days.goals).every(count) &&
    ["scan", "safety", "your_games"].every(key => valid(days[key])) &&
    ["lines", "tactics", "endgame"].every(key => !(key in days) || valid(days[key]));
}

async function renderWeek(day) {
  const gen = ++weekGen;
  const table = $("week-table");
  const head = table.tHead.rows[0];
  const body = table.tBodies[0];
  if (!body.rows.length) {
    const titles = [...$("today-train").querySelectorAll("button[data-source]")].map(row => trainingChoice(row.dataset.source).title);
    for (const title of [...titles, "Done"]) {
      const row = body.insertRow();
      const label = document.createElement("th");
      label.scope = "row";
      label.textContent = title;
      row.append(label);
      for (let i = 0; i < 7; i++) row.insertCell();
    }
  }
  head.replaceChildren(document.createElement("td"));
  const reads = [];
  for (let i = 1; i <= 7; i++) {
    const date = new Date(day);
    date.setUTCDate(date.getUTCDate() + i - 7);
    const iso = date.toISOString().slice(0, 10);
    const header = document.createElement("th");
    header.scope = "col";
    const time = document.createElement("time");
    time.dateTime = iso;
    if (i === 7) time.textContent = "Today";
    else {
      time.textContent = date.toLocaleDateString("en-US", { timeZone: "UTC", weekday: "short" });
      const number = document.createElement("strong");
      number.textContent = date.getUTCDate();
      time.append(number);
    }
    header.append(time);
    head.append(header);
    const cells = [...body.rows].map(row => row.cells[i]);
    paintWeekDay(cells);
    let attempt = 0;
    async function read() {
      const request = ++attempt;
      if (request > 1) paintWeekDay(cells);
      const days = await fetch("/api/puzzle/day?day=" + iso).then(r => r.ok ? r.json() : null).catch(() => null);
      if (gen !== weekGen || $("week-view").hidden || request !== attempt) return;
      if (days?.day !== iso || !validWeekDay(days)) paintWeekDay(cells, null, read);
      else paintWeekDay(cells, drillProgress(days));
    }
    reads.push(read);
  }
  for (const read of reads.reverse()) {
    if (gen !== weekGen) return;
    await read();
  }
}

function paintWeekDay(cells, progress, retry) {
  const last = cells.length - 1;
  for (const [i, cell] of cells.entries()) {
    cell.textContent = "";
    if (!progress) {
      cell.setAttribute("aria-label", retry ? "Failed" : "Loading…");
      if (i !== last && !retry) cell.textContent = "Loading…";
      if (i === 0 && retry) {
        const button = document.createElement("button");
        button.textContent = "Retry";
        button.addEventListener("click", retry);
        cell.append(button);
      }
    } else if (i === last) {
      cell.textContent = `${progress.done}/${progress.total}`;
      cell.removeAttribute("aria-label");
    } else {
      const { day, target, complete } = progress.modes[i];
      const score = target ? `${day?.done ?? 0}/${target}` : "—";
      if (complete) {
        const strong = document.createElement("strong");
        strong.textContent = score;
        cell.append(strong);
      } else cell.textContent = score;
      cell.setAttribute("aria-label", !target ? "No cards due" : complete ? score + " done" : score);
    }
  }
}

function setTodayDate(day) {
  const parts = typeof day === "string" && /^(\d{4})-(\d{2})-(\d{2})$/.exec(day);
  const date = new Date(0);
  if (parts) date.setUTCFullYear(+parts[1], parts[2] - 1, +parts[3]);
  const valid = !!parts && parts[1] !== "0000" && date.toISOString().slice(0, 10) === day;
  const time = $("today-date");
  time.dateTime = valid ? day : "";
  time.textContent = valid ? date.toLocaleDateString("en-US", {
    timeZone: "UTC", weekday: "long", month: "long", day: "numeric",
  }) : "";
  return valid;
}

function nextDayHint(now) {
  const hour = 60 * 60 * 1000;
  const hint = now - now % hour + 5000;
  return hint > now ? hint : hint + hour;
}

function refreshDayIfStale() {
  if (!document.hidden && route.kind === "home" && trainingEnabled && Date.now() >= dayStaleAt) {
    refreshDrillProgress();
  }
}

function scheduleDayHint() {
  const now = Date.now();
  setTimeout(() => {
    scheduleDayHint();
    refreshDayIfStale();
  }, nextDayHint(now) - now);
}

function formatTimeControl(value) {
  const tc = String(value).match(/^(\d+)(?:\+(\d+))?$/);
  return tc ? Number(tc[1]) / 60 + "+" + (tc[2] || "0") : "";
}

function timeControl(pgn) {
  return formatTimeControl(pgn?.match(/^\[TimeControl "([^"]+)"\]/m)?.[1]);
}

function shortGameDate(value) {
  const date = new Date(String(value).replaceAll(".", "-") + "T12:00:00");
  return Number.isNaN(+date) ? "" : date.toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

export function historyTimeControl(gameId, side) {
  const game = historyGames.find(g => g.game_id === gameId && g.reviewed_side === side);
  return timeControl(game?.pgn);
}

function renderRecent(failed = false) {
  const box = $("recent-games");
  const active = controlKey(document.activeElement);
  box.replaceChildren();
  const recent = historyGames.filter(g => g.speed === "rapid" && g.has_pgn && g.pgn).slice(0, 6);
  $("today-retry").hidden = !failed;
  $("today-import").hidden = failed || !!recent.length;
  $("recent-status").textContent = failed ? "Could not load games." : recent.length ? "" : "No rapid games to reopen yet.";
  for (const g of recent) {
    const white = g.reviewed_side === "white";
    const tc = timeControl(g.pgn);
    const meta = [white ? "White" : "Black"];
    if (tc) meta.push(tc);
    const day = shortGameDate(g.date);
    const result = resultClass(g.player_result);
    const button = document.createElement("button");
    button.className = "game";
    button.dataset.key = "rapid-" + g.game_id + "-" + g.reviewed_side;
    button.innerHTML = `<span aria-hidden="true" class="disk ${white ? "white" : "black"}"></span>
      <span class="opponent"><strong>${escapeHtml((white ? g.black : g.white) || "Opponent")}</strong>
      <span class="meta">${meta.join(" · ")}<span class="desktop">${day ? " · " + day : ""}</span></span></span>
      ${result ? `<span class="result ${result}">${result[0].toUpperCase() + result.slice(1)}</span>` : ""}
      <span class="chevron" aria-hidden="true">›</span>`;
    button.addEventListener("click", () => openGame(g.pgn, g.reviewed_side));
    box.append(button);
    if (active === button.dataset.key) button.focus({ preventScroll: true });
  }
}

function sessionRequest(gen, request) {
  const job = sessionQueue.then(() => {
    if (navGen !== gen) return;
    sessionGen++;
    stopPolling();
    const version = sessionGen;
    return request().then(result => {
      if (gen !== navGen) {
        if (result?.new_games || result?.total_games || result?.status) watchBackground(version);
        else if (result?.analysed) refreshReturn(version);
      }
      return result;
    });
  });
  sessionQueue = job.catch(() => {});
  return job;
}

function sessionMatches(session, tl) {
  if (!session?.pgn || !tl?.nodes?.length || tl.player !== session.player || tl.result !== session.result) return false;
  if (route.side !== "auto" && route.side !== session.player) return false;
  try {
    const nodes = buildProvisionalTimeline(session.pgn);
    return route.game === reviewId(session.pgn, nodes) && nodes.length === tl.nodes.length && nodes.every((n, i) => !n.move_uci || n.move_uci === tl.nodes[i].move_uci);
  } catch {
    return route.game === reviewId(session.pgn) && session.mistakes.every(m => tl.nodes[m.node_index]?.move_uci === m.move_uci);
  }
}

async function loadAll(gen, restore) {
  if (gen === undefined) return boot();
  await sessionQueue;
  if (gen !== navGen) return;
  const session = await fetch("/api/session").then(r => r.json());
  if (gen !== navGen) return;
  const tl = await fetch("/api/timeline").then(r => r.json());
  if (gen !== navGen) return;
  if (session.error || tl.error) throw new Error("Review unavailable");
  if (!sessionMatches(session, tl)) {
    liveReview = session?.pgn ? { game: reviewId(session.pgn), side: session.player } : null;
    $("today-return").hidden = !liveReview;
    navigate("games", { replace: true, message: "This review is no longer active. Reopen the game below." });
    return;
  }
  await loadNotes();
  if (gen !== navGen) return;
  const prevCur = !restore && timeline.length ? cur : 0;
  cur = clamp(prevCur, 0, tl.nodes.length - 1);
  analyzing = false;
  setAnalyzingUI(false);
  practicing = false;
  revealAnswer();
  bestArrowOn = null;
  threatArrowOn = false;
  $("threat-toggle").checked = false;
  currentMistake = -1;
  anchorNode = 0;
  currentPrompt = "";
  renderComment(null);
  setRoute({ side: session.player });
  applySession(session);
  applyTimeline(tl);
  liveReview = { game: route.game, side: player };
  $("today-return").hidden = false;
  reviewReady = true;
  return { session, prevCur };
}

async function boot() {
  const gen = navGen;
  const saved = savedActivity();
  const legacy = lsGet(ACTIVITY_KEY);
  const entry = history.state?.kind === "home" && history.state.source === "progress" ? route : history.state;
  history.replaceState(validRoute(entry) ? entry : route, "", "/");
  const sessionVersion = sessionGen;
  const config = configureTraining();
  // A fresh app session starts the Coach chat clean. The transcript lives server-side in memory,
  // so a server that actually restarts is already empty — but if the same long-lived board is reused
  // across app launches (e.g. an MCP-hosted board that didn't exit on tab-close), the old conversation
  // would linger. A brand-new browser session (new launch / new tab) has no sessionStorage flag → wipe;
  // a refresh keeps the flag → preserves the chat (so refresh never loses state).
  try {
    if (!sessionStorage.getItem("chessAppSession")) {
      sessionStorage.setItem("chessAppSession", "1");
      await fetch("/api/chat-reset", { method: "POST" }).catch(() => {});
    }
  } catch (_) {}
  // Identity + app-mode come from the server (settings-backed), so one source of truth.
  try {
    const cfg = await fetch("/api/app-config").then((r) => r.json());
    appMode = !!cfg.app_mode;
    appUsername = (cfg.lichess_username || "").trim();
    chesscomUsername = (cfg.chesscom_username || "").trim();
    chesscomSync = cfg.chesscom_sync !== false; // default on
    coachAiAuto = !!cfg.coach_ai_auto;
    personalizeHistory = cfg.personalize_history !== false; // default on
    setPuzzleSettings(cfg);
  } catch (_) {}
  if (appUsername) $("lichess-user").placeholder = appUsername;
  if (chesscomUsername) $("chesscom-user").placeholder = chesscomUsername;
  if (appMode) startHeartbeat(); // so closing this tab quits the standalone app
  checkSetup(); // surface a banner if Stockfish / the claude CLI is missing (fire-and-forget)
  checkUpdates(); // surface an "update available" banner in app mode (fire-and-forget)
  checkOnline(); // surface a banner if there's no internet (network features unavailable)

  await config;
  const session = await refreshReturn(sessionVersion);
  if (gen !== navGen || userActions) return;
  if (entry && !validRoute(entry)) {
    navigate("home", { replace: true, resume: true, message: "Saved view unavailable. Choose a tab." });
    return;
  }
  if (validRoute(entry)) {
    if (["solve", "drill", "storm"].includes(entry.kind) && !trainingEnabled) {
      navigate("train", { replace: true, message: "Training is unavailable." });
    } else {
      navigate(entry.kind, { entry, replace: true, resume: true });
    }
    return;
  }
  if (saved === "puzzles") {
    const choice = trainingChoice();
    if (!trainingEnabled || !choice.known) navigate("train", { replace: true, message: "Choose an available activity." });
    else navigate(choice.kind, { ...choice, root: "train", resume: true, replace: true });
  } else if (saved === "openings") navigate("openings", { replace: true });
  else if (legacy === "analyze" && liveReview) navigate("review", { ...liveReview, root: "games", replace: true });
  else if (legacy && legacy !== "analyze") $("route-message").textContent = "Saved activity unavailable. Choose a tab.";
  else if (appMode && session?.empty) await maybeAutoload();
}

function savedActivity() {
  const saved = lsGet(ACTIVITY_KEY);
  if (saved === "1") return "puzzles";
  return ACTIVITIES.includes(saved) ? saved : "analyze";
}

export async function setActivity(name, opts = {}) {
  lsSet(ACTIVITY_KEY, name === "puzzles" ? "1" : name);
  const report = setOpeningsMode(name === "openings", opts.report);
  const puzzle = setPuzzleMode(name === "puzzles", opts);
  if (opts.kind === "games") await restoreInsights(opts.report);
  await report;
  return puzzle;
}

// --- setup self-check banner ---------------------------------------------
// Hits /api/doctor (mirrors `python -m server.doctor`). A missing Stockfish is a blocker (red,
// always shown); a missing `claude` CLI only disables the AI chat + coach summary (amber, and
// dismissible — remembered so we don't nag). Fire-and-forget; failures are silent.
async function checkSetup() {
  const banner = $("setup-banner");
  if (!banner) return;
  let checks;
  try {
    checks = (await fetch("/api/doctor").then((r) => r.json())).checks || {};
  } catch (_) {
    return;
  }
  const sf = checks.stockfish || { ok: true };
  const cl = checks.claude || { ok: true };
  const arch = sf.arch || { suboptimal: false };

  if (!sf.ok) {
    showSetupBanner(
      banner,
      true,
      `<b>Stockfish engine not found.</b> ${escapeHtml(sf.hint || "Install Stockfish to analyze games.")}`,
      null
    );
  } else if (arch.suboptimal && localStorage.getItem("hideArchBanner") !== "1") {
    showArchFixBanner(banner);
  } else if (!cl.ok && localStorage.getItem("hideClaudeSetupBanner") !== "1") {
    showSetupBanner(
      banner,
      false,
      "<b>AI chat &amp; AI coach summary are off</b> — the <code>claude</code> CLI isn't installed. " +
        "Everything else works. Install it from " +
        '<a href="https://code.claude.com/docs/en/quickstart" target="_blank" rel="noopener">code.claude.com/docs</a>, ' +
        "then run <code>claude auth login</code>.",
      () => localStorage.setItem("hideClaudeSetupBanner", "1")
    );
  } else {
    banner.hidden = true;
  }
}

// Apple Silicon running the Intel Stockfish under Rosetta 2 (works, but slower for a search-heavy
// engine — the symptom of the old first-run install bug). Offer a one-click swap to the native
// arm64 build: POST /api/fix-stockfish-arch downloads it, pins it, and restarts the engine. Amber,
// dismissible (remembered so we don't nag).
function showArchFixBanner(banner) {
  banner.classList.remove("err");
  const dismiss = () => {
    banner.hidden = true;
    localStorage.setItem("hideArchBanner", "1");
  };
  banner.innerHTML =
    '<span class="sb-msg"><b>Stockfish is the Intel build running under Rosetta&nbsp;2.</b> ' +
    "It works, but the native Apple&nbsp;Silicon (arm64) engine is noticeably faster. " +
    '<button class="sb-fix" type="button">Download arm64 build</button></span>' +
    '<button class="sb-x" type="button" aria-label="Dismiss" title="Dismiss">×</button>';
  banner.querySelector(".sb-x").addEventListener("click", dismiss);
  const fix = banner.querySelector(".sb-fix");
  fix.addEventListener("click", async () => {
    fix.disabled = true;
    fix.textContent = "Downloading…";
    let res;
    try {
      res = await fetch("/api/fix-stockfish-arch", { method: "POST" }).then((r) => r.json());
    } catch (_) {
      res = null;
    }
    if (res && res.ok) {
      banner.classList.remove("err");
      banner.innerHTML =
        '<span class="sb-msg"><b>Now using the native arm64 Stockfish.</b> Analyses will run faster.</span>' +
        '<button class="sb-x" type="button" aria-label="Dismiss" title="Dismiss">×</button>';
      banner.querySelector(".sb-x").addEventListener("click", () => (banner.hidden = true));
    } else {
      fix.disabled = false;
      fix.textContent = "Retry";
      const msg = banner.querySelector(".sb-msg");
      if (msg && !msg.querySelector(".sb-err")) {
        const err = document.createElement("span");
        err.className = "sb-err";
        err.textContent = " " + ((res && res.error) || "Download failed — check your internet connection.");
        msg.appendChild(err);
      }
    }
  });
  banner.hidden = false;
}

function showSetupBanner(banner, isErr, msgHtml, onDismiss) {
  banner.classList.toggle("err", isErr);
  banner.innerHTML =
    `<span class="sb-msg">${msgHtml}</span>` +
    `<button class="sb-x" type="button" aria-label="Dismiss" title="Dismiss">×</button>`;
  banner.querySelector(".sb-x").addEventListener("click", () => {
    banner.hidden = true;
    if (onDismiss) onDismiss();
  });
  banner.hidden = false;
}

// --- offline notice ------------------------------------------------------
// Hits /api/connectivity (cached server-side reachability probe). When there's no internet, the
// network-only features won't work: Lichess game fetch + endgame tablebase always, and the Claude-
// backed AI chat / coach summary too — UNLESS a local LLM is configured (then AI stays available
// offline). Amber, informational, dismissible (remembered for the session so we don't nag).
async function checkOnline() {
  const banner = $("offline-banner");
  if (!banner) return;
  if (sessionStorage.getItem("hideOfflineBanner") === "1") return;
  let info;
  try {
    info = await fetch("/api/connectivity").then((r) => r.json());
  } catch (_) {
    return; // can't even reach our own server — leave it to the page-load failure to be visible
  }
  if (!info || info.online !== false) return; // online (or unknown) — nothing to warn about

  let msg =
    "<b>You're offline.</b> Local analysis (Stockfish) works as normal, but " +
    "<b>Lichess game fetch</b> and the <b>endgame tablebase</b> need internet and won't be available.";
  if (!info.local_llm) {
    // No local LLM, so the AI chat / coach summary go through Claude over the network.
    msg +=
      " The <b>AI chat &amp; coach summary</b> also won't work — they need internet (or a " +
      "local LLM, which you can set up in ⚙ Settings).";
  }
  msg += " Paste or upload a PGN to review a game.";
  showSetupBanner(banner, false, msg, () =>
    sessionStorage.setItem("hideOfflineBanner", "1")
  );
}

// --- update-available banner (app mode only) -----------------------------
// Hits /api/update-check (throttled GitHub release lookup). Non-blocking, dismissible notice when a
// newer release is out: info-blue for minor/patch, red for a major bump. Self-updatable installs
// (git/zip) get a one-click "Update now" (staged, applied by the launcher on the next reopen); the
// read-only .app gets a download link. Dismissal is remembered per version, so a newer release
// re-notifies. Fire-and-forget; failures are silent.
async function checkUpdates() {
  // Shown on EVERY launch, not just the double-click app: someone who cloned the repo and runs
  // `uv run python scripts/run_web.py` (or reaches the board through Claude Code) has no other way
  // to find out a release is out. It stays unobtrusive: per-version dismissal, a throttled check,
  // CHESS_UPDATE_CHECK=0 to turn it off, and nothing at all unless this install is actually behind
  // (a dev checkout whose pyproject is already ahead of the latest tag never sees it).
  const banner = $("update-banner");
  if (!banner) return;
  let info;
  try {
    info = await fetch("/api/update-check").then((r) => r.json());
  } catch (_) {
    return;
  }
  if (!info || !info.update_available || !info.latest) return;
  if (localStorage.getItem("hideUpdateBanner") === info.latest) return; // dismissed this version

  const major = info.severity === "major";
  banner.classList.remove("guide");
  banner.classList.toggle("err", major); // red for major, else the info-blue .update
  banner.classList.toggle("update", !major);
  const v = escapeHtml(info.latest);
  const lead = major ? `<b>Major update v${v} available.</b>` : `<b>Update available — v${v}.</b>`;
  // git/zip self-update in place; the read-only .app needs a guided manual download. Without a
  // launcher there's nothing to apply a staged update on the next start, so we update immediately
  // and the user restarts however they started it.
  const how = !info.can_self_update
    ? "A new version is ready."
    : appMode
      ? "Click Update now, then reopen the app to finish. Your games &amp; settings are kept."
      : "Click Update now, then restart the server to finish. Your games &amp; settings are kept.";
  const action = info.can_self_update
    ? `<button class="sb-btn" type="button" id="update-now">Update now</button>`
    : `<button class="sb-btn" type="button" id="update-guide">How to update</button>`;

  banner.innerHTML =
    `<span class="sb-msg">${lead} ${how}</span>` +
    action +
    dismissX();
  wireDismiss(banner, info);
  const now = banner.querySelector("#update-now");
  if (now) now.addEventListener("click", () => applyUpdate(now));
  const guide = banner.querySelector("#update-guide");
  if (guide) guide.addEventListener("click", () => showAppUpdateGuide(banner, info));
  banner.hidden = false;
}

function dismissX() {
  return `<button class="sb-x" type="button" aria-label="Dismiss" title="Dismiss">×</button>`;
}
function wireDismiss(banner, info) {
  banner.querySelector(".sb-x").addEventListener("click", () => {
    banner.hidden = true;
    localStorage.setItem("hideUpdateBanner", info.latest); // remember per version
  });
}

// The .app is read-only at runtime, so it can't self-update — expand the banner into step-by-step
// install instructions (incl. the one-time unsigned-app "Open" step) and reassure that data is kept.
function showAppUpdateGuide(banner, info) {
  const url = escapeHtml(info.release_url || "#");
  banner.classList.add("guide"); // full-width stacked layout
  banner.innerHTML =
    `<span class="sb-msg"><b>Update to v${escapeHtml(info.latest)}</b>` +
    `<ol class="sb-steps">` +
    `<li><a href="${url}" target="_blank" rel="noopener">Download the latest version</a> from the Releases page (the <code>…-macos.zip</code>).</li>` +
    `<li>Double-click the downloaded <code>.zip</code> to unzip it.</li>` +
    `<li>If you still have <b>Tintin's AI Chess Analysis.app</b>, the app's name before the rename, move it to the Trash first: opening it again would bring back its old data folder.</li>` +
    `<li>Drag <b>Chess Coach Board.app</b> into your <b>Applications</b> folder, replacing the old one. (Any location works — it doesn't have to be Applications.)</li>` +
    `<li>First open: right-click the app → <b>Open</b> → <b>Open</b> (macOS asks once because the app isn't Apple-signed).</li>` +
    `<li>That's it — your games, analysis, and settings carry over automatically.</li>` +
    `</ol></span>` +
    dismissX();
  wireDismiss(banner, info);
}

// POST /api/apply-update, the one place that knows WHICH apply path this session has:
//   * launcher-started app (app mode) -> stage a sentinel; the launcher applies it on the next
//     start, when nothing is running from the files being replaced. The safer path, so it stays
//     the default.
//   * anything else (clone run directly, the MCP board) -> `{now: true}`: update the checkout
//     right away, because no launcher will ever consume a sentinel. Deps sort themselves out,
//     since `uv run` syncs the environment on the next start.
async function requestUpdateApply() {
  try {
    const res = await fetch("/api/apply-update", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(appMode ? {} : { now: true }),
    }).then((r) => r.json());
    return res || { ok: false };
  } catch (_) {
    return { ok: false, error: "Couldn't reach the server." };
  }
}

// The banner's Update button. We can't reliably relaunch from a browser tab, so the end state is
// always an instruction: reopen the app (staged) or restart the server (applied in place).
async function applyUpdate(btn) {
  btn.disabled = true;
  btn.textContent = appMode ? "Staging…" : "Updating…";
  const msg = $("update-banner").querySelector(".sb-msg");
  const res = await requestUpdateApply();
  if (res && res.ok) {
    if (!appMode) {
      if (msg)
        msg.innerHTML =
          "<b>Updated.</b> Restart the app (stop and re-run it) to load the new version.";
      btn.remove();
      return;
    }
    if (msg) msg.innerHTML = "<b>Update staged.</b> Quit and reopen the app to finish updating.";
    btn.textContent = "Quit now";
    btn.disabled = false;
    btn.onclick = () => {
      try {
        navigator.sendBeacon("/api/closing"); // app-liveness then shuts the server down
      } catch (_) {}
      window.close(); // works if the tab was script-opened; otherwise the message guides the user
    };
  } else {
    if (msg)
      msg.innerHTML =
        "<b>Couldn't update.</b> " + escapeHtml((res && res.error) || "Try again later.");
    btn.textContent = "Update now";
    btn.disabled = false;
  }
}

// Settings -> About -> "Check for updates". The startup banner only runs in app mode and is
// dismissible per version, so this is the way anyone else (a git checkout, a dev run, the board
// behind Claude Code) can find out a release is out, and re-check after dismissing. Forces a fresh
// GitHub lookup rather than trusting the throttled cache.
async function checkUpdateFromSettings() {
  const btn = $("set-check-update");
  const status = $("set-update-status");
  const detail = $("set-update-detail");
  btn.disabled = true;
  status.textContent = "Checking…";
  detail.textContent = "";
  let info;
  try {
    info = await fetch("/api/update-check?force=1").then((r) => r.json());
  } catch (_) {
    info = null;
  }
  btn.disabled = false;
  if (!info || (!info.latest && !info.current)) {
    status.textContent = "Couldn't check right now (are you online?).";
    return;
  }
  if (!info.update_available) {
    status.textContent = info.latest
      ? `Up to date (v${info.latest} is the latest).`
      : "No newer release found.";
    return;
  }
  status.textContent = `v${info.latest} is available.`;
  if (info.can_self_update) {
    // git / zip installs can apply in place: same sentinel the banner's button writes.
    const go = document.createElement("button");
    go.type = "button";
    go.className = "sb-btn";
    go.textContent = "Update now";
    go.addEventListener("click", async () => {
      go.disabled = true;
      go.textContent = appMode ? "Staging…" : "Updating…";
      const res = await requestUpdateApply();
      if (res && res.ok) {
        detail.textContent = appMode
          ? "Update staged. Quit and reopen the app to finish. Your games and settings are kept."
          : "Updated. Restart the app (stop and re-run it) to load the new version. Your games and settings are kept.";
        go.remove();
      } else {
        detail.textContent = (res && res.error) || "Couldn't update. Try again later.";
        go.disabled = false;
        go.textContent = "Update now";
      }
    });
    detail.textContent = "";
    detail.appendChild(go);
  } else {
    // The .app bundle is read-only at runtime, so point at the download instead.
    const link = document.createElement("a");
    link.href = info.release_url || "#";
    link.target = "_blank";
    link.rel = "noopener";
    link.textContent = "Download the latest version";
    detail.textContent = "";
    detail.appendChild(link);
    detail.append(
      " — unzip it, delete any old Tintin's AI Chess Analysis.app, and drag the app into Applications, replacing the old one. Your games and settings carry over.",
    );
  }
}

// --- app mode: auto-open the latest Lichess game -------------------------
// App mode: let the server know when this tab is really gone, so it (and its terminal window) can
// quit. The reliable signal is `pagehide` → a close beacon; a slow heartbeat is just a backstop for
// the rare case pagehide never fires. We deliberately do NOT treat "lost focus / backgrounded" as
// closed — background tabs throttle timers, so a short heartbeat would false-quit during use.
let heartbeatTimer = null;
function startHeartbeat() {
  if (heartbeatTimer) return;
  const ping = () => fetch("/api/ping", { method: "POST", keepalive: true }).catch(() => {});
  ping();
  heartbeatTimer = setInterval(ping, 15000); // backstop only; server tolerates minutes of silence
  // Fires on tab close, navigation, and refresh. sendBeacon delivers even as the page unloads.
  window.addEventListener("pagehide", () => {
    try {
      navigator.sendBeacon("/api/closing");
    } catch (_) {}
  });
}

// App-mode empty board: first try the chess.com auto-sync (new games found -> the board shows the
// first of them while the rest analyze); else auto-load the configured user's latest game
// (Lichess, then chess.com); otherwise prompt for a username.
async function maybeAutoload() {
  const gen = ++navGen;
  const actions = userActions;
  if (chesscomSync && (await syncChesscom(true, gen))) return true;
  if (gen !== navGen || actions !== userActions || modal()) return;
  if (appUsername) await autoOpenLatest(appUsername);
  else if (chesscomUsername) await autoOpenLatest(chesscomUsername, "chesscom");
  else showFirstRun("");
  return true;
}

// Auto-sync: ask the server to fetch the configured chess.com user's newest games and analyze the
// Record a manual Chess.com refresh (Load or Sync). When the user triggers it 3+ times inside a
// 20s window — the tell-tale of waiting on a just-finished game that chess.com hasn't published
// yet — reveal the "upload the PGN instead" hint.
function noteChesscomRefresh() {
  const now = Date.now();
  chesscomRefreshTimes.push(now);
  chesscomRefreshTimes = chesscomRefreshTimes.filter((t) => now - t <= CHESSCOM_REFRESH_WINDOW_MS);
  if (chesscomRefreshTimes.length >= CHESSCOM_REFRESH_TRIGGER) {
    const hint = $("chesscom-hint");
    if (hint) hint.hidden = false;
  }
}

// Hide the rapid-refresh hint and reset its counter (on tab switch, or once new games arrive).
function clearChesscomHint() {
  chesscomRefreshTimes = [];
  const hint = $("chesscom-hint");
  if (hint) hint.hidden = true;
}

// ones history hasn't seen. Returns true when a sync batch was started (the board shows its first
// game). `quiet` suppresses the "nothing new" message (used on app launch).
async function syncChesscom(quiet, gen = sourceIntent("Syncing Chess.com games…")) {
  const actions = userActions;
  if (!chesscomUsername) return false;
  let res;
  try {
    res = await sessionRequest(gen, () => fetch("/api/sync/chesscom", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    }).then((r) => r.json()));
    if (gen !== navGen) return;
  } catch (_) {
    if (gen !== navGen) return;
    if (!quiet) sourceFeedback("Could not reach Chess.com.");
    return false;
  }
  if (quiet && (modal() || actions !== userActions)) {
    if (res?.new_games) watchBackground(sessionGen);
    return false;
  }
  if (res?.error || !res?.new_games) {
    const message = res?.new_games === 0 ? "Chess.com is up to date — no new games." : "Could not sync Chess.com games.";
    if (!quiet) sourceFeedback(res?.error || message);
    return false;
  }
  const n = res.new_games;
  clearChesscomHint(); // new games arrived — the "chess.com is slow" advice no longer applies
  batchInfo = { total: n, self_handle: res.self_handle, lastDone: -1 };
  if (!quiet) sourceFeedback(`Syncing ${n} new Chess.com game${n === 1 ? "" : "s"} into My games.`);
  beginProvisional(
    res.first_pgn,
    res.first_side,
    `Syncing ${n} new chess.com game${n === 1 ? "" : "s"}… you can step through this one now.`
  );
  startPolling();
  return true;
}

// Persist both handles server-side (Lichess + chess.com) in one write and reflect them locally.
// Used by the first-run prompt, which offers both fields at once.
async function saveIdentity(lichess, chesscom) {
  appUsername = (lichess || "").trim();
  chesscomUsername = (chesscom || "").trim();
  $("lichess-user").placeholder = appUsername;
  $("chesscom-user").placeholder = chesscomUsername;
  try {
    await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: appUsername, chesscom_username: chesscomUsername }),
    });
  } catch (_) {}
}

// Persist the configured username server-side (unified identity) and reflect it locally.
async function saveUsername(username) {
  try {
    const response = await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username }),
    });
    if (!response.ok) return false;
    appUsername = username;
    $("lichess-user").placeholder = appUsername;
    return true;
  } catch {
    return false;
  }
}

// Infer which side `who` played in a Lichess game (same rule as renderHistory's lichess branch).
function sideForUser(game, who) {
  const w = (game.white || "").toLowerCase();
  const b = (game.black || "").toLowerCase();
  const me = (who || "").toLowerCase();
  return me && w === me ? "white" : me && b === me ? "black" : "auto";
}

async function autoOpenLatest(username, mode = "lichess") {
  const gen = navGen;
  const actions = userActions;
  const lichess = mode === "lichess";
  const label = lichess ? "Lichess" : "chess.com";
  $("route-message").textContent = `Loading ${username}'s most recent ${label} game…`;
  const q = new URLSearchParams({ username, max: "1" });
  let data;
  try {
    data = await fetch(`/api/${mode}/games?` + q.toString()).then((r) => r.json());
    if (gen !== navGen || actions !== userActions || modal()) return;
  } catch (_) {
    if (gen !== navGen || actions !== userActions || modal()) return;
    $("route-message").textContent = `Could not reach ${lichess ? "Lichess" : "Chess.com"} — pick a game from the Games panel.`;
    return;
  }
  if (data.error || !(data.games || []).length) {
    $("route-message").textContent = data.error
      ? data.error
      : `No ${label} games found for ${username} — pick one from the Games panel.`;
    return;
  }
  const g = data.games[0];
  openGame(g.pgn, sideForUser(g, username));
}

function showFirstRun(defaultUsername) {
  const overlay = $("firstrun");
  if (!overlay) return;
  $("firstrun-user").value = defaultUsername || "";
  $("firstrun-chesscom-user").value = chesscomUsername || "";
  showModal(overlay);
  $("firstrun-user").focus();
}

// --- progressive open: navigate the PGN immediately, swap in engine analysis when ready ----
// Build a provisional timeline from a PGN entirely client-side (chess.js), so the board is
// steppable the instant a game is opened — no engine, no win%/classifications yet (those arrive
// in phase 2). Shape matches the server timeline's navigation fields. Throws on an unparseable PGN.
function buildProvisionalTimeline(pgn) {
  const c = new Chess();
  c.loadPgn(pgn);
  const moves = c.history({ verbose: true });
  if (!moves.length) throw new Error("no moves");
  const nodes = moves.map((mv, i) => ({
    node: i,
    fen: mv.before,
    win_white: null,
    color: mv.color === "w" ? "white" : "black",
    move_number: Math.floor(i / 2) + 1,
    ply: i + 1,
    move_san: mv.san,
    move_uci: mv.from + mv.to + (mv.promotion || ""),
    best_uci: null,
    best_san: null,
    classification: null,
    mistake_index: null,
  }));
  const last = moves[moves.length - 1];
  nodes.push({
    node: moves.length,
    fen: last.after,
    win_white: null,
    color: c.turn() === "w" ? "white" : "black",
    move_number: Math.floor(moves.length / 2) + 1,
  });
  return nodes;
}

function setAnalyzingUI(on) {
  $("best-toggle").disabled = on; // engine pool is busy with the sweep
  $("threat-toggle").disabled = on;
  if (on) {
    bestArrowOn = false;
    $("best-toggle").checked = false;
    threatArrowOn = false;
    $("threat-toggle").checked = false;
  }
  const box = $("analysis-progress");
  if (box) box.hidden = !on;
  if (on) renderProgress(null); // start indeterminate until the first status arrives
}

// Render the sweep progress bar over the win graph. `st` is the /analysis-status payload (or null
// for the initial indeterminate state). We show a measured fill + ETA once the job reports a stable
// per-ply rate (eta_seconds), and an indeterminate shimmer before that (engine pool warming up).
function renderProgress(st) {
  const fill = $("analysis-progress-fill");
  const label = $("analysis-progress-label");
  if (!fill || !label) return;
  // Multi-game batch: prefix the per-game bar with "Game k of N".
  const multi = st && (st.total_games || 1) > 1;
  const prefix = multi ? `Game ${st.current_game} of ${st.total_games} · ` : "";
  const done = st && st.total ? st.done : 0;
  const total = st && st.total ? st.total : 0;
  const eta = st ? st.eta_seconds : null;
  if (!total || eta == null) {
    fill.classList.add("indeterminate");
    label.textContent = `${prefix}Analyzing… estimating time`;
    return;
  }
  fill.classList.remove("indeterminate");
  const pct = Math.max(0, Math.min(100, Math.round((done / total) * 100)));
  fill.style.width = pct + "%";
  const secs = Math.max(1, Math.round(eta));
  label.textContent = `${prefix}Analyzing… ${pct}% · ~${secs}s left`;
}

// Set up the board to navigate a PGN immediately (provisional timeline, no engine yet) and reset
// per-game UI state. Shared by single-game opens and the first game of a batch upload.
function beginProvisional(pgn, side, metaText) {
  const landing = pendingLanding;
  pendingLanding = false;
  if (!landing) {
    pendingGotoPly = null;
    pendingPractice = false;
  }
  navigate("review", { game: reviewId(pgn), side: side || "auto", node: pendingGotoPly,
    practice: pendingPractice, open: true, prepared: !!landing });
  $("workspace").style.visibility = pendingPractice ? "hidden" : "";
  $("workspace").inert = pendingPractice;
  $("chat-send").disabled = false;
  $("route-message").textContent = "";
  $("note").hidden = true;
  $("today-return").hidden = true;
  $("today-review-retry").hidden = true;
  liveReview = null;
  analyzing = true;
  provisionalMoved = false;
  practicing = false;
  revealAnswer();
  currentMistake = -1;
  anchorNode = 0;
  mistakes = [];
  currentPgn = pgn; // enable "Review other side" immediately; names fill in at phase-2
  gameWhite = "";
  gameBlack = "";
  currentPrompt = "";
  renderComment(null);
  $("verdict").innerHTML = "";
  setAnalyzingUI(true);
  renderMistakeList();
  $("time-usage").hidden = true;
  $("scoreboard").hidden = true; // stale until the new game's stats land in phase-2
  quickSummaryHasText = false;
  quickSummaryUserExpanded = false;
  $("coach").hidden = true;
  $("coach-toggle").hidden = true;
  // Clear the chat panel for the new game; its prior in-memory transcript (if any) is restored
  // in onAnalysisReady once the session is loaded. chatSession is reset so we don't thread the
  // previous game's conversation into this one. Bumping chatGen invalidates any in-flight
  // restoreChat from the game we're leaving, so a late response can't repopulate this panel.
  chatGen++;
  $("chat-messages").innerHTML = "";
  chatSession = null;

  let prov = null;
  try {
    prov = buildProvisionalTimeline(pgn);
  } catch (_) {
    prov = null; // unparseable PGN -> fall back to a blocking spinner (phase-2 still works)
  }
  // Pull names + the source-site URL straight from the PGN headers so the header line (names + ↗
  // link) is populated during analysis too, not only once phase-2 lands.
  const hdr = pgnHeaders(pgn);
  currentGameUrl = hdr.url || null;
  if (prov && prov.length >= 2) {
    timeline = prov;
    player = side === "white" || side === "black" ? side : "white";
    orient = player;
    applyEvalBarTheme();
    renderMoveList(); // provisional notation: navigable immediately, glyphs fill in later
    gotoNode(0);
    provisionalMoved = false;
    const tail = metaText || "analyzing… you can step through the moves now (← / →)";
    setGameMeta(hdr.white, hdr.black, currentGameUrl, ` — ${tail}`);
  } else {
    timeline = [];
    renderMoveList();
    $("game-meta").textContent = "Analyzing…";
    $("workspace").inert = true;
    $("workspace").style.visibility = "hidden";
    $("route-message").textContent = "Analyzing…";
  }
  updateFlipReviewButton(); // side is known now; names fill in at phase-2
}

// Show/label the "Review other side" button for the loaded game (hidden until a game is open).
// It re-analyses the SAME game from the opponent's perspective — a separate history record
// (keyed by reviewed_side, so it never collides with the side already analysed).
function updateFlipReviewButton() {
  const btn = $("flip-review");
  if (!btn) return;
  if (!currentPgn || !timeline.length) {
    btn.hidden = true;
    return;
  }
  const otherColor = player === "white" ? "black" : "white";
  const name = otherColor === "white" ? gameWhite : gameBlack;
  const label = name && name !== "?" ? name : otherColor === "white" ? "White" : "Black";
  btn.textContent = `↺ Review ${label}'s side`;
  btn.hidden = false;
}

// Re-open the current game reviewing the opponent (the wrong side may have been auto-picked).
function reviewOtherSide() {
  if (!currentPgn) return;
  openGame(currentPgn, player === "white" ? "black" : "white");
}

async function openGame(pgn, side) {
  batchInfo = null; // a single open is not a batch
  beginProvisional(pgn, side);
  const gen = navGen;
  // AWAIT the POST: jobs.start switches the server's session/job synchronously, so by the time it
  // returns the status reflects THIS game. Polling before that could observe the *previous* game's
  // lingering "ready" and load the wrong session (showing its chat/board). On a cache hit the server
  // is already "ready", so we skip polling and render immediately.
  let st = null;
  try {
    st = await sessionRequest(gen, () => fetch("/api/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pgn, player: side || "auto" }),
    }).then((r) => r.json()));
  } catch (_) {}
  if (gen !== navGen) return;
  if (!st?.status) return onAnalysisError(st?.error || "Could not start analysis.");
  if (st.status === "ready") { onAnalysisReady(); return; }
  if (st.status === "error") { onAnalysisError(st.error); return; }
  startPolling();
}

export async function openGameAt(gameId, side, node, { practice = false } = {}) {
  const gen = ++navGen;
  const card = puzzleGen;
  const opener = openingsMode && $("openings-body").querySelector(`[data-key="${CSS.escape(focusKey)}"]`);
  if (openingsMode) restoring = false;
  let games = [];
  try {
    games = (await fetch("/api/history").then((r) => r.json())).games || [];
  } catch (_) {}
  if (gen !== navGen || card !== puzzleGen || (opener && !opener.isConnected)) return true;
  const row = games.find((r) => r.game_id === gameId && r.reviewed_side === side && r.has_pgn && r.pgn);
  if (!row) return false;
  if (opener) focusKey = opener.dataset.key;
  remember();
  pendingGotoPly = node;
  pendingPractice = practice;
  await setActivity("analyze");
  if (gen !== navGen) return true;
  pendingLanding = true;
  openGame(row.pgn, row.reviewed_side);
  return true;
}

// Analyze a multi-game PGN (e.g. a Chess.com export): the backend splits + analyzes each game in
// the background and records them to "My games"; we show the first game while the rest run.
async function openBatch(pgnText, side, username) {
  const gen = sourceIntent("Starting batch analysis…");
  let res;
  try {
    res = await sessionRequest(gen, () => fetch("/api/analyze-batch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pgn: pgnText, player: side || "auto", username: username || "" }),
    }).then((r) => r.json()));
    if (gen !== navGen) return;
  } catch (_) {
    if (gen !== navGen) return;
    $("history-status").textContent = "Could not start analysis.";
    return;
  }
  if (res?.error || !res?.total_games || !res.first_pgn) {
    $("history-status").textContent = res?.error || "No valid games found in that PGN.";
    return;
  }
  batchInfo = { total: res.total_games, self_handle: res.self_handle, lastDone: -1 };
  const who = res.self_handle ? ` as ${res.self_handle}` : "";
  $("history-status").textContent = `Analyzing ${res.total_games} games${who} → they'll appear in My games.`;
  beginProvisional(res.first_pgn, res.first_side, `Analyzing game 1 of ${res.total_games}…`);
  startPolling();
}

function watchBackground(version) {
  if (version !== sessionGen || pollTimer) return;
  startPolling(-1);
}

function startPolling(gen = navGen) {
  const version = sessionGen;
  let fetching = false;
  stopPolling();
  pollTimer = setInterval(async () => {
    if (fetching) return;
    fetching = true;
    let st;
    try {
      st = await fetch("/api/analysis-status").then((r) => r.json());
    } catch (_) {
      st = { status: "error", error: "Could not check analysis." };
    }
    fetching = false;
    if (version !== sessionGen) return;
    if (!st?.status || st.status === "idle") st = { status: "error", error: "Analysis is no longer active." };
    if (gen !== navGen) {
      if (st.status === "ready" || st.status === "error") {
        stopPolling();
        loadHistory();
        refreshReturn(version);
      }
      return;
    }
    // Batch: surface each finished game in "My games" as it lands.
    if (batchInfo && st.done_games != null && st.done_games !== batchInfo.lastDone) {
      batchInfo.lastDone = st.done_games;
      if (historyMode === "normal") loadHistory();
    }
    if (st.status === "ready") {
      stopPolling();
      onAnalysisReady();
    } else if (st.status === "error" && (!batchInfo || (st.total_games || 1) === 1)) {
      // A single-game failure is terminal; in a batch we keep going (error is just the last note).
      stopPolling();
      onAnalysisError(st.error);
    } else {
      renderProgress(st); // pending: advance the bar / ETA
    }
  }, 800);
}
function stopPolling() {
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = null;
}

async function refreshReturn(version) {
  const session = await fetch("/api/session").then(r => r.ok ? r.json() : null).catch(() => null);
  if (version !== sessionGen || route.kind === "review") return;
  const failed = !session?.empty && !session?.pgn;
  $("today-review-retry").hidden = !failed;
  if (failed) return;
  if (session.empty) liveReview = null;
  else if (liveReview?.game !== reviewId(session.pgn) || liveReview.side !== session.player) {
    liveReview = { game: reviewId(session.pgn), side: session.player };
  }
  $("today-return").hidden = !liveReview;
  return session;
}

async function onAnalysisReady(gen = navGen, cursor, restore = false) {
  let loaded;
  try {
    loaded = await loadAll(gen, restore);
  } catch {
    if (gen === navGen) onAnalysisError("Could not load review.", () => onAnalysisReady(gen, cursor, restore));
    return;
  }
  if (gen !== navGen || !loaded) {
    if (gen !== navGen && !restore) {
      loadHistory();
      refreshReturn(sessionGen);
    }
    return;
  }
  const { session, prevCur } = loaded;
  if (!restore && provisionalMoved && !pendingPractice) pendingGotoPly = null;
  $("chat-send").disabled = false;
  $("chat-messages").replaceChildren();
  chatSession = null;
  if (cursor) {
    orient = cursor.orient;
    applyEvalBarTheme();
    currentMistake = mistakes[cursor.currentMistake]?.node_index === cursor.anchorNode ? cursor.currentMistake : -1;
    anchorNode = clamp(cursor.anchorNode, 0, timeline.length - 1);
    pendingGotoPly = cursor.hidden >= 0 ? cursor.hidden : cursor.cur;
    pendingPractice = cursor.hidden >= 0;
    document.querySelectorAll(".reading details").forEach((el, i) => { el.open = !!cursor.disclosures?.[i]; });
    if ($("movelist").classList.contains("expanded") !== cursor.expanded) toggleMoveList();
  }
  // "Replay in full game" from a mistake puzzle wins: land on the exact position of the mistake.
  if (pendingGotoPly != null) {
    const node = clamp(pendingGotoPly, 0, timeline.length - 1);
    pendingGotoPly = null;
    practicing = pendingPractice;
    pendingPractice = false;
    if (practicing) {
      bestArrowOn = false;
      threatArrowOn = false;
      $("best-toggle").checked = false;
      $("threat-toggle").checked = false;
      hideAnswerAt(node);
    }
    const at = mistakes.findIndex((m) => m.node_index === node);
    if (at >= 0 && (!cursor || node === cursor.anchorNode)) await selectMistake(at);
    else {
      if (!cursor) anchorNode = node;
      gotoNode(node);
      if (currentMistake >= 0) {
        $("mistakes").children[currentMistake].classList.add("active");
        renderComment(mistakes[currentMistake]);
      }
    }
  }
  // Keep the user where they were navigating; if they hadn't moved, jump to the first coach note, else the first mistake.
  else if ((restore || !provisionalMoved) && (coachNotes.length || mistakes.length)) {
    const at = restore && mistakes[session.current_index] ? session.current_index : 0;
    if (at || !coachNotes.length) await selectMistake(at);
    else {
      anchorNode = coachNotes[0].ply - 1;
      await visitCoachNote(coachNotes[0]);
    }
  } else gotoNode(clamp(prevCur, 0, timeline.length - 1));
  if (gen !== navGen) return;
  $("workspace").inert = false;
  $("workspace").style.visibility = "";
  $("route-message").textContent = "";
  provisionalMoved = false;
  stampCursor();
  restoreChat(); // repopulate this game's in-memory Q&A (if we've chatted about it this session)
  prepareCoachAI(session); // timeline is set now → show saved summary, auto-generate, or offer button
  if (restore) {
    const state = entries.get(route.id);
    if (isPhone() && coachNoteOpen()) state.y = 0;
    finishEntry(gen, state);
    return;
  }
  if (batchInfo) {
    // Whole upload done: surface every game in "My games".
    const n = batchInfo.total;
    const who = batchInfo.self_handle ? ` as ${batchInfo.self_handle}` : "";
    batchInfo = null;
    loadHistory(`Analyzed ${n} game${n === 1 ? "" : "s"}${who}.`);
  } else {
    loadHistory(); // the just-analyzed game now appears in the list
  }
}

function onAnalysisError(msg, reload) {
  restoring = false;
  const message = $("route-message");
  message.textContent = (msg || "Analysis failed.") + " ";
  const retry = document.createElement("button");
  retry.textContent = "Retry";
  retry.onclick = () => {
    message.replaceChildren();
    if (reload) reload();
    else if (currentPgn) {
      pendingLanding = route.node != null;
      pendingPractice = route.practice;
      pendingGotoPly = route.node;
      openGame(currentPgn, route.side);
    }
  };
  message.append(retry);
  analyzing = false;
  setAnalyzingUI(false);
  renderGraph();
  $("game-meta").textContent = "Analysis failed — you can still step through the moves.";
}

// --- history / lichess panel ---------------------------------------------
// `resetPaging` collapses back to the first page + scrolls to top; callers pass it only on a
// genuine identity change. The default preserves how far the user paged/scrolled, so refreshing
// the list after opening/analyzing a game doesn't force them to press "Show more" and re-scroll
// to find an older game they were looking at.
async function loadHistory(doneMsg, { resetPaging = false } = {}) {
  const seq = ++historyGen;
  const timeClass = $("insights-class").value;
  if (historyMode === "normal" && !historyGames.length) $("history-status").textContent = "Loading…";
  let data;
  try {
    data = await fetch(`/api/history?time_class=${encodeURIComponent(timeClass)}`).then(r => r.ok ? r.json() : null);
    if (data?.error || !Array.isArray(data?.games)) throw new Error("Invalid history");
  } catch (_) {
    if (seq !== historyGen) return;
    renderTodayProgress(null);
    renderRecent(true);
    historyMessage = "Could not load history. Select My games to retry.";
    if (historyMode === "normal") $("history-status").textContent = historyMessage;
    return;
  }
  if (seq !== historyGen) return;
  myPlayerId = data.player_id || "";
  historyGames = data.games || [];
  if (timeClass === $("insights-class").value) renderTodayProgress(data.day);
  refreshDrillSource();
  if (resetPaging) {
    historyCount = HISTORY_PAGE;
  } else {
    // Keep the current page count (clamped to the list) so an expanded list stays expanded.
    historyCount = Math.min(Math.max(historyCount, HISTORY_PAGE), Math.max(historyGames.length, HISTORY_PAGE));
  }
  renderRecent();
  historyMessage = historyGames.length ? doneMsg || "" : "No analyzed games yet. Choose a source or paste a PGN.";
  if (historyMode === "normal") renderMyGames();
  if (route.kind === "games") loadInsights();
}

function renderMyGames() {
  $("history-status").textContent = historyMessage;
  const remaining = historyGames.length - historyCount;
  renderHistory(historyGames.slice(0, historyCount), "normal", "", remaining > 0 && {
    label: `Show more (${remaining})`,
    load() {
      historyCount += HISTORY_PAGE;
      renderMyGames();
    },
  });
}

function sourceFeedback(message) {
  sourceMessage = message;
  $("history-status").textContent = message;
}

function placeHistoryStatus(after) {
  const status = $("history-status");
  if (after) after.after(status);
  else if (status.closest("li")) $("history-list").before(status);
  return status;
}

function sourceIntent(message = "", after) {
  restoring = false;
  sourceMessage = "";
  const status = placeHistoryStatus(after);
  status.textContent = message;
  return ++navGen;
}

let remoteRows;
function clearSourceRows() {
  remoteRows = null;
  supabaseGames = [];
  supabaseTotal = 0;
  $("history-list").replaceChildren();
}

function renderRemote(data) {
  remoteRows = data;
  const { games, who, mode, count } = data;
  renderHistory(games, mode, who, games.length >= count && {
    label: "Load more",
    load: () => loadRemote(mode, who, count + LICHESS_PAGE),
  });
}

async function loadSourcePage(mode, label, query, append, render) {
  const pager = append && $("history-list").querySelector(".load-more");
  const gen = sourceIntent(`Loading from ${label}…`, pager);
  if (!append) clearSourceRows();
  let data;
  try {
    data = await fetch(`/api/${mode}/games?` + query).then(r => r.json());
  } catch {}
  if (gen !== navGen) return;
  if (data?.error || !Array.isArray(data?.games)) {
    sourceFeedback(data?.error || `Could not reach ${label}. Try again.`);
    return;
  }
  placeHistoryStatus().textContent = "";
  render(data);
}

function providerHandle(username, account) {
  const handle = username.trim().toLowerCase();
  return !handle || handle === "me" ? account.toLowerCase() : handle;
}

function loadRemote(mode, username, count = LICHESS_PAGE) {
  const lichess = mode === "lichess";
  const q = new URLSearchParams();
  if (username) q.set("username", username);
  q.set("max", String(count));
  const who = providerHandle(username, lichess ? appUsername : chesscomUsername);
  if (lichess) reflectSetAsMe();
  return loadSourcePage(mode, lichess ? "Lichess" : "Chess.com", q, count > LICHESS_PAGE, data => {
    renderRemote({ games: data.games, who, mode, count });
    sourceFeedback(data.games.length ? "" : "No games found.");
  });
}

function loadLichess(username) {
  return loadRemote("lichess", username);
}

function loadChesscom(username) {
  return loadRemote("chesscom", username);
}

function loadSupabase(append = false) {
  const q = new URLSearchParams();
  for (const [key, id] of SUPABASE_FILTERS) {
    const value = $(id).value.trim();
    if (value) q.set(key, value);
  }
  q.set("limit", String(SUPABASE_PAGE));
  q.set("offset", String(append ? supabaseGames.length : 0));
  return loadSourcePage("supabase", "Supabase", q, append, data => {
    supabaseGames = supabaseGames.concat(data.games);
    supabaseTotal = data.total || 0;
    renderSupabaseGames();
    sourceFeedback(supabaseGames.length ? "" : "No games match these filters.");
  });
}

function renderSupabaseGames() {
  const remaining = supabaseTotal - supabaseGames.length;
  renderHistory(supabaseGames, "supabase", "", remaining > 0 && {
    label: `Show more (${remaining})`,
    load: () => loadSupabase(true),
  });
}

async function openSupabaseGame(gameId, row) {
  const gen = sourceIntent("Opening from Supabase…", row);
  let res;
  try {
    res = await sessionRequest(gen, () => fetch("/api/supabase/open", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ game_id: gameId }),
    }).then((r) => r.json()));
    if (gen !== navGen) return;
  } catch (_) {
    if (gen !== navGen) return;
    $("history-status").textContent = "Could not reach Supabase.";
    return;
  }
  if (res?.error || typeof res?.analysed !== "boolean" || (res.analysed && !res.pgn)) {
    $("history-status").textContent = res?.error || "Could not open this game.";
    return;
  }
  if (!res.analysed) {
    showNotAnalysed(res.pgn, res.side);
    return;
  }
  $("history-status").textContent = "";
  batchInfo = null;
  stopPolling();
  closeHistoryDrawer();
  beginProvisional(res.pgn, res.side);
  onAnalysisReady();
}

function showNotAnalysed(pgn, side) {
  const status = $("history-status");
  status.textContent = "Not analysed yet. " + (pgn ? "" : "No PGN available for this game.");
  if (!pgn) return;
  const row = status.previousElementSibling;
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "set-as-me";
  btn.textContent = "Analyze";
  btn.addEventListener("click", () => {
    focusKey = row.dataset.key;
    status.textContent = "";
    openGame(pgn, side);
  });
  status.appendChild(btn);
  if (focusKey === row.dataset.key && !modal()) btn.focus();
}

const resultClass = (r) => (r === "win" ? "win" : r === "loss" ? "loss" : r === "draw" ? "draw" : "");
function remoteResult(result, side) {
  if (result === "1/2-1/2") return "draw";
  if (side === "auto" || !["1-0", "0-1"].includes(result)) return "";
  return (result === "1-0") === (side === "white") ? "win" : "loss";
}

function historyRow(g, mode, who) {
  const local = mode === "normal";
  const cloud = mode === "supabase";
  const side = local ? g.reviewed_side : cloud ? g.color : sideForUser(g, who);
  const color = side === "white" ? "White" : side === "black" ? "Black" : "";
  const mine = local && (g.is_me || (myPlayerId && g.player_id === myPlayerId));
  const title = cloud ? g.opponent : !color ? `${g.white || "?"} vs ${g.black || "?"}` :
    side === "white" ? g.black : g.white;
  const result = local ? resultClass(g.player_result) : cloud ? resultClass(g.result) : remoteResult(g.result, side);
  const speed = cloud ? g.time_class : g.speed;
  const date = cloud ? g.played_at?.slice(0, 10) : g.date;
  const line = parts => parts.filter(Boolean).join(" · ");
  const tc = timeControl(g.pgn);
  const cloudTime = cloud && !tc && formatTimeControl(g.time_control);
  const meta = line([mine && color ? "You as " + color : color, tc, speed !== "unknown" && speed, date]);
  const compact = line([color, tc || cloudTime, shortGameDate(date)]);
  const details = [];
  if (g.accuracy != null) details.push(`${g.accuracy}% accuracy`);
  const blunders = g.counts?.blunder;
  if (blunders) details.push(`${blunders} blunder${blunders === 1 ? "" : "s"}`);
  if (cloud && !g.has_session) details.push("Not analysed yet");
  if (!local && !cloud && !result && g.result && g.result !== "*") details.push(g.result);

  const disabled = !cloud && (!g.pgn || (local && !g.has_pgn));
  const li = document.createElement("li");
  if (mine) li.className = "mine";
  const row = document.createElement(disabled ? "div" : "button");
  row.className = "game";
  row.innerHTML =
    (color ? `<span class="disk ${side}" aria-hidden="true"></span>` : "") +
    `<span class="opponent"><strong>${escapeHtml(title || "Opponent")}</strong></span>`;
  const opponent = row.querySelector(".opponent");
  const addSpan = (parent, className, text) => {
    const span = document.createElement("span");
    span.className = className;
    span.textContent = text;
    parent.append(span);
    return span;
  };
  if (meta || cloudTime) {
    const full = addSpan(opponent, "meta full-meta", meta);
    if (cloudTime) addSpan(full, "mobile", (meta ? " · " : "") + cloudTime);
  }
  if (!disabled && compact) {
    addSpan(opponent, "meta mobile", compact).setAttribute("aria-hidden", "true");
  }
  if (g.opening || details.length) {
    const description = addSpan(opponent, "meta game-details", "");
    if (g.opening) addSpan(description, "opening", g.opening);
    if (details.length) addSpan(description, "summary", (g.opening ? " · " : "") + line(details));
  }
  if (result) addSpan(row, "result " + result, result[0].toUpperCase() + result.slice(1));
  if (disabled) {
    row.classList.add("unavailable");
    addSpan(opponent, "reason", local
      ? "No PGN was saved. Import the game again to review it."
      : "No PGN available for this game.");
  } else {
    row.type = "button";
    row.dataset.key = mode + "-" + (g.game_id || reviewId(g.pgn || title)) + "-" + side;
    row.insertAdjacentHTML("beforeend", '<span class="chevron" aria-hidden="true">›</span>');
    row.addEventListener("click", () => {
      if (cloud) openSupabaseGame(g.game_id, row);
      else openGame(g.pgn, side);
    });
  }
  li.append(row);
  return li;
}

function renderHistory(games, mode, who, more) {
  const list = $("history-list");
  const active = list.contains(document.activeElement) ? document.activeElement : null;
  const previous = list.childElementCount - 1;
  list.replaceChildren(...games.map(g => historyRow(g, mode, who)));
  if (more) {
    const li = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "load-more";
    button.dataset.key = mode + "-more";
    button.textContent = more.label;
    button.addEventListener("click", () => {
      button.focus({ preventScroll: true });
      more.load();
    });
    li.append(button);
    list.append(li);
  }
  if (!active) return;
  const buttons = [...list.querySelectorAll("button")];
  if (active.classList.contains("load-more")) {
    const next = [...list.children].slice(previous).find(li => li.firstElementChild.matches("button"));
    (next?.firstElementChild || buttons.at(-1))?.focus();
  } else {
    buttons.find(button => button.dataset.key === active.dataset.key)?.focus({ preventScroll: true });
  }
}

// Build a small "open this game on the source site" ↗ anchor (Lichess / Chess.com), or null if
// there's no usable URL. Opens in a new tab; stops click-propagation so it never triggers a
// surrounding row/handler.
function gameLink(url, className) {
  if (!url || !/^https?:\/\//i.test(url)) return null;
  let host = "the source site";
  try {
    host = new URL(url).hostname.replace(/^www\./, "");
  } catch (_) {}
  const a = document.createElement("a");
  a.className = className || "game-open";
  a.href = url;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  a.textContent = "↗";
  a.title = `Open this game on ${host}`;
  a.setAttribute("aria-label", `Open this game on ${host}`);
  a.addEventListener("click", (e) => e.stopPropagation());
  return a;
}

// Render the board-header line: "White vs Black" + an optional ↗ source-site link + a details tail.
// Built via DOM (not innerHTML) so the URL/names can't break out of an attribute or inject markup.
function setGameMeta(white, black, url, tail) {
  const gm = $("game-meta");
  if (!gm) return;
  gm.textContent = "";
  const names = document.createElement("span");
  names.textContent = `${white || "White"} vs ${black || "Black"}`;
  gm.appendChild(names);
  const link = gameLink(url, "meta-open");
  if (link) gm.appendChild(link);
  if (tail) gm.appendChild(document.createTextNode(tail));
}

// The original game's URL from PGN Site/Link headers (mirrors history.game_url_from_headers).
function gameUrlFromHeaders(h) {
  for (const k of ["Site", "Link"]) {
    const v = (h && h[k] != null ? String(h[k]) : "").trim();
    if (/^https?:\/\//i.test(v)) return v;
  }
  return null;
}

// Parse just the White/Black/URL out of a PGN's headers (chess.js), best-effort.
function pgnHeaders(pgn) {
  try {
    const c = new Chess();
    c.loadPgn(pgn);
    const h = c.header();
    return { white: h.White, black: h.Black, url: gameUrlFromHeaders(h) };
  } catch (_) {
    return {};
  }
}

// Just the tab chrome (active button + which form/list is shown), no data fetch.
function activateTab(mode) {
  historyMode = mode;
  clearChesscomHint(); // leaving/returning to a tab resets the rapid-refresh detector
  const list = $("history-list");
  placeHistoryStatus();
  clearSourceRows();
  sourceFeedback("");
  const titles = {
    normal: "My games", lichess: "Lichess games", chesscom: "Chess.com games",
    paste: "Paste PGN", supabase: "Cloud games",
  };
  for (const key of Object.keys(titles)) {
    const button = $("mode-" + key);
    button.classList.toggle("active", key === mode);
    button.setAttribute("aria-pressed", String(key === mode));
    if (key !== "normal") $(key + "-form").hidden = key !== mode;
  }
  $("library-title").textContent = titles[mode];
  list.hidden = mode === "paste";
}

// Update the "Set as my account" button to reflect whether `who` (lowercased) is already you.
function reflectSetAsMe() {
  const btn = $("set-as-me");
  const who = providerHandle($("lichess-user").value, appUsername);
  const isMe = !!who && appUsername.toLowerCase() === who;
  btn.disabled = !who || isMe;
  btn.textContent = isMe ? "✓ This is your account" : "Set as my account";
}

// --- settings panel ------------------------------------------------------
// "Coaching memory" is a friendly single-choice front for the two profile windows
// (profile_recent + profile_lifetime). Each preset sets both at once.
const PROFILE_PRESETS = {
  balanced: {
    recent: "100", lifetime: "all",
    hint: "Coaches on your last 100 games for current form, plus your whole history for long-term patterns.",
  },
  recent: {
    recent: "100", lifetime: "0",
    hint: "Focuses only on your last 100 games; older games are ignored.",
  },
  all: {
    recent: "0", lifetime: "all",
    hint: "Weighs every game you've played equally, recent or old.",
  },
};

// The two Advanced number fields are the source of truth; the dropdown is a convenience that
// fills them. Match the current field values to a preset (or "custom" for any other combination).
function profileModeFromFields() {
  const r = $("set-recent").value.trim();
  const l = $("set-lifetime").value.trim().toLowerCase() || "all"; // blank lifetime == "all"
  for (const [mode, p] of Object.entries(PROFILE_PRESETS)) {
    if (r === p.recent && l === p.lifetime) return mode;
  }
  return "custom";
}

// Picking a named preset writes its windows into the Advanced fields.
function applyProfilePreset() {
  const p = PROFILE_PRESETS[$("set-profile-mode").value];
  if (p) {
    $("set-recent").value = p.recent;
    $("set-lifetime").value = p.lifetime;
  }
  updateProfileHint();
}

// Editing a window by hand flips the dropdown to the matching preset (or "Custom").
function syncProfileModeFromFields() {
  $("set-profile-mode").value = profileModeFromFields();
  updateProfileHint();
}

function updateProfileHint() {
  const mode = $("set-profile-mode").value;
  $("set-profile-hint").textContent = PROFILE_PRESETS[mode]
    ? PROFILE_PRESETS[mode].hint
    : "Using your own window sizes from the fields below.";
}

// Mistake sensitivity: a checkbox auto-scales it to each game's PGN rating (default on). Unchecking
// reveals a slider whose value is a representative Elo (stored as `player_elo`; blank = Auto). The
// tier label tracks the same casual/intermediate/advanced/master bands the backend tunes against.
const SKILL_DEFAULT_ELO = "1200"; // where the slider starts when first switching to manual

// Named levels along the slider. Each entry is [minimum Elo, label]; the label shown is the highest
// tier whose minimum the value has reached. Anchors: Beginner 400, Intermediate 1200, Advanced 1800,
// Master 2300, with in-between levels so every slider stop reads as a recognisable strength.
const SKILL_TIERS = [
  [400, "Beginner"],
  [700, "Novice"],
  [1000, "Casual"],
  [1200, "Intermediate"],
  [1500, "Club player"],
  [1800, "Advanced"],
  [2100, "Expert"],
  [2300, "Master"],
];

function eloTier(elo) {
  let label = SKILL_TIERS[0][1];
  for (const [min, name] of SKILL_TIERS) {
    if (elo >= min) label = name;
  }
  return label;
}

// Show/hide the "how many recent games to check" field to match the auto-sync checkbox.
function updateChesscomSyncUI() {
  $("chesscom-sync-max-field").hidden = !$("set-chesscom-sync").checked;
}

// The warning text is static in index.html; once the box is checked, append where the board will
// be reachable so the user knows exactly what to type on their phone.
function updateLanHint() {
  const host = settingsLanIp || "<this computer's LAN IP>";
  $("set-lan-connect").textContent = $("set-lan-access").checked
    ? `Once restarted, on a phone or tablet on the same Wi-Fi scan the QR code under 📱 Phone at the top (the board is at http://${host}:${settingsWebPort}, but other devices must scan the code to pair first).`
    : "";
}

// The "Send key as" picker only matters once there's a key to send (a local server needs none),
// so keep it out of the way until the key field has something in it.
function updateLlmKeyUI() {
  const hasKey = llmKeyHidden || !!$("set-local-llm-key").value.trim();
  $("set-llm-key-header-row").hidden = !hasKey;
}

// Three backends can answer the "why?" chat, so spell out which one the current fields select
// (the custom URL wins over an API key, matching claude_bridge._byo_backend).
function updateAiBackendHint() {
  const url = $("set-local-llm-url").value.trim();
  const key = anthropicKeyHidden || !!$("set-anthropic-key").value.trim();
  const el = $("set-ai-backend");
  if (!el) return;
  if (url) {
    el.textContent = key
      ? "Now using: your own model at the URL above. It takes precedence — clear the URL to use the Claude API key instead."
      : "Now using: your own model at the URL above.";
  } else if (key) {
    el.textContent = "Now using: the Anthropic API with your key (billed per token).";
  } else {
    el.textContent = "Now using: your Claude subscription via the `claude` CLI (no extra cost).";
  }
}

// Show/hide the slider to match the checkbox and refresh the readout.
function updateSkillUI() {
  const auto = $("set-skill-auto").checked;
  $("skill-manual").hidden = auto;
  if (!auto) {
    const elo = parseInt($("set-elo").value, 10);
    $("set-elo-label").textContent = `${eloTier(elo)} · ~${elo} Elo`;
  }
}

let dialogOpener;
let dialogGen = 0;

function modal() {
  return document.querySelector(".firstrun-overlay:not([hidden])");
}

function showModal(dialog) {
  dialogOpener = document.activeElement;
  dialog.hidden = false;
  for (const el of document.querySelectorAll("body > :is(main,nav,.setup-banner)")) el.inert = true;
  dialog.querySelector("button, input").focus();
}

function closeModal() {
  dialogGen++;
  const dialog = modal();
  if (!dialog) return;
  dialog.hidden = true;
  for (const el of document.querySelectorAll("body > :is(main,nav,.setup-banner)")) el.inert = false;
  const opener = dialogOpener?.getClientRects().length ? dialogOpener : $("settings-toggle");
  opener.focus({ preventScroll: true });
}

async function openSettings() {
  const token = ++dialogGen;
  $("settings-status").textContent = "";
  let data;
  try {
    data = await fetch("/api/settings").then((r) => r.json());
  } catch (_) {
    $("settings-status").textContent = "Could not load settings.";
    if (token === dialogGen) showModal($("settings"));
    return;
  }
  if (token !== dialogGen) return;
  const s = data.settings || {};
  $("set-username").value = s.username || "";
  $("set-chesscom").value = s.chesscom_username || "";
  $("set-chesscom-sync").checked = s.chesscom_sync !== false; // auto-sync new games (default on)
  $("set-chesscom-sync-max").value = s.chesscom_sync_max || "5";
  updateChesscomSyncUI();
  $("set-aliases").value = s.aliases || "";
  $("set-token").value = s.lichess_token || "";
  // Opened from another device: the saved token isn't sent here, and a blank field keeps it.
  $("set-token").placeholder = data.lichess_token_hidden
    ? "saved (hidden on other devices)"
    : "for higher rate limits";
  // Coaching memory: load the raw windows into the Advanced fields, then point the
  // dropdown at whichever preset they match (or "Custom" for any other combination).
  $("set-recent").value = s.profile_recent || "";
  $("set-lifetime").value = s.profile_lifetime || "";
  syncProfileModeFromFields();
  // Mistake sensitivity: a stored rating means manual (slider shown); blank means auto-scale.
  const elo = (s.player_elo || "").trim();
  $("set-skill-auto").checked = !elo;
  $("set-elo").value = elo || SKILL_DEFAULT_ELO;
  updateSkillUI();
  const lan = (s.web_host || "").trim().toLowerCase();
  $("set-lan-access").checked = !["", "127.0.0.1", "localhost", "::1"].includes(lan);
  initialLanAccess = $("set-lan-access").checked;
  settingsWebPort = data.web_port || settingsWebPort;
  settingsLanIp = data.lan_ip || null;
  updateLanHint();
  $("set-stockfish").value = s.stockfish_path || "";
  $("set-local-llm-url").value = s.local_llm_base_url || "";
  $("set-local-llm-model").value = s.local_llm_model || "";
  $("set-local-llm-key").value = s.local_llm_api_key || "";
  // Same deal as the Lichess token: a saved key isn't sent to other devices, and a blank field
  // there keeps it. Locally, blank really means "no key" (a local server needs none).
  llmKeyHidden = !!data.local_llm_api_key_hidden;
  $("set-local-llm-key").placeholder = llmKeyHidden
    ? "saved (hidden on other devices)"
    : "only for hosted providers (a local server needs none)";
  const keyHeader = (s.local_llm_api_key_header || "").trim();
  const keySel = $("set-local-llm-key-header");
  // A custom header name (set via env or a hand-edited settings.json) isn't one of the presets;
  // add it as an option so saving from the panel round-trips it instead of silently dropping it.
  if (keyHeader && !Array.from(keySel.options).some((o) => o.value === keyHeader)) {
    keySel.add(new Option(`${keyHeader} (custom)`, keyHeader));
  }
  keySel.value = keyHeader;
  updateLlmKeyUI();
  anthropicKeyHidden = !!data.anthropic_api_key_hidden;
  $("set-anthropic-key").value = s.anthropic_api_key || "";
  $("set-anthropic-key").placeholder = anthropicKeyHidden
    ? "saved (hidden on other devices)"
    : "sk-ant-…";
  const modelSel = $("set-anthropic-model");
  const storedModel = (s.anthropic_model || "").trim() || "claude-opus-5";
  // A model set by hand (env / settings.json) may not be one of the listed options: keep it rather
  // than silently switching the user to the default on the next save.
  if (!Array.from(modelSel.options).some((o) => o.value === storedModel)) {
    modelSel.add(new Option(`${storedModel} (custom)`, storedModel));
  }
  modelSel.value = storedModel;
  updateAiBackendHint();
  // About tab: version, where the data lives, and a clean slate for the update check.
  $("set-version").textContent = `Chess Coach Board v${data.current_version || "?"}`;
  $("set-data-dir").value = data.data_dir || "";
  $("set-update-status").textContent = "";
  $("set-update-detail").textContent = "";
  $("set-ollama-status").textContent = "";
  $("set-ollama-pick-row").hidden = true; // picker only appears after a successful Detect
  $("set-coach-ai-auto").checked = !!s.coach_ai_auto; // auto-generate per game (default off)
  $("set-coach-ai-persist").checked = s.coach_ai_persist !== false; // remember summaries (default on)
  $("set-personalize").checked = s.personalize_history !== false; // personalize chat (default on)
  $("set-puzzle-animations").checked = s.puzzle_animations !== false; // solve animations (default on)
  $("set-puzzle-auto-advance").checked = s.puzzle_auto_advance === true; // auto-next after solve (default off)
  $("set-puzzle-interleave").checked = s.puzzle_mistake_interleave !== false; // mix in own-game mistakes (default on)
  $("set-sf-status").textContent = data.stockfish_ok
    ? "Stockfish engine found ✓"
    : "Stockfish not found — analysis won't run until this points at the engine.";
  // Open on the tab most relevant to what the user is doing (Puzzles while solving, else Account).
  activateSettingsTab(puzzleMode ? "puzzles" : "account");
  showModal($("settings"));
  if (!puzzleMode) $("set-username").focus();
}

// Switch the Settings panel to one category tab.
function activateSettingsTab(name) {
  document
    .querySelectorAll(".set-tab-btn")
    .forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  document
    .querySelectorAll(".set-panel")
    .forEach((p) => p.classList.toggle("active", p.dataset.panel === name));
}

// One-click model detection: fill in the default URL if blank, ask the backend what models the
// local server offers (Ollama-native or OpenAI-compatible), populate the picker, and auto-select
// the first one if none is chosen yet.
async function detectOllama() {
  const status = $("set-ollama-status");
  status.textContent = "Looking for models…";
  const url = $("set-local-llm-url").value.trim();
  let data;
  try {
    const q = url ? `?url=${encodeURIComponent(url)}` : "";
    data = await fetch(`/api/ollama/models${q}`).then((r) => r.json());
  } catch (_) {
    status.textContent = "Could not reach the server.";
    return;
  }
  if (!data.ok) {
    status.textContent = data.error || "No model server found.";
    return;
  }
  if (!url) $("set-local-llm-url").value = data.base_url; // adopt the URL we found it at
  const sel = $("set-ollama-model-select");
  sel.innerHTML = "";
  for (const name of data.models) {
    const opt = document.createElement("option");
    opt.value = name;
    opt.textContent = name;
    sel.appendChild(opt);
  }
  if (!data.models.length) {
    $("set-ollama-pick-row").hidden = true;
    status.textContent =
      "The server is running but lists no models. Pull/add one first (Ollama: ollama pull qwen2.5-coder).";
    return;
  }
  // Show the picker; keep the existing model if it's one Ollama has, else default to the first.
  $("set-ollama-pick-row").hidden = false;
  const current = $("set-local-llm-model").value.trim();
  const chosen = data.models.includes(current) ? current : data.models[0];
  sel.value = chosen;
  $("set-local-llm-model").value = chosen;
  status.textContent = `Found ${data.models.length} model${data.models.length === 1 ? "" : "s"} ✓ — pick one and Save.`;
}

async function saveSettings(e) {
  const token = dialogGen;
  e.preventDefault();
  $("settings-status").textContent = "Saving…";
  const patch = {
    username: $("set-username").value.trim(),
    chesscom_username: $("set-chesscom").value.trim(),
    chesscom_sync: $("set-chesscom-sync").checked,
    chesscom_sync_max: $("set-chesscom-sync-max").value.trim(),
    aliases: $("set-aliases").value.trim(),
    lichess_token: $("set-token").value.trim(),
    stockfish_path: $("set-stockfish").value.trim(),
    local_llm_base_url: $("set-local-llm-url").value.trim(),
    local_llm_model: $("set-local-llm-model").value.trim(),
    local_llm_api_key: $("set-local-llm-key").value.trim(),
    local_llm_api_key_header: $("set-local-llm-key-header").value.trim(),
    anthropic_api_key: $("set-anthropic-key").value.trim(),
    anthropic_model: $("set-anthropic-model").value.trim(),
    coach_ai_auto: $("set-coach-ai-auto").checked,
    coach_ai_persist: $("set-coach-ai-persist").checked,
    personalize_history: $("set-personalize").checked,
    puzzle_animations: $("set-puzzle-animations").checked,
    puzzle_auto_advance: $("set-puzzle-auto-advance").checked,
    puzzle_mistake_interleave: $("set-puzzle-interleave").checked,
  };
  // The Advanced fields are the source of truth (the dropdowns just fill them).
  patch.profile_recent = $("set-recent").value.trim();
  patch.profile_lifetime = $("set-lifetime").value.trim();
  // Auto-scale on -> blank (read each game's Elo); off -> the slider's chosen Elo.
  patch.player_elo = $("set-skill-auto").checked ? "" : $("set-elo").value.trim();
  // Only send the bind address when the box actually changed, so saving anything else never
  // overwrites a host set another way (e.g. CHESS_WEB_HOST pointing at one specific interface).
  const lanChanged = $("set-lan-access").checked !== initialLanAccess;
  if (lanChanged) patch.web_host = $("set-lan-access").checked ? "0.0.0.0" : "127.0.0.1";
  let res;
  try {
    res = await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    }).then((r) => r.json());
  } catch (_) {
    $("settings-status").textContent = "Could not save settings.";
    return;
  }
  if (res.error) {
    $("settings-status").textContent = res.error;
    return;
  }
  appUsername = (res.settings && res.settings.username) || "";
  chesscomUsername = (res.settings && res.settings.chesscom_username) || "";
  $("lichess-user").placeholder = appUsername;
  $("chesscom-user").placeholder = chesscomUsername;
  if (historyMode === "lichess") reflectSetAsMe();
  if (lanChanged) {
    // The socket is already bound; the new host only takes effect after a full app restart, so
    // keep the panel open a beat with an explicit note instead of silently closing as usual.
    initialLanAccess = $("set-lan-access").checked;
    $("settings-status").textContent = "Saved. Restart the app for the network-access change to take effect.";
    setTimeout(() => { if (token === dialogGen) closeModal(); }, 2200);
  } else {
    if (token === dialogGen) closeModal();
  }
  // Apply the auto-summary preference without clobbering a summary that's already shown/pending:
  // only act when nothing's there yet (turn-on -> generate now; turn-off -> offer the button).
  coachAiAuto = !!(res.settings && res.settings.coach_ai_auto);
  personalizeHistory = !(res.settings && res.settings.personalize_history === false);
  setPuzzleSettings(res.settings || {});
  chesscomSync = !(res.settings && res.settings.chesscom_sync === false);
  const card = $("coach-ai");
  const busy = card && !card.hidden && !card.classList.contains("err");
  if (reviewReady && timeline.length && !busy) {
    if (coachAiAuto) fetchCoachAI();
    else { setCoachAI("hidden"); showCoachButton(true); }
  } else if (!timeline.length) {
    setCoachAI("hidden");
    showCoachButton(false);
  }
  if (historyMode === "normal") loadHistory(); // identity may have changed -> refresh My games
}

function setMode(mode) {
  activateTab(mode);
  if (mode === "normal") {
    sourceIntent();
    renderMyGames();
    loadHistory();
  } else if (mode === "lichess") {
    loadLichess($("lichess-user").value.trim());
  } else if (mode === "chesscom") {
    loadChesscom($("chesscom-user").value.trim());
  } else if (mode === "supabase") {
    loadSupabase();
  } else {
    // paste: nothing to fetch; just a hint until they submit.
    sourceIntent();
    updatePasteHint();
  }
}

// Count games in a PGN by its [Event headers (>=1: a header-less PGN is still one game).
// One game per tag-pair section that follows move text (mirrors multipgn._chunks on the server), so
// exports without an [Event] tag still count every game.
const countGames = (pgn) => {
  let n = 0, hasMoves = true;
  for (const line of pgn.split(/\r?\n/)) {
    const isTag = /^\s*\[[A-Za-z0-9_]+\s+"/.test(line);
    if (isTag && hasMoves) { n++; hasMoves = false; }
    else if (line.trim() && !isTag) hasMoves = true;
  }
  return Math.max(1, n);
};

function updatePasteHint() {
  if (historyMode !== "paste") return;
  const pgn = $("paste-pgn").value.trim();
  if (!pgn) {
    $("history-status").textContent = "Paste or upload a PGN (one or many games), then Analyze.";
    return;
  }
  const n = countGames(pgn);
  $("history-status").textContent =
    n > 1 ? `${n} games detected — all will be analyzed into My games.` : "1 game ready to analyze.";
}

// Kick off analysis of a PGN typed/uploaded/dropped into the Paste panel. Shared by the Analyze
// button, the file picker, and the drag-and-drop drop zone. Routes multi-game PGNs to openBatch.
function startPasteAnalysis(pgn, side, username) {
  if (modal() === $("firstrun")) closeModal();
  $("history-status").textContent = "";
  if (countGames(pgn) > 1) openBatch(pgn, side, username);
  else openGame(pgn, side);
}

// Read a dropped/picked .pgn file, mirror it into the Paste textarea (so the user sees what loaded
// and can still pick a side), and — when `analyze` — start the sweep straight away. Dropping a file
// anywhere on the Games panel uses analyze=true so people don't have to click Upload then Analyze.
function loadPgnFile(file, analyze) {
  if (!file) return;
  const gen = sourceIntent("Reading PGN…");
  const reader = new FileReader();
  reader.onload = () => {
    if (gen !== navGen) return;
    setMode("paste"); // reveal the Paste panel so the loaded PGN is visible/editable
    $("paste-pgn").value = reader.result || "";
    updatePasteHint();
    const pgn = ($("paste-pgn").value || "").trim();
    if (!pgn) {
      $("history-status").textContent = "That file had no PGN text.";
      return;
    }
    if (!analyze) return;
    startPasteAnalysis(pgn, $("paste-side").value || "auto", ($("paste-username").value || "").trim());
  };
  reader.onerror = () => {
    if (gen !== navGen) return;
    $("history-status").textContent = "Could not read that file.";
  };
  reader.readAsText(file);
}

// True when a drag carries files (vs. selected text), so we only hijack file drags.
function dragHasFiles(e) {
  return !!e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files");
}

// First dropped file that looks like a PGN (by extension — many sources set no MIME type).
function firstPgnFile(dataTransfer) {
  const files = dataTransfer && dataTransfer.files ? Array.from(dataTransfer.files) : [];
  return files.find((f) => /\.(pgn|txt)$/i.test(f.name || "")) || null;
}

// Drag-and-drop a .pgn onto the Games panel (any tab) to load + analyze it. dragenter/leave use a
// depth counter so the highlight doesn't flicker as the cursor crosses child elements.
function initPgnDrop() {
  const col = $("history-col");
  if (!col) return;
  let depth = 0;
  const clear = () => {
    depth = 0;
    col.classList.remove("drag-over");
  };
  col.addEventListener("dragenter", (e) => {
    if (!dragHasFiles(e)) return;
    e.preventDefault();
    depth++;
    col.classList.add("drag-over");
  });
  col.addEventListener("dragover", (e) => {
    if (!dragHasFiles(e)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "copy";
  });
  col.addEventListener("dragleave", (e) => {
    if (!dragHasFiles(e)) return;
    if (--depth <= 0) clear();
  });
  col.addEventListener("drop", (e) => {
    if (!dragHasFiles(e)) return;
    e.preventDefault();
    clear();
    const file = firstPgnFile(e.dataTransfer);
    if (!file) {
      setMode("paste");
      $("history-status").textContent = "Drop a .pgn file to analyze it.";
      return;
    }
    loadPgnFile(file, true);
  });
  // Stop the browser from navigating away if a file is dropped outside the panel (only intercept
  // file drags, so dragging selected text into inputs/textarea still works normally).
  ["dragover", "drop"].forEach((ev) =>
    document.addEventListener(ev, (e) => {
      if (dragHasFiles(e)) e.preventDefault();
    })
  );
}

export function closeHistoryDrawer() {
  closePhonePop();
}

// --- board resizing (the iPad-style drag handle, #col-resizer) ------------------------------
// Everything board-sized derives from the CSS var --board-size, which falls back to the
// responsive --board-default unless we set an explicit --board-user (a px override). We keep the
// user's chosen px in localStorage and re-clamp it on every apply, so it never overflows the row.
const BOARD_SIZE_KEY = "chessBoardSize";
export let boardSizeUser = null; // px override, or null = use the responsive default
let boardSizeRoute = null;

function boardSizeBounds() {
  const workspace = $("workspace");
  const width = workspace.clientWidth - parseFloat(getComputedStyle(workspace).columnGap) - 330;
  const height = Math.max(400, window.innerHeight - 200);
  const max = Math.min(width, height, 600) - boardExtras();
  return { min: Math.min(240, max), max };
}

function boardExtras(board) {
  if (board) {
    let bottom = board.bottom;
    for (const el of document.querySelectorAll("#board coords.files, .pz-scan-call, #pz-hint, #pz-solution, #pz-skip, #pz-confirm, #pz-next")) {
      if (el.offsetHeight) bottom = Math.max(bottom, el.getBoundingClientRect().bottom);
    }
    return bottom - board.bottom;
  }
  const col = document.querySelector(".board-col");
  return puzzleMode ? 0 : 28 + col.offsetWidth - col.clientWidth;
}

let boardRedrawPending = false;
function scheduleBoardRedraw() {
  // Chessground caches its bounds, so it needs a redraw to re-place pieces after the board's
  // rendered size changes (a resize, an override, or the panel scrollbar appearing/disappearing).
  // Debounced to one redraw per frame — a ResizeObserver can fire many times in a burst.
  if (!ground || boardRedrawPending) return;
  boardRedrawPending = true;
  requestAnimationFrame(() => {
    boardRedrawPending = false;
    if (ground && $("board").offsetWidth) {
      ground.state.dom.bounds.clear();
      ground.redrawAll();
      if (reviewReady) renderGraph();
    }
  });
}

// Anchor the fixed drag handle to the board panel's *measured* right edge (+ a small gap) instead
// of a CSS var that can't see the panel's scrollbar gutter. This keeps the separator and the board
// reading the same width, so the handle clears the scrollbar in every browser (Chrome overlay,
// Firefox reserved-gutter) and in puzzle mode (no eval bar) alike. See issue #5.
const RESIZER_GAP = 6;
export function positionResizer() {
  const rez = $("col-resizer");
  const col = document.querySelector(".board-col");
  if (!rez || !col || !$("board").offsetWidth) return;
  // Hidden on narrow/stacked layouts (CSS display:none) — nothing to place.
  if (getComputedStyle(rez).display === "none") return;
  const rect = col.getBoundingClientRect();
  rez.style.top = rect.top + "px";
  rez.style.height = rect.height + "px";
  const right = rect.right; // viewport coords == fixed-position origin
  rez.style.left = Math.round(right + RESIZER_GAP) + "px";
}

export function applyBoardSize({ showingCard = false } = {}) {
  const root = document.documentElement;
  const workspace = $("workspace");
  if (workspace.hidden) return;
  if (isPhone()) {
    if (boardSizeRoute === route) return;
    if ((route.kind === "drill" || route.kind === "solve") && (!$("pz-prompt").hidden || !$("pz-result").hidden)) {
      const board = $("board").getBoundingClientRect();
      const wrap = $("board").parentElement;
      const controls = boardExtras(board);
      workspace.style.setProperty("--board-extras", Math.ceil(window.scrollY + board.top) + "px");
      wrap.style.removeProperty("--board-user");
      const room = parseFloat(getComputedStyle(wrap).maxWidth);
      const floor = Math.min(Math.ceil(window.innerWidth * 0.8), room);
      const size = Math.min(wrap.clientWidth, Math.max(floor, room - controls - 8));
      wrap.style.setProperty("--board-user", Math.max(1, Math.floor(size)) + "px");
      if (showingCard || $("board").style.visibility !== "hidden") boardSizeRoute = route;
    }
    return;
  }
  if (boardSizeUser == null) {
    root.style.removeProperty("--board-user");
  } else {
    const { min, max } = boardSizeBounds();
    boardSizeUser = Math.round(Math.max(min, Math.min(max, boardSizeUser)));
    root.style.setProperty("--board-user", (boardSizeUser + boardExtras()) + "px");
  }
  scheduleBoardRedraw();
  positionResizer();
}

// Watch the board's rendered size (changes on window resize even with no user override, on an
// override drag, and when the panel scrollbar toggles) and keep chessground's bounds + the
// separator in sync. Without this, a responsive resize with no --board-user left the pieces
// mis-centered against stale bounds (the old window-resize handler only redrew when an override
// was set). See issue #5.
function observeBoardLayout() {
  const board = $("board");
  const col = document.querySelector(".board-col");
  if (typeof ResizeObserver === "undefined") return;
  if (board) {
    new ResizeObserver(() => {
      scheduleBoardRedraw();
      positionResizer();
    }).observe(board);
  }
  // The panel's own width changes independently of the board when its scrollbar gutter appears or
  // the eval bar is hidden (puzzle mode) — reposition the handle for those too.
  const layout = new ResizeObserver(() => {
    if (!$("board").offsetWidth) return;
    if (isPhone() && $("board").style.visibility === "hidden") applyBoardSize();
    ground.state.dom.bounds.clear();
    positionResizer();
  });
  for (const el of [
    col, $("task-header"), ...document.querySelectorAll(".setup-banner"),
    document.querySelector(".question"), $("pz-position"), $("puzzle-rail"),
  ]) layout.observe(el);
}

function restoreBoardSize() {
  try {
    const v = parseInt(localStorage.getItem(BOARD_SIZE_KEY) || "", 10);
    if (Number.isFinite(v) && v > 0) boardSizeUser = v;
  } catch (_) {}
  applyBoardSize();
}

function resetBoardSize() {
  boardSizeUser = null;
  try {
    localStorage.removeItem(BOARD_SIZE_KEY);
  } catch (_) {}
  applyBoardSize();
}

function persistBoardSize() {
  if (boardSizeUser == null) return;
  try {
    localStorage.setItem(BOARD_SIZE_KEY, String(boardSizeUser));
  } catch (_) {}
}

function initBoardResizer() {
  const rez = $("col-resizer");
  if (!rez) return;
  let startX = 0;
  let startSize = 0;
  let dragging = false;
  const onMove = (e) => {
    if (!dragging) return;
    // Board is on the left, so dragging right (positive delta) grows it.
    boardSizeUser = startSize + (e.clientX - startX);
    applyBoardSize();
  };
  const onUp = () => {
    if (!dragging) return;
    dragging = false;
    rez.classList.remove("dragging");
    document.body.style.userSelect = "";
    window.removeEventListener("pointermove", onMove);
    window.removeEventListener("pointerup", onUp);
    persistBoardSize();
  };
  rez.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    dragging = true;
    startX = e.clientX;
    // Start from whatever the board is actually rendered at (works whether or not an override is set).
    startSize = Math.round($("board").getBoundingClientRect().width);
    rez.classList.add("dragging");
    document.body.style.userSelect = "none";
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  });
  // Double-click resets to the responsive default.
  rez.addEventListener("dblclick", resetBoardSize);
  // Keyboard nudge for accessibility (handle is focusable).
  rez.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault();
    const base = boardSizeUser == null ? Math.round($("board").getBoundingClientRect().width) : boardSizeUser;
    boardSizeUser = base + (e.key === "ArrowRight" ? 24 : -24);
    applyBoardSize();
    persistBoardSize();
  });
  // Re-clamp a fixed board size when the window changes (so it can't overflow a now-smaller window).
  // With no override the responsive board still changes size, so always re-place the handle (and the
  // ResizeObserver redraws the pieces); with an override, re-clamp too.
  let width = window.innerWidth;
  window.addEventListener("resize", () => {
    if (isPhone() && width === window.innerWidth) return;
    width = window.innerWidth;
    boardSizeRoute = null;
    applyBoardSize();
  });
}

// --- 📱 Phone popover ------------------------------------------------------
// Opened only from the header button (it never pops up by itself). Shows a QR code + the address for
// opening this board on a phone on the same Wi-Fi, or explains how to turn network access on. The
// state comes from /api/phone-access, the same source the AI chat uses, so both agree.
// "Problems connecting?": collapsed by default (a native <details>), opened only if the user presses it.
// Keep in sync with the troubleshooting line in claude_bridge._APP_HELP so the chat says the same.
const PHONE_HELP_HTML =
  `<details class="pp-help"><summary>Problems connecting?</summary><ul>` +
  `<li><b>Same Wi-Fi.</b> The phone has to be on the same Wi-Fi as this computer. Mobile data (4G/5G) won't work, so turn Wi-Fi on on the phone.</li>` +
  `<li><b>Guest or public Wi-Fi.</b> Guest, hotel, school and many office networks block devices from reaching each other. Use your main home network.</li>` +
  `<li><b>Firewall.</b> The first time, Windows (or a Mac with its firewall on) asks whether to allow incoming connections: choose Allow. On Windows, if you missed it: Windows Security, then Firewall &amp; network protection, then Allow an app through firewall.</li>` +
  `<li><b>The address changed.</b> After a router or computer restart the address can change. Open 📱 Phone again and scan the new code.</li>` +
  `<li><b>VPN.</b> A VPN on this computer can show the wrong address or block local connections. Pause it, then open 📱 Phone again.</li>` +
  `<li><b>Keep the app running.</b> The phone connects to this computer, so leave the app open and don't let the computer sleep.</li>` +
  `<li><b>"Not secure" in the browser</b> is expected: the board comes straight from your own computer over your Wi-Fi, without https.</li>` +
  `</ul></details>`;

let qrLibPromise = null;
function loadQrLib() {
  // Vendored (offline) and loaded lazily, so a normal page load never pays for it.
  if (window.qrcode) return Promise.resolve(window.qrcode);
  if (!qrLibPromise) {
    qrLibPromise = new Promise((resolve, reject) => {
      const s = document.createElement("script");
      s.src = "/vendor/qrcode.js";
      s.onload = () => (window.qrcode ? resolve(window.qrcode) : reject(new Error("qrcode missing")));
      s.onerror = () => {
        qrLibPromise = null;
        reject(new Error("qrcode failed to load"));
      };
      document.head.appendChild(s);
    });
  }
  return qrLibPromise;
}

// True when this page was opened on the computer running the app (not from a phone over Wi-Fi).
function isLocalPage() {
  return ["127.0.0.1", "localhost", "::1", "[::1]"].includes(location.hostname);
}

function positionPhonePop() {
  const pop = $("phone-pop");
  const r = $("phone-toggle").getBoundingClientRect();
  const w = pop.offsetWidth || 320;
  pop.style.maxHeight = Math.max(0, window.innerHeight - 16) + "px";
  pop.style.top = Math.round(clamp(r.bottom - pop.offsetHeight, 8, window.innerHeight - pop.offsetHeight - 8)) + "px";
  pop.style.left = Math.round(clamp(r.right + 20, 8, window.innerWidth - w - 8)) + "px";
}

async function openPhonePop() {
  const pop = $("phone-pop");
  pop.hidden = false;
  $("phone-toggle").setAttribute("aria-expanded", "true");
  pop.innerHTML = `<div class="pp-title">📱 Use this board on your phone</div><div class="pp-note">Checking…</div>`;
  positionPhonePop();
  let st = null;
  try {
    st = await fetch("/api/phone-access").then((r) => r.json());
  } catch (_) {}
  if (pop.hidden) return; // closed while we were checking
  await renderPhonePop(st);
  if (pop.hidden) return;
  positionPhonePop();
  pop.tabIndex = -1;
  pop.focus({ preventScroll: true });
}

function closePhonePop() {
  if ($("phone-pop").contains(document.activeElement)) $("phone-toggle").focus({ preventScroll: true });
  $("phone-pop").hidden = true;
  $("phone-toggle").setAttribute("aria-expanded", "false");
}

function phoneNetworkNote(st) {
  const notes = [];
  if (st.interface) {
    const ip = new URL(st.address || st.url).hostname;
    notes.push(`This computer's address is ${escapeHtml(ip)} (${escapeHtml(st.interface)}).`);
  }
  if (st.vpn) notes.push("A VPN is on; the phone must be on the same Wi-Fi.");
  return notes.length ? `<div class="pp-note">${notes.join(" ")}</div>` : "";
}

async function renderPhonePop(st) {
  const pop = $("phone-pop");
  const title = `<div class="pp-title">📱 Use this board on your phone</div>`;
  if (!st) {
    pop.innerHTML = title + `<div class="pp-note">Couldn't check right now. Try again in a moment.</div>`;
    return;
  }
  if (st.active && st.url) {
    let qr = "";
    try {
      const lib = await loadQrLib();
      const code = lib(0, "M");
      code.addData(st.url);
      code.make();
      qr = `<div class="pp-qr"><img alt="QR code for ${escapeHtml(st.url)}" src="${code.createDataURL(4, 0)}"></div>`;
    } catch (_) {} // no QR: the address below still works
    pop.innerHTML =
      title +
      `<div class="pp-row">${qr}<div>Scan the code with your phone's camera. It pairs the phone with this computer; typing just the address won't work.</div></div>` +
      `<div class="pp-url">${escapeHtml(st.address || st.url)}</div>` +
      phoneNetworkNote(st) +
      `<div class="pp-note">The code contains a private pairing key, so don't share a screenshot of it. ` +
      `Paired phones stay paired when the app restarts. If someone else may have seen the code, make a new key; ` +
      `every paired phone then has to scan the new code.</div>` +
      `<div class="pp-actions"><button type="button" class="pp-btn" id="pp-new-key">New pairing key</button></div>` +
      `<div class="pp-keep">💻 Keep this computer on and the app running while you use your phone. ` +
      `If the computer sleeps, shuts down, or the app is closed, the phone can't reach the board.</div>` +
      `<div class="pp-note">Your phone must be on the same Wi-Fi as this computer.` +
      (st.restart_needed ? " Network access is switched off in Settings and stops after the next restart." : "") +
      `</div>` +
      PHONE_HELP_HTML;
    $("pp-new-key").onclick = newPairingKey;
    return;
  }
  if (st.active) {
    pop.innerHTML =
      title +
      `<div class="pp-note">This computer doesn't seem to be on a network right now. Connect it to Wi-Fi and try again.</div>` +
      phoneNetworkNote(st) +
      PHONE_HELP_HTML;
    return;
  }
  if (st.enabled) {
    pop.innerHTML =
      title +
      `<div>Almost there: restart the app so your phone can connect. The QR code will show up here afterwards.</div>`;
    return;
  }
  pop.innerHTML =
    title +
    `<div>Review your games on a phone or tablet on the same Wi-Fi. Turning this on lets devices on ` +
    `your network connect to this computer; it takes effect after you restart the app.</div>` +
    `<div class="pp-note">Each device has to scan the code first. The connection is not encrypted, so only ` +
    `turn this on on a network you trust, like your home Wi-Fi.</div>` +
    `<div class="pp-actions"><button type="button" class="pp-btn" id="pp-turn-on">Turn on</button>` +
    `<button type="button" class="linklike" id="pp-settings">More in Settings</button></div>`;
  $("pp-turn-on").onclick = turnOnPhoneAccess;
  $("pp-settings").onclick = async () => {
    closePhonePop();
    await openSettings();
    if (modal() === $("settings")) activateSettingsTab("system");
  };
}

async function runPhonePopAction(btn, busyText, request) {
  const idleText = btn.textContent;
  btn.disabled = true;
  btn.textContent = busyText;
  let ok = false;
  try {
    ok = (await request()).ok;
  } catch (_) {}
  if (!ok) {
    btn.disabled = false;
    btn.textContent = idleText;
    return;
  }
  let st = null;
  try {
    st = await fetch("/api/phone-access").then((r) => r.json());
  } catch (_) {}
  await renderPhonePop(st);
  positionPhonePop();
}

function turnOnPhoneAccess() {
  return runPhonePopAction($("pp-turn-on"), "Turning on…", () =>
    fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ web_host: "0.0.0.0" }),
    })
  );
}

function newPairingKey() {
  return runPhonePopAction($("pp-new-key"), "Making a new key…", () =>
    fetch("/api/phone-access/new-key", { method: "POST" })
  );
}

function moveSettings() {
  const button = $("settings-toggle");
  const focused = button === document.activeElement;
  $(isPhone() ? "mobile-settings" : "desktop-settings").append(button);
  if (isPhone()) document.querySelector(".board-col").prepend($("game-meta"));
  else $("review-meta").after($("game-meta"));
  if (focused) (button.offsetWidth ? button : $("task-back")).focus({ preventScroll: true });
}

function initNavigation() {
  route = descriptor("home");
  entries.set(route.id, {});
  moveSettings();
  scheduleDayHint();
  document.addEventListener("visibilitychange", refreshDayIfStale);
  document.addEventListener("focusin", e => {
    if (!modal() && !e.target.closest("nav, #phone-pop")) focusKey = controlKey(e.target);
  });
  document.addEventListener("click", e => {
    userActions++;
    if (!modal() && !e.target.closest("nav, #phone-pop")) focusKey = controlKey(e.target);
  }, true);
  document.addEventListener("scroll", captureOffsets, true);
  window.addEventListener("scroll", () => {
    positionResizer();
    ground.state.dom.bounds.clear();
  }, { passive: true });
  document.addEventListener("toggle", () => {
    if (!$("phone-pop").hidden) positionPhonePop();
    if (!$("workspace").hidden) scheduleBoardRedraw();
  }, true);
  document.querySelector("nav").addEventListener("scroll", () => {
    if (!$("phone-pop").hidden) positionPhonePop();
  });
  for (const tab of document.querySelectorAll(".tabs button:not(#tab-train)")) {
    tab.addEventListener("click", () => navigate(tab.dataset.root));
  }
  $("tab-train").addEventListener("click", () => navigate("train"));
  document.querySelector(".brand").addEventListener("click", () => navigate("home"));
  $("task-back").addEventListener("click", goBack);
  $("week-back").addEventListener("click", goBack);
  const link = $("week-link");
  link.addEventListener("click", () => {
    if (!link.disabled && !link.hasAttribute("aria-disabled") && !$("today-view").hidden) {
      navigate("home", { entry: descriptor("home", { source: "progress" }) });
    }
  });
  function importGame() {
    setMode("paste");
    navigate("games", { reset: true });
  }
  $("today-import").addEventListener("click", importGame);
  $("pz-import").addEventListener("click", importGame);
  $("pz-home").addEventListener("click", () => navigate("home"));
  $("today-return").addEventListener("click", () => {
    if (liveReview) navigate("review", liveReview);
  });
  $("today-review-retry").addEventListener("click", async () => {
    $("today-review-retry").disabled = true;
    await refreshReturn(sessionGen);
    $("today-review-retry").disabled = false;
  });
  $("pz-mode-storm").addEventListener("click", () => {
    if (trainingEnabled && route.kind === "train") navigate("storm");
  });
  $("train-start").addEventListener("click", startSource);
  $("today-train").addEventListener("click", startSource);
  function startSource(e) {
    const button = e.target.closest("button[data-source]");
    if (!trainingEnabled || !button || button.disabled) return;
    if (e.currentTarget === $("train-start") ? route.kind !== "train" : route.kind !== "home") return;
    const choice = trainingChoice(button.dataset.source);
    if (choice.available) navigate(choice.kind, choice);
  }
  $("today-retry").addEventListener("click", () => {
    $("recent-status").textContent = "Loading games…";
    loadHistory();
  });
  $("train-retry").addEventListener("click", configureTraining);
  $("today-training-retry").addEventListener("click", configureTraining);
  let returningToStorm = false;
  window.addEventListener("popstate", e => {
    if (returningToStorm && e.state?.id === route.id) {
      returningToStorm = false;
      return;
    }
    if (e.state?.id === route.parent && closeStormReview()) {
      returningToStorm = true;
      history.forward();
      return;
    }
    if (!validRoute(e.state) || (e.state.kind === "home" && e.state.source === "progress" && !$("today-date").dateTime)) {
      return navigate("home", { replace: true });
    }
    navigate(e.state.kind, { entry: e.state, pop: true });
  });
  document.addEventListener("keydown", e => {
    userActions++;
    if (e.key === "Tab" && modal()) {
      const list = [...modal().querySelectorAll("button, input, select, textarea, a[href], summary")]
        .filter(el => !el.disabled && el.getClientRects().length);
      if (e.target === (e.shiftKey ? list[0] : list.at(-1))) {
        e.preventDefault();
        (e.shiftKey ? list.at(-1) : list[0])?.focus();
      }
    } else if (e.key === "Escape" && modal()) {
      e.preventDefault();
      closeModal();
    } else if ((e.key === "Enter" || e.key === " ") && e.target.matches("li[role=button]")) {
      e.preventDefault();
      e.target.click();
    }
  });
}

function initTransport() {
  const strip = document.querySelector(".transport");
  let start;
  let suppressUntil = 0;
  strip.addEventListener("touchstart", e => {
    suppressUntil = 0;
    start = e.touches.length === 1 ? { entry: route.id, x: e.touches[0].clientX, y: e.touches[0].clientY } : null;
  }, { passive: true });
  strip.addEventListener("touchcancel", () => { start = null; });
  strip.addEventListener("touchend", e => {
    if (!start || start.entry !== route.id || route.kind !== "review" || $("workspace").inert) return;
    const end = e.changedTouches[0];
    const dx = end.clientX - start.x;
    const dy = end.clientY - start.y;
    start = null;
    if (Math.abs(dx) < 40 || Math.abs(dx) < Math.abs(dy) * 1.5) return;
    if (e.cancelable) e.preventDefault();
    suppressUntil = performance.now() + 500;
    if (dx < 0) stepForward();
    else stepBack();
  }, { passive: false });
  strip.addEventListener("click", e => {
    if (performance.now() < suppressUntil && e.detail) {
      e.preventDefault();
      e.stopPropagation();
    }
    suppressUntil = 0;
  }, true);
}

function init() {
  history.scrollRestoration = "manual";
  ground = Chessground($("board"), {
    animation: { enabled: !reducedMotion.matches },
    fen: chess.fen(),
    orientation: orient,
    movable: { free: false, color: "white", dests: computeDests(), showDests: true },
    events: { move: onUserMove, select: onPuzzleSquare },
    drawable: { enabled: true },
  });
  reducedMotion.addEventListener("change", () => {
    ground.set({ animation: { enabled: !reducedMotion.matches } });
  });
  // Add a neutral grey brush for the "move you played" arrow (it marks what you did, not a
  // judgement, so grey reads more intuitively than blue). Keeps all default brushes intact.
  ground.state.drawable.brushes.grey = {
    key: "grey",
    color: "#526963",
    opacity: 0.9,
    lineWidth: 10,
  };
  for (const press of ["mousedown", "touchstart"]) {
    $("board").addEventListener(press, () => ground.state.dom.bounds.clear(), { capture: true, passive: true });
  }

  // Board-resize handle: apply any saved board size now that Chessground exists, then wire drag.
  restoreBoardSize();
  initBoardResizer();
  observeBoardLayout();
  positionResizer();

  initTransport();
  $("back").addEventListener("click", stepBack);
  $("fwd").addEventListener("click", stepForward);
  $("coach-back").addEventListener("click", stepBack);
  $("coach-next").addEventListener("click", stepForward);
  $("coach-show").addEventListener("click", toggleCoachNote);
  $("prev-mistake").addEventListener("click", () => currentMistake > 0 && selectMistake(currentMistake - 1));
  $("next-mistake").addEventListener(
    "click",
    () => currentMistake < mistakes.length - 1 && selectMistake(currentMistake + 1)
  );
  $("reset").addEventListener("click", returnToReview);
  $("flip-board").addEventListener("click", flipBoard);
  $("flip-review").addEventListener("click", reviewOtherSide);
  $("best-toggle").addEventListener("change", (e) => {
    bestArrowOn = e.target.checked;
    refreshBestMoves(); // starts the live search when on, clears arrows when off
  });
  $("threat-toggle").addEventListener("change", (e) => {
    threatArrowOn = e.target.checked;
    refreshBestMoves();
  });
  // Crossing the phone breakpoint (rotating a tablet, resizing a window) swaps layouts.
  PHONE_MQ.addEventListener("change", () => {
    moveSettings();
    closePhonePop();
    if (!reviewReady) return;
    renderMoveBadge();
    highlightCurrentMove();
  });
  // 📱 Phone: hidden when this page is itself open on another device (you're already on the phone).
  if (!isLocalPage()) $("phone-toggle").hidden = true;
  $("phone-toggle").addEventListener("click", (e) => {
    e.stopPropagation();
    if ($("phone-pop").hidden) openPhonePop();
    else closePhonePop();
  });
  document.addEventListener("click", (e) => {
    const pop = $("phone-pop");
    if (!pop.hidden && !pop.contains(e.target)) closePhonePop();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !$("phone-pop").hidden) {
      closePhonePop();
      $("phone-toggle").focus({ preventScroll: true });
    }
  });
  window.addEventListener("resize", () => {
    if (!$("phone-pop").hidden) positionPhonePop();
  });
  $("review-graph").addEventListener("toggle", renderGraph);
  $("review-moves").addEventListener("toggle", highlightCurrentMove);
  $("graph").addEventListener("click", onGraphClick);
  $("movelist-expand").addEventListener("click", toggleMoveList);
  $("coach-ai-btn").addEventListener("click", () => fetchCoachAI());
  $("coach-toggle").addEventListener("click", () => {
    quickSummaryUserExpanded = !quickSummaryUserExpanded;
    syncQuickSummary();
  });
  $("chat-form").addEventListener("submit", sendChat);

  $("mode-normal").addEventListener("click", () => setMode("normal"));
  $("mode-lichess").addEventListener("click", () => setMode("lichess"));
  $("mode-chesscom").addEventListener("click", () => setMode("chesscom"));
  $("mode-paste").addEventListener("click", () => setMode("paste"));
  $("mode-supabase").addEventListener("click", () => setMode("supabase"));
  for (const form of document.querySelectorAll(".game-sources form")) {
    form.addEventListener("input", () => {
      sourceIntent();
      clearSourceRows();
      if (historyMode === "lichess") reflectSetAsMe();
      sourceFeedback("Select Load to see matching games.");
    });
  }
  $("supabase-form").addEventListener("submit", (e) => {
    e.preventDefault();
    loadSupabase();
  });
  // Paste-PGN: analyze any PGN (e.g. Chess.com), single or multi-game, without the Lichess fetch.
  $("paste-upload").addEventListener("click", () => $("paste-file").click());
  $("paste-file").addEventListener("change", (e) => {
    const file = e.target.files && e.target.files[0];
    loadPgnFile(file, false); // picker just loads into the textarea; user presses Analyze
    e.target.value = ""; // allow re-selecting the same file later
  });
  initPgnDrop(); // drag a .pgn onto the Games panel to load + analyze it
  $("paste-form").addEventListener("input", e => {
    if (e.target.type === "file") return;
    sourceIntent();
    updatePasteHint();
  });
  $("paste-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const pgn = $("paste-pgn").value.trim();
    if (!pgn) {
      $("history-status").textContent = "Paste or upload a PGN first.";
      return;
    }
    startPasteAnalysis(pgn, $("paste-side").value || "auto", ($("paste-username").value || "").trim());
  });
  $("lichess-form").addEventListener("submit", (e) => {
    e.preventDefault();
    loadLichess($("lichess-user").value.trim());
  });
  $("chesscom-form").addEventListener("submit", (e) => {
    e.preventDefault();
    noteChesscomRefresh();
    loadChesscom($("chesscom-user").value.trim());
  });
  // Manual "Sync new games": fetch + analyze anything history hasn't seen for the configured user.
  $("chesscom-sync").addEventListener("click", () => {
    if (!chesscomUsername) {
      sourceIntent();
      sourceFeedback("Set your chess.com username in ⚙ Settings first.");
      return;
    }
    noteChesscomRefresh();
    syncChesscom(false);
  });
  // Hint shortcut: jump straight to the Paste PGN tab.
  $("chesscom-hint-paste").addEventListener("click", () => {
    setMode("paste");
    $("paste-pgn").focus();
  });
  // "Set as my account": make the looked-up Lichess handle your unified identity.
  $("set-as-me").addEventListener("click", async () => {
    const u = $("lichess-user").value.trim();
    if (!u) return;
    const gen = sourceIntent("Saving account…");
    const saved = await saveUsername(u);
    if (gen === navGen) {
      reflectSetAsMe();
      sourceFeedback(saved ? "Account saved." : "Could not save your account. Try again.");
    }
    if (!saved) return;
    loadHistory(undefined, { resetPaging: true }); // "My games" now resolves to this account
  });
  // First-run prompt (no configured account): two fields, fill in either. Save both, then sync +
  // open the user's latest game (chess.com sync first, else the Lichess/chess.com autoload).
  $("firstrun-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const lichess = $("firstrun-user").value.trim();
    const chesscom = $("firstrun-chesscom-user").value.trim();
    if (!lichess && !chesscom) return;
    const gen = dialogGen;
    await saveIdentity(lichess, chesscom);
    if (gen !== dialogGen) return;
    closeModal();
    maybeAutoload();
  });
  initNavigation();
  initInsights();
  initNotes();
  $("show-answer").addEventListener("click", stampCursor);
  initTraining();

  // Settings panel.
  $("settings-toggle").addEventListener("click", openSettings);
  $("settings-cancel").addEventListener("click", closeModal);
  $("settings-form").addEventListener("submit", saveSettings);
  document
    .querySelectorAll(".set-tab-btn")
    .forEach((b) => b.addEventListener("click", () => activateSettingsTab(b.dataset.tab)));
  $("set-profile-mode").addEventListener("change", applyProfilePreset);
  $("set-recent").addEventListener("input", syncProfileModeFromFields);
  $("set-lifetime").addEventListener("input", syncProfileModeFromFields);
  $("set-skill-auto").addEventListener("change", updateSkillUI);
  $("set-chesscom-sync").addEventListener("change", updateChesscomSyncUI);
  $("set-lan-access").addEventListener("change", () => updateLanHint());
  $("set-elo").addEventListener("input", updateSkillUI);
  $("set-ollama-detect").addEventListener("click", detectOllama);
  $("set-local-llm-key").addEventListener("input", updateLlmKeyUI);
  $("set-local-llm-url").addEventListener("input", updateAiBackendHint);
  $("set-anthropic-key").addEventListener("input", updateAiBackendHint);
  $("set-check-update").addEventListener("click", checkUpdateFromSettings);
  $("set-ollama-model-select").addEventListener("change", (e) => {
    $("set-local-llm-model").value = e.target.value; // picking a detected model fills the saved field
  });
  window.addEventListener("keydown", (e) => {
    // Escape blurs the chat box (or any field) so board hotkeys work again.
    if (e.key === "Escape" && (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA")) {
      e.target.blur();
      return;
    }
    if (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA") return;
    if (e.defaultPrevented || modal() || !$("phone-pop").hidden || e.ctrlKey || e.altKey || e.metaKey ||
        e.target.closest?.("select, [contenteditable], #col-resizer") || !window.getSelection().isCollapsed ||
        (e.key === " " && e.target.closest?.("button, a, summary, [role=button]"))) return;
    if (solutionPlay) {
      // Scrub the solution with the arrow keys, mirroring the ‹ › buttons (Storm review + Solve).
      if (e.key === "ArrowLeft") { e.preventDefault(); solutionStep(-1); return; }
      if (e.key === "ArrowRight") { e.preventDefault(); solutionStep(1); return; }
    }
    if (puzzleMode || openingsMode) return;
    if (route.kind !== "review" || !timeline.length || $("workspace").inert) return;
    if (e.key === "ArrowLeft") {
      e.preventDefault();
      stepBack();
    } else if (e.key === "ArrowRight") {
      e.preventDefault();
      stepForward();
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      gotoNode(0); // jump to the start of the game (Lichess: ↑)
    } else if (e.key === "ArrowDown") {
      e.preventDefault();
      gotoNode(timeline.length - 1); // jump to the end of the game (Lichess: ↓)
    } else if (e.key === " ") {
      e.preventDefault();
      stepForward(); // space = next move (Lichess)
    } else if (e.key === "f" || e.key === "F") {
      e.preventDefault();
      flipBoard(); // f = flip board (Lichess)
    } else if (e.key === "l" || e.key === "L") {
      e.preventDefault();
      toggleBestArrows(); // l = toggle best-move arrows (Lichess: local engine)
    } else if (e.key === "t" || e.key === "T") {
      e.preventDefault();
      toggleThreatArrows(); // t = toggle threat arrows
    } else if (e.key === "n" || e.key === "N") {
      e.preventDefault();
      if (currentMistake < mistakes.length - 1) selectMistake(currentMistake + 1); // next mistake
    } else if (e.key === "p" || e.key === "P") {
      e.preventDefault();
      if (currentMistake > 0) selectMistake(currentMistake - 1); // previous mistake
    }
  });

  loadAll();
  loadHistory(); // populate the games panel regardless of whether a game is loaded
}

init();
