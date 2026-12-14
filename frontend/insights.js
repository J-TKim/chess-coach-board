import { Chessground } from "/vendor/chessground.min.js";
import {
  $,
  closeHistoryDrawer,
  drawArrows,
  escapeHtml,
  ground,
  lsGet,
  lsSet,
  openGameAt,
  positionResizer,
  reducedMotion,
  renderMarkdown,
  navigate,
} from "/main.js";

// --- insights panel --------------------------------------------------------
// Cross-game themes + stats for the configured user over a chosen time window, aggregated
// server-side from the analyzed-games history (GET /api/insights). Refreshed whenever the
// history list reloads (i.e. as new games are analyzed) and when the period changes.
const CLASS_KEY = "insightsTimeClass";
const OPENINGS_CLASS_KEY = "openingsTimeClass";
const NOT_OPENED = "Could not open that game here: its PGN isn't stored, or the game list didn't load.";
let insightsDays = 30;
let insightsClass = "all";
let insightsFactor = "tag";
let insightsQuery = "";
let importance = null;
let importanceQuery = "";
export let openingsMode = false;
let openingsDays = 0;
let openingsClass = "rapid";
let openingsSide = "white";
let openings = null;
let openingsQuery = "";
const treeBoardElement = document.createElement("div");
treeBoardElement.className = "op-board";
const treeBoardCaption = document.createElement("figcaption");
treeBoardCaption.className = "op-board-caption";
const treeLeaks = document.createElement("div");
treeLeaks.className = "op-leaks";
const leakWhy = document.createElement("div");
let activeLeakButton = null;
let treeBoard = null;
let selectedNode = null;
const treeRows = new Map();
const forwardNodes = [];
const loads = { summary: 0, importance: 0, openings: 0 };

function query(days, timeClass) {
  return `days=${days}&time_class=${encodeURIComponent(timeClass)}`;
}

export async function loadInsights() {
  const body = $("insights-body");
  if (!body) return;
  if ($("insights-costs").open) loadImportance();
  const seq = ++loads.summary;
  const q = query(insightsDays, insightsClass);
  body.setAttribute("aria-busy", "true");
  if (q !== insightsQuery) {
    insightsQuery = q;
    sectionNote($("insights-record"), "Loading insights…");
    $("insights-themes").replaceChildren();
  }
  let data;
  try {
    data = await fetch(`/api/insights?${q}`).then((r) => r.json());
  } catch (_) {
    data = { error: "Could not load insights." };
  }
  if (seq !== loads.summary) return;
  renderInsights(data);
  body.removeAttribute("aria-busy");
  if ($("insights-costs").open) await importanceReady;
}

function renderInsights(d) {
  const record = $("insights-record");
  if (!d?.games || d.error) {
    $("insights-themes").replaceChildren();
    return sectionNote(record, d ? d.error || "No analyzed games in this period yet." : "No data.");
  }
  const r = d.results || {};
  const mt = d.mistake_totals || {};
  const count = (n, name, plural = name + "s") => `${n || 0} ${n === 1 ? name : plural}`;
  record.innerHTML =
    `<div class="ins-stat"><strong>${count(d.games, "game")}</strong>` +
    `<span>${r.win || 0}W–${r.loss || 0}L–${r.draw || 0}D</span></div>` +
    (d.avg_accuracy != null ? `<div class="ins-stat">Average accuracy <strong>${d.avg_accuracy}%</strong></div>` : "") +
    `<div class="ins-stat muted"><span>${count(mt.blunder, "blunder")}</span>` +
    `<span>${count(mt.mistake, "mistake")}</span><span>${count(mt.inaccuracy, "inaccuracy", "inaccuracies")}</span></div>`;
  const parts = [];
  const themes = d.top_motifs || [];
  if (themes.length) {
    parts.push(
      `<h3>Recurring themes</h3>` +
        `<p class="muted">${escapeHtml(d.themes_window || "")}</p>` +
        `<ul class="ins-list" role="list">` +
        themes
          .map((m) => `<li${m.source === "static" ? ' class="muted"' : ""}>${renderMarkdown(m.text)}</li>`)
          .join("") +
        `</ul>`
    );
  }
  if (d.weakest_phase_text) {
    parts.push(`<h3>Weakest phase</h3>${renderMarkdown(d.weakest_phase_text)}`);
  }
  $("insights-themes").innerHTML = parts.join("");
}

function sectionNote(box, text) {
  box.innerHTML = `<p class="muted">${escapeHtml(text)}</p>`;
}

function scopeHtml(d) {
  const notes = [`${d.filter}: ${d.summary}`, d.counted].filter(Boolean);
  return notes.map((text) => `<div class="ins-stat muted">${escapeHtml(text)}</div>`).join("");
}

function rankedHtml(lines, notes) {
  const parts = [
    lines.length
      ? `<ol class="ins-list ins-themes ins-rank">${lines.map((t) => `<li>${renderMarkdown(t)}</li>`).join("")}</ol>`
      : `<p class="muted">Not enough data for a ranking yet.</p>`,
  ];
  for (const text of notes) {
    if (text) parts.push(`<p class="ins-stat muted">${escapeHtml(text)}</p>`);
  }
  return parts.join("");
}

let importanceReady;
async function loadImportance() {
  const box = $("insights-costs-body");
  const q = query(insightsDays, insightsClass);
  const seq = ++loads.importance;
  if (q !== importanceQuery || !importance || importance.error) {
    importance = null;
    const picker = $("insights-factor");
    picker.hidden = true;
    picker.replaceChildren();
    sectionNote(box, "Ranking every game… the first load takes a few seconds.");
  }
  importanceQuery = q;
  importanceReady = fetch(`/api/insights/importance?${q}`)
    .then(r => r.json())
    .catch(() => ({ error: "Could not load the importance table." }));
  const data = await importanceReady;
  if (seq !== loads.importance) return;
  if (!$("insights-costs").open) return;
  importance = data;
  renderImportance(true);
}

function renderImportance(refreshPicker = false) {
  const box = $("insights-costs-body");
  const picker = $("insights-factor");
  const d = importance;
  if (!d?.games || d.error || !d.factors?.length) {
    picker.hidden = true;
    picker.replaceChildren();
    if (!d || d.error) return sectionNote(box, d?.error || "No data.");
    if (!d.games) return sectionNote(box, `No games match: ${d.filter}.`);
    return sectionNote(box, "Not enough data for a ranking yet.");
  }
  const factor = d.factors.find((f) => f.factor === insightsFactor) || d.factors[0];
  insightsFactor = factor.factor;
  if (refreshPicker) {
    picker.replaceChildren(...d.factors.map((f) => new Option(f.title, f.factor, false, f === factor)));
    picker.hidden = false;
  }
  box.innerHTML = scopeHtml(d) + rankedHtml(factor.lines, [factor.unranked, factor.note]);
}

export function reportState(kind) {
  if (kind === "games") {
    return { insightsDays, insightsClass, insightsFactor, costs: $("insights-costs").open };
  }
  return {
    openingsDays, openingsClass, openingsSide, line: selectedNode?.line,
    leak: activeLeakButton?.textContent,
    details: [...$("openings-body").querySelectorAll("details")].map(el => [el.dataset.key, el.open]),
  };
}

export async function restoreInsights(state) {
  insightsClass = $("insights-class").value = state.insightsClass;
  insightsDays = state.insightsDays;
  $("insights-period").value = String(insightsDays);
  insightsFactor = state.insightsFactor;
  $("insights-costs").open = state.costs;
  await loadInsights();
}

function restoreTree(state) {
  const node = [...treeRows.keys()].find(n => n.line === state.line);
  if (node) selectTreeNode(node);
  if (node && state.leak) {
    const leak = openings.leaks.find(item => item.summary === state.leak);
    const button = [...treeLeaks.querySelectorAll("button")].find(b => b.textContent === state.leak);
    if (leak && button) showLeak(leak, button);
  }
  const expanded = new Map(state.details);
  for (const el of $("openings-body").querySelectorAll("details")) {
    if (expanded.has(el.dataset.key)) el.open = expanded.get(el.dataset.key);
  }
}

export function setOpeningsMode(on, state) {
  $("openings-view").hidden = !on;
  if (!on && !openingsMode) return;
  loads.openings++;
  openingsMode = on;
  document.body.classList.toggle("openings-mode", on);
  if (on) {
    if (ground) drawArrows();
    closeHistoryDrawer();
    if (state) {
      openingsClass = $("openings-class").value = state.openingsClass;
      openingsDays = state.openingsDays;
      openingsSide = state.openingsSide;
      for (const btn of $("openings-view").querySelectorAll(".seg button")) {
        btn.classList.toggle("active", btn.dataset.side === openingsSide || btn.dataset.days === String(openingsDays));
      }
    }
    const ready = loadOpenings();
    const seq = loads.openings;
    return ready.then(() => {
      if (seq !== loads.openings) return;
      if (state) restoreTree(state);
      if (treeBoardElement.offsetWidth) treeBoard?.redrawAll();
    });
  }
  const seq = loads.openings;
  requestAnimationFrame(() => {
    if (seq !== loads.openings) return;
    if (ground && $("board").offsetWidth) {
      ground.redrawAll();
      drawArrows();
    }
    positionResizer();
  });
}

async function loadOpenings() {
  const q = query(openingsDays, openingsClass);
  const seq = ++loads.openings;
  if (q !== openingsQuery) {
    openings = null;
    $("openings-scope").innerHTML = "";
    sectionNote($("openings-body"), "Reading your openings… the first load takes a few seconds.");
  }
  let data;
  try {
    data = await fetch(`/api/insights/openings?${q}`).then((r) => r.json());
  } catch (_) {
    data = { error: "Could not load your openings." };
  }
  if (seq !== loads.openings) return;
  openings = data;
  openingsQuery = q;
  renderOpenings();
}

function renderOpenings() {
  const d = openings;
  const box = $("openings-body");
  selectedNode = null;
  treeRows.clear();
  forwardNodes.length = 0;
  $("openings-status").textContent = "";
  $("openings-scope").innerHTML = d && d.games ? scopeHtml({ ...d, summary: d.scope }) : "";
  if (!d || d.error) return sectionNote(box, (d && d.error) || "No data.");
  if (!d.games) return sectionNote(box, `No games match: ${d.filter}.`);
  box.innerHTML = "";
  renderSide(box, d.sides[openingsSide]);
  box.append(heading("Repeated leaks"));
  box.insertAdjacentHTML("beforeend", `<div class="ins-stat muted">${escapeHtml(d.summary)}</div>`);
  for (const row of d.leaks) box.appendChild(leakCard(row));
  if (d.costliest.length) box.append(heading("Costliest opening mistakes"), openList(d.costliest, true));
  box.append(heading("Opening loss by mistake type"));
  box.insertAdjacentHTML("beforeend", rankedHtml(d.tags.lines, [d.tags.unranked]));
}

function heading(text) {
  const h = document.createElement("h3");
  h.textContent = text;
  return h;
}

function renderSide(box, side) {
  if (!side) {
    box.insertAdjacentHTML("beforeend", `<p class="muted">No game with this colour matches the filter.</p>`);
    return;
  }
  box.insertAdjacentHTML(
    "beforeend",
    `<div class="ins-stat">${escapeHtml(side.summary)}</div>` +
      (side.families ? `<div class="ins-stat muted">Most played: ${escapeHtml(side.families)}</div>` : "")
  );
  box.append(heading("Repertoire tree"));
  if (!side.tree.length) {
    box.insertAdjacentHTML("beforeend", `<p class="muted">No line repeats often enough for a tree yet.</p>`);
    return;
  }
  const wrapper = document.createElement("div");
  wrapper.className = "op-board-tree";
  const figure = document.createElement("figure");
  figure.append(treeBoardElement, treeBoardCaption);
  wrapper.append(figure, treeList(side.tree, null));
  box.appendChild(wrapper);
  if (!treeBoard) {
    treeBoard = Chessground(treeBoardElement, { viewOnly: true });
    if (typeof ResizeObserver !== "undefined") {
      new ResizeObserver(() => {
        if (openingsMode && treeBoardElement.offsetWidth) treeBoard.redrawAll();
      }).observe(treeBoardElement);
    }
  }
  selectTreeNode(side.tree[0]);
}

function selectTreeNode(node, clickEvent) {
  if (!treeBoardElement.offsetWidth) return;
  const selectionChanged = node !== selectedNode;
  if (selectedNode) treeRows.get(selectedNode).row.classList.remove("op-selected");
  selectedNode = node;
  treeBoardCaption.textContent = `${node.label} · ${node.games} games`;
  const { row } = treeRows.get(node);
  row.classList.add("op-selected");
  treeBoard.set({
    animation: { enabled: !reducedMotion.matches },
    fen: node.fen,
    orientation: openingsSide,
    lastMove: [node.uci.slice(0, 2), node.uci.slice(2, 4)],
  });
  const children = [...node.children].sort((a, b) => Number(a.weak) - Number(b.weak));
  treeBoard.setAutoShapes(children.map((child) => ({
    orig: child.uci.slice(0, 2),
    dest: child.uci.slice(2, 4),
    brush: child.weak ? "red" : "paleBlue",
    modifiers: { lineWidth: 4 + Math.floor(9 * child.games / node.games) },
  })));
  activeLeakButton = null;
  treeLeaks.remove();
  treeLeaks.replaceChildren();
  if (!node.weak) return;
  const matches = openings.leaks.filter((leak) =>
    leak.side === node.side && (leak.line === node.line || leak.line.startsWith(node.line + " "))
  );
  if (!matches.length) return;
  row.after(treeLeaks);
  if (selectionChanged && node.children.length) {
    row.parentElement.open = true;
    clickEvent?.preventDefault();
  }
  for (const leak of matches.slice(0, 3)) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = leak.summary;
    button.addEventListener("click", () => showLeak(leak, button));
    treeLeaks.appendChild(button);
  }
  treeLeaks.scrollIntoView({ block: "nearest" });
}

function showLeak(leak, button) {
  activeLeakButton?.removeAttribute("aria-current");
  activeLeakButton = button;
  button.setAttribute("aria-current", "true");
  treeBoardCaption.textContent = leak.line;
  treeBoard.set({
    animation: { enabled: !reducedMotion.matches },
    fen: leak.fen,
    orientation: leak.side,
    lastMove: leak.last_uci ? [leak.last_uci.slice(0, 2), leak.last_uci.slice(2, 4)] : undefined,
  });
  const arrows = [[leak.played_uci, "red"], [leak.best_uci, "green"]];
  treeBoard.setAutoShapes(arrows.map(([uci, brush]) => ({
    orig: uci.slice(0, 2), dest: uci.slice(2, 4), brush,
  })));
  leakWhy.textContent = leak.why.join(" → ");
  button.after(leakWhy);
}

function navigateTree(e) {
  if (!openingsMode || !openings || !selectedNode || e.defaultPrevented || !treeBoardElement.offsetWidth) return;
  if (!$("settings").hidden || !$("firstrun").hidden || !$("phone-pop").hidden || !window.getSelection().isCollapsed) return;
  if (e.altKey || e.ctrlKey || e.metaKey || e.target.closest?.("input, textarea, select, [contenteditable=true]")) return;
  const { parent, row } = treeRows.get(selectedNode);
  if (activeLeakButton) {
    if (e.key === "ArrowLeft") {
      e.preventDefault();
      selectTreeNode(selectedNode);
    }
    return;
  }
  if (e.key === "ArrowLeft" && parent) {
    e.preventDefault();
    forwardNodes.push(selectedNode);
    selectTreeNode(parent);
  } else if (e.key === "ArrowRight" && selectedNode.children.length) {
    e.preventDefault();
    row.parentElement.open = true;
    const child = forwardNodes.pop() || selectedNode.children.reduce((best, next) =>
      next.games > best.games ? next : best
    );
    selectTreeNode(child);
  }
}

function hasWeak(node) {
  return node.weak || node.children.some(hasWeak);
}

function treeList(nodes, parent) {
  const list = document.createElement("div");
  list.className = "op-tree";
  for (const node of nodes) list.appendChild(treeNode(node, parent));
  return list;
}

function treeNode(node, parent) {
  const leaf = !node.children.length;
  const item = document.createElement(leaf ? "div" : "details");
  item.className = node.weak ? "op-node weak" : "op-node";
  const row = document.createElement(leaf ? "div" : "summary");
  row.className = "op-row";
  item.dataset.key = "branch-" + node.line;
  row.dataset.key = "row-" + node.line;
  row.innerHTML =
    `<span class="op-line"><b class="op-move">${escapeHtml(node.label)}</b>` +
    (node.name && node.name !== parent?.name ? `<span class="op-name">${escapeHtml(node.name)}</span>` : "") +
    `<span class="op-stats">${escapeHtml(node.text)}</span></span>`;
  row.appendChild(openButton(node));
  treeRows.set(node, { parent, row });
  row.addEventListener("click", (e) => {
    const returningFromLeak = activeLeakButton && node === selectedNode;
    if (returningFromLeak || (node !== selectedNode && item.open && e.detail > 0)) e.preventDefault();
    if (!returningFromLeak) forwardNodes.length = 0;
    selectTreeNode(node, e);
  });
  item.appendChild(row);
  if (!leaf) {
    item.open = node.children.some(hasWeak);
    item.appendChild(treeList(node.children, node));
  }
  return item;
}

function openButton(row) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "op-open";
  button.dataset.key = "open-" + row.game_id + "-" + row.side + "-" + row.node;
  button.textContent = "Open ›";
  button.addEventListener("click", (e) => {
    e.preventDefault();
    e.stopPropagation();
    openRow(row);
  });
  return button;
}

async function openRow(row, options) {
  if (!(await openGameAt(row.game_id, row.side, row.node, options))) $("openings-status").textContent = NOT_OPENED;
}

function thumbnail(fen, side) {
  const board = document.createElement("div");
  board.className = "op-thumb";
  Chessground(board, { fen, orientation: side, viewOnly: true, coordinates: false });
  return board;
}

function disclosure(className, label, content) {
  const box = document.createElement("details");
  box.className = className;
  const summary = document.createElement("summary");
  summary.textContent = label;
  box.append(summary, content);
  return box;
}

function leakCard(row) {
  const card = document.createElement("div");
  card.className = "op-card";
  const head = document.createElement("div");
  head.className = "op-card-head";
  const text = document.createElement("div");
  text.className = "op-card-text";
  text.innerHTML = renderMarkdown(row.text);
  const best = document.createElement("div");
  best.innerHTML = renderMarkdown(row.best);
  text.appendChild(disclosure("op-best", "Show best", best));
  head.append(thumbnail(row.fen, row.side), text);
  const practise = document.createElement("button");
  practise.type = "button";
  practise.className = "op-practise";
  practise.dataset.key = "practice-" + row.game_id + "-" + row.side + "-" + row.node;
  practise.textContent = "Practise from here";
  practise.addEventListener("click", () => openRow(row, { practice: true }));
  card.append(head, practise, disclosure("op-games", `${row.games.length} games`, openList(row.games, false)));
  for (const el of card.querySelectorAll("details")) {
    el.dataset.key = el.className + "-" + practise.dataset.key;
  }
  return card;
}

function openList(rows, boards) {
  const list = document.createElement("ul");
  list.className = "ins-list ins-themes ins-open op-rows";
  for (const row of rows) {
    const li = document.createElement("li");
    li.title = "Open this position in its game";
    li.dataset.key = (boards ? "cost-" : "leak-") + row.game_id + "-" + row.side + "-" + row.node;
    li.tabIndex = 0;
    li.setAttribute("role", "button");
    if (boards) li.appendChild(thumbnail(row.fen, row.side));
    const text = document.createElement("div");
    text.innerHTML = renderMarkdown(row.text);
    li.appendChild(text);
    li.addEventListener("click", () => openRow(row));
    list.appendChild(li);
  }
  return list;
}

function classPicker(id, key, initial, choose) {
  const picker = $(id);
  const saved = lsGet(key);
  picker.value = [...picker.options].some((o) => o.value === saved) ? saved : initial;
  picker.addEventListener("change", (e) => {
    lsSet(key, e.target.value);
    choose(e.target.value);
  });
  return picker.value;
}

function segment(id, key, choose) {
  const buttons = [...$(id).querySelectorAll("button")];
  for (const button of buttons) {
    button.addEventListener("click", () => {
      for (const other of buttons) other.classList.toggle("active", other === button);
      choose(button.dataset[key]);
    });
  }
}

export function initInsights() {
  window.addEventListener("keydown", navigateTree);
  insightsClass = classPicker("insights-class", CLASS_KEY, insightsClass, (value) => {
    insightsClass = value;
    loadInsights();
  });
  $("insights-period").addEventListener("change", (e) => {
    insightsDays = Number(e.target.value) || 0;
    loadInsights();
  });
  $("insights-factor").addEventListener("change", (e) => {
    insightsFactor = e.target.value;
    if (importanceQuery === query(insightsDays, insightsClass)) renderImportance();
  });
  $("insights-costs").addEventListener("toggle", (e) => {
    if (!e.target.open) {
      loads.importance++;
      importanceQuery = "";
    } else if (!importanceQuery) loadImportance();
  });
  $("insights-openings-link").addEventListener("click", () => navigate("openings"));
  openingsClass = classPicker("openings-class", OPENINGS_CLASS_KEY, openingsClass, (value) => {
    openingsClass = value;
    loadOpenings();
  });
  segment("openings-period", "days", (value) => {
    openingsDays = Number(value);
    loadOpenings();
  });
  segment("openings-side", "side", (value) => {
    openingsSide = value;
    if (openings) renderOpenings();
  });
}
