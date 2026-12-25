import { closeFromOutside, exercises, ratingCurveSvg, trainingChoice } from "/training.js";
import { Chessground } from "/vendor/chessground.min.js";
import {
  $,
  arrowShape,
  drawArrows,
  escapeHtml,
  ground,
  isPhone,
  lsGet,
  lsSet,
  openGameAt,
  reducedMotion,
  renderMarkdown,
  shapesOn,
  shortGameDate,
  navigate,
} from "/main.js";

// --- insights panel --------------------------------------------------------
const CLASS_KEY = "insightsTimeClass";
const OPENINGS_CLASS_KEY = "openingsTimeClass";
const NOT_OPENED = "Could not open that game here: its PGN isn't stored, or the game list didn't load.";
const causeTypes = {
  missed_tactic: { name: "Missed tactics", practise: "lichess" },
  small_slips: { name: "Small slips" },
  hung_piece: { name: "Hanging pieces", practise: "safety" },
  positional: { name: "Positional", practise: "your_games" },
  endgame_technique: { name: "Endgame technique", practise: "endgame" },
  allowed_mate: { name: "Allowed mate", practise: "safety" },
  opening_inaccuracy: { name: "Opening", practise: "openings" },
  allowed_fork: { name: "Walked into forks", practise: "lichess" },
  king_safety: { name: "Exposed king", practise: "lichess" },
  delayed_material: { name: "Material lost later", practise: "your_games" },
  other: { name: "Other", practise: "your_games" },
};
const phaseNames = { opening: "Opening", middlegame: "Middlegame", endgame: "Endgame" };
const timeNames = { "<5s": "Under 5 s", "5-10s": "5–10 s", "10-30s": "10–30 s", "30s+": "Over 30 s" };
const drawnFactors = ["tag", "phase", "time_bucket"];
let insightsDays = 30;
let insightsClass = "all";
let insightsFactor = "";
let insightsCause;
let importance;
export let openingsMode = false;
let openingsDays = 0;
let openingsClass = "rapid";
let openingsSide = "white";
let openingsQuery = "";
let openings = null;
let pendingTree = null;
let treeBoard = null;
let selectedNode = null;
let weakestNode = null;
let activeLeak = null;
let forwardMoves = "";
let returnMoves = null;
const treeNodes = new Map();
const PIECES = { K: "king", Q: "queen", R: "rook", B: "bishop", N: "knight", O: "king" };
const loads = { summary: 0, progress: 0, importance: 0, openings: 0, today: 0 };
const queries = { summary: "", progress: "", importance: "" };

function query(days, timeClass) {
  return `days=${days}&time_class=${encodeURIComponent(timeClass)}`;
}

const optionText = (id, value) => [...$(id).options].find((o) => o.value === String(value)).textContent;

export async function loadInsights() {
  $("insights-scope").querySelector("span").textContent = optionText("insights-period", insightsDays);
  await Promise.all([loadSummary(), loadImportance(), loadProgress()]);
}

const loadSummary = () => loadPart("summary", "", renderInsights, "Could not load insights.");
const loadImportance = () => loadPart("importance", "/importance", renderImportance, "Could not load the importance table.");
const loadProgress = () => loadPart("progress", "/progress", renderProgress, "Could not load progress.");

function loadFailed() {
  if (!queries.summary) loadSummary();
  if (!queries.importance) loadImportance();
  if (!queries.progress) loadProgress();
}

async function loadPart(part, path, render, error) {
  const q = query(insightsDays, insightsClass);
  const seq = ++loads[part];
  if (q !== queries[part]) render();
  queries[part] = q;
  const data = await fetch(`/api/insights${path}?${q}`)
    .then((r) => r.json())
    .then((d) => d || { error: "No data." })
    .catch(() => ({ error }));
  if (seq !== loads[part]) return;
  if (data.error) queries[part] = "";
  render(data);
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
  $("today-insights").querySelector(".period span").textContent =
    [optionText("insights-period", 30), insightsClass !== "all" && optionText("insights-class", insightsClass)].filter(Boolean).join(" · ");
  const data = await fetch(`/api/insights/importance?${query(30, insightsClass)}`).then(r => r.json()).catch(() => null);
  if (seq !== loads.today) return;
  if (!Array.isArray(data?.causes)) return void (box.textContent = "Could not load.");
  if (!data.causes.length) return void (box.textContent = "No analyzed games in this period yet.");
  box.innerHTML = data.causes.filter(({ key }) => causeTypes[key]).slice(0, 3).map(({ key, share, few }) =>
    `<span><span class="name">${causeName(key)}</span>${few ? '<span class="few">Few games so far</span>' : ""}` +
    `<span class="number">${share}%</span><span class="bar" aria-hidden="true"><span style="width: ${share}%"></span></span></span>`
  ).join("");
}

function progressRate(metric, unit = "") {
  if (!metric.n) return "—";
  return `<b>${metric.rate}${unit}</b> <span class="muted">(${metric.ci.join("–")})</span><br>n=${metric.n}`;
}

function weekStart(week) {
  const [, year, number] = week.match(/^(\d{4})-W(\d{2})$/) || [];
  if (!year) return week;
  const day = new Date(Date.UTC(year, 0, 4));
  day.setUTCDate(day.getUTCDate() - (day.getUTCDay() + 6) % 7 + 7 * (number - 1));
  return shortGameDate(day.toISOString().slice(0, 10));
}

function renderWeeks(progress) {
  const box = $("insights-weeks-body");
  const weeks = (progress?.weeks || []).slice(-4);
  const losses = weeks.map((w) => w.loss_per_game);
  const known = losses.filter((loss) => loss != null);
  $("insights-weeks").hidden = !!progress && !progress.error && !known.length;
  if (!progress) return sectionNote(box, "Loading progress…");
  if (progress.error) return failure(box, "Could not load progress.");
  const most = Math.max(...known);
  const least = Math.min(...known);
  const span = Math.max(most - least, most / 8) || 1;
  const yAt = (loss) => 42.5 + 33 * ((most + least) / 2 - loss) / span;
  const line = losses.map((loss, i) => loss == null ? "" : `${losses[i - 1] == null ? "M" : "L"}${i + .5} ${yAt(loss)}`);
  const latest = losses.lastIndexOf(known.at(-1));
  box.innerHTML =
    `<div class="report-line"><svg viewBox="0 0 ${weeks.length} 96" preserveAspectRatio="none" aria-hidden="true"><path d="${line.join("")}"/></svg>` +
    `<ol role="list">` + weeks.map((w, i) =>
      `<li${losses[i] == null ? "" : ` style="--y: ${yAt(losses[i])}"`}${i === latest ? ' class="latest"' : ""}>` +
      `<span>Week of </span>${escapeHtml(weekStart(w.week))}<span>: </span><strong>${losses[i] ?? "—"}</strong></li>`
    ).join("") + "</ol></div>";
}

function renderProgress(progress) {
  const box = $("insights-progress-body");
  renderWeeks(progress);
  if (!progress) return sectionNote(box, "Loading progress…");
  if (progress.error) return failure(box, "Could not load progress.");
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
  $("insights-mistakes").textContent = "";
  $("insights-themes").replaceChildren();
  if (!d) return sectionNote(record, "Loading insights…");
  if (d.error) return failure(record, d.error);
  if (!d.games) return sectionNote(record, "No analyzed games in this period yet.");
  const r = d.results || {};
  const mt = d.mistake_totals || {};
  record.innerHTML =
    `<p><strong>${count(d.games, insightsClass === "all" ? "game" : insightsClass + " game")}</strong>` +
    `<span>${r.win || 0} won · ${r.loss || 0} lost${r.draw ? ` · ${r.draw} drawn` : ""}</span></p>` +
    (d.avg_accuracy != null ? `<p><strong>${d.avg_accuracy}%</strong><span>Average accuracy</span></p>` : "");
  $("insights-mistakes").textContent = [
    count(mt.blunder, "blunder"), count(mt.mistake, "mistake"), count(mt.inaccuracy, "inaccuracy", "inaccuracies"),
  ].join(" · ");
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

function failure(box, text) {
  sectionNote(box, text);
  box.firstElementChild.append(retryButton(loadFailed));
}

function retryButton(load) {
  const retry = document.createElement("button");
  retry.className = "secondary";
  retry.textContent = "Retry";
  retry.addEventListener("click", load);
  return retry;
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

const icon = (path) => `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true">${path}</svg>`;
const fewGames = icon('<circle cx="12" cy="12" r="9.5"/><path d="M12 11.5v5m0-9v.3"/>') + "<span>Few games so far</span>";
const evidence = ({ moves, games }) => `${count(moves, "move")} in ${count(games, "game")}`;

export function causeName(key) {
  return causeTypes[key]?.name;
}

function renderImportance(d) {
  const active = document.activeElement?.dataset.key;
  importance = d;
  const { causes, phases = [], times = [], factors = [] } = d || {};
  $("insights-themes").hidden = !d?.error && (!d?.games || !!causes);
  $("insights-causes").hidden = !causes && factors.length > 0;
  renderPhases(phases.filter(({ key }) => phaseNames[key]));
  renderTimes(times.filter(({ key }) => timeNames[key]));
  renderFactors(causes ? factors.filter((f) => !drawnFactors.includes(f.factor)) : factors);
  renderCauses();
  renderCause();
  if (active) {
    [...$("insights").querySelectorAll("[data-key]")].find((el) => el.dataset.key === active && el.getClientRects().length)
      ?.focus({ preventScroll: true });
  }
}

function rankingNote(box) {
  if (!importance) {
    sectionNote(box, "Ranking every game… the first load takes a few seconds.");
    box.insertAdjacentHTML("beforeend", '<div class="report-wait" aria-hidden="true"></div>');
  } else failure(box, importance.error);
}

function renderCauses() {
  const box = $("insights-causes-body");
  const ready = importance && !importance.error;
  const causes = (importance?.causes || []).filter(({ key, share }) => causeTypes[key] && share);
  $("insights-causes-title").hidden = !!ready && !causes.length;
  if (!ready) return rankingNote(box);
  if (!importance.games) return sectionNote(box, `No games match: ${importance.filter}.`);
  if (!causes.length) return sectionNote(box, "Not enough data for a ranking yet.");
  const source = ({ key }) => causeTypes[key].practise;
  const practised = causes
    .filter((cause, i) => exercises.some((e) => e.source === source(cause)) && causes.findIndex((c) => source(c) === source(cause)) === i)
    .slice(0, 2);
  box.innerHTML =
    `<ol class="causes" role="list" style="--most: ${causes[0].share}">` +
    causes.map(({ key, share, moves, games, few, examples }, i) =>
      `<li class="cause${i ? "" : " cause-first"}" style="--share: ${share}"><h3>` +
      (examples.length ? `<button type="button" data-cause="${key}">${causeName(key)}${icon('<path d="M9 5l7 7-7 7"/>')}</button>` : causeName(key)) +
      `</h3>` + (moves ? `<span class="cause-moves">${evidence({ moves, games })}</span>` : "") +
      (few ? `<span class="cause-few">${fewGames}</span>` : "") +
      `<strong class="share">${share}%</strong><div class="bar" aria-hidden="true"><span></span></div></li>`
    ).join("") + `</ol><div class="cause-practise">` +
    (practised.length ? `<h2 class="desktop">What to practise</h2><ul class="cause-exercises desktop" role="list">` + practised.map((cause) =>
      `<li><svg class="cover" aria-hidden="true"><use href="#cover-${source(cause)}"/></svg><b>${causeName(cause.key)}</b></li>`
    ).join("") + "</ul>" : "") + "</div>";
  const rows = box.querySelectorAll(".cause");
  const entries = box.querySelectorAll(".cause-exercises > li");
  causes.forEach(({ key }, i) => {
    const name = rows[i].querySelector("button");
    if (name) {
      name.dataset.key = "cause-" + key;
      name.addEventListener("click", () => navigate("games", { source: "insights", cause: key }));
    }
  });
  practised.forEach((cause, i) => {
    const look = i ? "secondary" : "primary";
    rows[causes.indexOf(cause)].append(practiseButton(cause.key, look + " mobile"));
    entries[i].append(practiseButton(cause.key, look));
  });
  if (!$("insights-phases").hidden) {
    rows[0].insertAdjacentHTML("beforeend",
      `<button type="button" id="insights-phases-link" class="report-jump mobile">By phase${icon('<path d="m6 9 6 6 6-6"/>')}</button>`);
    $("insights-phases-link").addEventListener("click", () => {
      $("insights-phases").scrollIntoView();
      $("insights-phases-title").focus({ preventScroll: true });
    });
  }
  const notes = box.querySelector(".cause-practise");
  engineNote(notes);
  if (causes.some((c) => c.few)) {
    notes.insertAdjacentHTML("beforeend",
      `<p class="few-note"><b class="cause-few">${fewGames}</b>With fewer than 5 games or 30 moves, the share is only a hint.</p>`);
  }
}

function practiseButton(key, className) {
  const { practise } = causeTypes[key];
  const choice = practise === "openings" ? { kind: practise, title: "Openings", available: true } : trainingChoice(practise);
  const button = document.createElement("button");
  button.type = "button";
  button.className = className;
  button.dataset.practise = practise;
  button.dataset.key = "practise-" + key;
  button.innerHTML = `Practise ${choice.title}${icon('<path d="M3 12h17m-6.5-6.5L20 12l-6.5 6.5"/>')}`;
  if (!choice.available) {
    button.disabled = true;
    button.title = $("train-engine").textContent;
    button.setAttribute("aria-describedby", "train-engine");
  }
  button.addEventListener("click", () => navigate(choice.kind, choice));
  return button;
}

function engineNote(box) {
  if ([...box.querySelectorAll("[data-practise]")].some((b) => b.disabled)) {
    box.insertAdjacentHTML("beforeend", `<p class="meta">${$("train-engine").textContent}</p>`);
  }
}

function renderPhases(phases) {
  $("insights-phases").hidden = !phases.length;
  $("insights-phases-body").innerHTML =
    `<div class="phase-band" aria-hidden="true">${phases.map((p) => `<span style="--share: ${p.share}"></span>`).join("")}</div>` +
    `<ul class="phase-legend" role="list">` +
    phases.map((p) => `<li><strong>${p.share}%</strong>${phaseNames[p.key]}</li>`).join("") + "</ul>";
}

function renderTimes(times) {
  $("insights-times").hidden = !times.length;
  $("insights-times-body").innerHTML = `<ul class="report-bars" role="list">` + times.map((t) =>
    `<li style="--share: ${t.share}"><span>${timeNames[t.key]}</span><div class="bar" aria-hidden="true"><span></span></div><strong>${t.share}%</strong></li>`
  ).join("") + "</ul>";
}

function renderFactors(factors) {
  $("insights-costs").hidden = !factors.length;
  if (!factors.length) return;
  const factor = factors.find((f) => f.factor === insightsFactor) || factors.find((f) => f.lines.length) || factors[0];
  $("insights-factor").replaceChildren(...factors.map((f) => new Option(f.title, f.factor, false, f === factor)));
  renderFactor(factor.factor);
}

function renderFactor(name) {
  insightsFactor = name;
  const factor = importance.factors.find((f) => f.factor === name);
  $("insights-costs-body").innerHTML = scopeHtml(importance) + rankedHtml(factor.lines, [factor.unranked, factor.note]);
}

function renderCause() {
  const box = $("insights-cause-body");
  box.replaceChildren();
  if (!insightsCause) return;
  if (!importance || importance.error) return rankingNote(box);
  const cause = importance.causes?.find((c) => c.key === insightsCause);
  if (!cause?.examples.length) return sectionNote(box, "No example moves in this period.");
  box.innerHTML =
    `<div class="cause-head pine"><p class="cause-share"><strong>${cause.share}%</strong> <span>of the win chance you lost</span></p>` +
    `<p>${evidence(cause)}</p>` + (cause.few ? `<p class="cause-few">${fewGames}</p>` : "") + "</div>";
  const head = box.firstElementChild;
  head.append(practiseButton(insightsCause, "butter"));
  engineNote(box);
  const list = document.createElement("ul");
  list.className = "moments";
  list.setAttribute("role", "list");
  for (const row of cause.examples) list.append(moment(row));
  box.append(list);
}

function moment(row) {
  const li = document.createElement("li");
  const button = document.createElement("button");
  const move = Math.floor(row.node / 2) + 1 + (row.node % 2 ? "…" : ".") + row.san;
  const day = shortGameDate(row.day);
  button.type = "button";
  button.dataset.key = "example-" + row.game_id + "-" + row.side + "-" + row.node;
  button.setAttribute("aria-label", `${row.opponent}, ${day}, ${move}. Win chance lost ${row.loss}%. Review game.`);
  button.append(thumbnail(row.fen, row.side, row.uci));
  button.insertAdjacentHTML("beforeend",
    `<span class="moment-move"><b>${escapeHtml(move)}</b><strong>−${row.loss}%</strong></span>` +
    `<span class="moment-game"><span>${escapeHtml(row.opponent)}</span><span>${day}</span></span>`);
  button.addEventListener("click", () => openRow(row, undefined, $("insights-status")));
  li.append(button);
  return li;
}

export function reportState(kind) {
  if (kind === "games") return { insightsFactor, costs: $("insights-costs").open };
  if (pendingTree) return pendingTree;
  return {
    openingsDays, openingsClass, openingsSide, moves: selectedNode?.moves, forwardMoves, returnMoves,
    leak: activeLeak && leakKey(activeLeak),
    details: [...$("openings-body").querySelectorAll("details")].map(el => [el.dataset.key, el.open]),
  };
}

export async function restoreInsights(state = reportState("games"), cause) {
  insightsCause = causeName(cause) && cause;
  $("insights-body").hidden = !!insightsCause;
  $("insights-cause").hidden = !insightsCause;
  $("insights-status").textContent = "";
  $("insights-period").value = String(insightsDays);
  insightsFactor = state.insightsFactor;
  $("insights-costs").open = state.costs;
  renderCause();
  if (!insightsCause || !importance?.causes) await loadInsights();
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
      $("openings-period").value = String(openingsDays);
      openingsSide = state.openingsSide;
    }
    const loaded = loadOpenings();
    return openings ? null : loaded;
  }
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
  if (q !== openingsQuery) openings = null;
  openingsQuery = q;
  renderOpenings();
  $("openings-body").setAttribute("aria-busy", "true");
  let data;
  try {
    data = await fetch(`/api/insights/openings?${q}`).then((r) => r.json());
  } catch (_) {
    data = { error: "Could not load your openings." };
  }
  if (seq !== loads.openings) return;
  pendingTree = reportState("openings");
  openings = data || { error: "No data." };
  if (openings.error) openingsQuery = "";
  $("openings-body").removeAttribute("aria-busy");
  keepFocus(renderOpenings);
}

function renderOpenings() {
  const d = openings;
  const side = d?.sides?.[openingsSide];
  const state = pendingTree;
  const box = $("openings-body");
  const scope = $("openings-scope");
  for (const button of $("openings-side").children) {
    button.setAttribute("aria-pressed", String(button.dataset.side === openingsSide));
  }
  $("openings-choice").querySelector("span").textContent =
    ["openings-class", "openings-period"].map((id) => $(id).selectedOptions[0].textContent).join(" · ");
  $("openings-results").textContent = side ? resultsText(side) : "";
  $("openings-status").textContent = "";
  scope.textContent = d ? "" : "Reading your openings… the first load takes a few seconds.";
  treeNodes.clear();
  if (side) addTreeNode(startNode(side));
  weakestNode = treeNodes.get(side?.weakest);
  forwardMoves = "";
  returnMoves = null;
  const node = treeNodes.get(state?.moves) || treeNodes.get(side?.tree[0]?.moves || "");
  selectTreeNode(node, node && nodeLeaks(node).find((leak) => leakKey(leak) === state?.leak));
  if (state && node?.moves === state.moves) {
    if (treeNodes.has(state.forwardMoves)) forwardMoves = state.forwardMoves;
    returnMoves = state.returnMoves;
  }
  box.replaceChildren();
  if (!d) return;
  if (d.error) {
    $("openings-status").textContent = d.error;
    box.append(retryButton(loadOpenings));
    return;
  }
  if (!d.games) return sectionNote(scope, `No games match: ${d.filter}.`);
  scope.innerHTML = scopeHtml({ ...d, summary: d.scope });
  box.innerHTML = side
    ? `<div class="op-overview group"><div class="ins-stat">${escapeHtml(side.summary)}</div>` +
      (side.families ? `<div class="ins-stat muted">Most played: ${escapeHtml(side.families)}</div>` : "") + "</div>"
    : `<p class="muted">No game with this colour matches the filter.</p>`;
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
  const expanded = new Map(state?.details);
  for (const el of box.querySelectorAll("details")) el.open = !!expanded.get(el.dataset.key);
  pendingTree = null;
}

function heading(text) {
  const h = document.createElement("h2");
  h.textContent = text;
  return h;
}

function resultsText({ wins, draws, losses }) {
  if (wins == null) return "";
  const drawn = draws ? `${draws} drawn · ` : "";
  return (drawn ? "" : `${count(wins + losses, "game")} · `) + `${wins} won · ${drawn}${losses} lost`;
}

function startNode({ wins, draws, losses, score, few, tree }) {
  return { move: "Start position", moves: "", fen: "start", games: wins + draws + losses, score, few, children: tree };
}

function addTreeNode(node) {
  treeNodes.set(node.moves, node);
  for (const child of node.children) addTreeNode(child);
}

function parentNode({ moves }) {
  return treeNodes.get(moves.slice(0, Math.max(moves.lastIndexOf(","), 0)));
}

function nodeLeaks(node) {
  if (!node.weak) return [];
  return openings.leaks.filter((leak) =>
    leak.side === node.side && (leak.line === node.line || leak.line.startsWith(node.line + " "))
  ).slice(0, 3);
}

function leakKey(leak) {
  return "inline-" + leak.game_id + "-" + leak.side + "-" + leak.node;
}

function selectTreeNode(node, leak) {
  if (node?.moves && !`${forwardMoves},`.startsWith(`${node.moves},`)) forwardMoves = node.moves;
  selectedNode = node;
  activeLeak = leak;
  renderTreeBoard();
  renderNode();
}

function renderTreeBoard() {
  const fen = (activeLeak || selectedNode)?.fen ?? "start";
  const last = activeLeak ? activeLeak.last_uci : selectedNode?.uci;
  treeBoard ??= Chessground($("op-board"), { viewOnly: true });
  treeBoard.state.dom.bounds.clear();
  treeBoard.setAutoShapes(shapesOn(fen, openingsSide, activeLeak ? leakArrows(activeLeak) : nextArrows(selectedNode)));
  treeBoard.set({
    animation: { enabled: !reducedMotion.matches },
    fen,
    orientation: openingsSide,
    lastMove: last ? [last.slice(0, 2), last.slice(2, 4)] : undefined,
  });
}

function leakArrows(leak) {
  return [arrowShape(leak.played_uci, "played"), arrowShape(leak.best_uci, "green")];
}

function nextArrows(node) {
  const children = [...node?.children || []].sort((a, b) => Number(a.weak) - Number(b.weak));
  return children.map((child) => ({
    ...arrowShape(child.uci, child.weak ? "red" : "paleGrey"),
    modifiers: { lineWidth: 4 + Math.floor(9 * child.games / node.games || 0) },
  }));
}

function renderNode() {
  const node = selectedNode;
  const played = node?.moves ? node.moves.split(",") : [];
  const turn = played.length % 2 ? "black" : "white";
  $("op-start").disabled = $("op-back").disabled = !played.length;
  const side = activeLeak ? activeLeak.side : turn;
  $("op-side").innerHTML = `<span class="disk ${side}" aria-hidden="true"></span>${side === "white" ? "White" : "Black"} to move`;
  $("op-last").innerHTML = played.length && !activeLeak ? `Last move <b>${escapeHtml(moveName(node))}</b>` : "";
  $("op-line").replaceChildren(...played.map((_, at) => moveButton(played.slice(0, at + 1).join())).slice(-3));
  $("op-next").hidden = !node;
  $("op-detail").hidden = !played.length;
  if (!node) {
    $("op-caption").textContent = "";
    return;
  }
  if (activeLeak) $("op-caption").textContent = activeLeak.line;
  else {
    $("op-caption").innerHTML = `<b>${escapeHtml(moveName(node))}</b> ` +
      (node.name ? `<span class="op-name">${escapeHtml(node.name)}</span> ` : "") + recordHtml(node, "score ");
  }
  const { children } = node;
  const others = node.games - children.reduce((games, child) => games + child.games, 0);
  $("op-heading").textContent = turn === openingsSide ? "Your moves" : `${turn === "white" ? "White" : "Black"}'s replies`;
  $("op-others").textContent = children.length && others > 0 ? count(others, "other game") : "";
  if (children.length) $("op-replies").replaceChildren(...children.map(replyButton));
  else {
    sectionNote($("op-replies"), played.length
      ? "No reply here in three or more games."
      : "No line repeats often enough for a tree yet.");
  }
  $("op-weakest").hidden = !weakestNode;
  $("op-weakest").setAttribute("aria-pressed", String(node === weakestNode));
  if (weakestNode) {
    $("op-weakest").firstElementChild.innerHTML =
      `Weakest: <b>${escapeHtml(moveName(weakestNode))}</b> <span>${weakestNode.score}% in ${count(weakestNode.games, "game")}</span>`;
  }
  $("op-practise").hidden = !(node.positions > 0 && trainingChoice("your_games").available);
  $("op-practise").textContent = `Practise ${count(node.positions, "position")}`;
  if (played.length) $("op-detail").replaceChildren(...nodeDetail(node));
}

function moveName(node) {
  return node.move ?? node.label;
}

function recordHtml(node, label = "") {
  const known = node.score != null;
  return (node.games ? `<span class="op-games">${count(node.games, "game")}</span> ` : "") +
    (node.weak ? '<span class="op-weak">Weak</span> ' : "") +
    (node.few ? '<span class="op-few">Few games so far</span> ' :
      known ? `<span class="bar" aria-hidden="true"><span style="width: ${node.score}%"></span></span>` : "") +
    (known ? `<span class="op-score">${label}${node.score}%</span>` : "");
}

function nodeButton(node, key, html) {
  const button = document.createElement("button");
  button.type = "button";
  button.dataset.key = key + node.moves;
  button.innerHTML = html;
  button.addEventListener("click", () => goToNode(node));
  return button;
}

function moveButton(moves) {
  const node = treeNodes.get(moves);
  const button = nodeButton(node, "line-", escapeHtml(moveName(node)));
  button.setAttribute("aria-pressed", String(node === selectedNode));
  return button;
}

function replyButton(node) {
  const [, piece] = moveName(node).match(/^[\d.… ]+([KQRBNO]?)/);
  const colour = node.moves.split(",").length % 2 ? "white" : "black";
  return nodeButton(node, "reply-",
    `<span class="cg-wrap" aria-hidden="true"><piece class="${PIECES[piece] || "pawn"} ${colour}"></piece></span>` +
    `<b>${escapeHtml(moveName(node))}</b> ${recordHtml(node)}` +
    '<svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 5l7 7-7 7"/></svg>');
}

function nodeDetail(node) {
  const text = document.createElement("div");
  text.innerHTML = (node.name ? `<h3>${escapeHtml(node.name)}</h3> ` : "") + `<p class="meta">${escapeHtml(node.text)}</p>`;
  const leaks = document.createElement("div");
  leaks.className = "op-leaks";
  for (const leak of nodeLeaks(node)) {
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.key = leakKey(leak);
    button.textContent = leak.summary;
    button.addEventListener("click", () => showLeak(leak));
    leaks.append(button);
    if (leak === activeLeak) {
      button.setAttribute("aria-current", "true");
      const why = document.createElement("div");
      why.textContent = leak.why.join(" → ");
      leaks.append(why);
    }
  }
  return [text, openButton(node), leaks];
}

function keepFocus(render) {
  const focused = document.activeElement;
  render();
  if (focused.isConnected && !focused.disabled) return;
  const same = [...document.querySelectorAll("[data-key]")].find((el) => el.dataset.key === focused.dataset.key);
  (same || $("op-replies").querySelector("button") || $("op-back")).focus({ preventScroll: true });
}

function goToNode(node) {
  $("openings-status").textContent = "";
  keepFocus(() => selectTreeNode(node));
}

function showLeak(leak) {
  keepFocus(() => selectTreeNode(selectedNode, leak));
  $("op-board").scrollIntoView({ block: "nearest" });
}

function goBackInTree() {
  goToNode(activeLeak ? selectedNode : parentNode(selectedNode));
}

function navigateTree(e) {
  if (!openingsMode || !selectedNode || e.defaultPrevented) return;
  if (!$("firstrun").hidden || !window.getSelection().isCollapsed) return;
  if (e.altKey || e.ctrlKey || e.metaKey || e.target.closest?.("input, textarea, select, [contenteditable=true]")) return;
  const { moves, children } = selectedNode;
  if (e.key === "ArrowLeft" && moves) {
    e.preventDefault();
    goBackInTree();
  } else if (e.key === "ArrowRight" && children.length && !activeLeak) {
    e.preventDefault();
    const depth = moves ? moves.split(",").length : 0;
    goToNode(forwardMoves === moves
      ? children.reduce((best, next) => next.games > best.games ? next : best)
      : treeNodes.get(forwardMoves.split(",", depth + 1).join()));
  }
}

function openButton(row) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "op-open";
  button.dataset.key = "open-" + row.game_id + "-" + row.side + "-" + row.node;
  button.textContent = "Open ›";
  button.setAttribute("aria-label", "Open game at " + row.line);
  button.addEventListener("click", () => openRow(row));
  return button;
}

async function openRow(row, options, status = $("openings-status")) {
  status.textContent = "";
  if (!(await openGameAt(row.game_id, row.side, row.node, options))) {
    status.textContent = NOT_OPENED;
    status.scrollIntoView({ block: "nearest" });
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
  card.className = "op-card group";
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
  practise.className = "secondary";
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
  $("insights-scope").addEventListener("click", () => {
    const filters = $("insights-filters");
    filters.hidden = !filters.hidden;
    $("insights-scope").setAttribute("aria-expanded", String(!filters.hidden));
  });
  $("insights-factor").addEventListener("change", (e) => renderFactor(e.target.value));
  $("insights-causes-link").addEventListener("click", () => {
    window.scrollTo(0, 0);
    $("root-title").focus({ preventScroll: true });
  });
  $("today-insights").addEventListener("click", () => navigate("games", { source: "insights" }));
  $("games-insights").addEventListener("click", () => navigate("games", { source: "insights" }));
  openingsClass = classPicker("openings-class", OPENINGS_CLASS_KEY, openingsClass, (value) => {
    pendingTree = null;
    openingsClass = value;
    loadOpenings();
  });
  $("openings-period").addEventListener("change", (e) => {
    pendingTree = null;
    openingsDays = Number(e.target.value);
    loadOpenings();
  });
  for (const button of $("openings-side").children) {
    button.addEventListener("click", () => {
      pendingTree = null;
      openingsSide = button.dataset.side;
      renderOpenings();
    });
  }
  closeFromOutside($("openings-filter"));
  $("op-start").addEventListener("click", () => goToNode(treeNodes.get("")));
  $("op-back").addEventListener("click", goBackInTree);
  $("op-weakest").addEventListener("click", () => {
    const back = selectedNode === weakestNode && (treeNodes.get(returnMoves) || parentNode(weakestNode));
    returnMoves = back ? null : selectedNode.moves;
    goToNode(back || weakestNode);
  });
  $("op-practise").addEventListener("click", () => {
    const { side, moves, line, positions } = selectedNode;
    navigate("solve", { ...trainingChoice("your_games"), branch: { side, moves, label: line, total: positions, done: 0 } });
  });
}
