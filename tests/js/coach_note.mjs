// The coach's notes on the board, and the lines above it. main.js and notes.js run whole on the real index.html, in a small
// DOM, with a board that records what is drawn, a server with made-up games, and a clock that only moves when a test says so.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

const read = name => readFileSync(new URL("../../frontend/" + name, import.meta.url), "utf8");
const html = read("index.html");
const script = name => read(name).split('from "/training.js";')[1].replace(/^export /gm, "");
const review = script("notes.js") + script("main.js") + "\n({ openGameAt, navigate, entries })";
const { Chess } = await import("data:text/javascript;base64," + Buffer.from(read("vendor/chess.min.js")).toString("base64"));
const noop = () => {};
const settle = () => new Promise(resolve => setImmediate(resolve));

// --- the DOM, as far as the two files use it ---
const dashed = name => "data-" + name.replace(/[A-Z]/g, letter => "-" + letter.toLowerCase());
const unescaped = text => text.replace(/&(amp|lt|gt|quot);/g, (_, name) => ({ amp: "&", lt: "<", gt: ">", quot: '"' })[name]);

class El {
  constructor(tag) {
    Object.assign(this, {
      tagName: tag.toUpperCase(), attributes: {}, childNodes: [], parentElement: null, heard: [],
      style: { setProperty: noop, removeProperty: noop }, clientWidth: 320, clientHeight: 100, scrollTop: 0,
    });
    this.dataset = new Proxy(this.attributes, {
      get: (attributes, name) => attributes[dashed(name)],
      set: (attributes, name, value) => Reflect.set(attributes, dashed(name), String(value)),
      deleteProperty: (attributes, name) => Reflect.deleteProperty(attributes, dashed(name)),
    });
  }
  get children() { return this.childNodes.filter(node => node instanceof El); }
  get childElementCount() { return this.children.length; }
  get firstElementChild() { return this.children[0] ?? null; }
  get inside() { return this.children.flatMap(child => [child, ...child.inside]); }
  get root() { return this.parentElement ? this.parentElement.root : this; }
  get isConnected() { return this.root.tagName === "#DOCUMENT"; }
  put(node, next) {
    if (node instanceof El) {
      if (node === next) return;
      node.remove();
      node.parentElement = this;
    } else node = { textContent: String(node.textContent ?? node) };
    const at = this.childNodes.indexOf(next);
    this.childNodes.splice(at < 0 ? this.childNodes.length : at, 0, node);
  }
  append(...nodes) { for (const node of nodes) this.put(node); }
  appendChild(node) { this.put(node); }
  prepend(node) { this.put(node, this.childNodes[0]); }
  before(node) { this.parentElement.put(node, this); }
  after(node) {
    const around = this.parentElement.childNodes;
    this.parentElement.put(node, around[around.indexOf(this) + 1]);
  }
  remove() {
    const around = this.parentElement?.childNodes;
    if (around) around.splice(around.indexOf(this), 1);
    this.parentElement = null;
  }
  replaceChildren(...nodes) {
    for (const child of this.children) child.remove();
    this.childNodes = [];
    this.append(...nodes);
  }
  get textContent() { return this.childNodes.map(node => node.textContent).join(""); }
  set textContent(text) { this.replaceChildren(...[text ?? ""].map(String).filter(Boolean)); }
  set innerHTML(markup) {
    this.replaceChildren();
    parse(markup, this);
  }
  insertAdjacentHTML(_, markup) { parse(markup, this); }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return this.attributes[name] ?? null; }
  hasAttribute(name) { return name in this.attributes; }
  removeAttribute(name) { delete this.attributes[name]; }
  get classList() {
    const names = () => new Set(this.className.split(/\s+/).filter(Boolean));
    const list = {
      contains: name => names().has(name),
      add: (...added) => { this.className = [...names(), ...added].join(" "); },
      remove: (...gone) => { this.className = [...names()].filter(name => !gone.includes(name)).join(" "); },
      toggle(name, on = !list.contains(name)) {
        list.remove(name);
        if (on) list.add(name);
        return on;
      },
    };
    return list;
  }
  get value() { return this.typed ?? this.attributes.value ?? (this.tagName === "SELECT" ? this.children[0].value : ""); }
  set value(typed) { this.typed = String(typed); }
  matches(selector) { return matches(this, selector); }
  closest(selector) { return this.matches(selector) ? this : this.parentElement?.closest(selector) ?? null; }
  contains(el) { return !!el && (el === this || this.contains(el.parentElement)); }
  querySelectorAll(selector) { return this.inside.filter(el => el.matches(selector)); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] ?? null; }
  get shown() { return !this.hidden && (!this.parentElement || this.parentElement.shown); }
  get offsetWidth() { return this.shown ? 320 : 0; }
  get offsetHeight() { return this.offsetWidth; }
  getClientRects() { return this.shown ? [1] : []; }
  getBoundingClientRect() { return { left: 0, top: 0, right: 320, bottom: 320, width: 320, height: 320 }; }
  scrollIntoView() {}
  scrollTo(left, top) { this.scrollTop = top; }
  focus() { this.root.activeElement = this; }
  blur() { this.root.activeElement = null; }
  addEventListener(type, fn, options) { this.heard.push({ type, fn, capture: options === true || !!options?.capture }); }
  removeEventListener(type, fn) { this.heard = this.heard.filter(entry => entry.type !== type || entry.fn !== fn); }
  fire(type, init = {}) {
    const path = [];
    for (let at = this; at; at = at.parentElement ?? at.window) path.push(at);
    let stopped = false;
    const event = {
      type, target: this, cancelable: true, defaultPrevented: false,
      preventDefault() { event.defaultPrevented = true; }, stopPropagation() { stopped = true; }, ...init,
    };
    for (const [at, capture] of [...[...path].reverse().map(at => [at, true]), ...path.map(at => [at, false])]) {
      if (stopped) break;
      event.currentTarget = at;
      for (const heard of at.heard) if (heard.type === type && heard.capture === capture) heard.fn(event);
      if (!capture) at["on" + type]?.(event);
    }
    return event;
  }
  click() { this.fire("click", { detail: 1 }); }
}
for (const name of ["hidden", "disabled", "open", "checked", "inert"]) {
  Object.defineProperty(El.prototype, name, {
    get() { return name in this.attributes; },
    set(on) {
      if (on) this.attributes[name] = "";
      else delete this.attributes[name];
    },
  });
}
for (const [name, attribute] of [["id", "id"], ["className", "class"], ["type", "type"], ["title", "title"]]) {
  Object.defineProperty(El.prototype, name, {
    get() { return this.attributes[attribute] ?? ""; },
    set(value) { this.attributes[attribute] = String(value); },
  });
}

function parse(markup, root) {
  let at = root;
  const tokens = /<!--[^]*?-->|<![^>]*>|<\/([\w-]+)>|<([\w-]+)((?:[^>"']|"[^"]*"|'[^']*')*?)(\/?)>|([^<]+)/g;
  for (const [, closed, tag, attributes, single, text] of markup.matchAll(tokens)) {
    if (text) at.append(unescaped(text));
    if (closed) at = at.closest(closed)?.parentElement ?? at;
    if (!tag) continue;
    const el = new El(tag);
    for (const [, name, double, quoted, bare] of attributes.matchAll(/([\w:-]+)(?:=(?:"([^"]*)"|'([^']*)'|([^\s"']+)))?/g)) {
      el.attributes[name] = unescaped(double ?? quoted ?? bare ?? "");
    }
    at.append(el);
    if (!single && !/^(br|hr|img|input|link|meta)$/.test(tag)) at = el;
  }
}

function matches(el, selector) {
  return selector.split(/,(?![^(]*\))/).some(parts => fits(el, parts.trim().split(/\s+/)));
}

function fits(el, parts) {
  const before = parts.slice(0, -1);
  if (!el || !is(el, parts.at(-1))) return false;
  if (!before.length) return true;
  if (before.at(-1) === ">") return fits(el.parentElement, before.slice(0, -1));
  for (let at = el.parentElement; at; at = at.parentElement) if (fits(at, before)) return true;
  return false;
}

function is(el, simple) {
  const tests = /^[\w-]+|#([\w-]+)|\.([\w-]+)|\[([\w-]+)(?:="?([^\]"]*)"?)?\]|:([\w-]+)(?:\((.*)\))?/g;
  return [...simple.matchAll(tests)].every(([tag, id, name, attribute, value, pseudo, inner]) =>
    id ? el.id === id : name ? el.classList.contains(name) :
    attribute ? el.hasAttribute(attribute) && (value === undefined || el.attributes[attribute] === value) :
    pseudo === "not" ? !matches(el, inner) : pseudo === "is" ? matches(el, inner) :
    pseudo === "last-child" ? el.parentElement?.children.at(-1) === el : el.tagName === tag.toUpperCase());
}

// --- made-up games, as the server answers for them ---
const other = (fen, not) => new Chess(fen).moves({ verbose: true }).find(move => move.lan !== not);

// `flagged` names the plies of the mistakes. The best move is just another legal one.
function game(side, line, flagged) {
  const pgn = `[White "Ann"]\n[Black "Ben"]\n[Result "1-0"]\n\n${line} 1-0`;
  const played = new Chess();
  played.loadPgn(pgn);
  const moves = played.history({ verbose: true });
  const nodes = moves.map((move, node) => {
    const own = move.color === side[0], best = other(move.before, move.lan), flag = flagged.indexOf(node + 1);
    return {
      node, ply: node + 1, fen: move.before, move_uci: move.lan, move_san: move.san, is_my_move: own, win_white: 40 + node,
      color: move.color === "w" ? "white" : "black", move_number: Math.floor(node / 2) + 1, mate_white: null,
      classification: flag >= 0 ? "mistake" : own ? "good" : null, mistake_index: flag >= 0 ? flag : null,
      best_uci: best.lan, best_san: best.san,
    };
  });
  nodes.push({ node: moves.length, fen: moves.at(-1).after, win_white: 40 + moves.length, color: "white", move_number: 10 });
  const mistakes = flagged.map(ply => {
    const { move_number, color, move_san, move_uci, best_san } = nodes[ply - 1];
    return {
      node_index: ply - 1, ply, move_number, color, move_san, move_uci, classification: "mistake", win_swing: 12,
      comment: `Better was ${best_san}.`, best_move_san: best_san,
    };
  });
  const steps = move => [{ uci: move.lan ?? move.move_uci, san: move.san ?? move.move_san, material: 0 }];
  const explain = flagged.map(ply => ({
    best: [], played: [], best_line: steps(other(nodes[ply - 1].fen, nodes[ply - 1].move_uci)), played_line: steps(nodes[ply - 1]),
  }));
  return {
    side, pgn, nodes, notes: [], coach: [],
    session: {
      pgn, player: side, white: "Ann", black: "Ben", result: "1-0", speed: "rapid", time_control: "600", opening: "Made up",
      accuracy_white: 80, accuracy_black: 70, num_mistakes: mistakes.length, mistakes, explain, current_index: 0,
      coach_summary: "A quick summary.", coach_ai_text: null,
    },
  };
}

// The position in front of a ply, or after a line that starts there.
const at = ({ nodes }, ply, line = "") => {
  const board = new Chess(nodes[ply - 1].fen);
  for (const san of line.split(" ").filter(Boolean)) board.move(san);
  return board.fen();
};

// A coach note, as the server sends it: the line of a step always starts at the position in front of the move.
function note(game, ply, title, ...steps) {
  const { move_san, fen } = game.nodes[ply - 1];
  game.coach.push({
    key: "key-" + ply, game_id: "game", side: game.side, ply, move_san, fen_before: fen, title, saved_at: "2026-01-05T10:00:00Z",
    steps: steps.map(([line, marks, text]) => {
      const board = new Chess(fen);
      return {
        text, moves: line.split(" ").filter(Boolean).map(san => board.move(san)).map(({ lan, san }) => ({ uci: lan, san })),
        marks: marks.map(mark => mark.split(" ")).map(([color, squares]) =>
          ({ from: squares.slice(0, 2), ...(squares[2] && { to: squares.slice(2) }), color })),
        fen: board.fen(),
      };
    }),
  });
  return game;
}

// The server has analysed these games and answers for the one that was opened last.
function serve(...games) {
  let open = games[0];
  const answers = {
    "/api/history": () => ({
      games: games.map(({ side, pgn }, i) => ({
        game_id: "game-" + i, reviewed_side: side, speed: "rapid", has_pgn: true, pgn, white: "Ann", black: "Ben",
        player_result: "win", date: "2026.01.05",
      })),
    }),
    "/api/analyze": ({ pgn, player }) => {
      open = games.find(game => game.pgn === pgn && game.side === player);
      return { status: "ready" };
    },
    "/api/session": () => open.session,
    "/api/timeline": () => ({ player: open.side, result: open.session.result, nodes: open.nodes }),
    "/api/notes": () => open.coach ? { notes: open.notes, coach: open.coach } : new Error("offline"),
    "/api/position": () => ({ prompt: "The prompt of the mistake." }),
    "/api/best-move": ({ fen }) => ({ side_to_move: fen.includes(" w ") ? "white" : "black", win_percent: 71, eval: "+1.00" }),
    "/api/best-moves": ({ fen }) => ({ moves: [{ uci: other(fen).lan, win_percent: 71 }] }),
    "/api/threats": () => ({ moves: [{ uci: "a1a2", win_percent: 60 }] }),
    "/api/evaluate": ({ fen, move }) => ({
      move: {
        move_san: new Chess(fen).move({ from: move.slice(0, 2), to: move.slice(2, 4), promotion: move[4] }).san,
        classification: "good", win_before: 55, win_after: 52, win_swing: 3, eval_after: "+0.10", better_move_san: "Kd7",
        is_engine_best: false, refutation_line_san: [],
      },
      shapes: [{ orig: "h8", dest: "h1", brush: "red" }],
    }),
    "/api/coach": () => ({ summary: "**The whole game**\n\nA late summary.\n\nMore of it." }),
    "/api/chat": () => ({ answer: "Because." }),
  };
  return (url, body) => answers[url.split("?")[0].replace(/\/\d+$/, "")]?.(body) ?? {};
}

// --- one load of the page ---
function load(server, { phone = false, still = false, entry = null } = {}) {
  const document = new El("#document"), ids = new Map();
  parse(html, document);
  const body = document.querySelector("body");
  const window = Object.assign(new El("window"), {
    scrollY: 0, innerWidth: phone ? 393 : 1280, innerHeight: phone ? 696 : 800, scrollTo(_, y) { window.scrollY = y; },
    matchMedia: query => Object.assign(new El("media"), { matches: /reduce/.test(query) ? still : phone }),
    getSelection: () => ({ isCollapsed: true }),
  });
  Object.assign(document, {
    window, body, documentElement: document.querySelector("html"),
    createElement: tag => new El(tag), createTextNode: textContent => ({ textContent }),
    getElementById(id) {
      if (ids.get(id)?.id !== id || !ids.get(id).isConnected) ids.set(id, document.inside.find(el => el.id === id));
      return ids.get(id) ?? null;
    },
  });
  const $ = document.getElementById;

  const stack = [entry];
  let index = 0;
  const history = {
    get state() { return stack[index]; },
    replaceState(state) { stack[index] = structuredClone(state); },
    pushState(state) { stack.splice(++index, Infinity, structuredClone(state)); },
    back() { window.fire("popstate", { state: stack[--index] }); },
    forward() { window.fire("popstate", { state: stack[++index] }); },
  };

  let now = 0, timers = [];
  const later = (fn, ms = 0, every) => {
    const timer = { at: now + ms, fn, every };
    timers.push(timer);
    return timer;
  };
  const stop = timer => { timers = timers.filter(one => one !== timer); };

  const board = { drawn: [], shapes: [], placed: 0, measured: 0 };
  const watched = [];
  const Chessground = (_, { events }) => {
    board.play = events.move;
    return {
      state: { dom: { bounds: { clear() { board.measured++; } } }, drawable: { brushes: {} } },
      set(config) {
        if (config.fen && config.fen !== board.fen) board.drawn.push([now, config.fen]);
        Object.assign(board, config);
      },
      setAutoShapes(shapes) { board.shapes = shapes; },
      setShapes: noop, cancelMove: noop, stop: noop, redrawAll() { board.placed++; },
    };
  };

  const requests = [], held = new Map();
  const fetch = (url, options) => new Promise((resolve, reject) => {
    const body = options?.body && JSON.parse(options.body);
    requests.push(body ? [url, body] : [url]);
    const answer = structuredClone(server(url, body));
    const arrive = () => answer instanceof Error ? reject(answer) : resolve({ ok: true, json: async () => answer });
    const keep = held.get(url);
    held.delete(url);
    if (keep) keep(arrive);
    else arrive();
  });

  const storage = kept => ({ getItem: key => kept[key] ?? null, setItem(key, value) { kept[key] = value; }, removeItem(key) { delete kept[key]; } });
  const { openGameAt, navigate, entries } = runInNewContext(review, {
    document, window, history, Chess, Chessground, fetch, URL, URLSearchParams, location: new URL("http://localhost/"),
    localStorage: storage({}), sessionStorage: storage({ chessAppSession: "1" }), CSS: { escape: String },
    setTimeout: later, clearTimeout: stop, setInterval: (fn, ms) => later(fn, ms, ms), clearInterval: stop,
    requestAnimationFrame: fn => later(fn, 16), performance: { now: () => now },
    ResizeObserver: class {
      constructor(changed) { this.changed = changed; }
      observe(el) { watched.push([el, this.changed]); }
    },
    // The other pages: the review only asks whether one of them is open.
    puzzleMode: false, openingsMode: false, stormRunning: false, solutionPlay: null, puzzleGen: 0, puzzleShapes: [],
    initTraining: noop, initInsights: noop, loadInsights: noop, restoreInsights: noop, reportState: noop, renderTodayProgress: noop,
    refreshCatalogue: noop, refreshDrillSource: noop, closeStormReview: noop, trainingSnapshot: noop, renderDailyStreak: noop,
    trainingChoice: () => ({ title: "Tactics" }), setPuzzleConfig: noop, setPuzzleSettings: noop, onPuzzleSquare: noop,
    setPuzzleMode: async () => true, setOpeningsMode: async () => {},
  });

  const page = {
    $, board, document, window, history, openGameAt, navigate, entries, watched,
    async pass(ms) {
      const end = now + ms;
      for (await settle(); ; await settle()) {
        const [next] = timers.filter(timer => timer.at <= end).sort((a, b) => a.at - b.at);
        if (!next) break;
        now = next.at;
        if (next.every) next.at += next.every;
        else stop(next);
        next.fn();
      }
      now = end;
    },
    // Keeps back the next answer of one address. The returned function lets it through.
    hold(url) {
      let through;
      held.set(url, arrive => { through = arrive; });
      return async () => {
        through();
        await settle();
      };
    },
    // The positions that were drawn since the last look, and the times between them.
    drawn() {
      const seen = board.drawn.splice(0);
      page.gaps = seen.slice(1).map(([time], i) => time - seen[i][0]);
      return seen.map(([, fen]) => fen);
    },
    // What was asked of one address since the last look.
    asked(url) {
      const found = requests.filter(([asked]) => asked === url);
      for (const request of found) requests.splice(requests.indexOf(request), 1);
      return found.map(([, body]) => body);
    },
    async press(target) {
      const el = typeof target === "string" ? $(target) : target;
      assert.ok(el?.shown && !el.disabled, `${el?.id || target} can be pressed`);
      el.focus();
      el.click();
      await settle();
    },
    async key(key) {
      const focused = document.activeElement;
      const target = focused?.isConnected && focused.shown ? focused : body;
      if (!target.fire("keydown", { key }).defaultPrevented && key === " " && target.tagName === "BUTTON") target.click();
      await settle();
    },
    async swipe(dx) {
      const el = page.document.querySelector(".transport .primary:not([hidden])");
      el.fire("touchstart", { touches: [{ clientX: 200, clientY: 10 }] });
      el.fire("touchend", { changedTouches: [{ clientX: 200 + dx, clientY: 12 }] });
      el.click();
      await settle();
    },
    async move(uci) {
      const [from, to] = [uci.slice(0, 2), uci.slice(2, 4)];
      assert.ok(board.movable.dests.get(from)?.includes(to), `${uci} is a legal move on the board`);
      board.play(from, to);
      await settle();
    },
    async turn(id) {
      $(id).checked = !$(id).checked;
      $(id).fire("change");
      await settle();
    },
    async open(i = 0) {
      await page.press(document.querySelectorAll("#recent-games button")[i]);
    },
  };
  return page;
}

const text = el => el.textContent.replace(/\s+/g, " ").trim();
// The buttons of the row under the board, with the count of a note.
const row = ({ document }) => document.querySelectorAll(".transport button, #coach-count").filter(el => el.shown)
  .map(el => text(el) + (el.disabled ? " (off)" : ""));
// The Coach box: its title, its button and its text.
const box = ({ $ }) => $("coach-excerpt").shown ?
  [text($("coach-heading")), $("coach-show")?.shown ? text($("coach-show")) : null, text($("coach-opening"))] : null;
const marks = ({ board }) => Array.from(board.shapes, ({ orig, dest = "", brush }) => `${brush} ${orig}${dest}`);

async function start(server, options) {
  const page = load(server, options);
  await settle();
  return page;
}

const WHITE = "1. e4 e5 2. Nf3 Nc6 3. a3 a6 4. Bc4 h6 5. h3 b5 6. Ba2 Nf6 7. Nc3 d6 8. d3 Be7 9. Nh2 O-O";
const BLACK = "1. d4 d5 2. c4 e6 3. Nc3 Bb4 4. Nf3 b6 5. e3 Bb7 6. a3 Be7 7. b4 a5 8. b5 Nd7";

const last = ({ board }) => board.lastMove && Array.from(board.lastMove).join("");
const path = (game, ply, ...lines) => lines.map(line => at(game, ply, line));
const ENGINE = ["/api/best-move", "/api/best-moves", "/api/threats", "/api/evaluate"];
const engine = page => ENGINE.map(url => page.asked(url).length);

// White: 5. h3 and 8. d3 are the mistakes. 7. Nc3 has a note too. The lines have castling, taking en passant (step 4) and a
// promotion (step 5). Step 5 takes another way than step 4 from its sixth move on.
function lesson(summary = null) {
  const white = game("white", WHITE, [9, 15]);
  white.session.coach_ai_text = summary;
  note(white, 9, `<b>Castle</b> & "wait" with 5.h3`,
    ["", ["red h2h3", "yellow g8"], `Say "<b>O-O</b>" & look: what's asleep?`],
    ["O-O Nf6", ["green e1g1"], "Castle at once."],
    ["O-O Nf6 d4 exd4 e5", ["green e4e5", "yellow f6"], "Then open the centre."],
    ["O-O Nf6 d4 exd4 e5 d5 exd6", ["red e5d6"], "Do not take here."],
    ["O-O Nf6 d4 exd4 e5 d5 exf6 dxc4 fxg7 b5 gxh8=Q", ["green g7h8"], "Take the knight, and the pawn runs."]);
  note(white, 13, "Your king again", ["O-O d6", ["green e1g1", "green d7d6"], "Castling comes first here too."]);
  note(white, 15, "A square for the knight", ["", ["yellow d5"], "Nobody guards d5."], ["Nd5", ["green c3d5"], "Go there."]);
  return white;
}

// The page shows one step of a note: its whole line on the board, its marks and no others, its text and its number.
function shows(page, game, ply, step, next = "Next ›") {
  const { title, steps } = game.coach.find(note => note.ply === ply);
  const { text, moves, marks: wanted, fen } = steps[step - 1];
  assert.equal(page.board.fen, fen);
  assert.equal(last(page), (moves.at(-1)?.uci ?? game.nodes[ply - 2].move_uci).slice(0, 4));
  assert.deepEqual(marks(page), wanted.map(({ color, from, to = "" }) => `${color} ${from}${to}`));
  assert.deepEqual(box(page), [title, "Close", text]);
  assert.deepEqual(row(page), [step === 1 ? "‹ (off)" : "‹", `${step} of ${steps.length}`, next]);
}

// The normal view in front of a move that has a note: only the title of the note is left.
const NEXT_MISTAKE = ["‹ Previous", "Next ›", "Next mistake ›"], RETURN = ["‹ Previous", "Next ›", "↩ Return"];
const LINE = ["‹ Previous", "Next › (off)", "↩ Return"];
function folded(page, game, ply, buttons, line) {
  assert.equal(page.board.fen, at(game, ply, line));
  assert.deepEqual(box(page), [game.coach.find(note => note.ply === ply).title, "Show", ""]);
  assert.deepEqual(row(page), buttons);
}

// A game without coach notes is reviewed as before.
{
  const plain = game("white", WHITE, [9, 15]);
  plain.session.coach_ai_text = "**In short**\n\nCastle earlier.\n\nThe rest.";
  const page = await start(serve(plain));
  await page.open();
  assert.deepEqual(page.drawn(), [at(plain, 1), at(plain, 9)]);
  assert.deepEqual(row(page), NEXT_MISTAKE);
  assert.deepEqual(box(page), ["In short", null, "Castle earlier."]);
  assert.deepEqual(marks(page), ["red h2h3", "green c4b5"]);
  assert.equal(page.$("best-toggle").checked, true);
  await page.press("next-mistake");
  assert.equal(page.board.fen, at(plain, 15));
  assert.equal(box(page), null);
  await page.key("ArrowLeft");
  assert.deepEqual(row(page), RETURN);
  await page.move("c8b7");
  assert.deepEqual(row(page), LINE);
  await page.key("ArrowLeft");
  await page.press("reset");
  assert.equal(page.board.fen, at(plain, 15));
  assert.deepEqual(engine(page), [0, 0, 0, 1]);
}

// A game with notes starts at the first one: one request for the notes, one move of the board, none for the evaluation.
{
  const white = lesson("**In short**\n\nCastle earlier.");
  const page = await start(serve(white));
  await page.open();
  assert.equal(page.asked("/api/notes").length, 1);
  assert.deepEqual(page.drawn(), [at(white, 1), at(white, 9)]);
  shows(page, white, 9, 1);
  assert.equal(page.$("coach-excerpt").querySelector("b"), null);
  assert.equal(text(page.$("evaluation")), "Win chance · White 48% · Black 52%");
  assert.equal(page.$("comment").shown, true);

  // Next: the text is there at once, only the new moves are played, and the marks come with the last one.
  await page.press("coach-next");
  assert.equal(page.board.fen, at(white, 9, "O-O"));
  assert.deepEqual(box(page), [white.coach[0].title, "Close", "Castle at once."]);
  assert.deepEqual(row(page), ["‹", "2 of 5", "Next ›"]);
  assert.deepEqual(marks(page), []);
  assert.deepEqual(engine(page), [0, 0, 0, 0]);
  await page.pass(3000);
  assert.deepEqual(page.drawn(), path(white, 9, "O-O", "O-O Nf6"));
  shows(page, white, 9, 2);
  assert.equal(text(page.$("evaluation")), "Win chance · White 71% · Black 29%");
  // One request for the step. The positions in between ask nothing.
  assert.deepEqual(page.asked("/api/best-move"), [{ fen: at(white, 9, "O-O Nf6") }]);

  await page.press("coach-next");
  await page.pass(3000);
  assert.deepEqual(page.drawn(), path(white, 9, "O-O Nf6 d4", "O-O Nf6 d4 exd4", "O-O Nf6 d4 exd4 e5"));
  assert.ok(page.gaps.every(gap => gap >= 400 && gap <= 600), "the moves are about half a second apart: " + page.gaps);
  shows(page, white, 9, 3);

  await page.press("coach-next");
  await page.pass(3000);
  assert.deepEqual(page.drawn(), path(white, 9, "O-O Nf6 d4 exd4 e5 d5", "O-O Nf6 d4 exd4 e5 d5 exd6"));
  shows(page, white, 9, 4);
  engine(page);

  // A line that takes another way: back to where the two part, then on from there.
  await page.press("coach-next");
  assert.equal(box(page)[2], "Take the knight, and the pawn runs.");
  await page.pass(6000);
  assert.deepEqual(page.drawn(), path(white, 9, "O-O Nf6 d4 exd4 e5 d5", "O-O Nf6 d4 exd4 e5 d5 exf6", "O-O Nf6 d4 exd4 e5 d5 exf6 dxc4",
    "O-O Nf6 d4 exd4 e5 d5 exf6 dxc4 fxg7", "O-O Nf6 d4 exd4 e5 d5 exf6 dxc4 fxg7 b5",
    "O-O Nf6 d4 exd4 e5 d5 exf6 dxc4 fxg7 b5 gxh8=Q"));
  assert.ok(page.gaps.every(gap => gap >= 400 && gap <= 600));
  shows(page, white, 9, 5, "Next note ›");
  assert.deepEqual(engine(page), [1, 0, 0, 0]);

  // ‹ shows the step before at once, up to the first.
  for (const step of [4, 3, 2, 1]) {
    await page.press("coach-back");
    shows(page, white, 9, step);
    assert.equal(page.drawn().length, 1);
  }
  await page.pass(3000);
  assert.deepEqual(page.drawn(), []);
  assert.equal(text(page.$("evaluation")), "Win chance · White 48% · Black 52%");
}

// The way through three notes. 7. Nc3 is no mistake: ↩ Return leads from there to the mistake before it.
{
  const white = lesson();
  const page = await start(serve(white), { still: true });
  await page.open();
  for (const step of [2, 3, 4]) {
    await page.press("coach-next");
    shows(page, white, 9, step);
  }
  await page.press("coach-next");
  shows(page, white, 9, 5, "Next note ›");
  await page.press("coach-next");
  shows(page, white, 13, 1, "Next note ›");
  assert.equal(page.$("comment").shown, false);
  await page.press("coach-show");
  folded(page, white, 13, RETURN);
  assert.deepEqual(marks(page), []);
  await page.press("reset");
  folded(page, white, 9, NEXT_MISTAKE);
  assert.deepEqual(marks(page), ["red h2h3", "green c4b5"]);
  // Its last step was left through Next note, so the first note starts from the beginning again.
  await page.press("coach-show");
  shows(page, white, 9, 1);

  // The last note belongs to the second mistake, and its comment comes with it.
  await page.key("ArrowDown");
  await page.press(page.document.querySelector(`.ply[data-node="12"]`));
  await page.press("coach-show");
  shows(page, white, 13, 1, "Next note ›");
  await page.press("coach-next");
  shows(page, white, 15, 1);
  assert.match(text(page.$("comment")), /^8\.d3/);
  await page.press("coach-next");
  shows(page, white, 15, 2, "Done");
  engine(page);
  await page.press("coach-next");
  folded(page, white, 15, ["‹ Previous", "Next ›", "Next mistake › (off)"]);
  assert.deepEqual(marks(page), ["red d2d3", "green a3a4"]);
  assert.equal(text(page.$("evaluation")), "Win chance · White 54% · Black 46%");
  assert.deepEqual(engine(page), [0, 0, 0, 0]);
  await page.press("coach-show");
  shows(page, white, 15, 1);
}

// Done leaves the board at the move of the note, also when that is no mistake.
{
  const white = lesson();
  white.coach.pop();
  const page = await start(serve(white), { still: true });
  await page.open();
  for (let step = 1; step <= 5; step++) await page.press("coach-next");
  shows(page, white, 13, 1, "Done");
  await page.press("coach-next");
  folded(page, white, 13, RETURN);
}

// The first note can stand at a move that is no mistake. The game starts there, and the move is the one under review.
{
  const white = game("white", WHITE, [9, 15]);
  white.session.coach_ai_text = "**In short**\n\nCastle earlier.";
  note(white, 5, "A slow move", ["", ["red a2a3"], "This does nothing."], ["Bc4 Nf6", ["green f1c4"], "Develop."]);
  const page = await start(serve(white));
  await page.open();
  assert.deepEqual(page.drawn(), [at(white, 1), at(white, 5)]);
  shows(page, white, 5, 1);
  await page.press("coach-show");
  folded(page, white, 5, NEXT_MISTAKE);
  assert.deepEqual(marks(page), []);
  await page.press("fwd");
  await page.press("reset");
  folded(page, white, 5, NEXT_MISTAKE);
  // The first mistake has no note, so its box is the one of the AI summary.
  await page.press("next-mistake");
  assert.equal(page.board.fen, at(white, 9));
  assert.deepEqual(box(page), ["In short", null, "Castle earlier."]);
}

// Notes on a game without mistakes.
{
  const white = note(game("white", WHITE, []), 5, "A slow move", ["", ["red a2a3"], "This does nothing."]);
  const page = await start(serve(white));
  await page.open();
  shows(page, white, 5, 1, "Done");
  await page.press("coach-next");
  folded(page, white, 5, ["‹ Previous", "Next ›", "Next mistake › (off)"]);
}

// A tap while the moves are played jumps to the end of that step, not to the next one. ‹ leaves the moves where they are.
{
  const white = lesson();
  const page = await start(serve(white));
  await page.open();
  await page.press("coach-next");
  await page.press("coach-next");
  shows(page, white, 9, 2);
  await page.press("coach-next");
  await page.pass(700);
  assert.equal(page.board.fen, at(white, 9, "O-O Nf6 d4 exd4"));
  engine(page);
  await page.press("coach-next");
  shows(page, white, 9, 3);
  page.drawn();
  await page.pass(3000);
  assert.deepEqual(page.drawn(), []);
  assert.deepEqual(engine(page), [1, 0, 0, 0]);

  await page.press("coach-next");
  await page.press("coach-next");
  await page.press("coach-next");
  await page.pass(1200);
  await page.press("coach-back");
  shows(page, white, 9, 4);
  page.drawn();
  await page.pass(6000);
  assert.deepEqual(page.drawn(), []);
  shows(page, white, 9, 4);
  assert.deepEqual(engine(page), [2, 0, 0, 0]);

  // Nor does anything go on after Close in the middle. Show has the whole step.
  await page.press("coach-next");
  await page.pass(700);
  await page.press("coach-show");
  page.drawn();
  await page.pass(6000);
  assert.deepEqual(page.drawn(), []);
  folded(page, white, 9, NEXT_MISTAKE);
  await page.press("coach-show");
  shows(page, white, 9, 5, "Next note ›");
}

// Without motion a step is there at once.
{
  const white = lesson();
  const page = await start(serve(white), { still: true });
  await page.open();
  page.drawn();
  await page.press("coach-next");
  await page.press("coach-next");
  assert.deepEqual(page.drawn(), path(white, 9, "O-O Nf6", "O-O Nf6 d4 exd4 e5"));
  shows(page, white, 9, 3);
}

// A move tried in a step goes on from there as in any side line, with its verdict. The note waits at its step.
{
  const white = lesson();
  const page = await start(serve(white), { still: true });
  await page.open();
  await page.press("coach-next");
  engine(page);
  await page.move("b1c3");
  folded(page, white, 9, LINE, "O-O Nf6 Nc3");
  assert.match(text(page.$("verdict")), /^goodNc3/);
  assert.deepEqual(marks(page), ["red h8h1"]);
  assert.deepEqual(engine(page), [0, 0, 0, 1]);
  await page.press("back");
  folded(page, white, 9, LINE, "O-O Nf6");
  await page.move("f1e1");
  await page.press("reset");
  folded(page, white, 9, NEXT_MISTAKE);
  await page.move("d2d4");
  await page.press("coach-show");
  shows(page, white, 9, 2);
  assert.equal(text(page.$("verdict")), "");

  // The first step has no move of its own, and still the move of the game gets a verdict there.
  await page.press("coach-back");
  await page.move("h2h3");
  folded(page, white, 9, LINE, "h3");
  assert.match(text(page.$("verdict")), /^goodh3/);
  await page.press("back");
  folded(page, white, 9, NEXT_MISTAKE);

  // While the moves are played too: they stop, and the move goes on from the position on the board.
  const moving = await start(serve(white));
  await moving.open();
  await moving.press("coach-next");
  await moving.move("d7d6");
  await moving.pass(3000);
  folded(moving, white, 9, LINE, "O-O d6");
}

// Everything else that moves the board closes the note, in the middle of its moves too.
{
  const white = lesson();
  const list = (page, node) => page.document.querySelector(`.ply[data-node="${node}"]`);
  for (const [name, go, ply] of [
    ["up", page => page.key("ArrowUp"), 1],
    ["down", page => page.key("ArrowDown"), 19],
    ["the move list", page => page.press(list(page, 5)), 7],
    ["the graph", async page => page.$("graph").fire("click", { clientX: 320 * 5 / 18 }), 6],
    ["the way back to the review move", page => page.press(page.$("ret")), 9],
  ]) {
    const page = await start(serve(white));
    await page.open();
    await page.press("coach-next");
    await go(page);
    page.drawn();
    await page.pass(3000);
    assert.deepEqual(page.drawn(), [], name);
    assert.equal(page.board.fen, white.nodes[ply - 1].fen, name);
    assert.equal(row(page)[0].startsWith("‹ Previous"), true, name);
    assert.deepEqual(box(page), ply === 9 ? [white.coach[0].title, "Show", ""] : null, name);
  }

  // The ways to another mistake open its note instead. So does the way to the same one, from the beginning.
  for (const [name, go, ply] of [
    ["n", page => page.key("n"), 15],
    ["the mistakes", page => page.press(page.$("mistakes").children[1]), 15],
    ["the move list", page => page.press(list(page, 14)), 15],
    ["the same mistake", page => page.press(page.$("mistakes").children[0]), 9],
    ["a dot in the graph", page => {
      page.$("review-graph").open = true;
      page.$("review-graph").fire("toggle");
      return page.press(page.document.querySelector(`[data-mi="1"]`));
    }, 15],
  ]) {
    const page = await start(serve(white));
    await page.open();
    await page.press("coach-next");
    await page.pass(3000);
    await page.press("coach-next");
    await go(page);
    page.drawn();
    await page.pass(3000);
    assert.deepEqual(page.drawn(), [], name);
    shows(page, white, ply, 1);
  }

  // A move of the Line facts is a side line of its own.
  const page = await start(serve(white), { still: true });
  await page.open();
  await page.press("coach-next");
  await page.press(page.$("note-facts").querySelector(".step"));
  folded(page, white, 9, LINE, "Bb5");
  await page.press("coach-show");
  shows(page, white, 9, 2);
}

// The arrow keys, Space and a swipe on the row go through the steps. They do what the button does at the last one.
{
  const white = lesson();
  const page = await start(serve(white), { still: true });
  await page.open();
  await page.key("ArrowLeft");
  shows(page, white, 9, 1);
  await page.key("ArrowRight");
  shows(page, white, 9, 2);
  await page.key(" ");
  shows(page, white, 9, 3);
  await page.swipe(-80);
  shows(page, white, 9, 4);
  await page.swipe(80);
  shows(page, white, 9, 3);
  await page.key("ArrowLeft");
  shows(page, white, 9, 2);
  // Space on the button itself is one step, not two.
  await page.press("coach-next");
  await page.key(" ");
  shows(page, white, 9, 4);
  await page.key("ArrowRight");
  await page.key("ArrowRight");
  shows(page, white, 13, 1, "Next note ›");
  await page.key("ArrowRight");
  await page.key(" ");
  await page.key("ArrowRight");
  folded(page, white, 15, ["‹ Previous", "Next ›", "Next mistake › (off)"]);
  // And now they go through the game again.
  await page.key("ArrowRight");
  assert.equal(page.board.fen, at(white, 16));

  // While the moves are played, → jumps to their end.
  const moving = await start(serve(white));
  await moving.open();
  await moving.key("ArrowRight");
  await moving.key("ArrowRight");
  shows(moving, white, 9, 2);
}

// Both switches: no engine arrows and no search for them while a note is open. They keep their state and go on after it.
{
  const white = lesson();
  const page = await start(serve(white), { still: true });
  await page.open();
  assert.equal(page.$("best-toggle").checked, true);
  await page.press("coach-next");
  assert.equal(page.$("best-toggle").checked, true);
  await page.turn("best-toggle");
  await page.turn("best-toggle");
  await page.key("t");
  await page.pass(1000);
  shows(page, white, 9, 2);
  engine(page);
  await page.press("coach-show");
  await page.pass(1000);
  assert.deepEqual(engine(page), [0, 3, 1, 0]);
  assert.deepEqual(marks(page), ["red h2h3", "green c4b5", "yellow a1a2"]);

  // The answer of a search that was on its way when the note was opened draws nothing.
  const late = page.hold("/api/best-moves");
  await page.key("l");
  await page.key("l");
  await page.pass(200);
  await page.press("coach-show");
  await late();
  await page.press("coach-back");
  await page.press("coach-next");
  await page.pass(1000);
  shows(page, white, 9, 2);
  assert.deepEqual([page.$("best-toggle").checked, page.$("threat-toggle").checked], [true, true]);
  assert.deepEqual(engine(page).slice(1), [1, 1, 0]);
  await page.move("b1c3");
  await page.pass(1000);
  assert.deepEqual(engine(page), [0, 3, 1, 1]);
}

// Flipping the board in a step turns the board, and nothing else.
{
  const white = lesson();
  const page = await start(serve(white));
  await page.open();
  await page.press("coach-next");
  await page.key("f");
  assert.equal(page.board.orientation, "black");
  await page.pass(3000);
  shows(page, white, 9, 2);
  await page.key("f");
  assert.equal(page.board.orientation, "white");
  shows(page, white, 9, 2);
  await page.pass(3000);
  assert.deepEqual(engine(page), [1, 0, 0, 0]);
}

// An AI summary that arrives late does not touch the note. It waits for a mistake without one, and that is the first one only.
{
  const white = lesson();
  white.coach.shift();
  const page = await start(serve(white), { still: true });
  await page.open();
  shows(page, white, 13, 1, "Next note ›");
  const late = page.hold("/api/coach");
  await page.press("coach-ai-btn");
  shows(page, white, 13, 1, "Next note ›");
  await late();
  shows(page, white, 13, 1, "Next note ›");
  await page.press("coach-show");
  folded(page, white, 13, NEXT_MISTAKE);
  await page.press("next-mistake");
  assert.equal(page.board.fen, at(white, 9));
  assert.deepEqual(box(page), ["The whole game", null, "A late summary."]);
  await page.press("fwd");
  assert.equal(box(page), null);
  await page.press("reset");
  await page.press("next-mistake");
  shows(page, white, 15, 1);
}

// A hidden answer hides the note too. It can be opened once the answer is shown.
{
  const white = lesson("**In short**\n\nCastle earlier.");
  const page = await start(serve(white), { still: true });
  await page.openGameAt("game-0", "white", 8, { practice: true });
  await settle();
  assert.equal(page.board.fen, at(white, 9));
  assert.equal(page.$("show-answer").shown, true);
  assert.equal(box(page), null);
  assert.deepEqual(row(page), ["‹ Previous (off)", "Next › (off)", "Next mistake › (off)"]);
  assert.deepEqual(marks(page), []);
  await page.key("ArrowRight");
  assert.equal(page.board.fen, at(white, 9));
  await page.press("show-answer");
  folded(page, white, 9, NEXT_MISTAKE);
  await page.press("coach-show");
  shows(page, white, 9, 1);

  // A tried move shows the answer as well, and no note opens by itself.
  await page.press("task-back");
  await page.openGameAt("game-0", "white", 8, { practice: true });
  await settle();
  await page.move("e1g1");
  folded(page, white, 9, LINE, "O-O");
}

// The other ways into a game: no jump to the first note from a given move, or when the user moved while the analysis was running.
{
  const white = lesson();
  const page = await start(serve(white), { still: true });
  const analysed = page.hold("/api/analyze");
  await page.open();
  await page.press("fwd");
  await page.press("fwd");
  await analysed();
  assert.equal(page.board.fen, at(white, 3));
  assert.equal(box(page), null);
  await page.press("task-back");
  await page.openGameAt("game-0", "white", 12);
  await settle();
  folded(page, white, 13, NEXT_MISTAKE);
  // A given move that is a mistake is reviewed like any other: with its note.
  await page.press("task-back");
  await page.openGameAt("game-0", "white", 14);
  await settle();
  shows(page, white, 15, 1);

  // It is the same when the user went on while the notes were on their way.
  const slow = await start(serve(white));
  const notes = slow.hold("/api/notes");
  await slow.open();
  assert.equal(slow.board.fen, at(white, 1));
  await slow.press("fwd");
  await notes();
  assert.equal(slow.board.fen, at(white, 2));
  assert.deepEqual(row(slow), RETURN);

  // Without an answer for the notes the game starts at its first mistake.
  const offline = { ...lesson(), coach: null };
  const alone = await start(serve(offline));
  await alone.open();
  assert.equal(alone.board.fen, at(white, 9));
  assert.deepEqual(row(alone), NEXT_MISTAKE);
  assert.equal(box(alone), null);
}

// Leaving the page closes the note. On the way back the review stands where it was left, and a mistake opens its note again.
{
  const white = lesson();
  const page = await start(serve(white));
  await page.open();
  await page.press("coach-next");
  await page.press("task-back");
  page.drawn();
  engine(page);
  await page.pass(3000);
  assert.deepEqual(page.drawn(), []);
  assert.deepEqual(engine(page), [0, 0, 0, 0]);
  assert.deepEqual(row(page), []);
  await page.press("today-return");
  await page.pass(100);
  shows(page, white, 9, 1);
  await page.key("ArrowDown");
  await page.press("task-back");
  page.history.forward();
  await page.pass(100);
  assert.equal(page.board.fen, at(white, 19));
  assert.deepEqual(row(page), ["‹ Previous", "Next › (off)", "↩ Return"]);
  // The same after a reload.
  const reloaded = await start(serve(white), { entry: page.history.state });
  await reloaded.pass(100);
  assert.equal(reloaded.board.fen, at(white, 19));
}

// A review that was not open on this page before starts at the first note. One that stands at a later mistake goes there.
for (const [index, ply] of [[0, 9], [1, 15]]) {
  const white = lesson();
  white.session.current_index = index;
  const page = await start(serve(white));
  await page.press("today-return");
  await page.pass(100);
  shows(page, white, ply, 1);
}

// Another game is opened while the notes of the first one are on their way: their late answer changes nothing.
{
  const white = lesson(), black = note(game("black", BLACK, [10]), 10, "Black castles",
    ["Nf6 Bd2 O-O", ["green e8g8"], "Your king is safe."], ["", ["red c8b7"], "The bishop can wait."]);
  const page = await start(serve(white, black), { still: true });
  const late = page.hold("/api/notes");
  await page.open(0);
  assert.equal(box(page), null);
  await page.press("task-back");
  await page.open(1);
  assert.equal(page.board.orientation, "black");
  shows(page, black, 10, 1);
  await late();
  shows(page, black, 10, 1);
  await page.press("coach-next");
  shows(page, black, 10, 2, "Done");
  await page.press("coach-next");
  folded(page, black, 10, ["‹ Previous", "Next ›", "Next mistake › (off)"]);
  assert.equal(page.asked("/api/notes").length, 2);
}

// My note keeps what was typed, saved or not, through all steps.
{
  const white = lesson();
  white.notes = [{ ply: 9, note: "The saved one." }];
  const page = await start(serve(white), { still: true });
  await page.open();
  assert.equal(page.$("note-text").value, "The saved one.");
  page.$("note-text").value = "I wanted luft, but";
  page.$("note-text").fire("input");
  for (const id of ["coach-next", "coach-next", "coach-back", "coach-show", "coach-show", "coach-next"]) {
    await page.press(id);
    assert.equal(page.$("note").shown, true);
    assert.equal(page.$("note-text").value, "I wanted luft, but");
  }
  assert.deepEqual(page.asked("/api/note"), []);
}

// The chat asks about the position on the screen.
{
  const white = lesson();
  const page = await start(serve(white), { still: true });
  await page.open();
  await page.press("coach-next");
  page.$("chat-form").fire("submit");
  await settle();
  const [{ fen, last_move, move_fen }] = page.asked("/api/chat");
  assert.deepEqual([fen, last_move, move_fen], [at(white, 9, "O-O Nf6"), "Nf6", at(white, 9, "O-O")]);
}

// On the phone a note that opens brings the board into view. The page stays where it is without a note, and on the laptop.
for (const [phone, coach, y] of [[true, true, 0], [true, false, 500], [false, true, 500]]) {
  const white = lesson();
  if (!coach) white.coach = [];
  const page = await start(serve(white), { phone });
  await page.open();
  if (coach) {
    await page.press("coach-show");
    page.window.scrollY = 500;
    await page.press("coach-show");
    assert.equal(page.window.scrollY, y);
    await page.press("coach-show");
  }
  page.window.scrollY = 500;
  await page.press("task-back");
  page.history.forward();
  await page.pass(100);
  assert.equal(page.board.fen, at(white, 9));
  assert.equal(page.window.scrollY, y);
}

// --- the lines above the board ---
const above = ({ $ }) => ["task-title", "game-meta", "review-meta", "flag-index", "win-chance"].map(id => $(id).shown ? text($(id)) : null);
const chance = page => above(page).at(-1);
const back = ({ $ }) => [text($("task-back")), $("task-back").getAttribute("aria-label")];

// Who, how it ended, which move, which mistake, and the win chance of the player: it follows the player, not the board.
{
  const white = game("white", WHITE, [9, 15]);
  const page = await start(serve(white));
  await page.open();
  assert.deepEqual(above(page), ["Ben", "White · 10+0 rapid · Won · 80% accuracy", "Move 5", "Mistake 1 of 2", "Win chance 48%"]);
  await page.press("fwd");
  assert.deepEqual(above(page).slice(2), ["Move 5", "2 mistakes", "Win chance 49%"]);
  await page.key("f");
  assert.equal(page.board.orientation, "black");
  assert.equal(chance(page), "Win chance 49%");
  await page.press("reset");
  await page.press("next-mistake");
  assert.deepEqual(above(page).slice(2), ["Move 8", "Mistake 2 of 2", "Win chance 54%"]);
  await page.key("ArrowUp");
  assert.deepEqual(above(page).slice(2), ["Start", "2 mistakes", "Win chance 40%"]);
  // What the lines above the board leave out stands in Review tools.
  assert.equal(text(page.$("scoreboard").querySelector(".muted")), "Ann vs Ben · 1-0");
}

// A game played as Black. The numbers of the server are White's.
{
  const black = game("black", BLACK, [10]);
  black.session.review_elo = 804.4;
  black.session.game_url = "https://www.chess.com/game/live/1";
  black.nodes[9].win_white = 48;
  black.nodes[10].mate_white = -3;
  black.nodes[11].mate_white = 1;
  const page = await start(serve(black));
  await page.open();
  assert.deepEqual(above(page), ["Ann", "Black · 10+0 rapid · Lost · 70% accuracy ↗", "Move 5", "Mistake 1 of 1", "Win chance 52%"]);
  assert.equal(page.$("game-meta").querySelector("a").href, "https://www.chess.com/game/live/1");
  assert.equal(text(page.$("scoreboard").querySelector(".muted")), "Ann vs Ben · 1-0 · sensitivity ~804 Elo");
  await page.press("fwd");
  assert.deepEqual(above(page).slice(3), ["1 mistake", "Mate in 3"]);
  assert.equal(text(page.$("evaluation")), "Black mates in 3");
  await page.press("fwd");
  assert.equal(chance(page), "Mated in 1");
  assert.equal(text(page.$("evaluation")), "White mates in 1");
  await page.key("f");
  assert.equal(chance(page), "Mated in 1");

  // A tried move has its own number, for the player too. It says 52% for whoever made the move.
  await page.press("reset");
  await page.move("c8a6");
  assert.equal(chance(page), "Win chance 52%");
  await page.key("f");
  assert.equal(chance(page), "Win chance 52%");
}

// The same mate is lost for White.
{
  const white = game("white", WHITE, [9]);
  white.nodes[8].mate_white = -3;
  white.nodes[9].mate_white = 3;
  const page = await start(serve(white));
  await page.open();
  assert.equal(chance(page), "Mated in 3");
  await page.press("fwd");
  assert.equal(chance(page), "Mate in 3");
  // The move of the game, played on the board, leads to the same place.
  await page.press("reset");
  await page.move(white.nodes[8].move_uci);
  assert.equal(chance(page), "Mate in 3");
}

// The steps of a note have their own numbers. Back at the position itself its mate stands there again.
{
  const white = lesson();
  white.nodes[8].mate_white = 3;
  const page = await start(serve(white));
  await page.open();
  assert.equal(chance(page), "Mate in 3");
  await page.press("coach-next");
  await page.pass(3000);
  assert.match(chance(page), /^Win chance \d+%$/);
  await page.press("coach-back");
  assert.equal(chance(page), "Mate in 3");
}

// A game without a time control leaves it to the PGN. Without both, only the speed is there, and without a speed nothing.
for (const [header, speed, time] of [
  ['[TimeControl "900+10"]\n', "rapid", "15+10 rapid · "], ["", "blitz", "Blitz · "], ["", "unknown", ""],
]) {
  const white = game("white", WHITE, []);
  white.pgn = header + white.pgn;
  Object.assign(white.session, { pgn: white.pgn, time_control: null, speed, result: "1/2-1/2" });
  const page = await start(serve(white));
  await page.open();
  assert.equal(above(page)[1], `White · ${time}Draw · 80% accuracy`);
}

// No answer for a position: the number on the page belongs to the one before it and goes away. A late one changes nothing.
for (const answer of [new Error("offline"), { error: "Invalid FEN" }]) {
  const server = serve(lesson());
  const page = await start((url, body) => url === "/api/best-move" ? answer : server(url, body));
  await page.open();
  assert.equal(chance(page), "Win chance 48%");
  await page.press("coach-next");
  await page.pass(3000);
  assert.deepEqual([chance(page), text(page.$("evaluation"))], ["", ""]);
  await page.press("coach-back");
  assert.equal(chance(page), "Win chance 48%");
  const late = page.hold("/api/best-move");
  await page.press("coach-next");
  await page.pass(3000);
  await page.press("coach-back");
  await late();
  assert.equal(chance(page), "Win chance 48%");
}

// The moves of the Line facts have no number until the engine has looked at them. Then it is the player's, in whole percent.
{
  const black = game("black", BLACK, [10]);
  const server = serve(black);
  const page = await start((url, body) => url === "/api/best-move" ? { ...server(url, body), win_percent: 71.4 } : server(url, body));
  await page.open();
  const numbers = () => page.$("note-facts").querySelectorAll(".step-win").map(el => text(el));
  assert.deepEqual(numbers(), ["", ""]);
  await page.press(page.$("note-facts").querySelector(".step"));
  assert.deepEqual([numbers()[0], chance(page)], ["29%", "Win chance 29%"]);
  await page.press("reset");
  for (const button of ["fwd", "fwd"]) await page.press(button);
  assert.deepEqual(numbers(), []);
  for (const button of ["back", "back"]) await page.press(button);
  assert.deepEqual([numbers()[0], chance(page)], ["29%", "Win chance 51%"]);
}

// Nothing above the board tells how good the answer is while a mistake is played as a puzzle, or in an exercise after a review.
{
  const white = game("white", WHITE, [9, 15]);
  const page = await start(serve(white));
  await page.openGameAt("game-0", "white", 8, { practice: true });
  await settle();
  assert.deepEqual(above(page).slice(2), ["Move 5", "Mistake 1 of 2", null]);
  await page.press("show-answer");
  assert.equal(chance(page), "Win chance 48%");
  page.navigate("solve", { source: "lichess" });
  assert.deepEqual(above(page), ["Tactics", null, "", "", ""]);
  assert.equal(page.document.body.dataset.source, "lichess");
  page.navigate("home");
  assert.equal(page.document.body.dataset.source, "");
}

// Before the analysis is there the lines name the game and the move. The engine has no number yet.
{
  const white = game("white", WHITE, []);
  const page = await start(serve(white));
  const analysed = page.hold("/api/analyze");
  await page.open();
  await page.press("fwd");
  const waiting = "Ann vs Ben — analyzing… you can step through the moves now (← / →)";
  assert.deepEqual(above(page), ["Game review", waiting, "Move 1", "", ""]);
  await analysed();
  assert.deepEqual(above(page), ["Ben", "White · 10+0 rapid · Won · 80% accuracy", "Move 1", "No mistakes", "Win chance 41%"]);
}

// Back names Today when it leads there.
{
  const page = await start(serve(game("white", WHITE, [9])));
  await page.open();
  assert.deepEqual(back(page), ["Today", "Back to Today"]);
  const reloaded = await start(serve(game("white", WHITE, [9])), { entry: page.history.state });
  assert.deepEqual(back(reloaded), ["Today", "Back to Today"]);
  await page.press("task-back");
  page.navigate("solve", { source: "lichess" });
  assert.deepEqual(back(page), ["Today", "Back to Today"]);
  await page.openGameAt("game-0", "white", 8);
  await settle();
  assert.deepEqual(back(page), ["Back", "Back"]);
  await page.press("task-back");
  assert.equal(text(page.$("task-title")), "Tactics");
  assert.deepEqual(back(page), ["Today", "Back to Today"]);
  page.navigate("games");
  await page.openGameAt("game-0", "white", 8);
  assert.deepEqual(back(page), ["Back", "Back"]);
  const alone = await start(serve(game("white", WHITE, [9])), { entry: page.history.state });
  assert.deepEqual(back(alone), ["Back", "Back"]);
}

// An entry can name places that the page does not have: a box without an id, or one that is gone. The others are restored, and
// the page goes on as before.
{
  const white = game("white", WHITE, [9, 15]);
  const page = await start(serve(white));
  await page.open();
  const { $, history, entries } = page, { id } = history.state;
  await page.press("task-back");
  entries.get(id).offsets = [["", 0, 0], ["gone", 0, 0], ["mistakes", 0, 70], ["note-text", 0, 12]];
  history.forward();
  await page.pass(100);
  assert.equal(history.state.id, id);
  assert.deepEqual([$("mistakes").scrollTop, $("note-text").scrollTop], [70, 12]);
  await page.press("fwd");
  assert.equal(page.board.fen, white.nodes[9].fen);
  $("mistakes").scrollTop = 30;
  await page.press("task-back");
  $("mistakes").scrollTop = 0;
  history.forward();
  await page.pass(100);
  assert.equal($("mistakes").scrollTop, 30);
}

// The page only watches the board's own size. Each change puts the pieces on their squares again, once for each picture.
{
  const page = await start(serve(lesson()));
  assert.deepEqual(page.watched.map(([el]) => el.id), ["board"]);
  const [[, changed]] = page.watched;
  await page.open();
  await page.pass(100);
  Object.assign(page.board, { placed: 0, measured: 0 });
  changed();
  changed();
  assert.equal(page.board.placed, 0);
  await page.pass(20);
  assert.deepEqual([page.board.placed, page.board.measured > 0], [1, true]);
  changed();
  await page.pass(20);
  assert.equal(page.board.placed, 2);
  await page.press("task-back");
  changed();
  await page.pass(20);
  assert.equal(page.board.placed, 2);
}
