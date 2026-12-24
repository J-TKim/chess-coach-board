import { Chess } from "/vendor/chess.min.js";
import {
  $,
  analyzing,
  anchorNode,
  atMistakeAnchor,
  chess,
  classGlyph,
  coachNoteOpen,
  cur,
  currentPrompt,
  escapeHtml,
  exploreLine,
  exploreVerdict,
  exploring,
  finishPractice,
  isPhone,
  mistakes,
  orient,
  renderMarkdown,
  returnToReview,
  reviewKey,
  reviewedMoveNode,
  setChatSession,
  squareXY,
  syncQuickSummary,
  timeline,
} from "/main.js";
import { puzzleMode } from "/training.js";

// --- verdict / status ----------------------------------------------------
export function renderVerdict(payload, line) {
  delete $("verdict").dataset.cls; // colour key for the phone verdict card (unused by desktop CSS)
  if (!payload) return void ($("verdict").innerHTML = "");
  if (payload.error) return void ($("verdict").innerHTML = `<span class="line">${escapeHtml(payload.error)}</span>`);
  const m = payload.move;
  const refute = m.refutation_line_san.slice(0, 6).join(" ");
  const better = m.is_engine_best ? "Engine's top choice." : `Best was <b>${m.better_move_san}</b>.`;
  // "best" classification = within BEST_EPS of the top move. If it's NOT literally the engine's
  // top choice, show it as "good" so the badge doesn't contradict the "Best was …" text.
  const label = m.classification === "best" && !m.is_engine_best ? "good" : m.classification;
  $("verdict").dataset.cls = label;
  $("verdict").innerHTML =
    `<span class="tag ${label}">${label}</span>` +
    `<b>${m.move_san}</b> — win ${m.win_before}% → ${m.win_after}% ` +
    `(swing ${m.win_swing}, eval ${m.eval_after}). ${better}` +
    (refute ? `<div class="line">Reply: ${refute}</div>` : "") +
    (payload.facts && line ? gameMoveLine(payload.facts) + factsHtml(payload.facts, line, true) : "");
  if (payload.facts && line) wireSteps($("verdict"), payload.facts, line);
}

function nodeLabel(i) {
  const n = timeline[i];
  if (!n || i === 0) return "the start";
  const prev = timeline[i - 1];
  return `${prev.move_number}${prev.color === "white" ? "." : "…"} ${prev.move_san}`;
}

// Compact verdict for the move just tried in explore mode, shown inline in the status banner.
// Wrapped in .ev so the phone layout can hide it there (its verdict card shows the same thing).
function exploreVerdictHtml() {
  if (exploreVerdict === "pending") return `<span class="ev"> <span class="line">evaluating…</span></span>`;
  if (!exploreVerdict) return "";
  if (exploreVerdict.error) return `<span class="ev"> <span class="line">couldn't evaluate that move</span></span>`;
  const m = exploreVerdict;
  // Mirror renderVerdict: a "best" that isn't literally the engine's #1 reads as "good".
  const label = m.classification === "best" && !m.is_engine_best ? "good" : m.classification;
  return (
    `<span class="ev"> <span class="tag ${label}">${label}</span>` +
    `<b>${escapeHtml(m.move_san)}</b> — win ${m.win_before}% → ${m.win_after}%` +
    (m.is_engine_best ? "" : ` · best was <b>${escapeHtml(m.better_move_san || "")}</b>`) +
    `</span>`
  );
}

export function updateStatus() {
  const el = $("status");
  if (exploring) {
    el.className = "status away";
    el.innerHTML =
      `🔍 Exploring a variation.${exploreVerdictHtml()} ` +
      `<button id="ret">Back to review move</button>`;
    $("ret").onclick = returnToReview;
  } else if (cur !== anchorNode) {
    el.className = "status away";
    el.innerHTML = `Viewing ${nodeLabel(cur)} — not the review move. <button id="ret">Back to review move</button>`;
    $("ret").onclick = returnToReview;
  } else {
    el.className = "status";
    // Grade the move under review (the mistake's own move at an anchor, else the last move played).
    const mv = reviewedMoveNode();
    const g = mv >= 0 && timeline[mv] ? classGlyph(timeline[mv].classification) : "";
    el.innerHTML = g + escapeHtml(currentPrompt || nodeLabel(cur));
  }
  $("comment").hidden = hiddenAnswerNode >= 0 || !atMistakeAnchor();
  renderMoveBadge();
  renderNote();
}

// Phone only: a chess-app-style badge on the square a move landed on, so good vs. blunder is
// readable on the board itself (the text verdict sits below it on a small screen). Covers a move you
// tried (pulsing "…" until the engine answers) and, while stepping through the game, the reviewed
// player's graded moves. A no-op on desktop, where the badge layer is display:none anyway.
const MOVE_BADGES = { best: "★", good: "✓", inaccuracy: "?!", mistake: "?", blunder: "??", pending: "…" };
export function renderMoveBadge() {
  const layer = $("move-badge-layer");
  if (!layer) return;
  layer.innerHTML = "";
  if (!isPhone() || puzzleMode || hiddenAnswerNode >= 0 || !timeline.length) return;
  let square = null;
  let cls = null;
  if (exploring) {
    const last = chess.history({ verbose: true }).pop();
    if (!last) return;
    square = last.to;
    if (exploreVerdict === "pending") cls = "pending";
    else if (exploreVerdict && !exploreVerdict.error) {
      const m = exploreVerdict;
      cls = m.classification === "best" && !m.is_engine_best ? "good" : m.classification;
    }
  } else if (!atMistakeAnchor() && cur > 0 && timeline[cur - 1] && timeline[cur - 1].move_uci) {
    square = timeline[cur - 1].move_uci.slice(2, 4);
    cls = timeline[cur - 1].classification;
  }
  if (!square || !MOVE_BADGES[cls]) return;
  const xy = squareXY(square, orient);
  const badge = document.createElement("div");
  badge.className = `move-badge ${cls}`;
  badge.style.left = xy.left;
  badge.style.top = xy.top;
  badge.innerHTML = `<span><b>${MOVE_BADGES[cls]}</b></span>`;
  layer.appendChild(badge);
}

export function renderComment(mistake) {
  commented = mistake;
  if (noteNode >= 0) renderNoteFacts(noteNode);
  const el = $("comment");
  el.replaceChildren();
  $("explanations").replaceChildren();
  if (!mistake) return;
  const explain = mistake.explain || {};
  const best = mistake.best_move_san || timeline[mistake.node_index]?.best_san;
  const san = mistake.move_number + (mistake.color === "white" ? "." : "…") + mistake.move_san;
  const grade = ["inaccuracy", "mistake", "blunder"].includes(mistake.classification) ? mistake.classification : "flagged";
  const comment = escapeHtml(mistake.comment || "").replace(/\. (?=\D)/g, ".<br>");
  el.innerHTML =
    `<h2>${escapeHtml(san)}<span class="grade ${grade}">${grade[0].toUpperCase() + grade.slice(1)}</span>` +
    (best ? `<span class="best">Best <b>${escapeHtml(best)}</b></span>` : "") +
    `</h2><p>${best ? comment.replace(escapeHtml(best), "<b>" + escapeHtml(best) + "</b>") : comment}</p>`;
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
let commented = null;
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
  coachNotes = ((res && res.coach) || []).map((note) => ({ ...note, step: 0 }));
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
  $("comment").hidden = hidden;
  $("note-facts").hidden = hidden;
  $("review-more").hidden = hidden;
  $("evalbar").style.visibility = hidden ? "hidden" : "";
  if (hidden) {
    $("coach-excerpt").hidden = true;
    $("note").hidden = true;
    $("review-lines").hidden = true;
  }
  $("show-answer").hidden = !hidden;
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
  const open = coachNoteOpen();
  $("coach-heading").textContent = note.title;
  $("coach-show").textContent = open ? "Close" : "Show";
  $("coach-opening").replaceChildren();
  if (!open) return;
  const text = document.createElement("p");
  text.textContent = note.steps[note.step].text;
  $("coach-opening").append(text);
  $("coach-count").textContent = `${note.step + 1} of ${note.steps.length}`;
  $("coach-back").disabled = !note.step;
  const next = note.step < note.steps.length - 1 ? "Next" : laterCoachNote(note) ? "Next note" : "";
  $("coach-next").innerHTML = next ? `${next} <span aria-hidden="true">›</span>` : "Done";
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
  $("explanations").hidden = !flagged || flagged !== commented;
  const facts = flagged ? flagged.explain : playedFacts.get(nd.ply);
  if (facts && facts.played_line) {
    el.innerHTML = factsHtml(facts, line, !flagged || flagged !== commented);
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

function winText(fen, color) {
  if (!stepEvals.has(fen)) return "";
  const white = stepEvals.get(fen);
  return ` ${Math.round(color === "white" ? white : 100 - white)}%`;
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
          `<span class="step-win">${winText(fens[i], line.color)}</span></button>`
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
    if (chip.dataset.fen === fen) chip.querySelector(".step-win").textContent = winText(fen, chip.dataset.color);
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

function setNoteBusy(busy, status) {
  $("note-save").disabled = busy;
  $("note-check").disabled = busy;
  $("note-status").textContent = status;
}

async function storeNote(node, version) {
  const nd = timeline[node];
  const res = await fetch("/api/note", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ply: nd.ply, note: $("note-text").value }),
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
    status = saved && saved.note ? "Saved." : "Note cleared.";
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
      body: JSON.stringify({ ply: nd.ply, tried: triedLines.get(nd.fen) || [] }),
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
