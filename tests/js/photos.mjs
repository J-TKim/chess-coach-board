// Books on the real page. The clock and the reader move only when the test asks them to.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { Failure, load } from "./dom.mjs";

const read = name => readFileSync(new URL("../../frontend/" + name, import.meta.url), "utf8");
const html = read("index.html");
const script = name => read(name).replace(/^import [^;]+;/gm, "").replace(/^export /gm, "");
const app = [
  script("notes.js"), script("training.js"), script("insights.js").replaceAll("renderProgress(", "renderRatingProgress("),
  script("photos.js"), script("main.js"),
].join("\n");
const { Chess, validateFen } = await import("data:text/javascript;base64," + Buffer.from(read("vendor/chess.min.js")).toString("base64"));
const noop = () => {};
const text = el => el.textContent.replace(/\s+/g, " ").trim();
const books = "/api/puzzle/books", upload = books + "/photos", id = "0123456789abcdef";
const state = upload + "/" + id, add = state + "/add";
const missed = "Missed book problems", title = "Add from a photo", caption = "The whole board and the line under it";
const guide = caption + " (4-1 White to move) must be in the photo.";
const chapter = { id: 0, title: "Forks", done: 0, total: 2 };
const first = { title: "Evening Tactics", chapters: [chapter] };
const second = { title: "Rainy Day Puzzles", chapters: [{ ...chapter, id: 1, title: "Rook tricks" }] };
const library = { books: [first, second], photos: true };
const fen = "2k5/8/3p4/8/4N3/8/8/1K6 w - - 0 1";
const one = { number: "4-1", fen, chapter: "Loose pieces", unsure: [], known: false };
const two = { ...one, number: "4-2", fen: fen.replace(" w ", " b ") };
const third = { ...one, number: "5-12" };
const photo = { type: "image/jpeg", size: 25 * 1024 * 1024 };
const result = (...boards) => ({ state: "read", boards });
const sent = (...boards) => ({ boards: boards.map(({ number, fen }) => ({ number, fen })) });

async function open(changes = {}) {
  const replies = {
    "/api/puzzle/config": { enabled: true, has_engine: true, books: { done: 0, total: 4 } },
    "/api/puzzle/current": { active: false },
    "/api/puzzle/next": { id: "books-abc", source: "books", chapter, fen, solve_fen: fen, side_to_move: "white", themes: [] },
    "/api/history": { games: [] }, "/api/session": { empty: true },
    [books]: library, [upload]: { id }, [state]: result(one), [add]: { state: "adding" }, ...changes,
  };
  const calls = [];
  const page = load(html, app, (url, body, options) => {
    if (url.startsWith(upload)) calls.push([url, options]);
    return replies[url.split("?")[0]] ?? {};
  }, () => ({
    Chess, validateFen, AbortSignal,
    Chessground(el, options) {
      el.drawn = options;
      return {
        state: { dom: { bounds: { clear: noop }, redraw: noop }, drawable: { brushes: {} } },
        set: noop, setAutoShapes: noop, setShapes: noop, cancelMove: noop, stop: noop, redrawAll: noop,
      };
    },
  }), { phone: true });
  await page.pass(1000);
  await page.press("pz-mode-books");
  await page.pass(1000);
  const menu = page.$("book-chapters"), list = menu.querySelector(".group");
  menu.open = true;
  menu.fire("toggle");
  await page.pass(0);
  return Object.assign(page, { calls, replies, menu, list, input: page.$("photo-file"), dialog: page.$("book-photo") });
}

const row = page => page.list.querySelector(".photo-row");
const status = page => text(page.dialog.querySelector('[role="status"]'));
const actions = page => page.dialog.querySelectorAll(".photo-actions button").filter(el => el.shown);
const buttons = page => actions(page).map(text);
const picks = page => page.dialog.querySelectorAll(".photo-pick");
const pressed = el => el.getAttribute("aria-pressed");
const choose = async (page, file = photo) => {
  page.input.value = "photo.jpg";
  page.input.files = [file];
  page.input.fire("change");
  await page.pass(0);
  assert.equal(page.input.value, "");
};
async function found(...boards) {
  const page = await open({ [state]: result(...boards) });
  await page.press(row(page));
  await choose(page);
  await page.pass(1000);
  return page;
}

test("only a loaded list with photos enabled gets the camera, under the right heading", async () => {
  const ordinary = ["Evening Tactics", "Forks 0 of 2", "Rainy Day Puzzles", "Rook tricks 0 of 2"];
  for (const photos of [undefined, false, 1]) {
    const page = await open({ [books]: photos == null ? { books: library.books } : { ...library, photos } });
    assert.deepEqual(page.list.children.map(text), ordinary);
  }
  for (const failure of [new Error(), { photos: true, books: [] }]) {
    assert.deepEqual((await open({ [books]: failure })).list.children.map(text), ["Couldn't load the chapters."]);
  }
  const shelf = [{ title: missed, chapters: [...first.chapters, ...second.chapters] }, second];
  const without = await open({ [books]: { books: shelf } });
  assert.deepEqual(without.list.children.map(text), [missed, ordinary[1], ordinary[3], ...ordinary.slice(2)]);
  const existing = await open({ [books]: { photos: true, books: shelf } });
  const label = title + " " + caption;
  assert.deepEqual(existing.list.children.map(text), [missed, ordinary[1], ordinary[3], label, ...ordinary.slice(2)]);
  const page = await open(), { list, input, menu } = page;
  assert.deepEqual(list.children.map(text), [...ordinary, missed, label]);
  assert.equal(list.children.at(-2).tagName, "H2");
  assert.equal(row(page).querySelector("svg.icon").getAttribute("viewBox"), "0 0 24 24");
  assert.equal(text(row(page).querySelector("small")), caption);
  assert.deepEqual([input.type, input.hidden, input.getAttribute("accept"), input.hasAttribute("capture")], ["file", true, "image/*", false]);
  let taps = 0;
  input.onclick = () => taps++;
  row(page).click();
  assert.equal(taps, 1);
  input.files = [];
  input.fire("change");
  await page.pass(2000);
  assert.ok(menu.open && page.dialog.hidden);
  assert.deepEqual(page.asked(upload), []);
});

test("the upload is the file itself, and the clock starts only when it finishes", async () => {
  const page = await open({ [state]: new Error("offline") });
  const { dialog, menu, pass, asked, hold, replies } = page;
  const arrive = hold(upload);
  await page.press(row(page));
  await choose(page);
  assert.equal(asked(upload)[0], photo);
  const [[url, options]] = page.calls;
  assert.deepEqual([url, options.method, options.headers, options.signal], [upload, "POST", undefined, undefined]);
  assert.ok(!menu.open && dialog.shown);
  assert.equal(dialog.getAttribute("role"), "dialog");
  assert.equal(text(dialog.querySelector("h2")), title);
  assert.equal(status(page), "Reading the photo…");
  assert.deepEqual(buttons(page), ["Cancel"]);
  assert.ok(page.$("workspace").closest("main").inert);
  await pass(70000);
  assert.deepEqual(asked(state), []);
  await arrive();
  await pass(999);
  assert.deepEqual(asked(state), []);
  await pass(1);
  assert.deepEqual(asked(state), [undefined]);
  replies[state] = { state: "waiting" };
  await pass(1999);
  assert.deepEqual(asked(state), [undefined]);
  assert.equal(status(page), "Reading the photo…");
  replies[state] = result(one);
  await pass(1);
  assert.deepEqual(asked(state), [undefined]);
  assert.equal(status(page), "Compare it with your book, then add it.");
});

test("one problem is picked, saved, then checked every five seconds until done", async () => {
  const page = await found(one), { dialog, replies, asked, press, pass, calls } = page;
  const [pick] = picks(page);
  assert.equal(pressed(pick), "true");
  assert.ok(pick.querySelector(".done"));
  assert.equal(text(pick), "4-1");
  assert.equal(text(turn(page)), "White to move");
  assert.equal(text(dialog.querySelector(".photo-item p")), "Tap a square to change its piece.");
  assert.equal(text(pick.querySelector("b")), one.number);
  assert.equal(status(page), "Compare it with your book, then add it.");
  const thumb = dialog.querySelector(".op-thumb").drawn;
  assert.deepEqual([thumb.fen, thumb.orientation, thumb.viewOnly], [fen, "white", true]);
  assert.deepEqual(buttons(page), ["Cancel", "Add"]);
  assert.equal(text(dialog.querySelector("#photo-list > p")), "Problem missing? " + guide);
  const another = dialog.querySelector(".linklike");
  assert.equal(text(another), "Another photo");
  let taps = 0;
  page.input.onclick = () => taps++;
  await press(another);
  assert.equal(taps, 1);
  assert.equal(pressed(pick), "true");
  assert.deepEqual(asked(state), [undefined]);
  await press(actions(page)[1]);
  assert.deepEqual(asked(add), [sent(one)]);
  assert.equal(calls.at(-1)[1].method, "POST");
  assert.equal(status(page), "Saved. It will be under Missed book problems in a few minutes.");
  assert.equal(picks(page).length, 0);
  assert.deepEqual(buttons(page), ["Close", "Another photo"]);
  replies[state] = { state: "adding" };
  await pass(4999);
  assert.deepEqual(asked(state), []);
  await pass(1);
  assert.deepEqual(asked(state), [undefined]);
  replies[state] = new Error();
  await pass(5000);
  assert.deepEqual(asked(state), [undefined]);
  replies[state] = { state: "adding" };
  await pass(295000);
  assert.equal(asked(state).length, 59);
  assert.equal(status(page), "Saved. It will be under Missed book problems in a few minutes.");
  replies[state] = { state: "done", added: [one.number], unclear: [] };
  await pass(5000);
  assert.deepEqual(asked(state), [undefined]);
  assert.equal(status(page), "4-1 is under Missed book problems now.");
  await pass(20000);
  assert.deepEqual(asked(state), []);
  await press(actions(page)[1]);
  assert.equal(taps, 2);
  await choose(page);
  assert.deepEqual(asked(upload), [photo, photo]);
});

test("the picks stay in order, grow into view, and can be put back", async () => {
  const page = await found(one, two, third);
  const { dialog, document, press, asked } = page;
  const controls = () => items(page)[1].querySelectorAll(".photo-turn, p").map(el => el.shown);
  assert.deepEqual(controls(), [false, false]);
  assert.equal(status(page), "Pick the problems to add.");
  assert.deepEqual(picks(page).map(pressed), ["false", "false", "false"]);
  assert.deepEqual(picks(page).map(text), ["4-1 White to move", "4-2 Black to move", "5-12 White to move"]);
  const button = actions(page)[1], thumbs = dialog.querySelectorAll(".op-thumb");
  assert.ok(button.disabled);
  const scrolled = [];
  for (const selector of [".photo-item", ".photo-board"]) {
    thumbs[2].closest(selector).scrollIntoView = options => scrolled.push([selector, options.block]);
  }
  thumbs[2].click();
  assert.deepEqual(scrolled, [[".photo-item", "nearest"], [".photo-board", "nearest"]]);
  assert.equal(text(button), "Add");
  assert.ok(!button.disabled);
  await press(picks(page)[1]);
  assert.deepEqual(controls(), [true, true]);
  assert.equal(text(button), "Add 2 problems");
  assert.ok(document.activeElement === picks(page)[1]);
  await page.key(" ");
  assert.deepEqual(controls(), [false, false]);
  assert.equal(text(button), "Add");
  await press(picks(page)[0]);
  assert.deepEqual(picks(page).map(pressed), ["true", "false", "true"]);
  await press(button);
  assert.deepEqual(asked(add), [sent(one, third)]);
  assert.equal(status(page), "Saved. They will be under Missed book problems in a few minutes.");
  page.replies[state] = { state: "done", added: ["4-1", "5-12"], unclear: [] };
  await page.pass(5000);
  assert.equal(status(page), "4-1 and 5-12 are under Missed book problems now.");
});

test("new boards come first, with the reader's order kept in both groups", async () => {
  const numbers = page => picks(page).map(pick => text(pick.querySelector("b")));
  const known = { ...one, known: true };
  assert.deepEqual(numbers(await found(third, known, two)), ["5-12", "4-2", "4-1"]);
  assert.deepEqual(numbers(await found({ ...third, known: true }, two, known)), ["4-2", "5-12", "4-1"]);
});

test("known boards cannot be picked, and only the new boards count", async () => {
  const known = { ...one, known: true, unsure: ["e4"] };
  const page = await found(known, two);
  const [fresh, old] = picks(page);
  assert.equal(status(page), "Compare it with your book, then add it.");
  assert.equal(text(old), "4-1 Already on your list");
  assert.equal(pressed(fresh), "true");
  assert.ok(old.disabled);
  assert.ok(!old.closest(".photo-item").querySelector(".photo-mark"));
  old.closest(".photo-item").querySelector(".op-thumb").click();
  old.click();
  await page.press(actions(page)[1]);
  assert.deepEqual(page.asked(add), [sent(two)]);
  for (const boards of [[known], [known, { ...two, known: true }]]) {
    const all = await found(...boards);
    assert.deepEqual(buttons(all), ["Close", "Another photo"]);
    assert.equal(status(all), boards.length === 1 ? "Already on your list." : "All of these are on your list already.");
    assert.ok(picks(all).every(el => el.disabled));
  }
});

const marked = { ...one, unsure: ["d6", "e4"] };
const items = page => page.dialog.querySelectorAll(".photo-item");
const turn = (page, index = 0) => items(page)[index].querySelector("button.photo-turn");
const cells = (page, index = 0) => items(page)[index].querySelectorAll(".photo-grid button");
const label = el => el.getAttribute("aria-label");
const square = (page, name, index) => cells(page, index).find(el => label(el).startsWith(name + ", "));
const tabStops = (page, index) => cells(page, index).filter(el => el.getAttribute("tabindex") === "0");
const choices = page => page.dialog.querySelector(".photo-pieces");
const piece = (page, name) => choices(page).querySelectorAll("button").find(el => (el.getAttribute("aria-label") || text(el)) === name);

test("a board put back shows only the reader's marks and keeps other checks for the next pick", async () => {
  const page = await found(marked);
  await page.press(square(page, "a8"));
  await page.press(piece(page, "White rook"));
  await page.press(square(page, "e4"));
  await page.press(piece(page, "White bishop"));
  await page.press(picks(page)[0]);
  const marks = page.dialog.querySelectorAll(".photo-mark");
  assert.deepEqual(marks.map(el => [el.style.left, el.style.top]), [["37.5%", "25%"], ["50%", "50%"]]);
  assert.deepEqual(marks.map(el => el.classList.contains("checked")), [false, true]);
  await page.press(picks(page)[0]);
  assert.ok(square(page, "a8").classList.contains("checked"));
  assert.equal(label(square(page, "a8")), "a8, white rook");
});

test("marks on both sizes, the opposite half, all pieces, empty and a second edit", async () => {
  const page = await found(marked, two);
  const { dialog, press, document } = page;
  assert.equal(dialog.querySelectorAll(".photo-mark").length, 2);
  assert.equal(cells(page).length, 0);
  await press(picks(page)[0]);
  assert.equal(cells(page).length, 64);
  assert.equal(text(items(page)[0].querySelector("p")), "Check the marked squares. Tap a square to change its piece.");
  const e4 = square(page, "e4"), d6 = square(page, "d6");
  assert.equal(label(e4), "e4, white knight, not sure");
  assert.equal(label(d6), "d6, black pawn, not sure");
  assert.deepEqual(tabStops(page).map(label), [label(d6)]);
  d6.focus();
  assert.ok(d6.fire("keydown", { key: "Tab", shiftKey: true }).defaultPrevented);
  assert.ok(document.activeElement === actions(page)[1], "Shift+Tab at the first stop stays in the dialog");
  assert.equal(text(e4), "?");
  await press(e4);
  assert.ok(choices(page).classList.contains("top"));
  assert.equal(e4.getAttribute("aria-expanded"), "true");
  assert.equal(pressed(piece(page, "White knight")), "true");
  assert.ok(document.activeElement === piece(page, "White knight"));
  assert.equal(choices(page).querySelectorAll("piece").length, 12);
  assert.deepEqual(choices(page).querySelectorAll("button").map(el => el.getAttribute("aria-label") || text(el)), [
    ...["White", "Black"].flatMap(colour => ["king", "queen", "rook", "bishop", "knight", "pawn"].map(role => colour + " " + role)),
    "Empty",
  ]);
  await press(piece(page, "Black rook"));
  assert.ok(!choices(page));
  assert.equal(text(square(page, "e4")), "");
  assert.ok(document.activeElement === square(page, "e4"));
  assert.equal(label(square(page, "e4")), "e4, black rook");
  assert.ok(square(page, "e4").classList.contains("checked"));
  await press(square(page, "e4"));
  assert.equal(pressed(piece(page, "Black rook")), "true");
  await press(piece(page, "Empty"));
  await press(square(page, "e4"));
  assert.equal(pressed(piece(page, "Empty")), "true");
  await press(square(page, "e4"));
  assert.ok(!choices(page));
  await press(d6);
  assert.ok(choices(page).classList.contains("bottom"));
  assert.equal(pressed(piece(page, "Black pawn")), "true");
  dialog.querySelector("h2").click();
  assert.ok(!choices(page));
  assert.equal(text(d6), "?");
  assert.equal(label(d6), "d6, black pawn, not sure");
  await press(d6);
  await press(piece(page, "White bishop"));
  assert.equal(text(items(page)[0].querySelector("p")), "Check the marked squares. Tap a square to change its piece.");
  await press(turn(page));
  assert.equal(text(turn(page)), "Black to move");
  await press(picks(page)[0]);
  await press(picks(page)[0]);
  assert.equal(text(square(page, "d6")), "");
  assert.equal(label(square(page, "d6")), "d6, white bishop");
  assert.equal(text(turn(page)), "Black to move");
  await press(actions(page)[1]);
  assert.deepEqual(page.asked(add), [sent({ ...one, fen: "2k5/8/3B4/8/8/8/8/1K6 b - - 0 1" })]);
});

test("an incomplete position can be repaired, and Escape closes the picker before the window", async () => {
  const page = await found({ ...two, fen: "8/8/8/8/8/8/8/1K6 b - - 3 9", unsure: ["c8"] });
  await page.press(square(page, "c8"));
  await page.press(piece(page, "Black king"));
  assert.equal(page.dialog.querySelector(".op-thumb").drawn.fen, "2k5/8/8/8/8/8/8/1K6 b - - 3 9");
  await page.press(square(page, "c8"));
  await page.key("Escape");
  assert.ok(!choices(page));
  assert.ok(page.document.activeElement === square(page, "c8"));
  assert.ok(page.dialog.shown);
  await page.key("Escape");
  assert.ok(page.dialog.hidden);
  assert.ok(page.document.activeElement === page.menu.querySelector("summary"));
});

test("the image/ prefix alone is enough to send a photo", async () => {
  const page = await open(), file = { ...photo, type: "image/" };
  await page.press(row(page));
  await choose(page, file);
  assert.equal(page.asked(upload)[0], file);
});

test("bad files stay local, and upload and reader failures offer another photo", async () => {
  const badType = { ...photo, type: "text/plain" }, large = { ...photo, size: photo.size + 1 };
  const reason = "The page was folded.";
  for (const [file, changes, message] of [
    [large, {}, "This photo is larger than 25 MB."],
    [badType, {}, "This file is not a photo."],
    [{ ...photo, type: "" }, {}, "This file is not a photo."],
    [photo, { [upload]: new Failure({ error: "The file is empty." }) }, "The file is empty."],
    [photo, { [upload]: new Error() }, "Couldn't send the photo. Try again."],
    [photo, { [upload]: { id: "../books" } }, "Couldn't send the photo. Try again."],
    [photo, { [state]: { state: "failed", reason } }, reason + " " + guide],
    [photo, { [state]: result() }, "No board was found in the photo. " + guide],
  ]) {
    const page = await open(changes);
    await page.press(row(page));
    await choose(page, file);
    await page.pass(3000);
    assert.equal(status(page), message);
    assert.deepEqual(buttons(page), ["Close", "Another photo"]);
    assert.deepEqual(page.calls.map(([url]) => url), file !== photo ? [] : changes[state] ? [upload, state] : [upload]);
    let taps = 0;
    page.input.onclick = () => taps++;
    await page.press(actions(page)[1]);
    assert.equal(taps, 1);
    assert.equal(status(page), message);
  }
});

test("the sixtieth look counts even on failure, and is the last", async () => {
  for (const last of [new Error(), result(one)]) {
    const page = await open({ [state]: { state: "waiting" } });
    await page.press(row(page));
    await choose(page);
    await page.pass(59999);
    assert.equal(page.asked(state).length, 59);
    assert.equal(status(page), "Reading the photo…");
    page.replies[state] = last;
    await page.pass(1);
    if (last instanceof Error) {
      assert.equal(status(page), "The photo has not been read yet. Try again in a few minutes.");
      assert.deepEqual(buttons(page), ["Close", "Another photo"]);
    } else assert.equal(picks(page).length, 1);
    await page.pass(10000);
    assert.equal(page.asked(state).length, 1);
  }
});

test("closing in every state stops the clock, returns focus and ignores late answers, even across photos", async () => {
  for (const stage of ["upload", "waiting", "reading", "failed", "boards", "add", "saved", "checking", "done"]) {
    const page = await open();
    const { dialog, press, pass, hold, replies, menu, document } = page;
    await press(row(page));
    let arrive;
    if (stage === "upload") arrive = hold(upload);
    if (stage === "reading") arrive = hold(state);
    if (stage === "failed") replies[state] = { state: "failed", reason: "The page was folded." };
    await choose(page);
    if (!["upload", "waiting"].includes(stage)) await pass(1000);
    if (["add", "saved", "checking", "done"].includes(stage)) {
      if (stage === "add") arrive = hold(add);
      await press(actions(page)[1]);
      replies[state] = { state: "done", added: [one.number], unclear: [] };
      if (stage === "checking") arrive = hold(state);
      if (stage !== "saved") await pass(5000);
    }
    const before = page.calls.length;
    if (["upload", "failed", "boards", "saved", "done"].includes(stage)) await press(actions(page)[0]);
    else await page.key("Escape");
    assert.ok(dialog.hidden, stage);
    assert.ok(document.activeElement === menu.querySelector("summary"), stage);
    await pass(6000);
    assert.equal(page.calls.length, before, stage);
    if (!arrive) continue;
    menu.open = true;
    menu.fire("toggle");
    await pass(0);
    await press(row(page));
    replies[upload] = { id: "fedcba9876543210" };
    await choose(page);
    const fresh = page.calls.length;
    await arrive();
    await pass(5000);
    assert.equal(status(page), "Reading the photo…", stage);
    assert.deepEqual(page.calls.slice(fresh).map(([url]) => url), Array(5).fill(upload + "/fedcba9876543210"), stage);
  }
});

test("a late answer after Cancel cannot change the closed dialog, and Back leaves the page", async () => {
  const page = await open();
  const arrive = page.hold(state);
  await page.press(row(page));
  await choose(page);
  await page.pass(1000);
  await page.press(actions(page)[0]);
  const before = page.dialog.innerHTML;
  await arrive();
  await page.pass(7000);
  assert.equal(page.dialog.innerHTML, before);
  assert.equal(page.calls.length, 2);
  page.menu.open = true;
  await page.press(row(page));
  await choose(page);
  page.$("pz-next").hidden = false;
  let advanced = false;
  page.$("pz-next").onclick = () => { advanced = true; };
  page.document.body.fire("keydown", { key: "Enter" });
  assert.equal(advanced, false);
  page.history.back();
  await page.pass(7000);
  assert.ok(page.dialog.hidden && page.$("today-view").shown);
  assert.equal(page.calls.length, 3);
});

test("a new choice inside the dialog cancels the old checks", async () => {
  const page = await found(one);
  await page.press(actions(page)[1]);
  await page.press(actions(page)[1]);
  await choose(page);
  await page.pass(10000);
  assert.deepEqual(page.asked(state), [undefined, undefined]);
  assert.equal(picks(page).length, 1);
});

test("the chapter never appears, numbers and reasons stay text, and unclear results each get a line", async () => {
  const number = '<a href="/books">4-1</a>', reason = 'Try <img src="x"> again.';
  const page = await found({ ...one, number }, two, third);
  assert.doesNotMatch(page.document.body.innerHTML, /Loose pieces/);
  assert.equal(text(picks(page)[0]), number + " White to move");
  for (const pick of picks(page)) await page.press(pick);
  await page.press(actions(page)[1]);
  page.replies[state] = {
    state: "done", added: [number], unclear: [{ number: two.number, reason }, { number: third.number, reason }],
  };
  await page.pass(5000);
  assert.equal(page.dialog.querySelector('[role="status"]').textContent,
    number + " is under Missed book problems now.\n4-2 was not added. " + reason + "\n5-12 was not added. " + reason);
  assert.equal(page.dialog.querySelector("a, img"), null);
  page.replies[state] = { state: "failed", reason };
  await page.press(actions(page)[1]);
  await choose(page);
  await page.pass(1000);
  assert.equal(status(page), reason + " " + guide);
  assert.equal(page.dialog.querySelector("img"), null);
});

test("when nothing was added only the reasons appear", async () => {
  const page = await found(one, two);
  for (const pick of picks(page)) await page.press(pick);
  await page.press(actions(page)[1]);
  const reason = "More than one move solves it.";
  page.replies[state] = { state: "done", added: [], unclear: [one, two].map(({ number }) => ({ number, reason })) };
  await page.pass(5000);
  assert.equal(page.$("photo-status").textContent, "4-1 was not added. " + reason + "\n4-2 was not added. " + reason);
});

test("Add fires once, and an error leaves the picks and edits for another try", async () => {
  const page = await found(marked, two, third);
  await page.press(picks(page)[0]);
  await page.press(picks(page)[2]);
  await page.press(square(page, "e4"));
  await page.press(piece(page, "White queen"));
  const body = sent({ ...one, fen: fen.replace("N", "Q") }, third);
  const button = actions(page)[1];
  for (const [failure, message] of [
    [new Failure({ error: "Check the position." }), "Check the position."],
    [new Error("offline"), "Couldn't save it. Try again."],
  ]) {
    page.replies[add] = failure;
    const arrive = page.hold(add);
    button.focus();
    button.click();
    button.click();
    await page.pass(1);
    assert.ok(page.dialog.contains(page.document.activeElement), "waiting for Add keeps focus inside");
    assert.ok(button.disabled);
    assert.ok(page.$("photo-boards").inert);
    assert.deepEqual(page.asked(add), [body]);
    await arrive();
    assert.equal(status(page), message);
    assert.deepEqual(picks(page).map(pressed), ["true", "false", "true"]);
    assert.equal(text(square(page, "e4")), "");
    assert.ok(!button.disabled);
    assert.ok(!page.$("photo-boards").inert);
    assert.ok(page.document.activeElement === button);
  }
  page.replies[add] = { state: "adding" };
  await page.press(button);
  assert.deepEqual(page.asked(add), [body]);
});

test("an unmarked square is editable and the choice moves between squares and boards", async () => {
  const page = await found(one, { ...two, unsure: marked.unsure });
  const { press, dialog, document } = page;
  for (const pick of picks(page)) await press(pick);
  const a8 = square(page, "a8"), e4 = square(page, "e4"), d6 = square(page, "d6", 1);
  assert.equal(label(a8), "a8, empty");
  assert.equal(label(e4), "e4, white knight");
  await press(a8);
  assert.ok(document.activeElement === piece(page, "Empty"));
  assert.ok(choices(page).classList.contains("bottom"));
  await press(e4);
  assert.ok(choices(page).classList.contains("top"));
  assert.ok(document.activeElement === piece(page, "White knight"));
  await press(d6);
  assert.equal(dialog.querySelectorAll(".photo-pieces").length, 1);
  assert.ok(items(page)[1].contains(choices(page)));
  assert.ok(document.activeElement === piece(page, "Black pawn"));
  assert.equal(a8.getAttribute("aria-expanded"), "false");
  assert.ok(!e4.classList.contains("checked"));
  await page.key("Escape");
  assert.equal(text(d6), "?");
  assert.ok(document.activeElement === d6);
  await press(d6);
  await press(piece(page, "Black pawn"));
  assert.ok(d6.classList.contains("checked"));
  assert.equal(label(d6), "d6, black pawn");
  await press(e4);
  await press(e4);
  assert.ok(!choices(page));
  assert.ok(!e4.classList.contains("checked"));
  await press(e4);
  dialog.querySelector("h2").click();
  assert.ok(!e4.classList.contains("checked"));
  assert.ok(!choices(page));
  await press(e4);
  await press(piece(page, "Empty"));
  assert.ok(e4.classList.contains("checked"));
  assert.equal(label(e4), "e4, empty");
  await press(e4);
  await press(piece(page, "White rook"));
  assert.equal(label(e4), "e4, white rook");
  assert.ok(document.activeElement === e4);
  await press(actions(page)[1]);
  assert.deepEqual(page.asked(add), [sent({ ...one, fen: fen.replace("N", "R") }, two)]);
});

test("one Tab stop follows the arrow keys and stops at each edge", async () => {
  const page = await found(one);
  assert.deepEqual(tabStops(page).map(label), ["a8, empty"]);
  tabStops(page)[0].focus();
  const walk = async (key, to) => {
    await page.key("Arrow" + key);
    assert.ok(page.document.activeElement === square(page, to), key + " to " + to);
    assert.deepEqual(tabStops(page).map(label), [label(square(page, to))]);
  };
  await walk("Left", "a8");
  await walk("Up", "a8");
  for (const file of "bcdefghh") await walk("Right", file + "8");
  for (const rank of "76543211") await walk("Down", "h" + rank);
  await walk("Left", "g1");
  await walk("Up", "g2");
  await page.key(" ");
  assert.ok(page.document.activeElement === piece(page, "Empty"));
  await page.key("Escape");
  assert.ok(page.document.activeElement === square(page, "g2"));
});

test("the turn button changes only the second field and switches back", async () => {
  for (const twice of [false, true]) {
    const original = { ...two, fen: "2k5/8/3p4/8/4N3/8/8/1K6 b - - 7 20" };
    const page = await found(original);
    await page.press(turn(page));
    assert.equal(text(turn(page)), "White to move");
    if (twice) await page.press(turn(page));
    await page.press(picks(page)[0]);
    assert.equal(text(picks(page)[0]), twice ? "4-2 Black to move" : "4-2 White to move");
    assert.equal(cells(page).length, 0);
    await page.press(picks(page)[0]);
    assert.equal(text(turn(page)), twice ? "Black to move" : "White to move");
    await page.press(actions(page)[1]);
    assert.deepEqual(page.asked(add), [sent({ ...original, fen: twice ? original.fen : original.fen.replace(" b ", " w ") })]);
  }
});
