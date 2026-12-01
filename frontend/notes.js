import {
  $,
  anchorNode,
  atMistakeAnchor,
  chess,
  classGlyph,
  cur,
  currentPrompt,
  escapeHtml,
  exploreVerdict,
  exploring,
  isPhone,
  orient,
  puzzleMode,
  returnToReview,
  reviewedMoveNode,
  squareXY,
  timeline,
} from "/main.js";

// --- verdict / status ----------------------------------------------------
export function renderVerdict(payload) {
  delete $("verdict").dataset.cls; // colour key for the phone verdict card (unused by desktop CSS)
  if (!payload) return void ($("verdict").innerHTML = "");
  if (payload.error) return void ($("verdict").innerHTML = `<span class="line">${payload.error}</span>`);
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
    (refute ? `<div class="line">Reply: ${refute}</div>` : "");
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
  renderMoveBadge();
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
  if (!isPhone() || puzzleMode || !timeline.length) return;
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
  const el = $("comment");
  if (!mistake) return void (el.innerHTML = "");
  const explain = mistake.explain || {};
  el.innerHTML =
    escapeHtml(mistake.comment || "") +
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
