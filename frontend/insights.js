import { ratingCurveSvg, trainingChoice } from "/training.js";
import { Chessground } from "/vendor/chessground.min.js";
import {
  $,
  drawArrows,
  escapeHtml,
  ground,
  isPhone,
  lsGet,
  lsSet,
  openGameAt,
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
let progressQuery = "";
let importance = null;
let importanceQuery = "";
export let openingsMode = false;
let openingsDays = 0;
let openingsClass = "rapid";
let openingsSide = "white";
let openings = null;
let pendingTree = null;
const treeBoardElement = document.createElement("div");
treeBoardElement.className = "op-board";
treeBoardElement.setAttribute("role", "img");
treeBoardElement.setAttribute("aria-labelledby", "op-caption");
const treeBoardCaption = document.createElement("figcaption");
treeBoardCaption.id = "op-caption";
treeBoardCaption.className = "op-board-caption";
treeBoardCaption.setAttribute("aria-live", "polite");
const treeLeaks = document.createElement("div");
treeLeaks.className = "op-leaks";
const treePractise = document.createElement("button");
treePractise.type = "button";
treePractise.className = "op-practise";
treePractise.addEventListener("click", () => {
  const { side, moves, line, positions } = selectedNode;
  navigate("solve", { ...trainingChoice("your_games"), branch: { side, moves, label: line, total: positions, done: 0 } });
});
const leakWhy = document.createElement("div");
let activeLeakButton = null;
let treeBoard = null;
let treeObserver;
let selectedNode = null;
const treeRows = new Map();
const forwardNodes = [];
const loads = { summary: 0, progress: 0, importance: 0, openings: 0, today: 0 };
const CAUSES = {
  missed_tactic: "Missed tactics", small_slips: "Small slips", hung_piece: "Hanging pieces", positional: "Positional",
  endgame_technique: "Endgame technique", allowed_mate: "Allowed mate", opening_inaccuracy: "Opening",
  allowed_fork: "Walked into forks", king_safety: "Exposed king", delayed_material: "Material lost later", other: "Other",
};

function query(days, timeClass) {
  return `days=${days}&time_class=${encodeURIComponent(timeClass)}`;
}

export async function loadInsights() {
  const body = $("insights-body");
  if (!body) return;
  if ($("insights-progress").open) loadProgress();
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

const count = (n, name, plural = name + "s") => `${n || 0} ${n === 1 ? name : plural}`;

export function sessionRating(day) {
  if (day.start == null) return `—\u00a0→\u00a0${day.end}`;
  const sign = day.change < 0 ? "−" : day.change > 0 ? "+" : "";
  return `${day.start}\u00a0→\u00a0${day.end}\u00a0(${sign}${Math.abs(day.change)})`;
}

function swingText(day) {
  if (day.band == null) return "Not enough games for a noise band";
  return `${day.verdict || "Starting rating unavailable"} (±${day.band})`;
}

export async function loadTodayCauses() {
  if (isPhone()) return;
  const seq = ++loads.today;
  const box = $("today-causes");
  const data = await fetch(`/api/insights/importance?${query(30, insightsClass)}`).then(r => r.json()).catch(() => null);
  if (seq !== loads.today) return;
  if (!Array.isArray(data?.causes)) return void (box.textContent = "Could not load.");
  if (!data.causes.length) return void (box.textContent = "No analyzed games in this period yet.");
  box.innerHTML = data.causes.filter(({ key }) => CAUSES[key]).slice(0, 3).map(({ key, share, few }) =>
    `<span><span class="name">${CAUSES[key]}</span>${few ? '<span class="few">Few games so far</span>' : ""}` +
    `<span class="number">${share}%</span><span class="bar" aria-hidden="true"><span style="width: ${share}%"></span></span></span>`
  ).join("");
}

function progressRate(metric, unit = "") {
  if (!metric.n) return "—";
  return `<b>${metric.rate}${unit}</b> <span class="muted">(${metric.ci.join("–")})</span><br>n=${metric.n}`;
}

async function loadProgress() {
  const box = $("insights-progress-body");
  const q = query(insightsDays, insightsClass);
  const seq = ++loads.progress;
  if (q !== progressQuery) sectionNote(box, "Loading progress…");
  progressQuery = q;
  const data = await fetch(`/api/insights/progress?${q}`)
    .then(r => r.json())
    .catch(() => ({ error: "Could not load progress." }));
  if (seq !== loads.progress) return;
  if (!$("insights-progress").open) return;
  if (!data || data.error) progressQuery = "";
  renderProgress(data);
}

function renderProgress(progress) {
  const box = $("insights-progress-body");
  if (!progress || progress.error) return sectionNote(box, "Could not load progress.");
  const { day, weeks } = progress;
  if (!day) return sectionNote(box, "No rated games yet");
  const { win, draw, loss } = day.results;
  const spread = day.sigma == null ? "" : `σ = ${day.sigma.toLocaleString("en-US", { minimumFractionDigits: 1, maximumFractionDigits: 1 })} points per game · `;
  const habits = (day.habits || []).map(h =>
    `<li><span>${escapeHtml(h.label)}</span><b>${h.n ? `${h.rate}% (n=${h.n})` : "—"}</b></li>`
  ).join("");
  const ratings = weeks.map(w => w.rating);
  const rows = weeks.slice().reverse().map(w =>
    `<tr><th scope="row">${escapeHtml(w.week)}</th><td>${w.rating}</td><td>${w.games || "—"}</td>` +
    `<td>${progressRate(w.errors)}</td><td>${progressRate(w.hung_mate)}</td>` +
    `<td>${w.drills.answered ? `${w.drills.right}/${w.drills.answered}<br>n=${w.drills.answered}` : "—"}</td>` +
    `<td>${progressRate(w.adherence, "%")}</td></tr>`
  ).join("");
  box.innerHTML =
    `<div><p class="meta">${escapeHtml(day.date)} · ${escapeHtml(count(day.games, day.time_class + " game"))} · ${win}W–${draw}D–${loss}L</p>` +
    `<p class="progress-rating">${sessionRating(day)}</p><strong>${escapeHtml(swingText(day))}</strong>` +
    `<p class="meta">${spread}${count(day.changes, "rating change")}</p>` +
    (habits ? `<h3>Habits kept</h3><ul class="ins-list" role="list">${habits}</ul>` : "") + "</div>" +
    `<div class="progress-trend"><h3>Rating at the end of each week</h3>${ratingCurveSvg(ratings, true)}` +
    `<p class="meta"><span>${escapeHtml(weeks[0].week)} · ${ratings[0]}</span>` +
    (weeks.length > 1 ? `<span>${escapeHtml(weeks.at(-1).week)} · ${ratings.at(-1)}</span>` : "") +
    "</p></div>" +
    `<div class="progress-weeks"><h3>Last 12 weeks with rated games</h3>` +
    `<p class="meta">Game counts and move rates use saved reviews. Parentheses show 95% confidence intervals.</p>` +
    `<div class="progress-scroll" tabindex="0" role="region" aria-label="Weekly progress">` +
    `<table aria-label="Weekly progress"><thead><tr><th>Week</th><th>Rating</th><th>Games</th>` +
    `<th>Errors<br>per 100 moves</th><th>Hung pieces + mates allowed<br>per 100 moves</th>` +
    `<th>Drill accuracy<br>right / answered</th><th>Study → game<br>adherence</th></tr></thead><tbody>${rows}</tbody></table></div></div>`;
}

function renderInsights(d) {
  const record = $("insights-record");
  if (!d?.games || d.error) {
    $("insights-themes").replaceChildren();
    return sectionNote(record, d ? d.error || "No analyzed games in this period yet." : "No data.");
  }
  const r = d.results || {};
  const mt = d.mistake_totals || {};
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
  if (pendingTree) return pendingTree;
  return {
    openingsDays, openingsClass, openingsSide, line: selectedNode?.line,
    leak: activeLeakButton?.dataset.key,
    forward: forwardNodes.map(node => node.line),
    details: [...$("openings-body").querySelectorAll("details")].map(el => [el.dataset.key, el.open]),
  };
}

export async function restoreInsights(state = reportState("games")) {
  insightsClass = $("insights-class").value = state.insightsClass;
  insightsDays = state.insightsDays;
  $("insights-period").value = String(insightsDays);
  insightsFactor = state.insightsFactor;
  $("insights-costs").open = state.costs;
  await loadInsights();
}

function restoreTree(state) {
  const nodes = new Map([...treeRows.keys()].map(n => [n.line, n]));
  const node = nodes.get(state.line);
  if (node) selectTreeNode(node);
  let parent = node;
  for (const line of state.forward.slice().reverse()) {
    const child = nodes.get(line);
    if (!parent || treeRows.get(child)?.parent !== parent) break;
    forwardNodes.unshift(child);
    parent = child;
  }
  if (node && state.leak) {
    const leak = openings.leaks.find(item => leakKey(item) === state.leak);
    const button = [...treeLeaks.querySelectorAll("button")].find(b => b.dataset.key === state.leak);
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
    if (ground) {
      ground.state.dom.bounds.clear();
      drawArrows();
    }
    pendingTree = state;
    if (state) {
      openingsClass = $("openings-class").value = state.openingsClass;
      openingsDays = state.openingsDays;
      openingsSide = state.openingsSide;
      for (const btn of $("openings-view").querySelectorAll(".seg button")) {
        pressSegment(btn, btn.dataset.side === openingsSide || btn.dataset.days === String(openingsDays));
      }
    }
    return loadOpenings();
  }
  treeObserver?.disconnect();
  const seq = loads.openings;
  requestAnimationFrame(() => {
    if (seq !== loads.openings) return;
    if (ground && $("board").offsetWidth) {
      ground.state.dom.bounds.clear();
      ground.redrawAll();
      drawArrows();
    }
  });
}

async function loadOpenings() {
  const q = query(openingsDays, openingsClass);
  const seq = ++loads.openings;
  openings = null;
  resetTree();
  $("openings-scope").textContent = "Reading your openings… the first load takes a few seconds.";
  $("openings-body").setAttribute("aria-busy", "true");
  let data;
  try {
    data = await fetch(`/api/insights/openings?${q}`).then((r) => r.json());
  } catch (_) {
    data = { error: "Could not load your openings." };
  }
  if (seq !== loads.openings) return;
  openings = data;
  $("openings-body").removeAttribute("aria-busy");
  renderOpenings();
  if (pendingTree && data?.games && !data.error) restoreTree(pendingTree);
  measureTree();
  pendingTree = null;
}

function resetTree() {
  treeObserver?.disconnect();
  treePractise.remove();
  treeLeaks.remove();
  treeBoardElement.remove();
  treeBoardCaption.remove();
  activeLeakButton = null;
  selectedNode = null;
  treeRows.clear();
  forwardNodes.length = 0;
  $("openings-body").replaceChildren();
  $("openings-status").textContent = "";
}

function renderOpenings() {
  const d = openings;
  const box = $("openings-body");
  $("openings-scope").innerHTML = d && d.games ? scopeHtml({ ...d, summary: d.scope }) : "";
  if (!d || d.error) {
    $("openings-status").textContent = d?.error || "No data.";
    const retry = document.createElement("button");
    retry.className = "secondary";
    retry.textContent = "Retry";
    retry.addEventListener("click", loadOpenings);
    box.append(retry);
    return;
  }
  if (!d.games) return sectionNote($("openings-scope"), `No games match: ${d.filter}.`);
  renderSide(box, d.sides[openingsSide]);
  box.append(heading("Repeated leaks"));
  box.insertAdjacentHTML("beforeend", `<div class="ins-stat muted">${escapeHtml(d.summary)}</div>`);
  if (d.leaks.length) {
    const cards = document.createElement("div");
    cards.className = "op-cards";
    for (const row of d.leaks) cards.appendChild(leakCard(row));
    box.append(cards);
  }
  if (d.costliest.length) box.append(heading("Costliest opening mistakes"), openList(d.costliest, true));
  box.append(heading("Opening loss by mistake type"));
  box.insertAdjacentHTML("beforeend", rankedHtml(d.tags.lines, [d.tags.unranked]));
  box.querySelector(".ins-rank")?.classList.add("group");
}

function heading(text) {
  const h = document.createElement("h2");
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
    `<div class="op-overview group"><div class="ins-stat">${escapeHtml(side.summary)}</div>` +
      (side.families ? `<div class="ins-stat muted">Most played: ${escapeHtml(side.families)}</div>` : "") + "</div>"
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
  measureTree();
  if (!treeBoard) {
    treeBoard = Chessground(treeBoardElement, { viewOnly: true, fen: side.tree[0].fen, orientation: openingsSide });
  }
  if (typeof ResizeObserver !== "undefined") {
    treeObserver ??= new ResizeObserver(measureTree);
    for (const el of [treeBoardCaption, wrapper.lastElementChild, document.querySelector(".tabs")]) {
      treeObserver.observe(el);
    }
  }
  selectTreeNode(side.tree[0]);
}

function measureTree() {
  if (!openingsMode || !treeBoardElement.isConnected) return;
  const figure = treeBoardElement.parentElement;
  const wrapper = figure.parentElement;
  let rows = 0;
  let height = 0;
  for (const row of wrapper.querySelectorAll(".op-row")) {
    if (!row.offsetHeight) continue;
    height += row.offsetHeight + 1;
    if (++rows === 3) break;
  }
  wrapper.style.setProperty("--op-measured-rows", height + "px");
  wrapper.style.setProperty("--op-caption", treeBoardCaption.offsetHeight + "px");
  wrapper.style.setProperty("--op-tabs", document.querySelector(".tabs").offsetHeight + "px");
  const limit = parseFloat(getComputedStyle(treeBoardElement).maxWidth);
  figure.classList.toggle("op-unpinned", limit < 120);
  wrapper.style.setProperty("--op-offset", limit < 120 ? "0px" : figure.offsetHeight + "px");
  if (treeBoard && treeBoardElement.offsetWidth) {
    treeBoard.state.dom.bounds.clear();
    treeBoard.state.dom.redraw();
  }
}

function selectTreeNode(node, clickEvent) {
  if (!treeBoardElement.offsetWidth) return;
  const selectionChanged = node !== selectedNode;
  if (selectedNode) {
    const previous = treeRows.get(selectedNode);
    previous.row.classList.remove("op-selected");
    previous.control.removeAttribute("aria-current");
  }
  selectedNode = node;
  treeBoardCaption.textContent = `${node.label} · ${node.games} games`;
  const { row } = treeRows.get(node);
  row.classList.add("op-selected");
  treeRows.get(node).control.setAttribute("aria-current", "true");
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
  treePractise.remove();
  treeLeaks.remove();
  treeLeaks.replaceChildren();
  const practise = node.positions > 0 && trainingChoice("your_games").available;
  if (practise) {
    treePractise.textContent = `Practise ${count(node.positions, "position")}`;
    treePractise.dataset.key = "practise-" + node.line;
    row.after(treePractise);
    if (selectionChanged && node.children.length) {
      row.parentElement.open = true;
      clickEvent?.preventDefault();
    }
    if (clickEvent && selectionChanged) treePractise.scrollIntoView({ block: "nearest" });
  }
  if (!node.weak) return;
  const matches = openings.leaks.filter((leak) =>
    leak.side === node.side && (leak.line === node.line || leak.line.startsWith(node.line + " "))
  );
  if (!matches.length) return;
  if (practise) treePractise.after(treeLeaks);
  else row.after(treeLeaks);
  if (selectionChanged && node.children.length) {
    row.parentElement.open = true;
    clickEvent?.preventDefault();
  }
  for (const leak of matches.slice(0, 3)) {
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.key = leakKey(leak);
    button.textContent = leak.summary;
    button.addEventListener("click", () => showLeak(leak, button));
    treeLeaks.appendChild(button);
  }
  if (clickEvent && selectionChanged) treeLeaks.scrollIntoView({ block: "nearest" });
}

function leakKey(leak) {
  return "inline-" + leak.game_id + "-" + leak.side + "-" + leak.node;
}

function showLeak(leak, button) {
  if (!openingsMode || !treeBoardElement.offsetWidth) return;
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
  if (!$("firstrun").hidden || !window.getSelection().isCollapsed) return;
  if (e.altKey || e.ctrlKey || e.metaKey || e.target.closest?.("input, textarea, select, [contenteditable=true]")) return;
  const { parent, row } = treeRows.get(selectedNode);
  if (activeLeakButton) {
    if (e.key === "ArrowLeft") {
      e.preventDefault();
      selectTreeNode(selectedNode);
      focusTreeRow();
    }
    return;
  }
  if (e.key === "ArrowLeft" && parent) {
    e.preventDefault();
    forwardNodes.push(selectedNode);
    selectTreeNode(parent);
    focusTreeRow();
  } else if (e.key === "ArrowRight" && selectedNode.children.length) {
    e.preventDefault();
    row.parentElement.open = true;
    const child = forwardNodes.pop() || selectedNode.children.reduce((best, next) =>
      next.games > best.games ? next : best
    );
    selectTreeNode(child);
    focusTreeRow();
  }
}

function focusTreeRow() {
  const { row, control } = treeRows.get(selectedNode);
  control.focus({ preventScroll: true });
  row.scrollIntoView({ block: "nearest" });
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
  const line = document.createElement(leaf ? "button" : "span");
  line.className = "op-line";
  const control = leaf ? line : row;
  control.dataset.key = "row-" + node.line;
  line.innerHTML =
    `<b class="op-move">${escapeHtml(node.label)}</b>` +
    (node.weak ? '<span class="op-weak">Weak</span>' : "") +
    (node.name && node.name !== parent?.name ? `<span class="op-name">${escapeHtml(node.name)}</span>` : "") +
    `<span class="op-stats">${escapeHtml(node.text)}</span>`;
  row.append(line, openButton(node));
  treeRows.set(node, { parent, row, control });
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
  button.setAttribute("aria-label", "Open game at " + row.line);
  button.addEventListener("click", (e) => {
    e.preventDefault();
    e.stopPropagation();
    openRow(row);
  });
  return button;
}

async function openRow(row, options) {
  $("openings-status").textContent = "";
  if (!(await openGameAt(row.game_id, row.side, row.node, options))) {
    $("openings-status").textContent = NOT_OPENED;
    $("openings-status").scrollIntoView({ block: "nearest" });
  }
}

export function thumbnail(fen, side, lastMove) {
  const board = document.createElement("div");
  board.className = "op-thumb";
  board.setAttribute("aria-hidden", "true");
  Chessground(board, {
    fen, orientation: side, viewOnly: true, coordinates: false,
    lastMove: lastMove ? [lastMove.slice(0, 2), lastMove.slice(2, 4)] : undefined,
  });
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
    el.firstElementChild.dataset.key = "summary-" + el.dataset.key;
  }
  return card;
}

function openList(rows, boards) {
  const list = document.createElement("ul");
  list.className = boards ? "op-rows group" : "op-rows";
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

function pressSegment(button, active) {
  button.classList.toggle("active", active);
  button.setAttribute("aria-pressed", String(active));
}

function segment(id, key, choose) {
  const buttons = [...$(id).querySelectorAll("button")];
  for (const button of buttons) {
    button.dataset.key = id + "-" + button.dataset[key];
    button.addEventListener("click", () => {
      for (const other of buttons) pressSegment(other, other === button);
      pendingTree = null;
      choose(button.dataset[key]);
    });
  }
}

export function initInsights() {
  window.addEventListener("keydown", navigateTree);
  window.addEventListener("resize", measureTree);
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
  $("insights-progress").addEventListener("toggle", (e) => {
    if (!e.target.open) {
      loads.progress++;
      progressQuery = "";
    } else if (!progressQuery && !$("insights").hidden) loadProgress();
  });
  $("insights-costs").addEventListener("toggle", (e) => {
    if (!e.target.open) {
      loads.importance++;
      importanceQuery = "";
    } else if (!importanceQuery) loadImportance();
  });
  $("today-insights").addEventListener("click", () => navigate("games", { source: "insights" }));
  $("games-insights").addEventListener("click", () => navigate("games", { source: "insights" }));
  $("insights-openings-link").addEventListener("click", () => navigate("openings"));
  openingsClass = classPicker("openings-class", OPENINGS_CLASS_KEY, openingsClass, (value) => {
    pendingTree = null;
    openingsClass = value;
    loadOpenings();
  });
  segment("openings-period", "days", (value) => {
    openingsDays = Number(value);
    loadOpenings();
  });
  segment("openings-side", "side", (value) => {
    openingsSide = value;
    if (openings) {
      resetTree();
      renderOpenings();
      measureTree();
    }
  });
}
