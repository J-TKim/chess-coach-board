import { $, escapeHtml, lsGet, lsSet, openGameAt, renderMarkdown } from "/main.js";

// --- insights panel --------------------------------------------------------
// Cross-game themes + stats for the configured user over a chosen time window, aggregated
// server-side from the analyzed-games history (GET /api/insights). Refreshed whenever the
// history list reloads (i.e. as new games are analyzed) and when the period changes.
const CLASS_KEY = "insightsTimeClass";
let insightsDays = 30;
let insightsClass = "all";
let insightsFactor = "tag";
let importance = null;
let importanceQuery = "";
let leaksQuery = "";
const loads = { summary: 0, importance: 0, leaks: 0 };

function query() {
  return `days=${insightsDays}&time_class=${encodeURIComponent(insightsClass)}`;
}

export async function loadInsights() {
  const body = $("insights-body");
  if (!body) return;
  if ($("insights-costs").open) loadImportance();
  if ($("insights-leaks").open) loadLeaks();
  const seq = ++loads.summary;
  let data;
  try {
    data = await fetch(`/api/insights?${query()}`).then((r) => r.json());
  } catch (_) {
    data = { error: "Could not load insights." };
  }
  if (seq !== loads.summary) return;
  renderInsights(data);
}

function renderInsights(d) {
  const body = $("insights-body");
  const openings = $("insights-openings");
  openings.innerHTML = "";
  if (!d || d.error) {
    body.innerHTML = `<p class="muted">${escapeHtml((d && d.error) || "No data.")}</p>`;
    return;
  }
  if (!d.games) {
    body.innerHTML = `<p class="muted">No analyzed games in this period yet.</p>`;
    return;
  }
  const r = d.results || {};
  const mt = d.mistake_totals || {};
  const parts = [];
  parts.push(
    `<div class="ins-stat"><b>${d.games}</b> game${d.games === 1 ? "" : "s"} · ` +
      `${r.win || 0}W–${r.loss || 0}L–${r.draw || 0}D` +
      (d.avg_accuracy != null ? ` · <b>${d.avg_accuracy}%</b> avg accuracy` : "") +
      `</div>`
  );
  parts.push(
    `<div class="ins-stat muted">${mt.blunder || 0} blunders · ${mt.mistake || 0} mistakes · ` +
      `${mt.inaccuracy || 0} inaccuracies</div>`
  );
  const themes = d.top_motifs || [];
  if (themes.length) {
    parts.push(
      `<h3>Recurring themes</h3>` +
        `<div class="ins-stat muted">${escapeHtml(d.themes_window || "")}</div>` +
        `<ul class="ins-list ins-themes">` +
        themes
          .map((m) => `<li${m.source === "static" ? ' class="muted"' : ""}>${renderMarkdown(m.text)}</li>`)
          .join("") +
        `</ul>`
    );
  }
  if (d.weakest_phase_text) {
    parts.push(`<div class="ins-stat ins-phase">Weakest phase: ${renderMarkdown(d.weakest_phase_text)}</div>`);
  }
  body.innerHTML = parts.join("");
  const ops = (d.openings || []).slice(0, 3);
  if (ops.length) {
    openings.innerHTML =
      `<h3>Most played openings</h3><ul class="ins-list">` +
      ops
        .map(
          (o) =>
            `<li>${escapeHtml(o.opening)} <span class="muted">×${o.games}` +
            (o.avg_accuracy != null ? ` · ${o.avg_accuracy}%` : "") +
            `</span></li>`
        )
        .join("") +
      `</ul>`;
  }
}

function sectionNote(box, text) {
  box.innerHTML = `<p class="muted">${escapeHtml(text)}</p>`;
}

function scopeHtml(d) {
  const notes = [`${d.filter}: ${d.summary}`, d.counted].filter(Boolean);
  return notes.map((text) => `<div class="ins-stat muted">${escapeHtml(text)}</div>`).join("");
}

async function loadImportance() {
  const box = $("insights-costs-body");
  const q = query();
  const seq = ++loads.importance;
  if (q !== importanceQuery) sectionNote(box, "Ranking every game… the first load takes a few seconds.");
  let data;
  try {
    data = await fetch(`/api/insights/importance?${q}`).then((r) => r.json());
  } catch (_) {
    data = { error: "Could not load the importance table." };
  }
  if (seq !== loads.importance) return;
  importance = data;
  importanceQuery = q;
  renderImportance();
}

function renderImportance() {
  const box = $("insights-costs-body");
  const picker = $("insights-factor");
  const d = importance;
  picker.innerHTML = "";
  if (!d || d.error) return sectionNote(box, (d && d.error) || "No data.");
  if (!d.games) return sectionNote(box, `No games match: ${d.filter}.`);
  if (!d.factors.some((f) => f.factor === insightsFactor)) insightsFactor = d.factors[0].factor;
  for (const f of d.factors) picker.add(new Option(f.title, f.factor, false, f.factor === insightsFactor));
  const factor = d.factors.find((f) => f.factor === insightsFactor);
  const parts = [scopeHtml(d)];
  parts.push(
    factor.lines.length
      ? `<ol class="ins-list ins-themes ins-rank">${factor.lines.map((t) => `<li>${renderMarkdown(t)}</li>`).join("")}</ol>`
      : `<p class="muted">Not enough data for a ranking yet.</p>`
  );
  for (const text of [factor.unranked, factor.note]) {
    if (text) parts.push(`<p class="ins-stat muted">${escapeHtml(text)}</p>`);
  }
  box.innerHTML = parts.join("");
}

async function loadLeaks() {
  const box = $("insights-leaks-body");
  const q = query();
  const seq = ++loads.leaks;
  if (q !== leaksQuery) sectionNote(box, "Looking for opening leaks… the first load takes a few seconds.");
  let data;
  try {
    data = await fetch(`/api/insights/openings?${q}`).then((r) => r.json());
  } catch (_) {
    data = { error: "Could not load the opening leaks." };
  }
  if (seq !== loads.leaks) return;
  leaksQuery = q;
  renderLeaks(data);
}

function leakList(box, title, rows) {
  if (!rows.length) return;
  const heading = document.createElement("h3");
  heading.textContent = title;
  const list = document.createElement("ul");
  list.className = "ins-list ins-themes ins-open";
  for (const row of rows) {
    const li = document.createElement("li");
    li.title = "Open this position in its game";
    li.innerHTML = renderMarkdown(row.text);
    li.addEventListener("click", async () => {
      if (!(await openGameAt(row.game_id, row.side, row.node))) {
        $("insights-leaks-status").textContent =
          "Could not open that game here: its PGN isn't stored, or the game list didn't load.";
      }
    });
    list.appendChild(li);
  }
  box.append(heading, list);
}

function renderLeaks(d) {
  const box = $("insights-leaks-body");
  if (!d || d.error) return sectionNote(box, (d && d.error) || "No data.");
  if (!d.games) return sectionNote(box, `No games match: ${d.filter}.`);
  box.innerHTML = scopeHtml(d) + `<div id="insights-leaks-status" class="ins-stat muted"></div>`;
  leakList(box, "Repertoire leaks", d.leaks);
  leakList(box, "Costliest opening mistakes", d.costliest);
  leakList(box, "Weakest branches", d.branches);
}

export function initInsights() {
  const classes = $("insights-class");
  const saved = lsGet(CLASS_KEY);
  if ([...classes.options].some((o) => o.value === saved)) insightsClass = saved;
  classes.value = insightsClass;
  classes.addEventListener("change", (e) => {
    insightsClass = e.target.value;
    lsSet(CLASS_KEY, insightsClass);
    loadInsights();
  });
  $("insights-period").addEventListener("change", (e) => {
    insightsDays = Number(e.target.value) || 0;
    loadInsights();
  });
  $("insights-factor").addEventListener("change", (e) => {
    insightsFactor = e.target.value;
    if (importanceQuery === query()) renderImportance();
  });
  $("insights-costs").addEventListener("toggle", (e) => {
    if (e.target.open) loadImportance();
  });
  $("insights-leaks").addEventListener("toggle", (e) => {
    if (e.target.open) loadLeaks();
  });
}
