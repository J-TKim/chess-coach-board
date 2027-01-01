// A small browser for the tests that run whole files of the page on the real index.html, as far as those files use it.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

export const read = name => readFileSync(new URL("../../frontend/" + name, import.meta.url), "utf8");
export const html = read("index.html");
export const { Chess, validateFen } = await import("data:text/javascript;base64," + Buffer.from(read("vendor/chess.min.js")).toString("base64"));
export const script = name => read(name).replace(/^import [^;]+;/gm, "").replace(/^export /gm, "");

export function wholePage(...end) {
  // Two of the files have a function of the same name.
  return [
    script("notes.js"), script("training.js"), script("insights.js").replaceAll("renderProgress", "renderRatingProgress"),
    script("photos.js"), script("main.js"), ...end,
  ].join("\n");
}

export const training = script("training.js");
export const trainingGlobals = { photoRow() {} };

export function tag(id) {
  const match = html.match(new RegExp(`<[^>]* id="${id}"([^>]*)>([^<]*)`));
  assert.ok(match, "missing #" + id);
  return match;
}

const noop = () => {};
const single = /^(br|hr|img|input|link|meta)$/;
export const settle = () => new Promise(resolve => setImmediate(resolve));
const dashed = name => "data-" + name.replace(/[A-Z]/g, letter => "-" + letter.toLowerCase());
const unescaped = text => text.replace(/&(amp|lt|gt|quot);/g, (_, name) => ({ amp: "&", lt: "<", gt: ">", quot: '"' })[name]);
const escaped = text => text.replace(/[&<>"]/g, sign => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[sign]);

export class El {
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
  get lastElementChild() { return this.children.at(-1) ?? null; }
  get inside() { return this.collect([]); }
  collect(found) {
    for (const child of this.children) {
      found.push(child);
      child.collect(found);
    }
    return found;
  }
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
  get innerHTML() { return this.childNodes.map(node => node.outerHTML ?? escaped(node.textContent)).join(""); }
  get outerHTML() {
    const tag = this.tagName.toLowerCase();
    const attributes = Object.entries(this.attributes).map(([name, value]) => ` ${name}="${escaped(value)}"`).join("");
    return `<${tag}${attributes}>${this.innerHTML}` + (single.test(tag) ? "" : `</${tag}>`);
  }
  set innerHTML(markup) {
    this.replaceChildren();
    parse(markup, this);
  }
  insertAdjacentHTML(_, markup) { parse(markup, this); }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return this.attributes[name] ?? null; }
  hasAttribute(name) { return name in this.attributes; }
  removeAttribute(name) { delete this.attributes[name]; }
  toggleAttribute(name, on = !this.hasAttribute(name)) { on ? this.setAttribute(name, "") : this.removeAttribute(name); }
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
  get rows() { return this.querySelectorAll("tr"); }
  get cells() { return this.children; }
  get tHead() { return this.querySelector("thead"); }
  get tBodies() { return this.querySelectorAll("tbody"); }
  insertRow() { return this.grow("tr"); }
  insertCell() { return this.grow("td"); }
  grow(tag) {
    const el = new El(tag);
    this.append(el);
    return el;
  }
  get options() { return this.children.filter(child => child.tagName === "OPTION"); }
  get selectedOptions() { return this.options.filter(option => option.value === this.value); }
  add(option) { this.append(option); }
  get value() {
    const option = this.tagName === "SELECT" && (this.options.find(option => option.hasAttribute("selected")) ?? this.options[0]);
    return this.typed ?? this.attributes.value ?? (option ? option.value : "");
  }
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
  focus() {
    if (!this.shown || this.disabled) return;
    this.root.activeElement = this;
    this.fire("focusin");
  }
  blur() { this.root.activeElement = this.root.body; }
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
  // What a press does by itself: a label presses the control in it, a switch turns, and a button sends its form. A control that is
  // switched off does nothing.
  click() {
    if (this.disabled || this.fire("click", { detail: 1 }).defaultPrevented) return;
    if (this.tagName === "LABEL") this.querySelector("input")?.click();
    if (this.tagName === "BUTTON" && this.type !== "button") this.closest("form")?.fire("submit");
    if (this.type !== "checkbox") return;
    this.checked = !this.checked;
    this.fire("input");
    this.fire("change");
  }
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
for (const [name, attribute] of [
  ["id", "id"], ["className", "class"], ["type", "type"], ["title", "title"], ["placeholder", "placeholder"], ["defaultValue", "value"],
]) {
  Object.defineProperty(El.prototype, name, {
    get() { return this.attributes[attribute] ?? ""; },
    set(value) { this.attributes[attribute] = String(value); },
  });
}

export function parse(markup, root) {
  let at = root;
  const tokens = /<!--[^]*?-->|<![^>]*>|<\/([\w-]+)>|<([\w-]+)((?:[^>"']|"[^"]*"|'[^']*')*?)(\/?)>|([^<]+)/g;
  for (const [, closed, tag, attributes, ended, text] of markup.matchAll(tokens)) {
    if (text) at.append(unescaped(text));
    if (closed) at = at.closest(closed)?.parentElement ?? at;
    if (!tag) continue;
    const el = new El(tag);
    for (const [, name, double, quoted, bare] of attributes.matchAll(/([\w:-]+)(?:=(?:"([^"]*)"|'([^']*)'|([^\s"']+)))?/g)) {
      el.attributes[name] = unescaped(double ?? quoted ?? bare ?? "");
    }
    at.append(el);
    if (!ended && !single.test(tag)) at = el;
  }
}

// The page asks with the same selectors again and again, so each is taken apart once.
function remembered(takeApart) {
  const known = new Map();
  return text => known.get(text) ?? known.set(text, takeApart(text)).get(text);
}
const alternatives = remembered(selector => selector.split(/,(?![^(]*\))/).map(parts => parts.trim().split(/\s+/)));
const conditions = remembered(simple => [
  ...simple.matchAll(/^[\w-]+|#([\w-]+)|\.([\w-]+)|\[([\w-]+)(?:="?([^\]"]*)"?)?\]|:([\w-]+)(?:\((.*)\))?/g),
]);

function matches(el, selector) {
  return alternatives(selector).some(parts => fits(el, parts));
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
  return conditions(simple).every(([tag, id, name, attribute, value, pseudo, inner]) =>
    id ? el.id === id : name ? el.classList.contains(name) :
    attribute ? el.hasAttribute(attribute) && (value === undefined || el.attributes[attribute] === value) :
    pseudo === "not" ? !matches(el, inner) : pseudo === "is" ? matches(el, inner) :
    pseudo === "last-child" ? el.parentElement?.children.at(-1) === el : el.tagName === tag.toUpperCase());
}

// One load of the page. The history keeps copies of its entries, as the browser does; `before` and `after` are entries that
// an earlier load left around the one that is open now.
function browser(html, { phone = false, still = false, before = [], entry = null, after = [] }) {
  const document = new El("#document"), ids = new Map(), widths = [];
  parse(html, document);
  for (const el of document.inside) if (el.id && !ids.has(el.id)) ids.set(el.id, el);
  const window = Object.assign(new El("window"), {
    scrollY: 0, innerWidth: phone ? 393 : 1280, innerHeight: phone ? 696 : 800, scrollTo(_, y) { window.scrollY = y; },
    matchMedia(query) {
      const media = Object.assign(new El("media"), { matches: /reduce/.test(query) ? still : phone });
      if (/width/.test(query)) widths.push(media);
      return media;
    },
    getSelection: () => ({ isCollapsed: true }),
  });
  Object.assign(document, {
    window, head: document.querySelector("head"), body: document.querySelector("body"), documentElement: document.querySelector("html"),
    activeElement: document.querySelector("body"), title: document.querySelector("title").textContent,
    createElement: tag => new El(tag), createTextNode: textContent => ({ textContent }),
    getElementById(id) {
      if (ids.get(id)?.id !== id || !ids.get(id).isConnected) ids.set(id, document.inside.find(el => el.id === id));
      return ids.get(id) ?? null;
    },
  });

  const stack = [...before, entry, ...after];
  let index = before.length;
  const history = {
    get state() { return stack[index]; },
    replaceState(state) { stack[index] = structuredClone(state); },
    pushState(state) { stack.splice(++index, Infinity, structuredClone(state)); },
    back() { window.fire("popstate", { state: stack[--index] }); },
    forward() { window.fire("popstate", { state: stack[++index] }); },
  };
  return { document, window, history, widths };
}

// What a move or a call says. The number that it is sent with is a new one every time, and ahead.mjs looks at the place of a move.
export const unnumbered = ({ sent, fen, ...body }) => body;

// An answer of the server with an error status. It can say something like any other answer.
export class Failure {
  constructor(body, status = 400) { Object.assign(this, { body, status }); }
}

// Runs the code of the page on its html. The server answers at once unless a test keeps an answer back, and the clock only
// moves when a test says so. `globals` gives the code what is not part of the browser, and gets the clock. `late` is an address
// whose first answer is kept back from the start.
export function load(html, code, server, globals, { saved = {}, session = { chessAppSession: "1" }, address = "http://localhost/", late, ...options } = {}) {
  const { document, window, history, widths } = browser(html, options);
  const $ = document.getElementById;

  let now = 0, timers = [];
  const later = (fn, ms = 0, every) => {
    const timer = { at: now + ms, fn, every };
    timers.push(timer);
    return timer;
  };
  const stop = timer => { timers = timers.filter(one => one !== timer); };
  const clock = { now: () => now };

  const requests = [], aborted = [], held = new Map();
  const fetch = (url, options) => new Promise((resolve, reject) => {
    const body = typeof options?.body === "string" ? JSON.parse(options.body) : options?.body, signal = options?.signal;
    const request = body ? [url, body] : [url];
    const abort = () => {
      aborted.push(request);
      reject(signal.reason);
    };
    if (signal?.aborted) return abort();
    signal?.addEventListener("abort", abort);
    requests.push(request);
    const sent = server(url, body, options), ok = !(sent instanceof Failure);
    const answer = structuredClone(ok ? sent : sent.body);
    const arrive = () => {
      signal?.removeEventListener("abort", abort);
      if (answer instanceof Error) reject(answer);
      else resolve({ ok, status: ok ? 200 : sent.status, json: async () => answer });
    };
    const keep = held.get(url);
    held.delete(url);
    if (keep) keep(arrive);
    else arrive();
  });

  // Keeps back the next answer of one address. The returned function lets it through.
  const hold = url => {
    let through;
    held.set(url, arrive => { through = arrive; });
    return async () => {
      through();
      await settle();
    };
  };
  const arrive = late && hold(late);
  const sinceLastLook = list => url => {
    const found = list.filter(([asked]) => asked === url);
    for (const request of found) list.splice(list.indexOf(request), 1);
    return found.map(([, body]) => body);
  };

  const storage = kept => ({ getItem: key => kept[key] ?? null, setItem(key, value) { kept[key] = value; }, removeItem(key) { delete kept[key]; } });
  const api = runInNewContext(code, {
    document, window, history, fetch, URL, URLSearchParams, AbortController, location: new URL(address),
    localStorage: storage(saved), sessionStorage: storage(session), CSS: { escape: String },
    setTimeout: later, clearTimeout: stop, setInterval: (fn, ms) => later(fn, ms, ms), clearInterval: stop,
    requestAnimationFrame: fn => later(fn, 16), performance: clock, ResizeObserver: class { observe() {} },
    getComputedStyle: () => ({ columnGap: "40px", maxWidth: "320px" }),
    ...globals(clock),
  });

  return {
    $, api, document, window, history, hold, arrive,
    // A control that is switched off while it has the focus keeps it until the page is drawn again. Then the body has it.
    async pass(ms) {
      const end = now + ms;
      for (await settle(); ; await settle()) {
        if (document.activeElement.disabled) document.activeElement.blur();
        const [next] = timers.filter(timer => timer.at <= end).sort((a, b) => a.at - b.at);
        if (!next) break;
        now = next.at;
        if (next.every) next.at += next.every;
        else stop(next);
        next.fn();
      }
      now = end;
    },
    // The window gets as wide as on a laptop, or as narrow as on a phone.
    async widen(wide) {
      for (const media of widths) {
        media.matches = !wide;
        media.fire("change");
      }
      await settle();
    },
    // What was asked of one address since the last look, and what the page gave up before the answer came.
    asked: sinceLastLook(requests),
    aborted: sinceLastLook(aborted),
    async press(target) {
      const el = typeof target === "string" ? $(target) : target;
      assert.ok(el?.shown && !el.disabled, `${el?.id || target} can be pressed`);
      el.focus();
      el.click();
      await settle();
    },
    async key(key) {
      const focused = document.activeElement;
      const target = focused?.isConnected && focused.shown ? focused : document.body;
      if (!target.fire("keydown", { key }).defaultPrevented && key === " " && target.tagName === "BUTTON") target.click();
      await settle();
    },
  };
}
