import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

const read = name => readFileSync(new URL("../../frontend/" + name, import.meta.url), "utf8");
const html = read("index.html");
const page = name => read(name).split('from "/main.js";')[1].replace(/^export /gm, "");
const training = page("training.js"), insights = page("insights.js");
const main = read("main.js")
  .match(/const roots = [^]*?;\r?\n\r?\n|(?:export )?(?:async )?function (?:subPage|savedRoute|descriptor|validRoute|setRoute|remember|showRoute|labelBack|updateTrainingRoute|goBack|navigate|configureTraining|unreachable|showNext|renderTrain|boot|setActivity|initNavigation)\([^]*?\n\}/g)
  .join("\n").replace(/^export /gm, "");
const { Chess, validateFen } = await import("data:text/javascript;base64," + Buffer.from(read("vendor/chess.min.js")).toString("base64"));
const start = new Chess().fen();
const noop = () => {};
const tick = () => new Promise(resolve => setImmediate(resolve));

function element(id = "", hidden = false, textContent = "") {
  const el = {
    id, hidden, textContent, dataset: {}, options: [], children: [], offsetWidth: 320, scrolls: 0,
    style: { setProperty: noop }, classList: { add: noop, remove: noop, toggle: noop },
    addEventListener(type, fn) { this["on" + type] = fn; },
    setAttribute(name, value) { this[name] = value; },
    removeAttribute(name) { delete this[name]; },
    append(...nodes) { for (const node of nodes) this.appendChild(node); },
    appendChild(node) {
      node.remove();
      node.parentElement = this;
      this.children.push(node);
    },
    after(node) {
      node.remove();
      node.parentElement = this.parentElement;
      this.parentElement.children.splice(this.parentElement.children.indexOf(this) + 1, 0, node);
    },
    remove() {
      const siblings = this.parentElement?.children || [];
      if (siblings.includes(this)) siblings.splice(siblings.indexOf(this), 1);
      this.parentElement = null;
    },
    replaceChildren(...nodes) {
      for (const child of [...this.children]) child.remove();
      this.append(...nodes);
    },
    prepend: noop, insertAdjacentHTML: noop, closest: () => null, focus: noop, scrollTo: noop,
    scrollIntoView() { this.scrolls++; },
    cloneNode: () => element(),
    querySelector: selector => selector === ".ins-rank" || selector === "strong" ? null : element(),
    querySelectorAll: selector => selector === "details" ? all(el).filter(node => "open" in node) : [],
  };
  return el;
}
const all = el => el.children.flatMap(child => [child, ...all(child)]);

// What the server sends. Every request is kept, without the ones a finished card makes for its stats.
const requests = [];
let served = 0, current = { active: false }, engine = true, empty = null;
const deck = { due: 4, new: 10, cards: 40 };
const tried = new Chess();
tried.move("g4");
const step = {
  correct: false, is_complete: false, source: "your_games", repeat: "You tried this on 9 Dec too.", refutation_uci: ["d7d5"],
  phase: "prove", fen: tried.fen(), legal_moves: tried.moves({ verbose: true }).map(m => m.lan), prompt: "You are the opponent now: punish it.",
};
const dayText = "Today 5/30 · right first try 4/5";
const answers = {
  "/api/puzzle/config": () => ({ enabled: true, has_engine: engine, deck }),
  "/api/puzzle/day": () => ({ your_games: { done: 5, goal: 30, clean: 4, text: dayText } }),
  "/api/puzzle/next": (_, url) => empty || {
    id: "card-" + ++served, source: url.startsWith(next) ? "your_games" : "lichess", fen: start, solve_fen: start, side_to_move: "white", deck,
  },
  "/api/puzzle/current": () => current,
  "/api/puzzle/move": ({ uci, reply }) => reply ? { found: true, headline: "Found it." } : uci === "g2g4" ? step : uci === "e2e4" ?
    { correct: true, is_complete: true, source: "your_games" } :
    { correct: false, is_complete: false, source: "your_games" },
  "/api/puzzle/giveup": () => ({ solution_uci: ["e2e4"] }),
  "/api/insights/openings": () => openings,
};
const next = "/api/puzzle/next?source=your_games";

// A white tree: a weak branch with a leak, a normal one, one without cards, and lines below them.
const node = (line, moves, positions, extra = {}) => ({
  label: line, line, moves, positions, uci: moves.split(",").at(-1), fen: start, name: null, games: 5, text: "", weak: false,
  game_id: "g1", side: "white", node: 1, children: [], ...extra,
});
const weak = node("1. e4 e5", "e2e4,e7e5", 3, { weak: true, children: [node("1. e4 e5 2. Nf3", "e2e4,e7e5,g1f3", 1)] });
const normal = node("1. e4 c5", "e2e4,c7c5", 7, { children: [node("1. e4 c5 2. Nf3", "e2e4,c7c5,g1f3", 0)] });
const none = node("1. e4 d5", "e2e4,d7d5", 0, { weak: true });
const openings = {
  games: 15, filter: "rapid only", summary: "", scope: "", costliest: [], tags: { lines: [], unranked: null },
  leaks: [weak, none].map(at => ({
    game_id: "g1", side: "white", node: 3, line: at.line, fen: start, summary: "Leak in " + at.line, text: "", best: "", games: [],
  })),
  sides: { white: { summary: "", tree: [node("1. e4", "e2e4", 20, { children: [weak, normal, none] })] }, black: null },
};

// One load of the page: the three modules, wired to each other as the browser wires them.
function load(entry = null, saved = {}, address = "http://localhost/") {
  const nodes = new Map();
  const $ = id => {
    if (!nodes.has(id)) {
      const tag = html.match(new RegExp(`<[^>]* id="${id}"([^>]*)>([^<]*)`));
      assert.ok(tag, "missing #" + id);
      nodes.set(id, Object.assign(element(id, / hidden/.test(tag[1]), tag[2]), { parentElement: element() }));
    }
    return nodes.get(id);
  };
  const document = Object.assign(element(), {
    body: element(), documentElement: element(), createElement: () => element(),
    querySelectorAll: () => [],
  });
  const window = Object.assign(element(), { scrollY: 0, innerHeight: 800, scrollBy: noop });
  const stack = [entry];
  let index = 0;
  const history = {
    get state() { return stack[index]; },
    replaceState(state) { stack[index] = structuredClone(state); },
    pushState(state) { stack.splice(++index, Infinity, structuredClone(state)); },
    back() { window.onpopstate({ state: stack[--index] }); },
    forward() { window.onpopstate({ state: stack[++index] }); },
  };
  const drawn = { set: noop, setAutoShapes: noop, state: { dom: { bounds: { clear: noop }, redraw: noop } } };
  const chess = new Chess();
  const shared = {
    $, document, window, chess, history, AbortSignal, URLSearchParams, location: new URL(address),
    ground: { ...drawn, setShapes: noop, cancelMove: noop, stop: noop, redrawAll: noop },
    lsGet: key => saved[key] ?? null, lsSet: (key, value) => { saved[key] = value; },
    setTimeout: fn => { fn(); }, clearTimeout: noop, requestAnimationFrame: noop, sleep: async () => {},
    sessionStorage: { getItem: () => null, setItem: noop }, reducedMotion: { matches: true },
    escapeHtml: String, renderMarkdown: String, drawArrows: noop,
    arrowShape: (uci, brush) => ({ orig: uci.slice(0, 2), dest: uci.slice(2, 4), brush }),
    fetch: async (url, options) => {
      const body = options?.body && JSON.parse(options.body);
      if (url.startsWith("/api/puzzle/next?") || url === "/api/puzzle/day" || body) requests.push(body ? [url, body] : url);
      return { ok: true, json: () => structuredClone(answers[url.split("?")[0]]?.(body, url) ?? {}) };
    },
  };
  const app = {};
  Object.assign(app, runInNewContext(insights + "\n({ setOpeningsMode, reportState })", {
    ...shared, Chessground: () => drawn, openGameAt: noop,
    navigate: (...args) => {
      app.clicked = structuredClone(args);
      return app.navigate(...args);
    },
    trainingChoice: source => app.trainingChoice(source),
  }));
  Object.assign(app, runInNewContext(training + `
    initTraining();
    ({ setPuzzleMode, setPuzzleConfig, setPuzzleSettings, trainingChoice, trainingSnapshot, closeStormReview, onPuzzleMove,
       refreshCatalogue, puzzleMode: () => puzzleMode })
  `, {
    ...shared, Chess, validateFen, performance, orient: "white", setOrient: noop, clearBoardShapes: noop,
    COARSE_MQ: element(), isCoarsePointer: () => false, isPhone: () => false, isPromotion: () => false,
    computeDests: () => new Map(), squareXY: () => [0, 0], shortGameDate: () => "", turnColor: () => chess.turn() === "w" ? "white" : "black",
    updateTrainingRoute: source => app.updateTrainingRoute(source), navigate: (...args) => app.navigate(...args),
    setRoute(changes) {
      app.pillWhenSaved = $("pz-quiz-day").textContent;
      app.setRoute(changes);
    },
  }));
  Object.assign(app, runInNewContext(main + `
    initNavigation();
    ({ boot, navigate, descriptor, setRoute, updateTrainingRoute, route: () => structuredClone(route) })
  `, {
    ...shared, ...app, structuredClone, chatGen: 0, coachAiToken: 0, searchGen: 0, CSS: { escape: String },
    get puzzleMode() { return app.puzzleMode(); },
    reviewKey: noop, restoreInsights: noop, loadTodayCauses: noop, renderReview: noop, isLocalPage: () => true,
    captureOffsets: noop, closeModal: noop, invalidateNotes: noop, modal: () => null,
    finishEntry: noop, scheduleDayHint: noop, refreshDayIfStale: noop, setTodayDate: noop,
    refreshDrillProgress: noop, refreshReturn: noop, startHeartbeat: noop,
    checkSetup: noop, checkUpdates: noop, checkOnline: noop,
  }));
  const keyed = test => all($("openings-body")).filter(el => test.test(el.dataset.key));
  return Object.assign(app, {
    $, history,
    // The branch of a line, and the practise buttons in the whole tree.
    item: line => keyed(/^branch-/).find(el => el.dataset.key === "branch-" + line),
    practise: () => keyed(/^practise-/),
    select(line) {
      const event = { detail: 1, prevented: false, preventDefault() { this.prevented = true; } };
      this.item(line).children[0].onclick(event);
      return event.prevented;
    },
  });
}

const seen = ({ $ }) => ({
  status: $("pz-status").textContent, pill: $("pz-quiz-day").hidden ? null : $("pz-quiz-day").textContent,
  branch: $("pz-source-badge").hidden ? null : $("pz-source-badge").textContent,
  line: $("pz-source").hidden || $("pz-deck").hidden ? null : $("pz-deck").textContent,
  back: !$("pz-source").hidden && !$("pz-full-deck").hidden, retry: !$("pz-retry").hidden, home: !$("pz-home").hidden,
});
const normalView = { status: "", pill: "Card 6/30", branch: null, line: "4 due · 10 new", back: false, retry: false, home: false };
const runView = pill => ({ status: "", pill, branch: "1. e4 e5", line: null, back: true, retry: false, home: false });
const finishedView = pill => ({ ...runView(pill), status: "This run is finished." });
async function press(app, id) {
  app.$(id).onclick();
  await tick();
}
async function play(app, uci) {
  await app.onPuzzleMove(uci.slice(0, 2), uci.slice(2));
  await tick();
}

assert.match(html, /<div class="pz-deck" id="pz-deck" hidden><\/div>\s*<button type="button" id="pz-full-deck" class="secondary" hidden>Back to the full deck<\/button>/);

// The Openings tab selects the first branch by itself: its button is right below its row.
const app = load();
await app.boot();
app.navigate("openings");
await tick();
const parts = line => app.item(line).children.map(el => el.className);
const [button] = app.practise();
assert.equal(app.practise().length, 1);
assert.equal(button.textContent, "Practise 20 positions");
assert.deepEqual(parts("1. e4"), ["op-row", "op-practise", "op-tree"]);
assert.equal(button.scrolls, 0);

// A normal branch has it too. A click opens the branch so that the button can be seen, and scrolls to it.
assert.equal(app.item("1. e4 c5").open, false);
assert.equal(app.select("1. e4 c5"), true);
assert.deepEqual(app.practise(), [button]);
assert.equal(button.textContent, "Practise 7 positions");
assert.equal(button.dataset.key, "practise-1. e4 c5");
assert.deepEqual(parts("1. e4 c5"), ["op-row", "op-practise", "op-tree"]);
assert.equal(app.item("1. e4 c5").open, true);
assert.equal(button.scrolls, 1);
// The next click on the same row is left to the browser, which closes the branch.
assert.equal(app.select("1. e4 c5"), false);
assert.equal(button.scrolls, 1);

// A weak branch keeps its leaks, below the button.
app.select("1. e4 e5");
assert.equal(button.textContent, "Practise 3 positions");
assert.deepEqual(parts("1. e4 e5"), ["op-row", "op-practise", "op-leaks", "op-tree"]);
const leaks = app.item("1. e4 e5").children[2];
assert.deepEqual(leaks.children.map(leak => leak.textContent), ["Leak in 1. e4 e5"]);
assert.deepEqual([button.scrolls, leaks.scrolls], [2, 1]);

// A last move has a button without lines below it, and a branch without cards has only its leaks.
app.select("1. e4 e5 2. Nf3");
assert.equal(button.textContent, "Practise 1 position");
assert.deepEqual(parts("1. e4 e5 2. Nf3"), ["op-row", "op-practise"]);
app.select("1. e4 d5");
assert.deepEqual(app.practise(), []);
assert.deepEqual(parts("1. e4 d5"), ["op-row", "op-leaks"]);

// From your games needs an engine: without one there is no button, only the leaks.
engine = false;
const noEngine = load();
await noEngine.boot();
noEngine.navigate("openings");
await tick();
for (const line of ["1. e4", "1. e4 e5"]) {
  noEngine.select(line);
  assert.deepEqual(noEngine.practise(), []);
}
assert.deepEqual(noEngine.item("1. e4 e5").children.map(el => el.className), ["op-row", "op-leaks", "op-tree"]);
engine = true;

// The button starts a run of the selected branch in From your games.
app.select("1. e4 e5");
button.onclick();
const branch = { side: "white", moves: "e2e4,e7e5", label: "1. e4 e5", total: 3, done: 0 };
assert.deepEqual(app.clicked, ["solve", { ...app.trainingChoice("your_games"), branch }]);
await tick();
assert.deepEqual([app.route().kind, app.route().source, app.route().root], ["solve", "your_games", "openings"]);
assert.deepEqual(app.history.state.branch, branch);
const query = next + "&side=white&moves=e2e4%2Ce7e5";
assert.deepEqual(requests.splice(0), [query]);
assert.deepEqual(seen(app), runView("Card 1/3"));

// A skipped card does not count.
await press(app, "pz-skip");
assert.deepEqual(requests.splice(0), [query]);
assert.deepEqual(seen(app), runView("Card 1/3"));
assert.deepEqual(app.history.state.branch, branch);

// A solved card counts once, whatever was tried before it, and the page asks for no day count.
await play(app, "a2a3");
assert.deepEqual(app.history.state.branch, branch);
assert.equal(seen(app).pill, "Card 1/3");
await play(app, "e2e4");
assert.deepEqual(requests.splice(0), ["a2a3", "e2e4"].map(uci => ["/api/puzzle/move", { id: "card-2", uci }]));
assert.deepEqual(app.history.state.branch, { ...branch, done: 1 });
assert.deepEqual(seen(app), runView("1/3 done"));
await press(app, "pz-next");
assert.deepEqual(requests.splice(0), [query]);
assert.deepEqual(seen(app), runView("Card 2/3"));

// So does a card whose solution was shown. Its count is saved before the pill changes.
app.$("pz-quiz-day").textContent = "not refreshed yet";
await press(app, "pz-solution");
assert.deepEqual(requests.splice(0), [["/api/puzzle/giveup", { id: "card-3" }]]);
assert.deepEqual(app.history.state.branch, { ...branch, done: 2 });
assert.equal(app.pillWhenSaved, "not refreshed yet");
assert.deepEqual(seen(app), runView("2/3 done"));

// Back leads to the branch in the Openings tab, with the count of now. Forward leads to the card that was left.
weak.positions = 1;
await press(app, "task-back");
assert.equal(app.route().kind, "openings");
assert.equal(app.$("openings-view").hidden, false);
assert.equal(app.item("1. e4 e5").children[1], button);
assert.equal(button.textContent, "Practise 1 position");
assert.deepEqual(requests, []);
app.history.forward();
await tick();
assert.deepEqual(requests, []);
assert.deepEqual(app.route().branch, { ...branch, done: 2 });
assert.deepEqual({ ...seen(app), status: "" }, runView("2/3 done"));

// The card before it can be looked at again without changing the count.
await press(app, "pz-next");
assert.deepEqual(seen(app), runView("Card 3/3"));
await press(app, "pz-prev");
assert.equal(seen(app).pill, "2/3 done");
assert.deepEqual(app.history.state.branch, { ...branch, done: 2 });
await press(app, "pz-next");
assert.deepEqual(seen(app), runView("Card 3/3"));

// A reload keeps the run: the open card if the server still has it, else the next one.
current = { active: true, id: "card-5", source: "your_games", fen: start, side_to_move: "white" };
requests.length = 0;
const reloaded = load(app.history.state);
await reloaded.boot();
await tick();
assert.deepEqual(requests, []);
assert.deepEqual(seen(reloaded), { ...runView("Card 3/3"), status: "Resumed your puzzle." });
current = { active: false };
const afterReload = load({ ...app.history.state, branch: { ...branch, total: 20, done: 3 } });
await afterReload.boot();
await tick();
assert.deepEqual(requests.splice(0), [query]);
assert.deepEqual(seen(afterReload), runView("Card 4/20"));

// So does Retry when the check for the open card failed.
current = null;
const failed = load(app.history.state);
await failed.boot();
await tick();
assert.equal(seen(failed).retry, true);
assert.deepEqual(requests.splice(0), []);
current = { active: false };
await press(failed, "pz-retry");
assert.deepEqual(requests.splice(0), [query]);
assert.deepEqual(seen(failed), runView("Card 3/3"));

// The last card ends the run: the big button leads back to Openings. After a reload there is no button but "Back to the full deck".
assert.equal(app.$("pz-next-label").textContent, "Next card");
await play(app, "e2e4");
requests.length = 0;
assert.deepEqual(seen(app), runView("3/3 done"));
assert.equal(app.$("pz-next-label").textContent, "Openings");
await press(app, "pz-next");
assert.equal(app.route().kind, "openings");
assert.deepEqual(requests, []);
app.history.back();
await tick();
assert.deepEqual([seen(app).pill, app.$("pz-next-label").textContent], ["3/3 done", "Openings"]);
assert.deepEqual(app.history.state.branch, { ...branch, done: 3 });
const ended = load(app.history.state);
await ended.boot();
await tick();
assert.deepEqual(requests, []);
assert.deepEqual(seen(ended), finishedView("3 of 3"));
// A card opened in another window does not make it "4/3".
current = { active: true, id: "elsewhere", source: "your_games", fen: start, side_to_move: "white" };
const over = load(app.history.state);
await over.boot();
await tick();
assert.equal(seen(over).pill, "Card 4");
current = { active: false };

// A branch can run out of cards early: the server says so, and it looks like the end of a run.
empty = { empty: "No positions left in this branch today.", deck };
const short = load({ ...app.history.state, id: "short", branch: { ...branch, done: 1 } });
await short.boot();
await tick();
assert.deepEqual(requests.splice(0), [query]);
assert.deepEqual(seen(short), { ...runView("1 of 3"), status: empty.empty });
empty = null;

// "Back to the full deck" ends the run for good, open or finished. The header's Back still leads to Openings.
for (const run of [short, ended]) {
  await press(run, "pz-full-deck");
  assert.deepEqual(requests.splice(0), [next, "/api/puzzle/day"]);
  assert.deepEqual(seen(run), normalView);
  assert.equal(run.history.state.branch, null);
  const again = load(run.history.state);
  await again.boot();
  await tick();
  assert.deepEqual(requests.splice(0), [next, "/api/puzzle/day"]);
  assert.deepEqual(seen(again), normalView);
  for (const from of [run, again]) {
    await press(from, "task-back");
    assert.equal(from.route().kind, "openings");
  }
}

// A normal start is as before: no branch in the query, the day's pill, the deck's line, no button.
// It is the same on a page that has shown a run until now.
const usual = load();
await usual.boot();
for (const from of [usual, app]) {
  from.navigate("home");
  from.navigate("solve", from.trainingChoice("your_games"));
  await tick();
  assert.equal(from.history.state.branch, undefined);
  assert.deepEqual(requests.splice(0), [next, "/api/puzzle/day"]);
  assert.deepEqual(seen(from), normalView);
  await play(from, "e2e4");
  assert.equal(from.history.state.branch, undefined);
  assert.deepEqual(requests.splice(0), [["/api/puzzle/move", { id: "card-" + served, uci: "e2e4" }], "/api/puzzle/day"]);
  assert.deepEqual(seen(from), { ...normalView, pill: "5/30 done" });
}

// The first wrong try on a card of a run asks for their reply. A reply and Show it end the step, and the card does not count yet.
const asked = load({ ...app.history.state, branch });
await asked.boot();
await tick();
for (const [end, sent, lead] of [
  [() => play(asked, "d7d5"), [{ uci: "d7d5", reply: true }], "Found it."],
  [() => press(asked, "pz-solution"), [], step.repeat],
]) {
  requests.length = 0;
  await play(asked, "g2g4");
  assert.equal(asked.$("pz-prompt-line").textContent, step.prompt);
  assert.deepEqual(seen(asked), { ...runView("Card 1/3"), status: step.repeat });
  await end();
  assert.equal(asked.$("pz-prompt-line").textContent, "Find a better move than you played");
  assert.deepEqual(seen(asked), { ...runView("Card 1/3"), status: lead + " Try another move." });
  assert.deepEqual(asked.history.state.branch, branch);
  assert.deepEqual(requests, [{ uci: "g2g4" }, ...sent].map(fields => ["/api/puzzle/move", { id: "card-" + served, ...fields }]));
  await press(asked, "pz-skip");
}

// Threats and Defense have left the list, but a tab can still be on one of them and the server can still have one of their
// cards open. The player lands on Today, or gets a card of the activity that was open. No puzzle is asked for in their name.
// The entries are from a page that still had Train. A new tab opens Today, whatever was open before.
const lost = "This puzzle is no longer active. Start again below.";
const entryOf = (kind, source) => ({ version: 1, id: kind + "-" + source, parent: null, root: "train", kind, source });
const landing = app => ({
  kind: app.route().kind, source: app.route().source, message: app.$("route-message").textContent,
  today: app.$("today-training-status").textContent, card: app.trainingSnapshot().id, note: app.$("pz-status").textContent,
});
const view = (kind, message) => ({
  kind, source: undefined, message, today: "", card: undefined, note: "",
});
const day = "/api/puzzle/day", tactics = "/api/puzzle/next?";
const open = source => ({ active: true, id: "open", source, fen: start, side_to_move: "white" });
const goesOn = source => ({ ...view("solve", ""), source, card: "open", note: "Resumed your puzzle." });
requests.length = 0;
for (const [kind, gone, source] of [["drill", "threats", "threats"], ["solve", "defense", "lichess"]]) {
  const onGone = { pzLastMode: "1", pzSource: gone };
  for (current of [{ active: false }, open(source)]) {
    // The puzzle of a Defense card is one like those in Tactics, so Tactics goes on with it.
    const inTactics = current.source === "lichess" ? [goesOn("lichess"), [day]] : ["lichess", [tactics, day]];
    for (const [saved, entry, expected, sent] of [
      [onGone, null, view("home", ""), []],
      [onGone, entryOf(kind, gone), view("home", lost), []],
      [{ pzLastMode: "1", pzSource: "lichess" }, null, view("home", ""), []],
      [{}, entryOf("solve", "lichess"), ...inTactics],
      [{}, entryOf("solve", "your_games"), "your_games", [next, day]],
    ]) {
      const reopened = load(entry, { ...saved });
      await reopened.boot();
      await tick();
      assert.deepEqual(landing(reopened), typeof expected === "string" ?
        { ...view("solve", ""), source: expected, card: "card-" + served } : expected, JSON.stringify([saved, entry, current]));
      assert.deepEqual(requests.splice(0), sent);
    }

    // Back and Forward to one of its cards lead to Today too, and the entry does not name it any longer.
    for (const way of ["back", "forward"]) {
      const walk = load();
      await walk.boot();
      if (way === "back") walk.history.replaceState(entryOf(kind, gone));
      walk.navigate("openings");
      if (way === "forward") {
        walk.history.replaceState(entryOf(kind, gone));
        walk.history.back();
      }
      await tick();
      walk.history[way]();
      await tick();
      assert.deepEqual(landing(walk), view("home", lost), [gone, way].join());
      assert.deepEqual([walk.history.state.kind, walk.history.state.source], ["home", undefined]);
      assert.deepEqual(requests, []);
    }
  }
}

// From your games without its engine is not an unknown activity: an open card goes on, and without one the message is
// about the card. One of these cards that was open in Tactics goes on in From your games.
engine = false;
for (const [at, card, expected, sent] of [
  ["your_games", open("your_games"), goesOn("your_games"), [day]],
  ["your_games", { active: false }, view("home", lost), []],
  ["lichess", open("your_games"), goesOn("your_games"), [day]],
]) {
  current = card;
  const reopened = load(entryOf("solve", at));
  await reopened.boot();
  await tick();
  assert.deepEqual(landing(reopened), expected);
  assert.deepEqual(requests.splice(0), sent);
}
engine = true;

// The difficulty and the weaknesses belong to Tactics. No other activity asks for them.
current = open("lichess");
const steered = load(entryOf("solve", "lichess"));
await steered.boot();
await tick();
assert.deepEqual(requests.splice(0), [day]);
steered.$("solve-difficulty").open = true;
await press(steered, "pz-easier");
assert.deepEqual(requests.splice(0), [tactics + "difficulty=easier", day]);
steered.$("pz-weakness").onchange({ target: { checked: true } });
await tick();
assert.deepEqual(requests.splice(0), [tactics + "difficulty=easier&weakness=1", day]);
steered.navigate("home");
steered.navigate("solve", steered.trainingChoice("your_games"));
await tick();
assert.deepEqual(requests.splice(0), [next, day]);
current = { active: false };

// An address cannot name a drill: the page opens on Today.
const addressed = load(null, {}, "http://localhost/?source=threats#threats");
await addressed.boot();
await tick();
assert.deepEqual(landing(addressed), view("home", ""));
assert.deepEqual(requests, []);
