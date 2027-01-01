// Vendored locally (frontend/vendor) so the board works fully offline — no CDN dependency.
import { Chessground } from "/vendor/chessground.min.js";
import { Chess } from "/vendor/chess.min.js";
import { causeName, loadTodayCauses, reportState, restoreInsights, sessionRating, thumbnail } from "/insights.js";
import { initInsights, loadInsights, openingsMode, setOpeningsMode } from "/insights.js";
import {
  chanceBar,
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
  renderCompare,
  renderExplanations,
  renderMoveBadge,
  renderTriedFacts,
  renderVerdict,
  revealAnswer,
  updateStatus,
  winText,
} from "/notes.js";
import { initPhotos } from "/photos.js";
import {
  cardCount,
  drillProgress,
  exercises,
  fitStormReview,
  initTraining,
  leaveStorm,
  nextExercise,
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
  renderExercises,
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
export let player = "white"; // the reviewed side (drives the header label)
export let orient = "white"; // board orientation; starts at `player` but the `f` hotkey flips it
// Current game's PGN + player names, so "Review other side" can re-open the same game reviewing
// the opponent without a refetch. Set when a game is opened (provisional) and on /session.
export let currentPgn = null;
let gameWhite = "";
let gameBlack = "";
let currentGameUrl = null;

export let cur = 0; // current timeline node (valid when !exploring)
let anchorNode = 0; // the review (mistake) node we started from
let beforeNode = -1;
let currentMistake = -1;
export let chosenRow = "";
export let boardChance = null;

export let exploring = false; // off the game line, free-playing variations
let exploreBaseNode = 0; // node we left the timeline from
let exploreUcis = [];
export let exploreVerdict = null;

let bestArrowOn = null;
let provisionalMoved = false;
// Live best-move arrows: progressively deepen and refine while you sit on a position,
// cancelled the moment the position changes, with a hard time cap so it never runs forever.
let bestArrows = [];
// Threat arrows (red): what the side that just moved is threatening to play next
// (a null-move engine search server-side). Toggled like the best-move arrows.
let threatArrowOn = false;
let threatArrows = [];
const THREAT_DEPTH = 16; // one fixed-depth probe is enough for "what's the threat?"
let searchGen = 0; // bumped on every position change to invalidate in-flight searches
let searches = new AbortController();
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
let sourceMode = "";
let myPlayerId = ""; // configured user's id, for inferring side on lichess lookups
let pollTimer = null; // analysis-status poller
let analysisState = null;
let analysisNote = "";
let batchInfo = null; // {self_handle} while a multi-game upload is analyzing
const LICHESS_PAGE = 5; // initial count + how many more each "Load more"
let historyMessage = "Loading…";
let historyLoaded = false;
let selectedGame = "";
let previewBoard = null;
let sourceMessage = "";
let historyGames = []; // all rows from the last /api/history fetch
let historyCount = 10; // how many to show now ("Show more" grows it)
const HISTORY_PAGE = 10; // initial count + how many more each "Show more"
const HISTORY_FAILED = "Could not load history.";
const NO_SAVED_PGN = "No PGN was saved. Import the game again to review it.";
const PAWN = '<svg class="icon" viewBox="0 0 24 24"><path d="M5 20q0-2 2.5-3.5c2.4-1.4 2.6-4.1 2.6-5.5A4.38 4.38 0 1 1 14 11c0 1.4.1 4.1 2.5 5.5Q19 18 19 20v1H5Z"/><path d="M8.4 11.6h7.2"/></svg>';
const SOURCES = ["chesscom", "lichess", "paste", "supabase"];
const SOURCE_TITLES = { chesscom: "Chess.com games", lichess: "Lichess games", supabase: "Cloud games" };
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

export function lsGet(k) { try { return localStorage.getItem(k); } catch (_) { return null; } }
export function lsSet(k, v) { try { localStorage.setItem(k, v); } catch (_) {} }
// When set, the next analysis to become ready jumps to this timeline node (a "replay in full game"
// from a mistake puzzle). Consumed once in onAnalysisReady.
let pendingGotoPly = null;
let pendingPractice = false;
let practicing = false;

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
export const capitalize = (text) => text && text[0].toUpperCase() + text.slice(1);
function samePosition(fenA, fenB) {
  // compare board + side-to-move + castling + ep, ignore clocks
  return fenA.split(" ").slice(0, 4).join(" ") === fenB.split(" ").slice(0, 4).join(" ");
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

export function arrowShape(uci, brush) {
  return { orig: uci.slice(0, 2), dest: uci.slice(2, 4), brush };
}

export function moveDirection(uci, side = orient) {
  const [from, to] = [uci.slice(0, 2), uci.slice(2, 4)].map((square) => squareXY(square, side));
  const right = (parseFloat(to.left) - parseFloat(from.left)) / 12.5;
  const down = (parseFloat(to.top) - parseFloat(from.top)) / 12.5;
  return { squares: Math.hypot(right, down), turn: (Math.atan2(right, -down) * 180) / Math.PI };
}

function drawnShape({ orig, dest, brush, modifiers }, position = chess, view = orient) {
  if (!dest) {
    const ring = (name) => `<circle class="ring ${name}" cx="50" cy="50" r="44"/>`;
    return { orig, customSvg: { html: ring("edge") + ring(brush) } };
  }
  const { squares, turn } = moveDirection(orig + dest, view);
  const side = (modifiers?.lineWidth ?? 14) / 2;
  const start = modifiers?.start ?? 20;
  const tip = (position.get(dest) ? 86 : 50) - 100 * squares;
  const neck = tip + 30;
  const path = `M${50 - side} ${start}V${neck}H${40 - side}L50 ${tip}L${60 + side} ${neck}H${50 + side}V${start}Z`;
  return { orig, dest, customSvg: { html: `<path class="arrow ${brush}" d="${path}" transform="rotate(${turn} 50 50)"/>` } };
}

export function shapesOn(fen, side, shapes) {
  const position = fen === "start" ? new Chess() : new Chess(fen);
  return shapes.map((shape) => drawnShape(shape, position, side));
}

export function betterMove() {
  const node = timeline[reviewedMoveNode()];
  const flagged = mistakes[node.mistake_index];
  const uci = node.best_uci || flagged?.explain?.best_line?.[0]?.uci;
  const san = node.best_san || flagged?.best_move_san;
  return uci && san && uci !== node.move_uci ? { uci, san } : null;
}

function chooseRow(id) {
  if (!canChooseArrow()) {
    if (bestArrowOn === false) bestArrowOn = null;
    return gotoNode(cur - 1, true);
  }
  chosenRow = chosenRow === id ? "" : id;
  renderCompare();
  drawArrows();
}

// True when we're parked on a selected mistake's anchor: the position BEFORE your move, with you
// to move. Free browsing (no mistake selected, or scrubbed away) normally sits AFTER the last move instead.
function atMistakeAnchor() {
  return currentMistake >= 0 && cur === anchorNode;
}

export function reviewedMoveNode() {
  return coachNoteOpen() || atMistakeAnchor() || cur === beforeNode ? cur : cur - 1;
}

function behindMistake() {
  return !exploring && cur !== beforeNode && !!mistakes[timeline[cur - 1]?.mistake_index];
}

export function canChooseArrow() {
  return reviewedMoveNode() === cur || behindMistake();
}

export function drawArrows() {
  if (!$("board").offsetWidth || (!puzzleMode && !reviewReady && !openingsMode)) return;
  ground.state.dom.bounds.clear();
  // autoShapes (not setShapes): app-managed annotations that survive piece press/drag and
  // only change when we redraw — so the played-move arrow stays until you actually move.
  ground.setAutoShapes(boardShapes().map((shape) => drawnShape(shape)));
}

function boardShapes() {
  if (puzzleMode) return puzzleShapes;
  if (openingsMode || hiddenAnswerNode >= 0) return [];
  if (coachNoteOpen()) return coachShapes();
  const shapes = [];
  if (!practicing && !exploring && !analyzing && canChooseArrow()) {
    const { move_uci, classification } = timeline[reviewedMoveNode()];
    const played = arrowShape(move_uci, classification === "good" ? "played good" : "played");
    const best = betterMove();
    const better = best && arrowShape(best.uci, "green");
    if (chosenRow) return [chosenRow === "compare-played" ? played : better];
    if (reviewedMoveNode() === cur) shapes.push(played);
    if (better && bestArrowOn !== false && !bestArrows.length) shapes.push(better);
    if (shapes.length === 2 && played.orig === better.orig) {
      const playedDirection = moveDirection(move_uci), betterDirection = moveDirection(best.uci);
      if (playedDirection.turn === betterDirection.turn && playedDirection.squares !== betterDirection.squares) {
        const longer = playedDirection.squares > betterDirection.squares ? played : better;
        longer.modifiers = { start: 50 - 100 * Math.min(playedDirection.squares, betterDirection.squares) };
      }
    }
  }
  if (bestArrowOn) shapes.push(...bestArrows);
  if (threatArrowOn) shapes.push(...threatArrows);
  return [...shapes, ...evalShapes];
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

function stopSearches() {
  searchGen += 1;
  searches.abort();
  searches = new AbortController();
}

// Refresh the engine-driven arrows (best moves + threats) for the current position. Bumps
// searchGen so any in-flight search for a previous position cancels itself; each enabled
// arrow kind then fetches independently.
function refreshBestMoves() {
  stopSearches();
  bestArrows = [];
  threatArrows = [];
  drawArrows();
  if (hiddenAnswerNode >= 0 || coachNoteOpen()) return;
  const myGen = searchGen;
  const fen = chess.fen();
  if (bestArrowOn && !behindMistake()) deepenBestMoves(fen, myGen);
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
        signal: searches.signal,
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
// Drawn as red arrows, slightly thinner than the green best-move arrows.
async function fetchThreats(fen, myGen) {
  await sleep(SEARCH_DEBOUNCE_MS);
  if (myGen !== searchGen) return;
  let res;
  try {
    res = await fetch("/api/threats", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ fen, depth: THREAT_DEPTH, multipv: 3 }),
      signal: searches.signal,
    }).then((r) => r.json());
  } catch (_) {
    return;
  }
  if (myGen !== searchGen) return;
  if (res && res.moves) {
    threatArrows = movesToArrows(res.moves, "red", 11);
    drawArrows();
  }
}

export function playerChance({ win_white, mate_white }) {
  const mate = player === "white" ? mate_white : -mate_white;
  if (mate) return { mate, percent: mate > 0 ? 100 : 0, text: `${mate > 0 ? "Mate" : "Mated"} in ${Math.abs(mate)}` };
  if (!Number.isFinite(win_white)) return null;
  return { percent: player === "white" ? win_white : 100 - win_white, text: winText(win_white, player) };
}

function setWinChance(winWhite, mateWhite = null) {
  boardChance = playerChance({ win_white: winWhite, mate_white: mateWhite });
  $("win-chance").innerHTML = boardChance
    ? `${boardChance.mate ? "" : "Win chance "}<strong>${boardChance.text}</strong>` : "";
  $("evaluation").textContent = mateWhite
    ? `${mateWhite > 0 ? "White" : "Black"} mates in ${Math.abs(mateWhite)}`
    : Number.isFinite(winWhite) ? `Win chance · White ${winText(winWhite, "white")} · Black ${winText(winWhite, "black")}` : "";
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
export function gotoNode(n, before = false) {
  if (route?.kind !== "review" || !timeline.length) return;
  if (hiddenAnswerNode >= 0 && n !== hiddenAnswerNode) return;
  if (analyzing) provisionalMoved = true;
  positionGen++;
  exploring = false;
  exploreUcis = [];
  cur = clamp(n, 0, timeline.length - 1);
  beforeNode = before ? cur : -1;
  chosenRow = "";
  evalShapes = [];
  // chat context: the "move in question" is the reviewed move for this cursor (the move about
  // to be played or the move that just landed us here). chatFen is where it was played from.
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
  setWinChance(timeline[cur].win_white, timeline[cur].mate_white);
  renderTriedFacts(null);
  updateStatus();
  updateNav();
  renderGraph();
  highlightCurrentMove();
  refreshBestMoves();
}

function flipBoard() {
  orient = orient === "white" ? "black" : "white";
  renderBoard();
  updateStatus();
  updateNav();
}

// Toggle the "Show best move" arrows from the keyboard (hotkey `l`), keeping the checkbox in sync.
function toggleBestArrows() {
  if (analyzing || practicing) return;
  const box = $("best-toggle");
  box.checked = !box.checked;
  bestArrowOn = box.checked;
  refreshBestMoves();
}

// Toggle the red "Show threats" arrows from the keyboard (hotkey `t`), keeping the checkbox in sync.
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
    gotoNode(exploreBaseNode, exploreBaseNode === beforeNode); // rejoined the game line
    return;
  }
  chatFen = chess.fen(); // backed up mid-line: ask about the position, no single move
  chatMove = null;
  exploreVerdict = null; // no specific move under judgement at the backed-up position
  evalShapes = [];
  boardChance = null;
  renderBoard();
  renderTriedFacts(null);
  updateStatus();
  updateNav();
  renderGraph();
  syncExplore();
  refreshBestMoves();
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
    setWinChance(
      info.side_to_move === "white" ? info.win_percent : 100 - info.win_percent,
      mateWhiteFromEval(info.eval, info.side_to_move),
    );
    renderVerdict();
    return info;
  } catch (_) {
    if (gen === positionGen) setWinChance(null);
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
  boardChance = null;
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
  setWinChance(timeline[node].win_white, timeline[node].mate_white);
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
  renderTriedFacts(null);
  drawCoachStep(note);
  if (isPhone()) window.scrollTo(0, 0);
}

function gotoUnselectedNode(node) {
  currentMistake = -1;
  anchorNode = node;
  for (const line of $("mistakes").children) line.classList.remove("active");
  gotoNode(node);
}

function visitCoachNote(note, step) {
  const node = note.ply - 1;
  if (timeline[node].mistake_index != null) return selectMistake(timeline[node].mistake_index, step);
  gotoUnselectedNode(node);
  openCoachNote(step);
}

function toggleCoachNote() {
  const note = coachNoteHere();
  if (coachNoteOpen()) gotoNode(note.ply - 1);
  else visitCoachNote(note, note.step);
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
    if (cur === beforeNode) chosenRow = "";
    cur += 1;
    renderBoard();
    setWinChance(timeline[cur].win_white, timeline[cur].mate_white);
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
  exploreVerdict = "pending";
  boardChance = null;
  renderBoard();
  renderTriedFacts(null);
  updateStatus();
  updateNav();
  renderGraph();
  highlightCurrentMove();
  refreshBestMoves(); // live best-move arrows for the new position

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
    exploreVerdict = { error: "Couldn't evaluate that move — the engine may be busy or restarting. Try again." };
    setWinChance();
    updateStatus();
    return;
  }
  if (gen !== positionGen) return;
  exploreVerdict = { ...res.move, answer: res.answer };
  const { win_after, mate_after } = res.move;
  if (moverColor === "white") setWinChance(win_after, mate_after);
  else setWinChance(100 - win_after, -mate_after);
  updateStatus();
  renderTriedFacts(res.facts && { ...res.facts, move: res.move }, line);
  if (line.node === hiddenAnswerNode) revealAnswer();
  stampCursor();
  evalShapes = res.shapes || []; // red refutation arrow drawn on the resulting position
  drawArrows();
}

// --- win graph -----------------------------------------------------------
const GRAPH_MARGIN = 6;
const GRAPH_MARKS = {
  inaccuracy: `<circle r="4"/>`,
  mistake: `<path d="M0-5.5 5.5 0 0 5.5-5.5 0Z"/>`,
  blunder: `<rect x="-4" y="-4" width="8" height="8"/>`,
};

function renderGraph() {
  const svg = $("graph");
  const width = svg.clientWidth;
  const height = svg.clientHeight;
  const last = timeline.length - 1;
  if (hiddenAnswerNode >= 0 || !width || !height) return;
  if (last < 1) {
    svg.innerHTML = "";
    return;
  }
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  const step = (width - 2 * GRAPH_MARGIN) / last;
  const x = (node) => GRAPH_MARGIN + node * step;
  const y = (percent) => height - GRAPH_MARGIN - (percent / 100) * (height - 2 * GRAPH_MARGIN);
  const chances = timeline.map(playerChance);
  const points = chances.flatMap((chance, node) => (chance ? [`${x(node).toFixed(1)},${y(chance.percent).toFixed(1)}`] : []));

  const flagged = timeline.filter((nd) => nd.mistake_index != null);
  const marks = flagged.map((nd) =>
    `<g class="mark ${nd.classification}" transform="translate(${x(nd.node + 1).toFixed(1)} ${y(chances[nd.node + 1].percent).toFixed(1)})">` +
    `${GRAPH_MARKS[nd.classification]}</g>`);
  const target = Math.max(step, Math.min(16, 2 * step));
  const targets = flagged.map((nd) =>
    `<rect data-mi="${nd.mistake_index}" pointer-events="all" x="${(x(nd.node + 1) - target / 2).toFixed(1)}" y="0" ` +
    `width="${target.toFixed(1)}" height="${height}" fill="none"/>`);

  const at = reviewedMoveNode() + 1;
  const [before, after] = [chances[at - 1], chances[at]];
  $("graph-move").textContent = before && after ? `Move ${timeline[at - 1].move_number} · ${before.text} → ${after.text}` : "";
  svg.innerHTML =
    `<path class="midline" d="M${GRAPH_MARGIN} ${height / 2}H${width - GRAPH_MARGIN}"/>` +
    `<path class="guide" d="M${x(at).toFixed(1)} 0V${height}"/>` +
    `<polyline class="series" points="${points.join(" ")}"/>` +
    (after ? `<circle class="cursor" cx="${x(at).toFixed(1)}" cy="${y(after.percent).toFixed(1)}" r="5"/>` : "") +
    marks.join("") +
    targets.join("");
}

function classGlyph(cls) {
  if (GRAPH_MARKS[cls]) return `<span class="dot ${cls}" role="img" aria-label="${cls}"></span>`;
  return cls === "best" ? `<span class="glyph">✓</span>` : "";
}

function onGraphClick(ev) {
  const target = ev.target && ev.target.closest && ev.target.closest("[data-mi]");
  if (target) {
    selectMistake(Number(target.getAttribute("data-mi")));
    return;
  }
  const n = timeline.length;
  if (n < 2) return;
  const rect = $("graph").getBoundingClientRect();
  const frac = (ev.clientX - rect.left - GRAPH_MARGIN) / (rect.width - 2 * GRAPH_MARGIN);
  gotoNode(Math.round(frac * (n - 1))); // gotoNode clamps to a valid node
}

function renderTimeUsage(usage) {
  const block = $("time-usage");
  block.hidden = false;
  if (!usage) {
    block.textContent = "This game has no clock data.";
    return;
  }
  block.replaceChildren();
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
    fill.className = "fill";
    bar.innerHTML = classGlyph(classes.get(move.ply));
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
    const [before, after] = [m.node_index, m.node_index + 1].map((node) => playerChance(timeline[node]));
    li.innerHTML =
      `<span class="move">${num}${m.move_san}</span>` +
      `<span class="grade"><span class="dot ${m.classification}"></span>${capitalize(m.classification)}</span>` +
      `${chanceBar(after, before)}<span class="change">${before.text} → ${after.text}</span>`;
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

async function selectMistake(i, step) {
  if (!mistakes[i] || (practicing && mistakes[i].node_index !== hiddenAnswerNode)) return;
  currentMistake = i;
  anchorNode = mistakes[i].node_index;
  [...$("mistakes").children].forEach((li) =>
    li.classList.toggle("active", Number(li.dataset.index) === i)
  );
  gotoNode(anchorNode);
  renderExplanations(mistakes[i]);
  openCoachNote(step);
  await fetch(`/api/position/${i}`).catch(() => {});
}

function nextMistake() {
  return currentMistake < 0 ? mistakes.findIndex((m) => m.node_index >= cur) : currentMistake + 1;
}

function previousMistake() {
  return currentMistake < 0 ? mistakes.findLastIndex((m) => m.node_index < cur) : currentMistake - 1;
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
    `<div class="muted">${escapeHtml(`${session.white || "White"} vs ${session.black || "Black"} · ${session.result}`)}` +
    `${session.review_elo ? ` · sensitivity ~${Math.round(session.review_elo)} Elo` : ""}</div>` +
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
  else if (i + 1 === anchorNode) gotoUnselectedNode(i + 1);
  else gotoNode(i + 1); // show the position with the clicked move just completed
}

// Highlight the move at the current node and keep it scrolled into view (works in compact mode).
function highlightCurrentMove() {
  const ol = $("movelist");
  if (!ol) return;
  let active = null;
  ol.querySelectorAll(".ply[data-node]").forEach((el) => {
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
  $("movelist-expand").textContent = expanded ? "Collapse" : "Show all";
  $("movelist-expand").setAttribute("aria-expanded", expanded);
  highlightCurrentMove();
}

function reviewPlace() {
  if (hiddenAnswerNode >= 0 && !exploring) return ["practice", "show-answer"];
  if (coachNoteOpen()) return ["coach-excerpt", "coach-next"];
  if (!reviewReady && !analyzing) return ["analysis-error", "review-retry"];
  if (exploring) return ["verdict", "reset"];
  if (!reviewReady) return ["analysis-progress"];
  if (atMistakeAnchor()) return ["compare", "next-mistake"];
  if (cur === beforeNode) return ["compare", "reset"];
  const grade = timeline[cur - 1]?.classification;
  const panel = grade && grade !== "best" ? "compare" : "verdict";
  if (cur !== anchorNode) return [panel, "reset"];
  return mistakes.length ? [panel, "next-mistake"] : [!cur || grade === "best" ? "no-mistakes" : panel];
}

function updateNav() {
  stampCursor();
  const [panel, button] = reviewPlace();
  for (const el of $("review-now").children) el.hidden = el.id !== panel;
  for (const el of document.querySelectorAll(".transport .primary")) el.hidden = el.id !== button;
  if (panel === "compare") renderCompare();
  const inNote = coachNoteOpen();
  const note = coachNoteHere();
  if (note) renderCoachNote(note);
  $("coach-show").hidden = $("coach-lesson").hidden = !note || inNote;
  $("coach-back").hidden = $("coach-count").hidden = $("coach-mark").hidden = !inNote;
  $("back").hidden = $("fwd").hidden = inNote || panel === "practice";
  $("reset").textContent = exploring ? "Back to the game" : "Return";
  const move = timeline[reviewedMoveNode()];
  $("review-meta").textContent = move ? "Move " + move.move_number : "Start";
  $("flag-index").textContent = !reviewReady || inNote ? "" :
    atMistakeAnchor() ? `Mistake ${currentMistake + 1} of ${mistakes.length}` :
    `${mistakes.length || "No"} mistake${mistakes.length === 1 ? "" : "s"}`;
  $("best-toggle").checked = bestArrowOn ?? (inNote ? atMistakeAnchor() : !exploring && canChooseArrow());
  $("back").disabled = !exploring && (practicing || cur <= 0);
  $("fwd").disabled = practicing || exploring || cur >= timeline.length - 1;
  $("prev-mistake").disabled = practicing || !mistakes[previousMistake()];
  $("next-mistake").disabled = practicing || !mistakes[nextMistake()];
}

export function finishPractice() {
  if (!practicing) return;
  practicing = false;
  bestArrowOn = null;
  renderBoard();
  updateStatus();
  updateNav();
  renderGraph();
  refreshBestMoves();
}

function openReviewTab(name) {
  for (const tab of $("review-tabs").children) tab.setAttribute("aria-pressed", String(tab.dataset.tab === name));
  if (isPhone()) return;
  for (const part of $("review-more").querySelectorAll("details")) part.open = part.dataset.tab === name;
}

// --- chat ("why?") -------------------------------------------------------
export const escapeHtml = (s) =>
  s.replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));

// Themes that describe a puzzle's length/format/phase/outcome, not a tactical motif — mirrors
// `_STORM_NON_MOTIF_THEMES` in claude_bridge.py so a review row labels the real motif (fork/pin/…)
// rather than "middlegame". Falls back to the length of the mate, then to the raw themes, when nothing tactical is tagged.
const NON_MOTIF_THEMES = new Set([
  "oneMove", "short", "long", "veryLong", "master", "masterVsMaster", "superGM",
  "opening", "middlegame", "endgame",
  "rookEndgame", "bishopEndgame", "knightEndgame", "pawnEndgame", "queenEndgame", "queenRookEndgame",
  "crushing", "advantage", "equality", "mate",
]);
export function motifThemes(themes) {
  const named = (themes || []).filter(Boolean);
  const mates = named.filter((x) => /^mateIn\d/.test(x));
  const motifs = named.filter((x) => !NON_MOTIF_THEMES.has(x) && !mates.includes(x));
  return [motifs, mates, named].find((list) => list.length) ?? [];
}

export function themeName(theme) {
  return theme.replace(/[A-Z]+\d*|\d+/g, (part) => " " + part.toLowerCase());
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
  const opponent = session.player === "white" ? session.black : session.white;
  const speed = session.speed !== "unknown" && session.speed;
  $("task-title").textContent = opponent && opponent !== "?" ? opponent : "Game review";
  currentGameUrl = session.game_url || null;
  const time = [formatTimeControl(session.time_control) || timeControl(session.pgn), speed].filter(Boolean).join(" ");
  const accuracy = session.player === "white" ? session.accuracy_white : session.accuracy_black;
  updateGameLink();
  $("game-meta").textContent = [
    capitalize(session.player), capitalize(time),
    { win: "Won", loss: "Lost", draw: "Draw" }[remoteResult(session.result, session.player)], `${accuracy}% accuracy`,
  ].filter(Boolean).join(" · ");
  mistakes = session.mistakes.map((m, i) => ({ ...m, explain: (session.explain || [])[i], compare: (session.compare || [])[i] }));
  // Remember the game (PGN + names) so "Review other side" can re-open it for the opponent.
  if (session.pgn) currentPgn = session.pgn;
  gameWhite = session.white || "";
  gameBlack = session.black || "";
  updateFlipReviewButton();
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
  toggle.textContent = quickSummaryUserExpanded ? "Hide quick summary" : "Show quick summary";
  toggle.setAttribute("aria-expanded", quickSummaryUserExpanded);
}

// Claude-written summary (board column, bottom). The card shows its state; the button offers
// on-demand generation. Server caches per game, so re-requests don't spend Claude again.
function showCoachButton(show) {
  const btn = $("coach-ai-btn");
  if (btn) btn.hidden = !show;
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
    // Render bold / italics / lists / paragraphs (same safe markdown as the chat answers). The
    // button re-runs the summary on demand (spends Claude) — handy if it's a stale saved one.
    el.innerHTML =
      `<span class="coach-ai-tag">AI coach` +
      `<button id="coach-ai-refresh" class="coach-ai-refresh" type="button" ` +
      `title="Regenerate this summary (uses your Claude subscription)" aria-label="Regenerate summary"><svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M20 10a8 8 0 1 0-2 8M20 4v6h-6"/></svg></button>` +
      `</span>${renderMarkdown(text)}`;
    const rb = $("coach-ai-refresh");
    if (rb) rb.addEventListener("click", () => fetchCoachAI(true));
  }
  // Only a finished AI summary supersedes the templated quick one; while it's pending/errored the
  // quick summary stays visible so there's never a gap with no overview.
  coachAiReady = state === "ready";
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
  renderMoveList();
  // Re-check "Review other side" now that the timeline exists: applySession() runs first and checks
  // it too early (with an empty timeline), which used to leave the button hidden for every game.
  updateFlipReviewButton();
}

const roots = { home: "today-view", games: "history-col", openings: "openings-view", settings: "settings-view" };
const pages = {
  progress: { root: "home", view: "week-view", title: "Progress" },
  insights: { root: "games", view: "insights", title: "Insights" },
  add: { root: "games", view: "add-games", title: "Add games" },
  chesscom: { root: "games", view: "add-games", title: "Chess.com" },
  lichess: { root: "games", view: "add-games", title: "Lichess" },
  paste: { root: "games", view: "add-games", title: "Paste PGN" },
  supabase: { root: "games", view: "add-games", title: "Cloud" },
  accounts: { root: "settings", view: "settings-view", title: "Accounts" },
  coaching: { root: "settings", view: "settings-view", title: "Coaching" },
  exercises: { root: "settings", view: "settings-view", title: "Exercises" },
  phone: { root: "settings", view: "settings-view", title: "Phone" },
  engine: { root: "settings", view: "settings-view", title: "Engine and AI" },
  about: { root: "settings", view: "settings-view", title: "About" },
};
const oldGroups = { account: "accounts", puzzles: "exercises", system: "engine" };
const titles = { home: "Today", games: "Games", openings: "Openings", settings: "Settings", review: "Game review", storm: "Storm" };
const adding = page => page?.view === pages.add.view;
const pageTitle = page => adding(page) && !isPhone() ? pages.add.title : page.title;
const entries = new Map();
const lastRoot = new Map();
let route;
let navGen = 0;
let positionGen = 0;
let historyGen = 0;
let summaryGen = 0;
let sessionQueue = Promise.resolve();
let sessionGen = 0;
let liveReview = null;
let reviewReady = false;
let trainingEnabled = false;
let configGen = 0;
let drillProgressGen = 0;
let weekGen = 0;
let week = [];
let nextCard = "";
let nextPosition = "";
let dayStaleAt = 0;
let userActions = 0;
let focusKey = "";
let pendingLanding = false;
let restoring = false;

function subPage({ kind, source }) {
  const page = pages[source];
  return page?.root === kind && (kind !== "settings" || isPhone()) ? page : undefined;
}

function savedRoute(value) {
  const place = name => name === "train" ? "home" : name;
  return value && {
    ...value, root: place(value.root), kind: place(value.kind), source: oldGroups[value.source] ?? value.source,
  };
}

function descriptor(kind, opts = {}) {
  const task = !Object.hasOwn(roots, kind);
  return {
    version: 1, id: Date.now().toString(36) + Math.random().toString(36).slice(2),
    parent: opts.replace ? null : route?.id || null,
    root: task ? opts.root || route.root : kind,
    kind, source: opts.source, cause: opts.cause, game: opts.game, side: opts.side, node: opts.node,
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
  setRoute({ node: hiddenAnswerNode >= 0 ? hiddenAnswerNode : cur, practice: hiddenAnswerNode >= 0,
    cursor: cur === beforeNode || (timeline[cur]?.mistake_index != null && !atMistakeAnchor()) ? reviewCursor() : undefined });
}

function reviewCursor() {
  return {
    cur, currentMistake, anchorNode, beforeNode, orient, hidden: hiddenAnswerNode,
    expanded: $("movelist").classList.contains("expanded"),
    disclosures: [...document.querySelectorAll(".reading details")].map(el => el.open),
  };
}

function controlKey(target) {
  const control = target?.closest?.("[data-key],button,a,input,textarea,select,summary,[tabindex]");
  return control?.dataset.key || control?.id || "";
}

function captureOffsets() {
  if (!route || restoring) return;
  const state = entries.get(route.id);
  state.y = window.scrollY;
  const host = $(subPage(route)?.view || roots[route.kind] || "workspace");
  state.offsets = [...host.querySelectorAll(".chat-messages, #movelist, #mistakes, #paste-pgn, #note-text")]
    .map(el => [el.id, el.scrollLeft, el.scrollTop]);
}

function remember() {
  if (!route) return;
  captureOffsets();
  const state = entries.get(route.id);
  state.focus = focusKey || state.focus;
  const page = subPage(route);
  if (route.kind === route.root && !page) lastRoot.set(route.root, state);
  if (route.kind === "games") state.games = gamesState(page);
  if (route.kind === "openings" || page === pages.insights) state.report = reportState(route.kind);
  if (puzzleMode && route.kind !== "storm") state.snapshot = trainingSnapshot();
  if (route.kind === "review" && reviewReady) {
    state.cursor = reviewCursor();
    liveReview = { game: route.game, side: player, node: cur, practice: hiddenAnswerNode >= 0, cursor: state.cursor };
    renderReview();
  }
}

function gamesState(page) {
  if (adding(page)) {
    return { mode: sourceMode,
      filters: [...$("add-games").querySelectorAll("form input:not([type=file]), form select")].map(el => [el.id, el.value]),
      supabaseGames, supabaseTotal, remote: remoteRows, status: sourceMessage,
      chesscomHint: !$("chesscom-hint").hidden };
  }
  if (!page) analysisNote = "";
  return { count: historyCount, selected: selectedGame };
}

function restoreGames(saved) {
  const page = subPage(route);
  if (adding(page)) restoreSources(saved);
  else if (!page) {
    if (saved) {
      historyCount = saved.count;
      selectedGame = saved.selected;
    }
    renderMyGames();
  }
}

function restoreSources(saved) {
  sourceMode = saved?.mode || "";
  clearChesscomHint();
  placeSourceStatus();
  clearSourceRows();
  if (saved) {
    for (const [id, value] of saved.filters) $(id).value = value;
    if (sourceMode === "supabase") {
      supabaseGames = saved.supabaseGames;
      supabaseTotal = saved.supabaseTotal;
      renderSupabaseGames();
    } else if (saved.remote) {
      renderRemote(saved.remote);
    }
    $("chesscom-hint").hidden = !saved.chesscomHint;
  }
  reflectSetAsMe();
  updatePasteHint();
  sourceFeedback(saved?.status || (sourceMode || SOURCE_TITLES[route.source] ? sourceHint() : ""));
}

function finishEntry(gen, state, actions = userActions) {
  requestAnimationFrame(() => requestAnimationFrame(() => {
    if (gen !== navGen) return;
    if (actions !== userActions) {
      restoring = false;
      return;
    }
    for (const [id, left, top] of state.offsets || []) $(id)?.scrollTo(left, top);
    window.scrollTo(0, state.y || 0);
    const target =
      [...document.querySelectorAll("[data-key]")].find(el => el.dataset.key === state.focus && el.getClientRects().length) ||
      (state.focus && $(state.focus));
    const heading = $(route.kind === route.root ? "root-title" : "task-title");
    if (!modal()) {
      (target && target.getClientRects().length && !target.disabled ? target : heading).focus({ preventScroll: true });
    }
    restoring = false;
    if ($("board").offsetWidth) {
      ground.state.dom.bounds.clear();
      if (puzzleMode || reviewReady) drawArrows();
    }
  }));
}

function showRoute() {
  const { kind, root, source } = route;
  const task = kind !== root;
  const page = subPage(route);
  const cause = page === pages.insights && causeName(route.cause);
  document.body.dataset.view = kind;
  document.body.dataset.source = source ?? "";
  const selected = task ? (kind === "review" ? "games" : "home") : root;
  for (const tab of document.querySelectorAll(".tabs button")) {
    if (tab.dataset.root === selected) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  }
  const view = page?.view ?? roots[kind];
  for (const id of [...Object.values(roots), ...Object.values(pages).map(other => other.view)]) $(id).hidden = id !== view;
  $("games-tools").hidden = kind !== "games" || !!page;
  $("root-header").hidden = task;
  const back = $("root-back");
  back.hidden = !page;
  if (page) {
    const from = entries.get(route.parent);
    const place = cause ? page.title : from?.page || titles[from?.tab || root];
    back.querySelector("span").textContent = place;
    back.setAttribute("aria-label", "Back to " + place);
    if (adding(page)) showSources();
  }
  $("today-date").hidden = $("week-link").hidden = kind !== "home" || !!page;
  $("insights-scope").hidden = page !== pages.insights;
  $("task-header").hidden = !task;
  $("workspace").hidden = !task;
  $("puzzle-rail").hidden = kind === "review" || !task;
  document.querySelector(".side-col").hidden = kind !== "review";
  $("game-meta").hidden = kind !== "review";
  const title = cause || (page ? pageTitle(page) : titles[kind] || trainingChoice(source).title);
  $(task ? "task-title" : "root-title").textContent = title;
  document.title = title + " · Chess Coach Board";
  labelBack();
  if (kind === "settings") showSettingsGroup();
}

export function labelBack(today = (entries.get(route.parent) ?? { tab: route.root }).tab === "home") {
  const back = $("task-back");
  back.querySelector("span").textContent = stormRunning ? "Exit" : today ? "Today" : "Back";
  back.setAttribute("aria-label", stormRunning ? "Exit" : today ? "Back to Today" : "Back");
  if (stormRunning) back.setAttribute("aria-haspopup", "dialog");
  else back.removeAttribute("aria-haspopup");
}

function goBack() {
  if (closeStormReview()) return;
  if (stormRunning) return leaveStorm();
  if (entries.has(route.parent)) history.back();
  else navigate(route.root, { replace: true, source: route.cause && route.source });
}

export function navigate(kind, opts = {}) {
  if (kind === "settings" && puzzleMode) opts = { source: "exercises", ...opts };
  const page = subPage(opts.entry || { kind, source: opts.source });
  const left = subPage(route);
  if (!opts.entry && !opts.replace && kind === route.kind && Object.hasOwn(roots, kind)) {
    if (page === left && opts.cause === route.cause) {
      if (kind === "home") refreshDrillProgress();
      if (kind === "settings" && opts.source && opts.source !== settingsGroup()) {
        setRoute({ source: opts.source });
        showRoute();
      }
      return;
    }
    if (!page && entries.get(route.parent)?.tab === kind) return goBack();
  }
  const gen = ++navGen;
  if (!opts.prepared) remember();
  const withinSettings = kind === "settings" && route.kind === "settings";
  if (route.kind === "settings" && !withinSettings) leaveSettings();
  closeModal();
  const leavingWeek = left === pages.progress;
  if (leavingWeek) $("week-full").hidePopover?.();
  const withinHome = kind === "home" && route.kind === "home" && (leavingWeek || page === pages.progress);
  if (leavingWeek) weekGen++;
  if (!withinHome) {
    chatGen++;
    coachAiToken++;
    stopSearches();
    positionGen++;
    reviewReady = false;
    invalidateNotes();
    $("coach-show").hidden = $("coach-mark").hidden = true;
    $("flag-index").textContent = "";
    $("review-meta").textContent = "";
    $("win-chance").textContent = "";
    ground.cancelMove();
    ground.stop();
    ground.setShapes([]);
    ground.setAutoShapes([]);
  }
  const outgoing = route;
  route = opts.entry || descriptor(kind, opts);
  if (!opts.pop) history[opts.replace ? "replaceState" : "pushState"](route, "", "/");
  const state = entries.get(route.id) || (kind === route.root && !page && !opts.reset ? { ...lastRoot.get(kind) } : {});
  if (kind === route.root && !page) state.tab = kind;
  if (page) state.page = pageTitle(page);
  const actions = userActions;
  entries.set(route.id, state);
  if (opts.pop && outgoing?.parent === route.id && outgoing.returnKey) state.focus = outgoing.returnKey;
  focusKey = "";
  restoring = true;
  $("route-message").textContent = opts.message || "";
  showRoute();
  if (kind === "settings" && !withinSettings) {
    state.focus = "root-title";
    state.y = 0;
  }
  if (page === pages.progress) {
    if ($("today-date").dateTime) renderWeek($("today-date").dateTime);
    refreshCatalogue();
  }
  if (withinHome || withinSettings) {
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
  if (kind === "home" && !opts.resume) {
    refreshDrillProgress();
    loadTodayCauses();
  }
  if (kind === "review") {
    $("workspace").inert = true;
    $("workspace").style.visibility = "hidden";
    $("game-meta").textContent = "Opening game…";
    setCoachAI("hidden");
    showCoachButton(false);
    document.querySelectorAll(".reading details").forEach(el => { el.open = false; });
    openReviewTab("mistakes");
    if ($("movelist").classList.contains("expanded")) toggleMoveList();
  } else {
    $("workspace").inert = false;
    $("workspace").style.visibility = "";
  }
  const activity = kind === "openings" ? "openings" : ["solve", "drill", "storm"].includes(kind) ? "puzzles" : "analyze";
  const ready = opts.prepared ? Promise.resolve() : setActivity(activity, {
    kind, source: route.source, resume: opts.resume || opts.pop, traverse: opts.pop, snapshot: state.snapshot,
    report: state.report, cause: route.cause, branch: route.branch,
  });
  if (kind === "home") renderTrain();
  if (kind !== route.root) {
    window.scrollTo(0, 0);
    $("task-title").focus({ preventScroll: true });
  } else if (!opts.pop) {
    window.scrollTo(0, 0);
    $("root-title").focus({ preventScroll: true });
  }
  if (kind !== route.root && !opts.pop && !opts.resume && (kind !== "review" || opts.open)) restoring = false;
  if (kind === "review" && !opts.open) {
    pendingGotoPly = route.node;
    pendingPractice = route.practice;
    batchInfo = null;
    onAnalysisReady(gen, state.cursor || opts.cursor || route.cursor, true);
  } else {
    ready.then(ok => {
      if (gen !== navGen) return;
      if (ok === false) {
        navigate("home", { replace: true, reset: true, message: "This puzzle is no longer active. Start again below." });
      } else if (restoring) finishEntry(gen, state, actions);
    });
  }
  if (kind === "games" && !page) {
    loadHistory();
    checkAnalysis();
    loadGamesSummary();
  }
  if (adding(page) && !opts.entry) openSource(route.source);
  return gen;
}

function renderTrain() {
  $("today-train").hidden = $("pz-mode-storm").hidden = !trainingEnabled;
  $("pz-mode-storm").disabled = false;
  $("pz-mode-books").hidden = !trainingEnabled || !trainingChoice("books").available;
  refreshCatalogue();
}

function showNext(part, status = "") {
  $("today-view").removeAttribute("aria-busy");
  $("today-invitation").hidden = $("today-next-board").hidden = part !== "next";
  $("today-complete").hidden = part !== "done";
  $("today-training-retry").hidden = part !== "failed";
  $("today-training-status").textContent = status;
}

async function configureTraining() {
  const gen = ++configGen;
  const cfg = await fetch("/api/puzzle/config").then(r => r.ok ? r.json() : null).catch(() => null);
  if (gen !== configGen) return;
  const failed = !!cfg?.error || typeof cfg?.enabled !== "boolean";
  trainingEnabled = !!cfg?.enabled && !failed;
  if (trainingEnabled) setPuzzleConfig(cfg);
  else {
    setTodayDate();
    $("today-streak").hidden = $("train-engine").hidden = true;
    if (failed) showNext("failed", unreachable());
    else showNext("off", "Training is disabled.");
  }
  renderTrain();
  if (route.kind === "home") refreshDrillProgress();
}

function unreachable() {
  return isLocalPage() ? "Couldn't load today's exercises." : "Can't reach the board on your Mac. Is it awake?";
}

export async function refreshDrillProgress() {
  const gen = ++drillProgressGen;
  const link = $("week-link");
  if (!trainingEnabled) {
    link.disabled = $("today-done-count").hidden = true;
    return;
  }
  const started = Date.now();
  const days = await fetch("/api/puzzle/day").then(r => r.ok ? r.json() : null).catch(() => null);
  if (gen !== drillProgressGen || route.kind !== "home") return;
  const valid = setTodayDate(days?.day);
  link.disabled = $("today-done-count").hidden = !valid;
  if (!valid) {
    showNext("failed", unreachable());
    renderExercises({}, null);
    if (!$("week-view").hidden && !week.length) navigate("home", { replace: true });
    return;
  }
  link.removeAttribute("aria-disabled");
  renderDailyStreak(days.daily_streak, days.best_daily_streak);
  dayStaleAt = nextDayHint(started);
  const { done, total } = drillProgress(days);
  $("today-summary").textContent = total ? `${done} of ${total} done` : "No goals due";
  if (!$("week-view").hidden && days.day !== week.at(-1)?.iso) renderWeek(days.day);
  const empty = new Set();
  for (let next; (next = nextExercise(days, empty)); empty.add(next.source)) {
    renderNext(days, next, empty);
    if (next.source === "lichess") return;
    const preview = await fetch("/api/puzzle/preview?source=" + next.source).then(r => r.ok ? r.json() : null).catch(() => null);
    if (gen !== drillProgressGen || route.kind !== "home") return;
    if (!preview?.empty) return renderPreview(preview);
  }
  const waiting = document.activeElement === $("today-continue");
  if (total) showNext("done");
  else showNext("off", "No goals due");
  renderExercises(days, null, empty);
  if (waiting) $("root-title").focus({ preventScroll: true });
}

function renderNext(days, next, empty) {
  const { source, title, day } = next;
  const button = $("today-continue");
  showNext("next");
  $("today-next-title").textContent = title;
  $("today-next-score").textContent = cardCount(next, empty) + (day?.done ? ` · First try ${day.clean}/${day.done}` : "");
  button.textContent = day?.done ? "Continue" : "Start";
  button.setAttribute("aria-label", button.textContent + " " + title);
  button.dataset.source = source;
  button.hidden = false;
  renderExercises(days, next, empty);
  const card = source + (day?.done ?? 0);
  if (card === nextCard) return;
  nextCard = card;
  nextPosition = "";
  $("today-next-board").innerHTML = source === "lichess" ? '<svg class="cover"><use href="#cover-lichess"/></svg>' : "";
}

function renderPreview(preview) {
  const position = preview?.fen ? JSON.stringify(preview) : "";
  if (position === nextPosition) return;
  nextPosition = position;
  $("today-next-board").replaceChildren(...(position ? [thumbnail(preview.fen, preview.side_to_move, preview.last_move)] : []));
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
  week = Array.from({ length: 7 }, (_, i) => {
    const date = new Date(day);
    date.setUTCDate(date.getUTCDate() + i - 6);
    const entry = { date, iso: date.toISOString().slice(0, 10) };
    entry.read = async () => {
      entry.progress = undefined;
      paintWeek();
      const days = await fetch("/api/puzzle/day?day=" + entry.iso).then(r => r.ok ? r.json() : null).catch(() => null);
      entry.progress = days?.day === entry.iso && validWeekDay(days) ? drillProgress(days) : null;
      paintWeek();
    };
    return entry;
  });
  drawWeek();
  for (const { read } of [...week].reverse()) {
    if (gen !== weekGen) return;
    await read();
  }
}

function dayName(date, options) {
  return date.toLocaleDateString("en-US", { timeZone: "UTC", ...options });
}

function drawWeek() {
  const cells = "<i></i>".repeat(exercises.length);
  const row = title => `<span>${escapeHtml(title)}</span><span class="bar" aria-hidden="true"><span></span></span><b></b>`;
  $("week-days").innerHTML = week.map(({ date, iso }) =>
    `<button type="button" data-key="day-${iso}" data-day="${iso}"><strong></strong><span class="stack" aria-hidden="true">${cells}</span>` +
    `<span class="weekday">${dayName(date, { weekday: "short" })}</span><span class="number">${date.getUTCDate()}</span></button>`
  ).join("");
  $("week-day-cards").innerHTML = "<ul>" + exercises.map(({ source, title }) =>
    `<li><button type="button" data-source="${source}" data-key="week-${source}">${row(title)}` +
    '<svg class="icon ahead" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 5l7 7-7 7"/></svg></button></li>'
  ).join("") + "</ul>";
  $("week-first-rows").innerHTML = "<ul>" + exercises.map(({ title }) => `<li>${row(title)}</li>`).join("") + "</ul>";
  const table = $("week-table");
  table.tHead.innerHTML = "<tr><td></td>" + week.map(({ date, iso }) =>
    `<th scope="col"><time datetime="${iso}">${dayName(date, { weekday: "short" })}<strong>${date.getUTCDate()}</strong></time></th>`
  ).join("") + "</tr>";
  table.tBodies[0].innerHTML = exercises.map(({ title }) =>
    `<tr><th scope="row">${escapeHtml(title)}</th>${"<td></td>".repeat(week.length)}</tr>`).join("");
}

function paintWeek() {
  const today = week.at(-1);
  const pressed = week.find(({ iso }) => iso === route.day) ?? today;
  for (const [i, entry] of week.entries()) {
    const { date, progress } = entry;
    const button = $("week-days").children[i];
    const count = progress ? `${progress.done} of ${progress.total} done` : progress === null ? "could not be loaded, retry" : "loading";
    button.setAttribute("aria-pressed", String(entry === pressed));
    button.setAttribute("aria-label", `${dayName(date, { weekday: "long", month: "long", day: "numeric" })}, ${count}`);
    button.querySelector("strong").textContent = progress ? progress.done : progress === null ? "Retry" : "";
    for (const [cell, el] of [...button.querySelector(".stack").children].entries()) {
      el.className = cell < progress?.done ? "filled" : "";
      el.hidden = !!progress && cell >= progress.total;
    }
    paintWeekDay(i, entry, entry === pressed);
  }
  paintDay(pressed, pressed === today);
  paintFirstTries();
}

function paintWeekDay(i, { progress, read }, pressed) {
  $("week-table").tHead.rows[0].cells[i + 1].classList.toggle("pressed", pressed);
  for (const [row, tr] of [...$("week-table").tBodies[0].rows].entries()) {
    const cell = tr.cells[i + 1];
    const { day, target, complete } = progress?.modes[row] ?? {};
    const score = target ? `${day?.done ?? 0}/${target}` : "—";
    cell.className = !target ? "" : complete ? "met" : day?.done ? "started" : "empty";
    cell.classList.toggle("pressed", pressed);
    cell.textContent = progress ? score : "";
    cell.setAttribute("aria-label", !progress ? progress === null ? "Failed" : "Loading…" :
      !target ? "No cards due" : complete ? score + " done" : score);
    if (progress === null && !row) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = "Retry";
      button.addEventListener("click", read);
      cell.append(button);
    }
  }
}

function paintRow(row, part, whole, text) {
  row.classList.toggle("met", !!whole && part >= whole);
  row.querySelector(".bar > span").style.width = (whole ? Math.min(part / whole, 1) * 100 : 0) + "%";
  row.querySelector("b").textContent = text;
}

function paintDay({ date, progress }, today) {
  $("week-day-title").textContent = (today ? "Today, " : dayName(date, { weekday: "long" }) + ", ") + dayName(date, { month: "short", day: "numeric" });
  $("week-day-done").innerHTML = progress ? `<strong>${progress.done}</strong> of ${progress.total} done` :
    progress === null ? "Could not load this day." : "Loading…";
  for (const [i, row] of [...$("week-day-cards").querySelectorAll("button")].entries()) {
    const { title, available } = trainingChoice(row.dataset.source);
    const { day, target } = progress?.modes[i] ?? {};
    const done = day?.done ?? 0;
    row.disabled = !today || !available;
    row.setAttribute("aria-label", !progress ? title : target ? `${title}, ${done} of ${target} done` : `${title}, no cards due`);
    paintRow(row, done, target, !progress ? "" : target ? `${done}/${target}` : "—");
  }
}

function paintFirstTries() {
  const read = week.filter(({ progress }) => progress);
  const label = ({ date }) => dayName(date, { month: "short", day: "numeric" });
  const [first, last] = [week[0], week.at(-1)];
  const range = label(first) + "–" + (first.date.getUTCMonth() === last.date.getUTCMonth() ? last.date.getUTCDate() : label(last));
  $("week-range").textContent = range + (week.some(({ progress }) => progress === null) ? ` · ${read.length} of ${week.length} days` : "");
  $("week-heading").querySelector("span").textContent = " · " + range;
  for (const [i, row] of [...$("week-first-rows").querySelectorAll("li")].entries()) {
    const days = read.map(({ progress }) => progress.modes[i].day);
    const sum = key => days.reduce((total, day) => total + (day?.[key] ?? 0), 0);
    paintRow(row, sum("clean"), sum("done"), sum("done") ? `${sum("clean")}/${sum("done")}` : "—");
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

export function shortGameDate(value) {
  const date = new Date(String(value).replaceAll(".", "-") + "T12:00:00");
  return Number.isNaN(+date) ? "" : date.toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

export function historyTimeControl(gameId, side) {
  const game = historyGames.find(g => g.game_id === gameId && g.reviewed_side === side);
  return timeControl(game?.pgn);
}

function renderLastGame(failed = false) {
  const [game] = historyGames;
  $("today-last").removeAttribute("aria-busy");
  $("today-game").hidden = !game;
  $("today-retry").hidden = !failed;
  $("today-import").hidden = failed || !!game;
  $("recent-status").textContent = failed ? "Could not load games." : game ? "" : "No games to review yet.";
  if (game) {
    $("today-opponent").textContent = gameTitle(game, game.reviewed_side, isMine(game));
    $("today-game-meta").textContent = gameFacts(game);
    $("today-game-rating").textContent = ratingText(game.rating, true);
  }
  renderReview();
}

function renderReview() {
  if ($("today-last").hasAttribute("aria-busy")) return;
  const [game] = historyGames;
  const playable = !!game?.has_pgn && !!game.pgn;
  const open = playable && !!liveReview && reviewId(game.pgn) === liveReview.game;
  $("today-review").hidden = !playable;
  $("today-review").textContent = open ? "Return to review" : "Review game";
  $("today-return").hidden = !liveReview || open;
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
    renderReview();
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
  renderExplanations(null);
  setRoute({ side: session.player });
  applySession(session);
  applyTimeline(tl);
  renderMistakeList(session.time_view?.moves);
  liveReview = { game: route.game, side: player };
  reviewReady = true;
  return { session, prevCur };
}

async function boot() {
  const gen = navGen;
  const entry = savedRoute(history.state);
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
      navigate("home", { replace: true, message: "Training is unavailable." });
    } else if (subPage(entry) === pages.progress && (!trainingEnabled || !$("today-training-retry").hidden)) {
      navigate("home", { replace: true, resume: true });
    } else {
      navigate(entry.kind, { entry, replace: true, resume: true, message: $("route-message").textContent });
    }
    return;
  }
  if (appMode && session?.empty) await maybeAutoload();
}

export async function setActivity(name, opts = {}) {
  const report = setOpeningsMode(name === "openings", opts.report);
  const puzzle = setPuzzleMode(name === "puzzles", opts);
  if (subPage(opts) === pages.insights) {
    const loaded = restoreInsights(opts.report, opts.cause);
    if (opts.traverse) await loaded;
  }
  if (opts.kind === "settings") await loadSettings();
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
    showBanner(banner, "Stockfish engine not found.", escapeHtml(sf.hint || "Install Stockfish to analyze games."), { err: true });
  } else if (arch.suboptimal && localStorage.getItem("hideArchBanner") !== "1") {
    showArchFixBanner(banner);
  } else if (!cl.ok && localStorage.getItem("hideClaudeSetupBanner") !== "1") {
    showBanner(
      banner,
      "AI chat &amp; AI coach summary are off",
      "The <code>claude</code> CLI isn't installed. " +
        "Everything else works. Install it from " +
        '<a href="https://code.claude.com/docs/en/quickstart" target="_blank" rel="noopener">code.claude.com/docs</a>, ' +
        "then run <code>claude auth login</code>.",
      { onDismiss: () => localStorage.setItem("hideClaudeSetupBanner", "1") }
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
  const failed = "Download failed — check your internet connection.";
  showBanner(
    banner,
    "Stockfish is the Intel build.",
    "It runs under Rosetta&nbsp;2. It works, but the native Apple&nbsp;Silicon (arm64) engine is noticeably faster.",
    {
      action: '<button class="sb-btn" type="button" aria-label="Download arm64 build">Download</button>',
      onDismiss: () => localStorage.setItem("hideArchBanner", "1"),
    }
  );
  const fix = banner.querySelector(".sb-btn");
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
      showBanner(banner, "Now using the native arm64 Stockfish.", "Analyses will run faster.");
    } else {
      fix.disabled = false;
      fix.textContent = "Retry";
      const msg = banner.querySelector(".sb-msg");
      msg.open = true;
      if (!msg.querySelector(".sb-err")) {
        const err = document.createElement("span");
        err.className = "sb-err";
        err.textContent = " " + ((res && res.error) || failed);
        msg.querySelector(".sb-more").append(err);
      }
    }
  });
}

function showBanner(banner, lead, more, { err = false, open = !isPhone(), action = "", onDismiss } = {}) {
  banner.classList.toggle("err", err);
  banner.innerHTML =
    `<details class="sb-msg"${open ? " open" : ""}><summary><b>${lead}</b><svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 9l7 7 7-7"/></svg></summary>` +
    `<div class="sb-more">${more}</div></details>${action}` +
    `<button class="sb-x" type="button" aria-label="Dismiss" title="Dismiss"><svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M6 18 18 6"/></svg></button>`;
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
    "Local analysis (Stockfish) works as normal, but " +
    "<b>Lichess game fetch</b> and the <b>endgame tablebase</b> need internet and won't be available.";
  if (!info.local_llm) {
    // No local LLM, so the AI chat / coach summary go through Claude over the network.
    msg +=
      " The <b>AI chat &amp; coach summary</b> also won't work — they need internet (or a " +
      "local LLM, which you can set up in Settings).";
  }
  msg += " Paste or upload a PGN to review a game.";
  showBanner(banner, "You're offline.", msg, { onDismiss: () => sessionStorage.setItem("hideOfflineBanner", "1") });
}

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
  const v = escapeHtml(info.latest);
  const lead = major ? `Major update v${v}.` : `v${v} is available.`;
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

  showBanner(banner, lead, how, { err: major, action, onDismiss: () => hideVersion(info) });
  const now = banner.querySelector("#update-now");
  if (now) now.addEventListener("click", () => applyUpdate(now));
  const guide = banner.querySelector("#update-guide");
  if (guide) guide.addEventListener("click", () => showAppUpdateGuide(banner, info));
}

function hideVersion(info) {
  localStorage.setItem("hideUpdateBanner", info.latest);
}

// The .app is read-only at runtime, so it can't self-update — expand the banner into step-by-step
// install instructions (incl. the one-time unsigned-app "Open" step) and reassure that data is kept.
function showAppUpdateGuide(banner, info) {
  const url = escapeHtml(info.release_url || "#");
  const steps =
    `<ol class="sb-steps">` +
    `<li><a href="${url}" target="_blank" rel="noopener">Download the latest version</a> from the Releases page (the <code>…-macos.zip</code>).</li>` +
    `<li>Double-click the downloaded <code>.zip</code> to unzip it.</li>` +
    `<li>If you still have <b>Tintin's AI Chess Analysis.app</b>, the app's name before the rename, move it to the Trash first: opening it again would bring back its old data folder.</li>` +
    `<li>Drag <b>Chess Coach Board.app</b> into your <b>Applications</b> folder, replacing the old one. (Any location works — it doesn't have to be Applications.)</li>` +
    `<li>First open: right-click the app → <b>Open</b> → <b>Open</b> (macOS asks once because the app isn't Apple-signed).</li>` +
    `<li>That's it — your games, analysis, and settings carry over automatically.</li>` +
    `</ol>`;
  showBanner(banner, `Update to v${escapeHtml(info.latest)}`, steps, {
    err: banner.classList.contains("err"), open: true, onDismiss: () => hideVersion(info),
  });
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
  const banner = $("update-banner");
  const close = banner.querySelector(".sb-x");
  const say = (lead, more, open = !isPhone()) => {
    banner.querySelector("summary b").textContent = lead;
    banner.querySelector(".sb-more").textContent = more;
    banner.querySelector(".sb-msg").open = open;
  };
  close.hidden = true;
  const res = await requestUpdateApply();
  close.hidden = false;
  if (res && res.ok) {
    if (!appMode) {
      say("Updated. Restart the app.", "Stop and re-run it to load the new version.");
      btn.remove();
      return;
    }
    say("Update staged.", "Quit and reopen the app to finish updating.");
    btn.textContent = "Quit now";
    btn.disabled = false;
    btn.onclick = () => {
      try {
        navigator.sendBeacon("/api/closing"); // app-liveness then shuts the server down
      } catch (_) {}
      window.close(); // works if the tab was script-opened; otherwise the message guides the user
    };
  } else {
    say("Couldn't update.", (res && res.error) || "Try again later.", true);
    btn.textContent = "Update now";
    btn.disabled = false;
  }
}

// Settings -> About -> "Check for updates". The startup banner only runs in app mode and is
// dismissible per version, so this is the way anyone else (a git checkout, a dev run, the board
// behind Claude Code) can find out a release is out, and re-check after dismissing. Forces a fresh
// GitHub lookup rather than trusting the throttled cache.
async function checkUpdateFromSettings() {
  const gen = settingsGen;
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
  if (gen !== settingsGen) return;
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
  batchInfo = { self_handle: res.self_handle };
  if (!quiet) sourceFeedback(`Syncing ${n} new Chess.com game${n === 1 ? "" : "s"} into My games.`);
  beginProvisional(res.first_pgn, res.first_side);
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
  const saving = settingsQueue.then(() => fetch("/api/settings", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username }),
  }));
  settingsQueue = saving.catch(() => {});
  try {
    const response = await saving;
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
    $("route-message").textContent = `Could not reach ${lichess ? "Lichess" : "Chess.com"} — pick a game from Games.`;
    return;
  }
  if (data.error || !(data.games || []).length) {
    $("route-message").textContent = data.error
      ? data.error
      : `No ${label} games found for ${username} — pick one from Games.`;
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
    renderProgress(null);
  }
}

function renderProgress(st) {
  const fill = $("analysis-progress-fill");
  drawProgress(st, $($("workspace").inert ? "route-message" : "analysis-progress-label"), fill);
}

function drawProgress(st, label, fill) {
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
function beginProvisional(pgn, side) {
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
  $("today-review-retry").hidden = true;
  liveReview = null;
  renderReview();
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
  renderExplanations(null);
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
  const hdr = pgnHeaders(pgn);
  currentGameUrl = hdr.url || null;
  updateGameLink();
  if (prov && prov.length >= 2) {
    timeline = prov;
    player = side === "white" || side === "black" ? side : "white";
    orient = player;
    renderMoveList(); // provisional notation: navigable immediately, glyphs fill in later
    gotoNode(0);
    provisionalMoved = false;
    $("game-meta").textContent = `${hdr.white || "White"} vs ${hdr.black || "Black"}`;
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
  btn.textContent = `Review ${label}'s side`;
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
  const opener = openingsMode && $("openings-view").querySelector(`[data-key="${CSS.escape(focusKey)}"]`);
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
  const gen = pasteIntent("Starting batch analysis…");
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
    $("paste-status").textContent = "Could not start analysis.";
    return;
  }
  if (res?.error || !res?.total_games || !res.first_pgn) {
    $("paste-status").textContent = res?.error || "No valid games found in that PGN.";
    return;
  }
  batchInfo = { self_handle: res.self_handle };
  beginProvisional(res.first_pgn, res.first_side);
  startPolling();
}

function watchBackground(version) {
  if (version !== sessionGen || pollTimer) return;
  startPolling(-1);
}

function startPolling(gen = navGen, first = null) {
  const version = sessionGen;
  let fetching = false;
  let doneGames;
  stopPolling();
  analysisNote = "";
  showAnalysis(first);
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
    const watched = gen === navGen;
    // Batch: surface each finished game in "My games" as it lands.
    if (st.total_games > 1 && st.done_games !== doneGames) {
      doneGames = st.done_games;
      loadHistory();
    }
    if (st.status === "pending") {
      showAnalysis(st);
      if (watched) renderProgress(st); // pending: advance the bar / ETA
      return;
    }
    stopPolling();
    if (st.status === "ready") analysisNote = analyzedNote(st);
    else if (!watched) analysisNote = st.error || "Analysis failed.";
    batchInfo = null;
    if (!watched) {
      loadHistory();
      refreshReturn(version);
    } else if (st.status === "ready") onAnalysisReady();
    else onAnalysisError(st.error);
  }, 800);
}
function stopPolling() {
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = null;
  analysisState = null;
}

async function checkAnalysis() {
  const version = sessionGen;
  const st = await fetch("/api/analysis-status").then((r) => r.json()).catch(() => null);
  if (st?.status === "pending" && version === sessionGen && !pollTimer) startPolling(-1, st);
}

function showAnalysis(st) {
  const changed = !analysisState !== !st;
  analysisState = st;
  if (changed) renderMyGames();
  else renderLatest();
}

function analyzedNote(st) {
  const total = st.total_games;
  if (!batchInfo && total === 1) return "";
  const failed = st.failed_games || 0;
  const who = batchInfo?.self_handle ? ` as ${batchInfo.self_handle}` : "";
  const note = `Analyzed ${failed ? `${total - failed} of ` : ""}${total} game${total === 1 ? "" : "s"}${who}.`;
  return failed ? `${note} ${st.error}` : note;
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
  renderReview();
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
    currentMistake = mistakes[cursor.currentMistake]?.node_index === cursor.anchorNode ? cursor.currentMistake : -1;
    anchorNode = clamp(cursor.anchorNode, 0, timeline.length - 1);
    pendingGotoPly = cursor.hidden >= 0 ? cursor.hidden : cursor.cur;
    pendingPractice = cursor.hidden >= 0;
    document.querySelectorAll(".reading details").forEach((el, i) => { el.open = !!cursor.disclosures?.[i]; });
    openReviewTab($("review-more").querySelector("details[open]")?.dataset.tab || "mistakes");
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
    if (at >= 0 && (!cursor || at === currentMistake)) await selectMistake(at);
    else {
      if (!cursor) anchorNode = node;
      gotoNode(node, cursor?.beforeNode === node);
      if (currentMistake >= 0) {
        $("mistakes").children[currentMistake].classList.add("active");
        renderExplanations(mistakes[currentMistake]);
      }
    }
  }
  // Keep the user where they were navigating; if they hadn't moved, jump to the first coach note, else the first mistake.
  else if ((restore || !provisionalMoved) && (coachNotes.length || mistakes.length)) {
    const at = restore && mistakes[session.current_index] ? session.current_index : 0;
    if (at || !coachNotes.length) await selectMistake(at);
    else await visitCoachNote(coachNotes[0]);
  } else {
    anchorNode = clamp(prevCur, 0, timeline.length - 1);
    gotoNode(anchorNode);
  }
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
  loadHistory(); // the just-analyzed game now appears in the list
}

function onAnalysisError(msg, reload) {
  restoring = false;
  const message = $("route-message");
  const text = msg || "Analysis failed.";
  const retry = () => {
    message.replaceChildren();
    if (reload) reload();
    else if (currentPgn) {
      pendingLanding = route.node != null;
      pendingPractice = route.practice;
      pendingGotoPly = route.node;
      openGame(currentPgn, route.side);
    }
  };
  analyzing = false;
  setAnalyzingUI(false);
  if ($("workspace").inert) {
    const button = document.createElement("button");
    button.textContent = "Retry";
    button.onclick = retry;
    message.replaceChildren(text + " ", button);
    $("game-meta").textContent = "Analysis failed";
    return;
  }
  $("analysis-error-text").textContent = text;
  $("review-retry").onclick = retry;
  $("mistakes").replaceChildren();
  updateNav();
}

// --- history / lichess panel ---------------------------------------------
// Preserves how far the user paged/scrolled, so refreshing
// the list after opening/analyzing a game doesn't force them to press "Show more" and re-scroll
// to find an older game they were looking at.
async function loadHistory() {
  const seq = ++historyGen;
  loadTodayCauses();
  if (historyMessage === HISTORY_FAILED) {
    historyMessage = "Loading…";
    renderMyGames();
  }
  let data;
  try {
    data = await fetch("/api/history").then(r => r.ok ? r.json() : null);
    if (data?.error || !Array.isArray(data?.games)) throw new Error("Invalid history");
  } catch (_) {
    if (seq !== historyGen) return;
    renderLastGame(true);
    historyMessage = HISTORY_FAILED;
    renderMyGames();
    return;
  }
  if (seq !== historyGen) return;
  historyLoaded = true;
  myPlayerId = data.player_id || "";
  historyGames = data.games || [];
  refreshDrillSource();
  // Keep the current page count (clamped to the list) so an expanded list stays expanded.
  historyCount = Math.min(Math.max(historyCount, HISTORY_PAGE), Math.max(historyGames.length, HISTORY_PAGE));
  renderLastGame();
  historyMessage = analysisNote;
  renderMyGames();
  if (subPage(route) === pages.insights) loadInsights();
}

function renderMyGames() {
  renderLatest();
  renderSpark();
  $("history-status").textContent = historyMessage;
  $("history-retry").hidden = historyMessage !== HISTORY_FAILED;
  const remaining = historyGames.length - historyCount;
  renderHistory(historyGames.slice(0, historyCount), "normal", "", remaining > 0 && {
    label: `Show more (${remaining})`,
    load() {
      historyCount += HISTORY_PAGE;
      renderMyGames();
    },
  });
  selectGame();
}

function setLine(id, value) {
  $(id).textContent = value;
  $(id).hidden = !value;
}

function latestGame() {
  return analysisState ? undefined : historyGames.find(isMine) || historyGames[0];
}

function renderLatest() {
  const st = analysisState;
  const g = latestGame();
  const empty = historyLoaded && !st && !g;
  $("latest-game").hidden = !st && !empty && (!g || !isPhone());
  const day = g && gameDate(g.date);
  setLine("latest-date", g ? "Last game" + (day ? " · " + day : "") : "");
  setLine("latest-title", st ? gameTitle(st, st.side) : g ? gameTitle(g, g.reviewed_side, isMine(g)) : "");
  setLine("latest-facts", g ? gameFacts(g) : "");
  setLine("latest-rating", ratingText(g?.rating, true));
  setLine("latest-reason", empty ? "No analyzed games yet. Choose a source or paste a PGN." : g && !canReview(g) ? NO_SAVED_PGN : "");
  setLine("latest-blunders", blunderText(g));
  $("latest-accuracy").innerHTML = g?.accuracy == null ? "" : `<strong>${accuracyText(g)}</strong> accuracy`;
  $("latest-accuracy").hidden = g?.accuracy == null;
  $("latest-open").hidden = !g || !canReview(g);
  $("latest-add").hidden = !empty;
  $("latest-progress").hidden = !st;
  if (st) drawProgress(st, $("latest-progress").querySelector("p"), $("latest-progress").querySelector(".bar > span"));
}

function renderSpark() {
  const first = new Date(Date.now() - 30 * 864e5).toISOString().slice(0, 10);
  const rated = historyGames.filter(g => isMine(g) && g.rating?.after != null && String(g.date).replaceAll(".", "-") >= first);
  const points = rated.filter(g => g.speed === rated[0].speed).map(g => g.rating.after).reverse();
  const svg = $("games-spark");
  svg.replaceChildren();
  if (points.length < 2) return;
  const low = Math.min(...points);
  const range = Math.max(...points) - low || 1;
  const line = points.map((rating, i) => [
    Math.round(5 + (84 * i) / (points.length - 1)), Math.round(30 - (24 * (rating - low)) / range),
  ]);
  const path = line.map(at => at.join(" ")).join(" ");
  svg.innerHTML = `<path d="M${path}V34H5Z" fill="currentColor" opacity=".1"/>` +
    `<path d="M${path}" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linejoin="round"/>` +
    line.slice(line.length > 8 ? -1 : 0).map(([x, y]) => `<circle cx="${x}" cy="${y}" r="3" fill="currentColor"/>`).join("");
}

async function loadGamesSummary() {
  const seq = ++summaryGen;
  const read = part => fetch(`/api/insights${part}?days=30&time_class=all`).then(r => r.ok ? r.json() : null).catch(() => null);
  const data = await read("");
  if (seq !== summaryGen) return;
  const count = data?.games == null ? "" : `${data.games} game${data.games === 1 ? "" : "s"}`;
  $("games-line").textContent = joined([count, "Last 30 days"]);
  const { win, loss, draw } = data?.results || {};
  const results = `${win} won · ${loss} lost` + (draw ? ` · ${draw} drawn` : "");
  $("games-totals").innerHTML = (count && `<strong>${count}</strong>`) + (data?.games ? ` <span>${results}</span>` : "") +
    (data?.avg_accuracy == null ? "" : ` <span><b>${data.avg_accuracy.toFixed(1)}%</b> average accuracy</span>`);
  const costs = data?.games && !isPhone() ? await read("/importance") : null;
  if (seq !== summaryGen) return;
  const cause = costs?.causes?.[0];
  const box = $("games-cause");
  box.hidden = !cause;
  if (!cause) return;
  box.querySelector(".cause > span").textContent = causeName(cause.key);
  box.querySelector(".cause > strong").textContent = cause.share + "%";
  box.querySelector(".bar > span").style.width = cause.share + "%";
}

function selectGame(key) {
  if (key) selectedGame = key;
  const games = isPhone() || $("history-col").hidden ? [] : historyGames.slice(0, historyCount).filter(canReview);
  const g = games.find(g => gameKey(g) === selectedGame) || games[0];
  for (const row of $("history-list").querySelectorAll("button[aria-pressed]")) {
    row.setAttribute("aria-pressed", String(row.dataset.key === gameKey(g)));
  }
  $("game-preview").hidden = !g;
  if (g) renderGamePreview(g);
}

function renderGamePreview(g) {
  const { worst, reviewed_side: side } = g;
  $("preview-title").textContent = gameTitle(g, side, isMine(g));
  $("preview-result").textContent = joined([sideWord(side), resultWord(g.player_result)]);
  $("preview-board").hidden = !worst;
  $("preview-mistake").innerHTML = !worst ? "<p>No mistake to show.</p>" :
    `<p><strong>Move ${worst.move_number} · ${resultWord(worst.classification)}</strong></p>` +
    `<p>Win chance <strong>${Math.round(worst.win_before)}% → ${Math.round(worst.win_after)}%</strong></p>`;
  $("preview-open").onclick = () => openGame(g.pgn, side);
  if (!worst) return;
  previewBoard ??= Chessground($("preview-board"), { viewOnly: true, coordinates: false, animation: { enabled: false } });
  const arrows = [worst.best_uci && arrowShape(worst.best_uci, "green"), worst.uci && arrowShape(worst.uci, "played")];
  previewBoard.set({ fen: worst.fen, orientation: side, drawable: { autoShapes: shapesOn(worst.fen, side, arrows.filter(Boolean)) } });
  previewBoard.redrawAll();
}

function sourceFeedback(message) {
  sourceMessage = message;
  $("source-status").textContent = message;
}

function sourceHint() {
  return $("source-list").childElementCount ? "" : "Select Load to see matching games.";
}

function placeSourceStatus(after) {
  const status = $("source-status");
  if (after) after.after(status);
  else if (status.closest("li")) $("source-list").before(status);
  return status;
}

function sourceIntent(message = "", after) {
  restoring = false;
  sourceMessage = "";
  placeSourceStatus(after).textContent = message;
  updatePasteHint();
  return ++navGen;
}

function pasteIntent(message = "") {
  restoring = false;
  if ($("source-status").textContent !== sourceMessage) {
    placeSourceStatus();
    sourceFeedback(sourceHint());
  }
  $("paste-status").textContent = message;
  return ++navGen;
}

let remoteRows;
function clearSourceRows() {
  remoteRows = null;
  supabaseGames = [];
  supabaseTotal = 0;
  $("source-list").replaceChildren();
  $("source-title").textContent = SOURCE_TITLES[sourceMode] || "";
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
  const pager = append && $("source-list").querySelector(".load-more");
  const gen = sourceIntent(`Loading from ${label}…`, pager);
  if (!append) {
    sourceMode = mode;
    clearSourceRows();
    $("source-status").scrollIntoView({ block: "nearest" });
  }
  let data;
  try {
    data = await fetch(`/api/${mode}/games?` + query).then(r => r.json());
  } catch {}
  if (gen !== navGen) return;
  if (data?.error || !Array.isArray(data?.games)) {
    sourceFeedback(data?.error || `Could not reach ${label}. Try again.`);
    return;
  }
  placeSourceStatus().textContent = "";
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
    $("source-status").textContent = "Could not reach Supabase.";
    return;
  }
  if (res?.error || typeof res?.analysed !== "boolean" || (res.analysed && !res.pgn)) {
    $("source-status").textContent = res?.error || "Could not open this game.";
    return;
  }
  if (!res.analysed) {
    showNotAnalysed(res.pgn, res.side, row);
    return;
  }
  $("source-status").textContent = "";
  batchInfo = null;
  stopPolling();
  beginProvisional(res.pgn, res.side);
  onAnalysisReady();
}

function showNotAnalysed(pgn, side, row) {
  const status = $("source-status");
  status.textContent = "Not analysed yet. " + (pgn ? "" : "No PGN available for this game.");
  if (!pgn) return;
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "primary";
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

const resultWord = (result) => result ? result[0].toUpperCase() + result.slice(1) : "";
const sideWord = (side) => (side === "white" ? "White" : side === "black" ? "Black" : "");
const joined = (parts) => parts.filter(Boolean).join(" · ");
const isMine = (g) => !!(g.is_me || (myPlayerId && g.player_id === myPlayerId));
const canReview = (g) => !!(g.has_pgn && g.pgn);
const accuracyText = (g) => g.accuracy.toFixed(1) + "%";

function gameKey(g, mode = "normal", side = g?.reviewed_side) {
  return g && mode + "-" + (g.game_id || reviewId(g.pgn || "")) + "-" + side;
}

function gameTitle({ white, black }, side, mine = true) {
  if (!mine || !sideWord(side)) return `${white || "?"} vs ${black || "?"}`;
  return (side === "white" ? black : white) || "Opponent";
}

function gameDate(value) {
  const day = shortGameDate(value);
  const year = String(value).slice(0, 4);
  return day && year !== String(new Date().getFullYear()) ? `${day}, ${year}` : day;
}

function gamePace(g) {
  return timeControl(g.pgn) || (g.speed && g.speed !== "unknown" ? resultWord(g.speed) : "");
}

function gameFacts(g) {
  return joined([sideWord(g.reviewed_side), gamePace(g), resultWord(g.player_result)]);
}

function ratingText(rating, withChange = false) {
  const { before, after } = rating ?? {};
  if (after == null) return "";
  if (before == null) return String(after);
  return withChange ? sessionRating({ start: before, end: after, change: after - before }) : `${before} → ${after}`;
}

function blunderText(g) {
  const n = g?.counts?.blunder;
  return n ? `${n} blunder${n === 1 ? "" : "s"}` : "";
}

function historyRow(g, mode, who) {
  const local = mode === "normal";
  const cloud = mode === "supabase";
  const side = local ? g.reviewed_side : cloud ? g.color : sideForUser(g, who);
  const color = sideWord(side);
  const title = cloud ? g.opponent || "Opponent" : gameTitle(g, side, !local || isMine(g));
  const result = local ? resultClass(g.player_result) : cloud ? resultClass(g.result) : remoteResult(g.result, side);
  const pace = cloud ? timeControl(g.pgn) || formatTimeControl(g.time_control) || resultWord(g.time_class) : gamePace(g);
  const meta = joined([color, pace, gameDate(cloud ? g.played_at?.slice(0, 10) : g.date)]);
  const rating = local ? ratingText(g.rating) : "";
  const numbers = [];
  if (g.accuracy != null) numbers.push(`<span class="accuracy">${accuracyText(g)}<span> accuracy</span></span>`);
  const blunders = g.counts?.blunder;
  if (blunders != null) {
    numbers.push(`<span class="blunders${blunders ? "" : " desktop"}">${blunders}<span> blunder${blunders === 1 ? "" : "s"}</span></span>`);
  }
  if (cloud && !g.has_session) numbers.push("<span>Not analysed yet</span>");
  if (!local && !cloud && !result && g.result && g.result !== "*") numbers.push(`<span>${escapeHtml(g.result)}</span>`);
  const disabled = !cloud && (local ? !canReview(g) : !g.pgn);
  const reason = disabled && (local ? NO_SAVED_PGN : "No PGN available for this game.");

  const li = document.createElement("li");
  li.hidden = local && isPhone() && g === latestGame();
  const row = document.createElement(disabled ? "div" : "button");
  row.className = "past-game" + (disabled ? " unavailable" : "");
  row.innerHTML =
    (color ? `<span class="piece ${side}" aria-hidden="true">${PAWN}</span>` : "") +
    `<span class="opponent"><strong>${escapeHtml(title)}</strong> <span class="meta">${escapeHtml(meta)}` +
    (g.opening ? `<span class="desktop">${meta ? " · " : ""}${escapeHtml(g.opening)}</span>` : "") + "</span>" +
    (reason ? ` <span class="reason">${reason}</span>` : "") + "</span> " +
    (result ? `<span class="result ${result}">${resultWord(result)}</span> ` : "") +
    (rating ? `<span class="rating">${rating}</span> ` : "") +
    (numbers.length ? `<span class="numbers">${numbers.join(" ")}</span>` : "");
  if (!disabled) {
    row.type = "button";
    row.dataset.key = gameKey(g, mode, side);
    const open = () => cloud ? openSupabaseGame(g.game_id, row) : openGame(g.pgn, side);
    if (local && !isPhone()) {
      row.setAttribute("aria-pressed", "false");
      row.insertAdjacentHTML("beforeend", '<svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 5l7 7-7 7"/></svg>');
      row.addEventListener("click", () => row.getAttribute("aria-pressed") === "true" ? open() : selectGame(row.dataset.key));
      row.addEventListener("keydown", (e) => {
        if (e.key !== "Enter") return;
        e.preventDefault();
        open();
      });
    } else row.addEventListener("click", open);
  }
  li.append(row);
  return li;
}

function renderHistory(games, mode, who, more) {
  const list = $(mode === "normal" ? "history-list" : "source-list");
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
    const next = [...list.children].slice(previous).find(li => !li.hidden && li.firstElementChild.matches("button"));
    (next?.firstElementChild || buttons.at(-1))?.focus();
  } else {
    buttons.find(button => button.dataset.key === active.dataset.key)?.focus({ preventScroll: true });
  }
}

function updateGameLink() {
  const link = $("game-link");
  link.hidden = !/^https?:\/\//i.test(currentGameUrl || "");
  if (link.hidden) return;
  let host = "the source site";
  try {
    host = new URL(currentGameUrl).hostname.replace(/^www\./, "");
  } catch (_) {}
  link.href = currentGameUrl;
  link.textContent = `Open this game on ${host}`;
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

function showSources() {
  const phone = isPhone();
  const source = SOURCES.includes(route.source) ? route.source : "add";
  const list = !phone || (source !== "add" && source !== "paste");
  for (const key of SOURCES) {
    const form = $(key + "-form");
    $("mode-" + key).hidden = !phone || source !== "add";
    form.hidden = phone && source !== key;
    form.parentElement.hidden = form.hidden && source !== "add";
  }
  for (const id of ["other-sources", "add-accounts"]) $(id).hidden = phone ? source !== "add" : id === "other-sources";
  for (const id of ["source-title", "source-status", "source-list"]) $(id).hidden = !list;
  $(phone ? "add-accounts" : "local-sources").before($("source-games"));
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

let settingsGen = 0;
let settingsQueue = Promise.resolve();
let openedGroup = null;
const storedSettings = {};
const settingsTurns = new Map();

function settingsGroup() {
  if (pages[route.source]?.root === "settings") return route.source;
  return isPhone() ? "" : "accounts";
}

function showSettingsGroup() {
  const group = settingsGroup();
  $("settings-list").hidden = !!group && isPhone();
  $("settings-body").hidden = !group;
  for (const row of document.querySelectorAll("#settings-list button")) {
    const open = row.dataset.group === group;
    if (open) row.setAttribute("aria-current", "true");
    else row.removeAttribute("aria-current");
    if (!open) continue;
    $("settings-group").querySelector("h2").textContent = row.querySelector("strong").textContent;
    $("settings-group").querySelector("p").textContent = row.querySelector(".meta").textContent;
  }
  for (const panel of document.querySelectorAll(".set-panel")) panel.hidden = panel.dataset.panel !== group;
  if (group === openedGroup) return;
  openedGroup = group;
  $("set-saved").textContent = "";
  closePhoneAccess();
  if (group === "phone") openPhoneAccess();
}

function leaveSettings() {
  settingsGen++;
  openedGroup = null;
  closePhoneAccess();
}

function takeSettings({ settings, secrets_hidden }) {
  for (const { dataset, type } of document.querySelectorAll("#settings-form [data-setting]")) {
    const key = dataset.setting;
    storedSettings[key] = type === "password" ? !!settings[key] || secrets_hidden.includes(key) : settings[key];
  }
}

function saveButton(input) {
  return input.closest("form").querySelector("button");
}

function showSaveButton(input, word) {
  const button = saveButton(input);
  const changed = input.value.trim() !== input.defaultValue;
  const kept = input.type === "password" && storedSettings[input.dataset.setting];
  const focused = document.activeElement === button;
  button.textContent = word ?? (kept && !changed ? "Saved" : "Save");
  button.disabled = input.disabled || word === "Saving…" || !changed;
  button.classList.toggle("saved", ["Saved", "Removed"].includes(button.textContent));
  if (focused && button.disabled && !isCoarsePointer()) input.focus({ preventScroll: true });
}

function offerRemoval(input) {
  if (input.value || !isLocalPage() || !storedSettings[input.dataset.setting]) return;
  const button = saveButton(input);
  button.textContent = "Remove";
  button.disabled = false;
  button.classList.remove("saved");
}

function drawField(input, sent) {
  const stored = storedSettings[input.dataset.setting];
  const typed = input.value.trim();
  const untouched = typed === (sent ?? input.defaultValue);
  if (input.type === "password") input.placeholder = stored ? (isLocalPage() ? "Saved (Backspace removes it)" : "Saved") : "";
  else input.defaultValue = stored;
  if (untouched) input.value = input.defaultValue;
  const word = input.type === "password" && !stored ? "Removed" : "Saved";
  showSaveButton(input, sent !== undefined && untouched ? word : undefined);
  const button = saveButton(input);
  if (sent !== undefined && button.classList.contains("saved")) $("set-saved").textContent = button.textContent;
}

function drawChoice(select, stored) {
  const value = stored || select.options[0].value;
  if (![...select.options].some(option => option.value === value)) select.add(new Option(`${value} (custom)`, value));
  select.value = value;
}

function drawSetting(control, sent) {
  const stored = storedSettings[control.dataset.setting];
  if (control.closest("form")) drawField(control, sent);
  else if (control.id === "set-lan-access") control.checked = !["", "127.0.0.1", "localhost", "::1"].includes(stored.trim().toLowerCase());
  else if (control.type === "checkbox") control.checked = stored;
  else if (control.type === "range") showStrictness(stored);
  else drawChoice(control, stored);
}

function showStrictness(elo) {
  $("set-skill-own").setAttribute("aria-pressed", String(!!elo));
  $("set-skill-auto").setAttribute("aria-pressed", String(!elo));
  $("skill-manual").hidden = !elo;
  $("skill-auto").hidden = !!elo;
  if (elo) $("set-elo").value = elo;
  const shown = parseInt($("set-elo").value, 10);
  $("set-elo-label").textContent = `${eloTier(shown)} · ~${shown} Elo`;
}

function chooseStrictness(button, elo) {
  if (button.getAttribute("aria-pressed") === "true") return;
  showStrictness(elo);
  saveSettings({ player_elo: elo }, $("set-elo"));
}

function drawProfile() {
  const { profile_recent, profile_lifetime } = storedSettings;
  const typed = [$("set-recent"), $("set-lifetime")].some(input => input.value.trim() !== input.defaultValue);
  const preset = Object.keys(PROFILE_PRESETS).find(mode =>
    PROFILE_PRESETS[mode].recent === profile_recent && PROFILE_PRESETS[mode].lifetime === profile_lifetime);
  $("set-profile-mode").value = (!typed && preset) || "custom";
  showDependentRows();
}

function chooseProfile() {
  const preset = PROFILE_PRESETS[$("set-profile-mode").value];
  if (preset) {
    for (const input of [$("set-recent"), $("set-lifetime")]) input.value = input.defaultValue;
    saveSettings({ profile_recent: preset.recent, profile_lifetime: preset.lifetime }, $("set-profile-mode"));
  }
  showDependentRows();
}

function showDependentRows() {
  const preset = PROFILE_PRESETS[$("set-profile-mode").value];
  $("profile-windows").hidden = !!preset;
  $("set-profile-hint").textContent = preset ? preset.hint : "Using your own window sizes from the fields below.";
  $("chesscom-sync-max-field").hidden = !$("set-chesscom-sync").checked;
  $("set-llm-key-header-row").hidden = !storedSettings.local_llm_api_key && !$("set-local-llm-key").value.trim();
}

function showEngineAndAi(stockfishOk) {
  $("set-sf-status").textContent = stockfishOk
    ? "Stockfish engine found ✓"
    : "Stockfish not found — analysis won't run until this points at the engine.";
  const key = storedSettings.anthropic_api_key;
  $("set-ai-backend").textContent = storedSettings.local_llm_base_url
    ? "Now using: your own model at the address above." +
      (key ? " It takes precedence — clear the address to use the Claude API key instead." : "")
    : key
      ? "Now using: the Anthropic API with your key (billed per token)."
      : "Now using: your Claude subscription via the `claude` CLI (no extra cost).";
}

let dialogGen = 0;

function modal() {
  return document.querySelector(".firstrun-overlay:not([hidden])");
}

export function showModal(dialog) {
  dialog.hidden = false;
  for (const el of document.querySelectorAll("body > :is(main,nav,.setup-banner)")) el.inert = true;
  dialog.querySelector("button, input").focus();
}

export function closeModal() {
  dialogGen++;
  const dialog = modal();
  if (!dialog) return;
  dialog.hidden = true;
  for (const el of document.querySelectorAll("body > :is(main,nav,.setup-banner)")) el.inert = false;
  if (dialog === $("book-photo")) return $("book-chapters").querySelector("summary").focus({ preventScroll: true });
  $(route.kind === "storm" ? "task-back" : "root-title").focus({ preventScroll: true });
}

async function loadSettings() {
  const gen = settingsGen;
  $("settings-status").textContent = "Loading…";
  $("settings-form").hidden = $("settings-retry").hidden = true;
  await settingsQueue;
  const data = await fetch("/api/settings").then((r) => r.json()).catch(() => null);
  if (gen !== settingsGen) return;
  const loaded = !!data?.settings;
  $("settings-status").textContent = loaded ? "" : "Could not load settings.";
  $("settings-form").hidden = !loaded;
  $("settings-retry").hidden = loaded;
  if (!loaded) return;
  takeSettings(data);
  for (const control of document.querySelectorAll("#settings-form [data-setting]")) drawSetting(control);
  for (const reason of document.querySelectorAll("#settings-form .set-reason")) reason.textContent = "";
  drawProfile();
  showEngineAndAi(data.stockfish_ok);
  $("set-version").textContent = `Chess Coach Board v${data.current_version || "?"}`;
  $("set-data-dir").value = data.data_dir || "";
  for (const id of ["set-saved", "set-update-status", "set-update-detail", "set-ollama-status"]) $(id).textContent = "";
  $("set-ollama-pick-row").hidden = true;
}

function showReason(control, text, failed = false) {
  const reason = control.closest(".setting").querySelector(".set-reason");
  reason.textContent = text;
  reason.classList.toggle("error", failed);
}

function saveSettings(patch, control) {
  const turn = {}, keys = Object.keys(patch);
  for (const key of keys) settingsTurns.set(key, turn);
  showReason(control, "");
  $("set-saved").textContent = "";
  if (control.closest("form")) showSaveButton(control, "Saving…");
  settingsQueue = settingsQueue.then(async () => {
    const answer = await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    }).then((r) => r.json()).catch(() => null);
    const saved = !!answer?.settings;
    if (saved) {
      takeSettings(answer);
      applySettings(patch, answer);
    }
    if (keys.some(key => settingsTurns.get(key) !== turn)) return;
    for (const key of keys) {
      settingsTurns.delete(key);
      const changed = document.querySelector(`#settings-form [data-setting="${key}"]`);
      drawSetting(changed, saved && changed === control ? patch[key] : undefined);
    }
    if (control.id === "set-profile-mode") drawProfile();
    showDependentRows();
    if (!saved) showReason(control, answer?.error || "Could not save settings.", true);
    else if (control.id === "set-lan-access") {
      showReason(control, "Saved. Restart the app for the network-access change to take effect.");
      if (openedGroup === "phone") openPhoneAccess();
    }
  }).catch(() => {});
}

function applySettings(patch, { settings, stockfish_ok }) {
  const saved = (...keys) => keys.some(key => key in patch);
  showEngineAndAi(stockfish_ok);
  if (saved("username")) {
    appUsername = settings.username;
    $("lichess-user").placeholder = appUsername;
    reflectSetAsMe();
  }
  if (saved("chesscom_username")) {
    chesscomUsername = settings.chesscom_username;
    $("chesscom-user").placeholder = chesscomUsername;
  }
  if (saved("chesscom_sync")) chesscomSync = settings.chesscom_sync;
  if (saved("personalize_history")) personalizeHistory = settings.personalize_history;
  if (saved("puzzle_animations", "puzzle_auto_advance", "puzzle_mistake_interleave")) setPuzzleSettings(settings);
  if (saved("coach_ai_auto")) coachAiAuto = settings.coach_ai_auto;
  if (saved("username", "chesscom_username", "aliases")) loadHistory();
}

function submitSetting(e) {
  e.preventDefault();
  const input = e.target.querySelector("[data-setting]");
  if (!saveButton(input).disabled) saveSettings({ [input.dataset.setting]: input.value.trim() }, input);
}

function typeSetting({ target }) {
  if (target.type === "range") showStrictness(target.value);
  if (!target.closest("form")) return;
  showReason(target, "");
  showSaveButton(target);
  if (target.type === "password") offerRemoval(target);
  showDependentRows();
}

function changeSetting({ target }) {
  const key = target.dataset.setting;
  if (target.id === "set-profile-mode") chooseProfile();
  else if (target.id === "set-ollama-model-select") suggestSetting("set-local-llm-model", target.value);
  else if (target.id === "set-lan-access") saveSettings({ web_host: target.checked ? "0.0.0.0" : "127.0.0.1" }, target);
  else if (target.id === "set-remember") changeRemember(target);
  else if (key && !target.closest("form")) saveSettings({ [key]: target.type === "checkbox" ? target.checked : target.value }, target);
  showDependentRows();
}

function suggestSetting(id, value) {
  $(id).value = value;
  typeSetting({ target: $(id) });
}

async function detectOllama() {
  const gen = settingsGen;
  const status = $("set-ollama-status");
  status.textContent = "Looking for models…";
  const url = $("set-local-llm-url").value.trim();
  let data;
  try {
    const q = url ? `?url=${encodeURIComponent(url)}` : "";
    data = await fetch(`/api/ollama/models${q}`).then((r) => r.json());
  } catch (_) {
    if (gen === settingsGen) status.textContent = "Could not reach the server.";
    return;
  }
  if (gen !== settingsGen) return;
  if (!data.ok) {
    status.textContent = data.error || "No model server found.";
    return;
  }
  if (!url) suggestSetting("set-local-llm-url", data.base_url);
  $("set-ollama-pick-row").hidden = !data.models.length;
  if (!data.models.length) {
    status.textContent =
      "The server is running but lists no models. Pull/add one first (Ollama: ollama pull qwen2.5-coder).";
    return;
  }
  const select = $("set-ollama-model-select");
  select.replaceChildren();
  for (const name of data.models) select.add(new Option(name, name));
  const current = $("set-local-llm-model").value.trim();
  select.value = data.models.includes(current) ? current : data.models[0];
  suggestSetting("set-local-llm-model", select.value);
  const next = $("set-local-llm-url").value.trim() === storedSettings.local_llm_base_url
    ? "pick one and save it."
    : "pick one, then save the address and the model.";
  status.textContent = `Found ${data.models.length} model${data.models.length === 1 ? "" : "s"} ✓ — ${next}`;
}

function openSource(source) {
  if (!isPhone()) return;
  if (source === "lichess") loadLichess($("lichess-user").value.trim());
  else if (source === "chesscom") loadChesscom($("chesscom-user").value.trim());
  else if (source === "supabase") loadSupabase();
}

function openPaste() {
  if (!adding(subPage(route)) || (isPhone() && route.source !== "paste")) navigate("games", { source: "paste" });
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
  const pgn = $("paste-pgn").value.trim();
  if (!pgn) {
    $("paste-status").textContent = "Paste or upload a PGN (one or many games), then Analyze.";
    return;
  }
  const n = countGames(pgn);
  $("paste-status").textContent =
    n > 1 ? `${n} games detected — all will be analyzed into My games.` : "1 game ready to analyze.";
}

// Kick off analysis of a PGN typed/uploaded/dropped into the Paste panel. Shared by the Analyze
// button, the file picker, and the drag-and-drop drop zone. Routes multi-game PGNs to openBatch.
function startPasteAnalysis(pgn, side, username) {
  if (modal() === $("firstrun")) closeModal();
  $("paste-status").textContent = "";
  if (countGames(pgn) > 1) openBatch(pgn, side, username);
  else openGame(pgn, side);
}

// Read a dropped/picked .pgn file, mirror it into the Paste textarea (so the user sees what loaded
// and can still pick a side), and — when `analyze` — start the sweep straight away. Dropping a file
// anywhere on the Games panel uses analyze=true so people don't have to click Upload then Analyze.
function loadPgnFile(file, analyze) {
  if (!file) return;
  openPaste(); // reveal the Paste panel so the loaded PGN is visible/editable
  const gen = pasteIntent("Reading PGN…");
  const reader = new FileReader();
  reader.onload = () => {
    if (gen !== navGen) return;
    $("paste-pgn").value = reader.result || "";
    updatePasteHint();
    const pgn = ($("paste-pgn").value || "").trim();
    if (!pgn) {
      $("paste-status").textContent = "That file had no PGN text.";
      return;
    }
    if (!analyze) return;
    startPasteAnalysis(pgn, $("paste-side").value || "auto", ($("paste-username").value || "").trim());
  };
  reader.onerror = () => {
    if (gen !== navGen) return;
    $("paste-status").textContent = "Could not read that file.";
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

// Drag-and-drop a .pgn onto Games or Add games to load + analyze it. dragenter/leave use a
// depth counter so the highlight doesn't flicker as the cursor crosses child elements.
function initPgnDrop() {
  for (const view of [$("history-col"), $("add-games")]) takePgnDrop(view);
  // Stop the browser from navigating away if a file is dropped outside the panel (only intercept
  // file drags, so dragging selected text into inputs/textarea still works normally).
  ["dragover", "drop"].forEach((ev) =>
    document.addEventListener(ev, (e) => {
      if (dragHasFiles(e)) e.preventDefault();
    })
  );
}

function takePgnDrop(col) {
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
      openPaste();
      $("paste-status").textContent = "Drop a .pgn file to analyze it.";
      return;
    }
    loadPgnFile(file, true);
  });
}

let boardRedrawPending = false;
function scheduleBoardRedraw() {
  // Chessground caches its bounds, so it needs a redraw to re-place pieces after the board's
  // rendered size changes.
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

function observeBoardLayout() {
  new ResizeObserver(scheduleBoardRedraw).observe($("board"));
}

const PHONE_HELP_HTML =
  `<details class="pp-help"><summary>Problems connecting?</summary><ul>` +
  `<li><b>Same Wi-Fi.</b> The phone has to be on the same Wi-Fi as this computer. Mobile data (4G/5G) won't work, so turn Wi-Fi on on the phone.</li>` +
  `<li><b>Guest or public Wi-Fi.</b> Guest, hotel, school and many office networks block devices from reaching each other. Use your main home network.</li>` +
  `<li><b>Firewall.</b> The first time, Windows (or a Mac with its firewall on) asks whether to allow incoming connections: choose Allow. On Windows, if you missed it: Windows Security, then Firewall &amp; network protection, then Allow an app through firewall.</li>` +
  `<li><b>The address changed.</b> After a router or computer restart the address can change. Open Settings → Phone again and scan the new code.</li>` +
  `<li><b>A remembered phone has to scan again.</b> See whether Remember phones on this network is still on: it goes off while a VPN is on and after a change of the router. If it is on, the phone's Wi-Fi address may have changed (on an iPhone: Private Wi-Fi Address): scan once more.</li>` +
  `<li><b>VPN.</b> A VPN on this computer can show the wrong address or block local connections. Pause it, then open Settings → Phone again.</li>` +
  `<li><b>Keep the app running.</b> The phone connects to this computer, so leave the app open and don't let the computer sleep.</li>` +
  `<li><b>"Not secure" in the browser</b> is expected: the board comes straight from your own computer over your Wi-Fi, without https.</li>` +
  `</ul></details>`;

let qrLibPromise = null;
let phoneGen = 0;
let pendingRemember = null;
function loadQrLib() {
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

function isLocalPage() {
  return ["127.0.0.1", "localhost", "::1", "[::1]"].includes(location.hostname);
}

async function openPhoneAccess() {
  closePhoneAccess();
  if (!isLocalPage()) return false;
  const gen = phoneGen;
  $("phone-access").innerHTML = `<p class="pp-note">Checking…</p>`;
  const st = await fetch("/api/phone-access").then((r) => r.json()).catch(() => null);
  await renderPhoneAccess(st, gen);
  return gen === phoneGen;
}

function closePhoneAccess() {
  phoneGen++;
  pendingRemember = null;
  $("set-remember").closest(".setting").hidden = true;
  $("phone-access").replaceChildren();
  $("set-lan-connect").textContent = "";
}

function phoneNetworkNote(st) {
  const notes = [];
  if (st.interface) {
    const ip = new URL(st.address || st.url).hostname;
    notes.push(`This computer's address is ${escapeHtml(ip)} (${escapeHtml(st.interface)}).`);
  }
  if (st.vpn) notes.push("A VPN is on; the phone must be on the same Wi-Fi.");
  return notes.length ? `<p class="pp-note">${notes.join(" ")}</p>` : "";
}

async function renderPhoneAccess(st, gen) {
  let qr = "";
  if (st?.active && st.url) {
    try {
      const lib = await loadQrLib();
      const code = lib(0, "M");
      code.addData(st.url);
      code.make();
      qr = `<img alt="QR code for ${escapeHtml(st.address || st.url)}" src="${code.createDataURL(4, 0)}">`;
    } catch (_) {}
  }
  if (gen !== phoneGen) return;
  const box = $("phone-access");
  if (!st) {
    box.innerHTML = `<p class="pp-note">Couldn't check right now. Try again in a moment.</p>`;
    return;
  }
  if (st.active && st.url) {
    box.innerHTML =
      `<figure>${qr}<figcaption>Scan it with your phone’s camera. Both need the same Wi-Fi.</figcaption></figure>` +
      `<p class="pp-url">${escapeHtml(st.address || st.url)}</p>` +
      phoneNetworkNote(st) +
      `<p class="pp-note">The code contains a private pairing key, so don't share a screenshot of it. ` +
      `Typing just the address works only on a phone that is remembered. Paired phones stay paired when the app restarts.</p>` +
      `<div class="pp-key"><p>If someone else may have seen the code, make a new key.</p>` +
      `<button type="button" id="pp-new-key" class="secondary">New key</button>` +
      `<div id="pp-replace" hidden><p>Phones that are connected now have to scan again.</p>` +
      `<button type="button" id="pp-cancel-key" class="primary">Cancel</button> ` +
      `<button type="button" id="pp-replace-key" class="secondary">New key</button>` +
      `<p id="pp-key-state" class="set-reason" role="status"></p></div></div>` +
      `<p class="pp-keep">Keep this computer on and the app running while you use your phone. ` +
      `If the computer sleeps, shuts down, or the app is closed, the phone can't reach the board.</p>` +
      (st.restart_needed ? `<p class="pp-note">Network access is switched off and stops after the next restart.</p>` : "") +
      PHONE_HELP_HTML;
    $("pp-new-key").onclick = () => askForNewKey(true);
    $("pp-cancel-key").onclick = () => askForNewKey(false);
    $("pp-replace-key").onclick = newPairingKey;
    showRemember(st);
    return;
  }
  if (st.active) {
    box.innerHTML =
      `<p class="pp-note">This computer doesn't seem to be on a network right now. Connect it to Wi-Fi and try again.</p>` +
      phoneNetworkNote(st) +
      PHONE_HELP_HTML;
    return;
  }
  if (st.enabled) {
    box.innerHTML = `<p>Almost there: restart the app so your phone can connect. The QR code will show up here afterwards.</p>`;
    $("set-lan-connect").textContent = `Once restarted, on a phone or tablet on the same Wi-Fi scan the QR code under Settings → Phone (the board is at ${st.address || `http://<this computer's LAN IP>:${st.port}`}; a phone that is not remembered must scan the code first).`;
    return;
  }
  box.innerHTML = `<p>Phone access is off.</p>`;
}

function showRemember({ remember, remembered }) {
  const control = $("set-remember"), count = $("set-remember-count");
  control.closest(".setting").hidden = false;
  control.checked = remember;
  showReason(control, "");
  count.textContent = !remember ? "" : !remembered
    ? "Scan the code, or open the board again on a phone that is connected already. It will be remembered."
    : remembered === 1 ? "1 phone is remembered." : `${remembered} phones are remembered.`;
}

async function changeRemember(control) {
  if (pendingRemember !== null) {
    control.checked = pendingRemember;
    return;
  }
  const gen = phoneGen, on = control.checked;
  pendingRemember = on;
  showReason(control, "");
  const answer = await fetch("/api/phone-access/remember", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ on }),
  }).then((r) => r.json()).catch(() => null);
  if (gen !== phoneGen) return;
  pendingRemember = null;
  if (answer?.ok) showRemember(answer);
  else {
    control.checked = !on;
    showReason(control, answer?.error || "Could not save this.", true);
  }
}

function askForNewKey(asking) {
  $("pp-new-key").hidden = asking;
  $("pp-replace").hidden = !asking;
  $("pp-key-state").textContent = "";
  $(asking ? "pp-cancel-key" : "pp-new-key").focus({ preventScroll: true });
}

async function newPairingKey() {
  const gen = phoneGen;
  const button = $("pp-replace-key"), state = $("pp-key-state");
  button.disabled = true;
  button.textContent = "Making a new key…";
  state.textContent = "";
  const answer = await fetch("/api/phone-access/new-key", { method: "POST" }).then((r) => r.json()).catch(() => null);
  if (gen !== phoneGen) return;
  if (answer?.ok) {
    if (await openPhoneAccess()) $("pp-new-key")?.focus({ preventScroll: true });
    return;
  }
  button.disabled = false;
  button.textContent = "New key";
  state.textContent = answer?.error || "Could not make a new key.";
}

function initNavigation() {
  route = descriptor("home");
  entries.set(route.id, { tab: "home" });
  scheduleDayHint();
  document.addEventListener("visibilitychange", refreshDayIfStale);
  document.addEventListener("focusin", e => {
    if (!modal() && !e.target.closest("nav")) focusKey = controlKey(e.target);
  });
  document.addEventListener("click", e => {
    userActions++;
    if (!modal() && !e.target.closest("nav")) focusKey = controlKey(e.target);
  }, true);
  document.addEventListener("scroll", captureOffsets, true);
  document.addEventListener("toggle", () => {
    if (!$("workspace").hidden) scheduleBoardRedraw();
  }, true);
  for (const tab of document.querySelectorAll(".tabs button")) {
    tab.addEventListener("click", () => navigate(tab.dataset.root));
  }
  document.querySelector(".brand").addEventListener("click", () => navigate("home"));
  $("task-back").addEventListener("click", goBack);
  $("storm-exit-keep").addEventListener("click", closeModal);
  $("root-back").addEventListener("click", goBack);
  const link = $("week-link");
  link.addEventListener("click", () => {
    if (!link.disabled && !link.hasAttribute("aria-disabled") && !$("today-view").hidden) {
      navigate("home", { source: "progress" });
    }
  });
  function importGame() {
    navigate("games", { source: "paste" });
  }
  $("today-import").addEventListener("click", importGame);
  $("pz-import").addEventListener("click", importGame);
  $("pz-home").addEventListener("click", () => navigate("home"));
  $("today-to-progress").addEventListener("click", () => navigate("home", { source: "progress" }));
  $("week-days").addEventListener("click", e => {
    const button = e.target.closest("button");
    if (!button) return;
    setRoute({ day: button.dataset.day });
    const { progress, read } = week.find(({ iso }) => iso === route.day);
    if (progress === null) read();
    else paintWeek();
  });
  $("today-review").addEventListener("click", () => {
    const [{ pgn, reviewed_side }] = historyGames;
    if (reviewId(pgn) === liveReview?.game) navigate("review", liveReview);
    else openGame(pgn, reviewed_side);
  });
  $("today-return").addEventListener("click", () => {
    if (liveReview) navigate("review", liveReview);
  });
  $("today-review-retry").addEventListener("click", async () => {
    $("today-review-retry").disabled = true;
    await refreshReturn(sessionGen);
    $("today-review-retry").disabled = false;
  });
  $("pz-mode-storm").addEventListener("click", () => {
    if (trainingEnabled && route.kind === "home") navigate("storm");
  });
  function startSource(e) {
    const button = e.target.closest("button[data-source]");
    if (!trainingEnabled || !button || button.disabled || route.kind !== "home") return;
    const choice = trainingChoice(button.dataset.source);
    if (choice.available) navigate(choice.kind, choice);
  }
  $("today-view").addEventListener("click", startSource);
  $("week-day-cards").addEventListener("click", startSource);
  $("today-retry").addEventListener("click", () => {
    $("recent-status").textContent = "Loading games…";
    loadHistory();
  });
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
    const entry = savedRoute(e.state);
    if (!validRoute(entry) || (subPage(entry) === pages.progress && !$("today-date").dateTime)) {
      return navigate("home", { replace: true });
    }
    navigate(entry.kind, { entry, pop: true });
  });
  document.addEventListener("keydown", e => {
    userActions++;
    if (e.key === "Tab" && modal()) {
      const list = [...modal().querySelectorAll("button, input, select, textarea, a[href], summary")]
        .filter(el => !el.disabled && !el.closest('[inert], [tabindex="-1"]') && el.getClientRects().length);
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
  for (const [brush, color] of [["green", "best"], ["red", "played"], ["blue", "ink"], ["yellow", "ink"]]) {
    ground.state.drawable.brushes[brush] = { key: brush, color: `var(--${color})`, opacity: 1, lineWidth: 10 };
  }
  for (const press of ["mousedown", "touchstart"]) {
    $("board").addEventListener(press, () => ground.state.dom.bounds.clear(), { capture: true, passive: true });
  }

  observeBoardLayout();

  initTransport();
  $("back").addEventListener("click", stepBack);
  $("fwd").addEventListener("click", stepForward);
  $("coach-back").addEventListener("click", stepBack);
  $("coach-next").addEventListener("click", stepForward);
  for (const id of ["coach-show", "coach-lesson", "coach-close"]) $(id).addEventListener("click", toggleCoachNote);
  for (const id of ["compare-played", "compare-better"]) $(id).addEventListener("click", () => chooseRow(id));
  $("prev-mistake").addEventListener("click", () => selectMistake(previousMistake()));
  $("next-mistake").addEventListener("click", () => selectMistake(nextMistake()));
  $("reset").addEventListener("click", () => gotoNode(exploring ? exploreBaseNode : anchorNode, exploring && exploreBaseNode === beforeNode));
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
    if (route.kind === "home") loadTodayCauses();
    openReviewTab($("review-tabs").querySelector('[aria-pressed="true"]').dataset.tab);
    if (route.kind === "games") {
      renderMyGames();
      loadGamesSummary();
    }
    fitStormReview();
    if (Object.hasOwn(roots, route.kind)) showRoute();
    if (!reviewReady) return;
    renderMoveBadge();
    highlightCurrentMove();
  });
  for (const tab of $("review-tabs").children) tab.addEventListener("click", () => openReviewTab(tab.dataset.tab));
  $("review-moves").addEventListener("toggle", highlightCurrentMove);
  $("graph").addEventListener("click", onGraphClick);
  $("movelist-expand").addEventListener("click", toggleMoveList);
  $("coach-ai-btn").addEventListener("click", () => fetchCoachAI());
  $("coach-toggle").addEventListener("click", () => {
    quickSummaryUserExpanded = !quickSummaryUserExpanded;
    syncQuickSummary();
  });
  $("chat-form").addEventListener("submit", sendChat);

  $("games-add").addEventListener("click", () => navigate("games", { source: "add" }));
  $("latest-add").addEventListener("click", () => navigate("games", { source: "add" }));
  $("latest-open").addEventListener("click", () => {
    const g = latestGame();
    if (g) openGame(g.pgn, g.reviewed_side);
  });
  $("history-retry").addEventListener("click", () => {
    $("root-title").focus({ preventScroll: true });
    loadHistory();
  });
  for (const source of SOURCES) $("mode-" + source).addEventListener("click", () => navigate("games", { source }));
  $("add-accounts").addEventListener("click", () => navigate("settings", { source: "accounts" }));
  for (const source of Object.keys(SOURCE_TITLES)) {
    $(source + "-form").addEventListener("input", () => {
      if (source === "lichess") reflectSetAsMe();
      if (sourceMode && sourceMode !== source) return;
      sourceIntent();
      clearSourceRows();
      sourceFeedback(sourceHint());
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
  initPgnDrop(); // drag a .pgn onto Games or Add games to load + analyze it
  $("paste-form").addEventListener("input", e => {
    if (e.target.type === "file") return;
    pasteIntent();
    updatePasteHint();
  });
  $("paste-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const pgn = $("paste-pgn").value.trim();
    if (!pgn) {
      $("paste-status").textContent = "Paste or upload a PGN first.";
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
      sourceFeedback("Set your chess.com username in Settings first.");
      return;
    }
    noteChesscomRefresh();
    syncChesscom(false);
  });
  // Hint shortcut: jump straight to the Paste PGN form.
  $("chesscom-hint-paste").addEventListener("click", () => {
    openPaste();
    restoring = false;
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
    loadHistory(); // "My games" now resolves to this account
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
  initPhotos();
  $("show-answer").addEventListener("click", stampCursor);
  initTraining();

  for (const row of document.querySelectorAll("#settings-list button")) {
    row.addEventListener("click", () => {
      if (row.dataset.group === "phone" && openedGroup === "phone") openPhoneAccess();
      else navigate("settings", { source: row.dataset.group });
    });
  }
  $("settings-form").addEventListener("submit", submitSetting);
  $("settings-form").addEventListener("input", typeSetting);
  $("settings-form").addEventListener("change", changeSetting);
  $("settings-form").addEventListener("keydown", (e) => {
    if (e.target.type === "password" && ["Backspace", "Delete"].includes(e.key)) offerRemoval(e.target);
  });
  $("settings-retry").addEventListener("click", () => {
    $("root-title").focus({ preventScroll: true });
    loadSettings();
  });
  $("set-skill-own").addEventListener("click", (e) => chooseStrictness(e.currentTarget, $("set-elo").value));
  $("set-skill-auto").addEventListener("click", (e) => chooseStrictness(e.currentTarget, ""));
  $("set-ollama-detect").addEventListener("click", detectOllama);
  $("set-check-update").addEventListener("click", checkUpdateFromSettings);
  if (!isLocalPage()) {
    $("set-ollama-detect").hidden = $("set-ollama-detect").disabled = true;
    for (const note of document.querySelectorAll(".set-elsewhere")) {
      note.hidden = false;
      for (const el of note.closest(".setting").querySelectorAll("input, select, button")) el.hidden = el.disabled = true;
    }
  }
  window.addEventListener("keydown", (e) => {
    // Escape blurs the chat box (or any field) so board hotkeys work again.
    if (e.key === "Escape" && (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA")) {
      e.target.blur();
      return;
    }
    if (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA") return;
    if (e.defaultPrevented || modal() || e.ctrlKey || e.altKey || e.metaKey ||
        e.target.closest?.("select, [contenteditable]") || !window.getSelection().isCollapsed ||
        ([" ", "Enter"].includes(e.key) && e.target.closest?.("button, a, summary, [role=button]"))) return;
    if (e.key === "Enter" && puzzleMode && route.kind !== "storm" && $("pz-next").offsetWidth) {
      e.preventDefault();
      $("pz-next").click();
      return;
    }
    if (solutionPlay) {
      // Scrub the solution with the arrow keys, mirroring the step buttons (Storm review + Solve).
      if (e.key === "ArrowLeft") { e.preventDefault(); solutionStep(-1); return; }
      if (e.key === "ArrowRight") { e.preventDefault(); solutionStep(1); return; }
    }
    if (e.key === "1" || e.key === "2") {
      const answers = document.querySelectorAll(`#pz-ask [aria-keyshortcuts="${e.key}"]`);
      [...answers].find(button => button.offsetWidth)?.click();
      return;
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
      selectMistake(nextMistake());
    } else if (e.key === "p" || e.key === "P") {
      e.preventDefault();
      selectMistake(previousMistake());
    }
  });

  loadAll();
  loadHistory(); // populate the games panel regardless of whether a game is loaded
}

init();
