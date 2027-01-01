import { Chess } from "/vendor/chess.min.js";
import {
  $,
  analyzing,
  betterMove,
  boardChance,
  canChooseArrow,
  capitalize,
  chess,
  chosenRow,
  coachNoteOpen,
  cur,
  currentPgn,
  escapeHtml,
  exploreLine,
  exploreVerdict,
  exploring,
  finishPractice,
  isPhone,
  mistakes,
  moveDirection,
  orient,
  player,
  playerChance,
  renderMarkdown,
  reviewKey,
  reviewedMoveNode,
  setChatSession,
  squareXY,
  syncQuickSummary,
  timeline,
} from "/main.js";
import { puzzleMode } from "/training.js";

// --- verdict / status ----------------------------------------------------
function moveOnBoard() {
  if (!exploring) {
    if (hiddenAnswerNode >= 0 || reviewedMoveNode() === cur) return null;
    const played = timeline[cur - 1];
    return played && { uci: played.move_uci, san: played.move_san, grade: played.classification || "" };
  }
  const last = chess.history({ verbose: true }).pop();
  if (!last) return null;
  const { classification = "", is_engine_best } = exploreVerdict || {};
  const grade = classification === "best" && !is_engine_best ? "good" : classification;
  return { uci: last.lan, san: last.san, grade: exploreVerdict === "pending" ? "pending" : grade };
}

const moveIcon = (uci) =>
  `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true">` +
  `<path d="M10 22V10H6.5L12 2l5.5 8H14v12Z" transform="rotate(${moveDirection(uci).turn} 12 12)"/></svg>`;

export function chanceBar(chance, before = chance) {
  return `<span class="bar" style="--before: ${before.percent}%"><span style="width: ${chance.percent}%"></span></span>`;
}

const chanceText = (chance) => `<strong class="${chance.mate ? "mate" : ""}">${chance.text}</strong>`;

export function renderVerdict() {
  const verdict = exploring ? exploreVerdict : null;
  if (verdict?.error) {
    $("verdict").innerHTML = `<p>${escapeHtml(verdict.error)}</p>`;
    return;
  }
  const { uci, san, grade } = moveOnBoard() || { san: "Start", grade: "" };
  const reply = verdict?.refutation_line_san?.[0];
  const answer = verdict?.answer || "";
  const best = reply && !answer.includes(reply) ? `<b>Best reply ${escapeHtml(reply)}</b> ` : "";
  $("verdict").innerHTML =
    `<div class="move-line">${uci ? moveIcon(uci) : ""}<b>${escapeHtml(san)}</b>` +
    `<span class="grade ${grade}">${grade === "pending" ? "Evaluating…" : capitalize(grade)}</span></div>` +
    (boardChance ? `<div class="chance-line"><span>Win chance</span>${chanceBar(boardChance)}${chanceText(boardChance)}</div>` : "") +
    (best || answer ? `<p>${best}${escapeHtml(answer)}</p>` : "");
}

function renderRow(id, { uci, san }, word, chance, before, sentence) {
  const row = $(id);
  if (canChooseArrow()) row.setAttribute("aria-pressed", String(chosenRow === id));
  else row.removeAttribute("aria-pressed");
  row.innerHTML =
    `${moveIcon(uci)}<b>${escapeHtml(san)}</b><span class="word">${word}</span>` +
    chanceBar(chance, before) + chanceText(chance) +
    (sentence ? `<span class="sentence">${escapeHtml(sentence)}</span>` : "");
}

export function renderCompare() {
  const node = reviewedMoveNode();
  const { move_uci: uci, move_san: san, classification, mistake_index } = timeline[node];
  const before = playerChance(timeline[node]);
  const better = betterMove();
  const { compare } = mistakes[mistake_index] ?? timeline[node];
  const theirs = timeline[node].is_my_move === false;
  const word = theirs && classification !== "good" ? "Their " + classification : capitalize(classification);
  $("compare-played").classList.toggle("good", classification === "good");
  renderRow("compare-played", { uci, san }, word, playerChance(timeline[node + 1]), before, compare?.played);
  $("compare-better").hidden = !better;
  if (better) renderRow("compare-better", better, theirs ? "Better for them" : "Better", before, before, compare?.better);
}

function nodeLabel(i) {
  const n = timeline[i];
  if (!n || i === 0) return "the start";
  const prev = timeline[i - 1];
  return `${prev.move_number}${prev.color === "white" ? "." : "…"} ${prev.move_san}`;
}

export function renderTriedFacts(facts, line) {
  const el = $("tried-facts");
  el.innerHTML = facts ? gameMoveLine(facts) + factsHtml(facts, line, true) : "";
  if (!facts) return;
  wireSteps(el, facts, line);
  $("review-lines").hidden = false;
}

export function updateStatus() {
  renderVerdict();
  renderMoveBadge();
  renderNote();
}

// Phone only: a chess-app-style badge on the square a move landed on, so good vs. blunder is
// readable on the board itself (the text verdict sits below it on a small screen). Covers a move you
// tried (pulsing "…" until the engine answers) and, while stepping through the game, both players'
// graded moves. A no-op on desktop, where the badge layer is display:none anyway.
const MOVE_BADGES = { best: "★", good: "✓", inaccuracy: "?!", mistake: "?", blunder: "??", pending: "…" };
export function renderMoveBadge() {
  const layer = $("move-badge-layer");
  if (!layer) return;
  layer.innerHTML = "";
  if (!isPhone() || puzzleMode || hiddenAnswerNode >= 0) return;
  const { uci, grade } = moveOnBoard() || {};
  if (!MOVE_BADGES[grade]) return;
  const xy = squareXY(uci.slice(2, 4), orient);
  const badge = document.createElement("div");
  badge.className = `move-badge ${grade}`;
  badge.style.left = xy.left;
  badge.style.top = xy.top;
  badge.innerHTML = `<span><b>${MOVE_BADGES[grade]}</b></span>`;
  layer.appendChild(badge);
}

export function renderExplanations(mistake) {
  explained = mistake;
  if (noteNode >= 0) renderNoteFacts(noteNode);
  const explain = mistake?.explain || {};
  $("explanations").innerHTML =
    explainLines("Better line", explain.best) +
    explainLines("Played line", explain.played);
}

function explainLines(title, lines) {
  if (!lines || !lines.length) return "";
  return (
    `<div class="explain"><div class="explain-title">${title}</div>` +
    lines.map((line) => `<div class="explain-move">${escapeHtml(line)}</div>`).join("") +
    `</div>`
  );
}

let notes = new Map();
export let coachNotes = [];
let notesGen = 0;
let noteVersion = 0;
let noteNode = -1;
export let hiddenAnswerNode = -1;
let explained = null;
const drafts = new Map();
const triedLines = new Map();
const playedFacts = new Map();
const stepEvals = new Map();

const isPrefix = (a, b) => a.length <= b.length && a.every((uci, i) => uci === b[i]);
const moveOf = (uci) => ({ from: uci.slice(0, 2), to: uci.slice(2, 4), promotion: uci[4] });
const signed = (n) => (n > 0 ? `+${n}` : n < 0 ? `−${-n}` : "=");

export function recordTriedLine(fen, ucis) {
  const kept = (triedLines.get(fen) || []).filter((line) => !isPrefix(line, ucis));
  if (!kept.some((line) => isPrefix(ucis, line))) kept.push(ucis.slice());
  triedLines.set(fen, kept);
}

function draftKey(ply) {
  return reviewKey() + ":" + ply;
}

export function invalidateNotes() {
  notesGen++;
  noteVersion++;
  noteNode = -1;
  coachNotes = [];
  $("note").hidden = true;
  $("review-lines").hidden = true;
}

export async function loadNotes() {
  invalidateNotes();
  const gen = notesGen;
  notes = new Map();
  triedLines.clear();
  playedFacts.clear();
  let res = null;
  try {
    res = await fetch("/api/notes").then((r) => r.json());
  } catch (_) {}
  if (gen !== notesGen) return;
  for (const note of (res && res.notes) || []) {
    if (!notes.has(note.ply)) notes.set(note.ply, note);
  }
  coachNotes = (res && res.coach) || [];
}

export function initNotes() {
  $("note-text").addEventListener("input", () => {
    if (noteNode < 0) return;
    noteVersion++;
    drafts.set(draftKey(timeline[noteNode].ply), $("note-text").value);
    setNoteBusy(false, "");
    renderFeedback(null);
  });
  $("note-save").addEventListener("click", saveNote);
  $("note-check").addEventListener("click", checkNote);
  $("show-answer").addEventListener("click", revealAnswer);
}

export function hideAnswerAt(node) {
  hiddenAnswerNode = node;
  $("practice-played").textContent = timeline[node].move_san;
  syncAnswer();
}

export function revealAnswer() {
  const wasHidden = hiddenAnswerNode >= 0;
  hiddenAnswerNode = -1;
  syncAnswer();
  if (wasHidden) finishPractice();
}

function syncAnswer() {
  const hidden = hiddenAnswerNode >= 0;
  $("note-facts").hidden = hidden;
  $("review-graph").hidden = hidden;
  $("review-more").hidden = hidden;
  $("win-chance").hidden = hidden;
  if (hidden) {
    $("note").hidden = true;
    $("review-lines").hidden = true;
  }
  syncQuickSummary();
}

function ownMoveNode() {
  if (hiddenAnswerNode >= 0 || analyzing || puzzleMode || !timeline.length) return -1;
  const here = timeline[cur];
  if (here && here.move_uci && here.is_my_move) return cur;
  const before = timeline[cur - 1];
  return before && before.is_my_move ? cur - 1 : -1;
}

export function coachNoteHere() {
  const node = ownMoveNode();
  return coachNotes.find((note) => note.ply - 1 === node);
}

export function laterCoachNote(note) {
  return coachNotes.find((later) => later.ply > note.ply);
}

export function renderCoachNote(note) {
  for (const id of ["coach-heading", "coach-title", "coach-lesson-title"]) $(id).textContent = note.title;
  if (!coachNoteOpen()) return;
  const { text } = note.steps[note.step];
  $("coach-opening").textContent = text;
  $("coach-excerpt").classList.toggle("long", text.length > 102 || note.title.length > 28);
  $("coach-count").textContent = `${note.step + 1} of ${note.steps.length}`;
  $("coach-back").disabled = !note.step;
  const more = note.step < note.steps.length - 1 ? "Next" : laterCoachNote(note) && "Next note";
  $("coach-next").firstElementChild.textContent = more || "Done";
  $("coach-next").lastElementChild.toggleAttribute("hidden", !more);
}

function renderNote() {
  const box = $("note");
  if (!box) return;
  const node = ownMoveNode();
  box.hidden = node < 0;
  $("review-lines").hidden = node < 0;
  if (node === noteNode) return;
  noteVersion++;
  noteNode = node;
  setNoteBusy(false, "");
  if (node < 0) return;
  const nd = timeline[node];
  const saved = notes.get(nd.ply);
  const key = draftKey(nd.ply);
  $("note-text").value = drafts.get(key) ?? saved?.note ?? "";
  $("note-text").setAttribute("aria-label", `My note for ${nodeLabel(node + 1)}`);
  renderNoteFacts(node);
  renderFeedback(drafts.has(key) ? null : saved);
}

function renderNoteFacts(node) {
  const el = $("note-facts");
  const nd = timeline[node];
  const line = { node, prefix: [], color: nd.color };
  const flagged = nd.mistake_index != null ? mistakes[nd.mistake_index] : null;
  $("explanations").hidden = !flagged || flagged !== explained;
  const facts = flagged ? flagged.explain : playedFacts.get(nd.ply);
  if (facts && facts.played_line) {
    el.innerHTML = factsHtml(facts, line, !flagged || flagged !== explained);
    wireSteps(el, facts, line);
    return;
  }
  el.onclick = null;
  el.innerHTML = `<button type="button" class="facts-btn" id="note-facts-btn">Show line facts</button>`;
  $("note-facts-btn").addEventListener("click", () => fetchPlayedFacts(node));
}

async function fetchPlayedFacts(node) {
  const gen = notesGen;
  const version = noteVersion;
  const nd = timeline[node];
  $("note-facts").innerHTML = `<span class="muted">Evaluating…</span>`;
  let res = null;
  try {
    res = await fetch("/api/evaluate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ fen: nd.fen, move: nd.move_uci }),
    }).then((r) => r.json());
  } catch (_) {}
  if (gen !== notesGen) return;
  if (res && res.facts) playedFacts.set(nd.ply, { ...res.facts, move: res.move });
  if (noteNode !== node) return;
  renderNoteFacts(node);
  if (version === noteVersion && !res?.facts) $("note-status").textContent = "Couldn't evaluate that move. Try again.";
}

function gameMoveLine(facts) {
  const game = facts.game_move;
  if (!game) return "";
  return `<div class="line">In the game: <b>${escapeHtml(game.move_san)}</b> — win ${game.win_after}%</div>`;
}

function stepFens(line, steps) {
  const board = new Chess(timeline[line.node].fen);
  const fens = [];
  try {
    for (const uci of line.prefix) board.move(moveOf(uci));
    for (const step of steps) {
      board.move(moveOf(step.uci));
      fens.push(board.fen());
    }
  } catch (_) {}
  return fens;
}

export function winText(white, color) {
  return white == null ? "" : `${Math.round(color === "white" ? white : 100 - white)}%`;
}

function stepsHtml(title, key, steps, line) {
  if (!steps || !steps.length) return "";
  const fens = stepFens(line, steps);
  return (
    `<div class="facts-line"><span class="facts-title">${title}</span>` +
    steps
      .slice(0, fens.length)
      .map(
        (step, i) =>
          `<button type="button" class="step" data-line="${key}" data-i="${i}" data-fen="${fens[i]}" ` +
          `data-color="${line.color}" title="Show the position after ${escapeHtml(step.san)}">` +
          `${escapeHtml(step.san)}<span class="step-mat">${signed(step.material)}</span>` +
          ` <span class="step-win">${winText(stepEvals.get(fens[i]), line.color)}</span></button>`
      )
      .join("") +
    `</div>`
  );
}

function textLines(lines) {
  return (lines || []).map((text) => `<div class="explain-move">${escapeHtml(text)}</div>`).join("");
}

function factsHtml(facts, line, withTexts) {
  const head = facts.move
    ? `<div class="facts-row"><b>${escapeHtml(facts.move.move_san)}</b> — win ${facts.move.win_before}% → ` +
      `${facts.move.win_after}%` +
      (facts.move.is_engine_best ? " · the engine's top choice" : ` · best was <b>${escapeHtml(facts.move.better_move_san || "")}</b>`) +
      `</div>`
    : "";
  const played = facts.played_line[0];
  return (
    `<div class="facts">` +
    head +
    (facts.why ? `<div class="facts-row"><span class="facts-title">Why</span>${escapeHtml(facts.why)}</div>` : "") +
    (facts.material_delta ? `<div class="facts-row">Material once the line settles: <b>${signed(facts.material_delta)}</b></div>` : "") +
    stepsHtml("Best line", "best", facts.best_line, line) +
    (withTexts ? textLines(facts.best) : "") +
    stepsHtml(played ? `After ${escapeHtml(played.san)}` : "Played line", "played", facts.played_line, line) +
    (withTexts ? textLines(facts.played) : "") +
    `</div>`
  );
}

function setStepEval(fen, info) {
  stepEvals.set(fen, info.side_to_move === "white" ? info.win_percent : 100 - info.win_percent);
  document.querySelectorAll(".step[data-fen]").forEach((chip) => {
    if (chip.dataset.fen === fen) chip.querySelector(".step-win").textContent = winText(stepEvals.get(fen), chip.dataset.color);
  });
}

async function fetchStepEval(fen) {
  try {
    const info = await fetch("/api/best-move", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ fen }),
    }).then((r) => r.json());
    if (info && info.side_to_move) setStepEval(fen, info);
  } catch (_) {}
}

function wireSteps(el, facts, line) {
  let prefetched = false;
  el.onclick = async (ev) => {
    const chip = ev.target.closest(".step");
    if (!chip || !el.contains(chip)) return;
    const steps = chip.dataset.line === "best" ? facts.best_line : facts.played_line;
    el.querySelectorAll(".step.on").forEach((other) => other.classList.remove("on"));
    chip.classList.add("on");
    const ucis = steps.slice(0, Number(chip.dataset.i) + 1).map((step) => step.uci);
    const info = await exploreLine(line.node, line.prefix.concat(ucis));
    if (info && info.side_to_move) setStepEval(chip.dataset.fen, info);
    if (prefetched) return;
    prefetched = true;
    for (const first of el.querySelectorAll(`.step[data-line="${chip.dataset.line}"]`)) {
      if (Number(first.dataset.i) > 2) break;
      if (!stepEvals.has(first.dataset.fen)) await fetchStepEval(first.dataset.fen);
    }
  };
}

function tagsHtml(title, ids, cls) {
  if (!ids || !ids.length) return "";
  return `<span class="facts-title">${title}</span>` + ids.map((id) => `<span class="note-tag ${cls}">${escapeHtml(id)}</span>`).join("");
}

function renderFeedback(note, message = "", fresh = false) {
  const el = $("note-feedback");
  const parts = [];
  if (note && note.feedback) {
    parts.push(renderMarkdown(note.feedback));
    const tags = tagsHtml("Covered", note.covered, "covered") + tagsHtml("Skipped", note.skipped, "skipped");
    if (tags) parts.push(`<div class="note-tags">${tags}</div>`);
    const when = note.checked_at ? new Date(note.checked_at).toLocaleString() : "";
    parts.push(
      `<div class="note-meta">Checked by Coach ${escapeHtml(when)}` +
        (fresh ? " · ask Coach below to follow up." : "") +
        `</div>`
    );
  }
  if (message) parts.push(`<div class="note-error">${escapeHtml(message)}</div>`);
  el.innerHTML = parts.join("");
  el.hidden = !parts.length;
}

const SAVED = "✓ Saved";

function setNoteBusy(busy, status) {
  $("note-save").disabled = busy;
  $("note-save").hidden = status === SAVED;
  $("note-check").disabled = busy;
  $("note-status").textContent = status;
}

async function storeNote(node, version) {
  const nd = timeline[node];
  const res = await fetch("/api/note", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ pgn: currentPgn, player, ply: nd.ply, note: $("note-text").value }),
  }).then((r) => r.json());
  if (res.error) throw new Error(res.error);
  if (version !== noteVersion) return;
  drafts.delete(draftKey(nd.ply));
  notes.set(nd.ply, res.note?.note ? res.note : null);
  return res.note;
}

async function saveNote() {
  const node = noteNode;
  if (node < 0) return;
  const version = ++noteVersion;
  setNoteBusy(true, "Saving…");
  let status = "";
  try {
    const saved = await storeNote(node, version);
    if (version !== noteVersion) return;
    status = saved && saved.note ? SAVED : "Note cleared.";
    renderFeedback(saved);
  } catch (err) {
    status = `Couldn't save the note: ${err.message}`;
  }
  if (version === noteVersion) setNoteBusy(false, status);
}

async function checkNote() {
  const node = noteNode;
  if (node < 0) return;
  if (!$("note-text").value.trim()) {
    $("note-status").textContent = "Write why you played the move first.";
    return;
  }
  const nd = timeline[node];
  const version = ++noteVersion;
  setNoteBusy(true, "Coach is checking your reasoning…");
  let res = null;
  let failure = "";
  try {
    await storeNote(node, version);
    if (version !== noteVersion) return;
    res = await fetch("/api/note/check", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pgn: currentPgn, player, ply: nd.ply, tried: triedLines.get(nd.fen) || [] }),
    }).then((r) => r.json());
    if (res.error) failure = res.error;
  } catch (err) {
    failure = err.message;
  }
  if (version !== noteVersion) return;
  if (res && res.note) notes.set(nd.ply, res.note);
  if (res && res.session_id) setChatSession(res.session_id);
  setNoteBusy(false, "");
  if (failure) return renderFeedback(notes.get(nd.ply), `The check failed: ${failure}`);
  const catalogNote = res.catalog_error ? `No tags: your principles.json has problems. ${res.catalog_error}` : "";
  renderFeedback(res.note, catalogNote, true);
}
