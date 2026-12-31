import { $, capitalize, closeModal, escapeHtml, showModal, sleep, squareXY } from "/main.js";
import { PIECES, thumbnail } from "/insights.js";
import { checkMark } from "/training.js";

export function photoRow() {
  const row = document.createElement("button");
  row.type = "button";
  row.className = "photo-row";
  row.innerHTML = '<svg class="icon" viewBox="0 0 24 24" aria-hidden="true">' +
    '<path d="M3 6h4l2-3h6l2 3h4a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1Z"/>' +
    '<circle cx="12" cy="13" r="4"/></svg><span>Add from a photo <small>The whole board and the line under it</small></span>';
  row.onclick = () => $("photo-file").click();
  return row;
}

export function initPhotos() {
  const dialog = $("book-photo"), input = $("photo-file"), status = $("photo-status"), list = $("photo-list");
  const boards = $("photo-boards"), close = $("photo-close"), add = $("photo-add"), another = $("photo-another");
  const upload = "/api/puzzle/books/photos", guide = $("photo-guide").textContent;
  let photoGen = 0;
  const current = gen => gen === photoGen && !dialog.hidden;

  function message(text, reading = false) {
    status.textContent = text;
    boards.replaceChildren();
    list.hidden = add.hidden = true;
    close.textContent = reading ? "Cancel" : "Close";
    another.hidden = reading;
    close.focus({ preventScroll: true });
  }

  async function watch(url, gen, saved = false) {
    for (let i = 0; saved || i < 60; i++) {
      await sleep(saved ? 5000 : 1000);
      if (!current(gen)) return;
      const data = await fetch(url).then(r => r.json()).catch(() => null);
      if (!current(gen)) return;
      if (data?.state === "done") {
        const names = new Intl.ListFormat("en").format(data.added);
        const lines = data.unclear.map(({ number, reason }) => number + " was not added. " + reason);
        if (names) lines.unshift(names + (data.added.length === 1 ? " is" : " are") + " under Missed book problems now.");
        status.textContent = lines.join("\n");
        return;
      }
      if (data?.state === "failed") return message(data.reason + " " + guide);
      if (data?.state !== "read") continue;
      if (!data.boards?.length) return message("No board was found in the photo. " + guide);
      return showBoards(data.boards, url, gen);
    }
    message("The photo has not been read yet. Try again in a few minutes.");
  }

  function showBoards(rows, url, gen) {
    rows.sort((a, b) => Number(a.known) - Number(b.known));
    const count = rows.filter(row => !row.known).length;
    status.textContent = count > 1 ? "Pick the problems to add." : count ? "Compare it with your book, then add it." :
      rows.length === 1 ? "Already on your list." : "All of these are on your list already.";
    list.hidden = boards.inert = false;
    list.scrollTop = 0;
    close.textContent = count ? "Cancel" : "Close";
    add.hidden = list.querySelector(".linklike").hidden = !count;
    another.hidden = !!count;
    const picked = () => rows.filter(row => row.picked);
    function update() {
      const n = picked().length;
      add.disabled = !n;
      add.textContent = n > 1 ? `Add ${n} problems` : "Add";
    }
    for (const row of rows) boards.append(photoBoard(row, count === 1 && !row.known, update));
    update();
    add.onclick = async () => {
      const chosen = picked().map(({ number, fen }) => ({ number, fen }));
      close.focus({ preventScroll: true });
      add.disabled = boards.inert = true;
      const answer = await fetch(url + "/add", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ boards: chosen }),
      }).then(r => r.json()).catch(() => null);
      if (!current(gen)) return;
      if (answer?.state !== "adding") {
        status.textContent = answer?.error || "Couldn't save it. Try again.";
        add.disabled = boards.inert = false;
        if (document.activeElement === close) add.focus({ preventScroll: true });
        return;
      }
      message(`Saved. ${chosen.length === 1 ? "It" : "They"} will be under Missed book problems in a few minutes.`);
      watch(url, gen, true);
    };
  }

  dialog.addEventListener("click", e => {
    if (!e.target.closest('.photo-pieces, [aria-expanded="true"]')) closePieces();
  }, true);
  dialog.onkeydown = e => {
    if (e.key !== "Escape" || !closePieces()) return;
    e.preventDefault();
    e.stopPropagation();
  };
  close.onclick = closeModal;
  another.onclick = list.querySelector(".linklike").onclick = () => input.click();
  input.onchange = async () => {
    const file = input.files[0];
    if (!file) return;
    input.value = "";
    const gen = ++photoGen;
    showModal(dialog);
    message("Reading the photo…", true);
    if (file.size > 25 * 1024 * 1024) return message("This photo is larger than 25 MB.");
    if (!file.type.startsWith("image/")) return message("This file is not a photo.");
    const answer = await fetch(upload, { method: "POST", body: file }).then(r => r.json()).catch(() => null);
    if (!current(gen)) return;
    if (!/^[a-f0-9]{16}$/.test(answer?.id)) return message(answer?.error || "Couldn't send the photo. Try again.");
    watch(upload + "/" + answer.id, gen);
  };
}

function photoBoard(row, picked, update) {
  const item = document.createElement("div"), checked = new Set();
  item.className = "photo-item";
  item.innerHTML = '<div class="photo-board"></div><button class="photo-pick"></button>' +
    '<button class="photo-turn secondary"></button><p class="muted"></p>';
  const [frame, pick, turn, help] = item.children;
  row.picked = picked;
  pick.disabled = row.known;
  help.textContent = (row.unsure.length ? "Check the marked squares. " : "") + "Tap a square to change its piece.";
  const side = () => row.fen.split(" ")[1] === "w" ? "White to move" : "Black to move";
  turn.onclick = () => {
    row.fen = row.fen.replace(/ [wb] /, value => value === " w " ? " b " : " w ");
    turn.textContent = side();
  };
  function draw() {
    const { picked, number, known, fen, unsure } = row;
    item.classList.toggle("picked", picked);
    pick.setAttribute("aria-pressed", picked);
    pick.innerHTML = (picked ? checkMark : "") + `<b>${escapeHtml(number)}</b>` + (picked ? "" : known ? " Already on your list" : " " + side());
    turn.hidden = help.hidden = !picked;
    turn.textContent = side();
    frame.replaceChildren(frame.firstElementChild || thumbnail(fen, "white"));
    if (picked) return editSquares(frame, row, checked);
    if (known) return;
    for (const square of unsure) {
      const mark = document.createElement("span");
      mark.className = checked.has(square) ? "photo-mark checked" : "photo-mark";
      Object.assign(mark.style, squareXY(square, "white"));
      frame.append(mark);
    }
  }
  frame.onclick = () => { if (!row.picked) pick.click(); };
  pick.onclick = () => {
    row.picked = !row.picked;
    draw();
    update();
    pick.focus({ preventScroll: true });
    item.scrollIntoView({ block: "nearest" });
    frame.scrollIntoView({ block: "nearest" });
  };
  draw();
  return item;
}

function closePieces() {
  const open = $("photo-boards").querySelector('[aria-expanded="true"]');
  if (!open) return false;
  const choices = $("photo-boards").querySelector(".photo-pieces");
  open.setAttribute("aria-expanded", "false");
  if (choices.contains(document.activeElement)) open.focus({ preventScroll: true });
  choices.remove();
  return true;
}

function photoPiece(letter) {
  if (letter === ".") return "empty";
  const role = PIECES[letter.toUpperCase()] || "pawn";
  return (letter === letter.toUpperCase() ? "white " : "black ") + role;
}

function editSquares(frame, row, checked) {
  const grid = document.createElement("div");
  grid.className = "photo-grid";
  frame.append(grid);
  grid.addEventListener("focusin", e => {
    grid.querySelector('[tabindex="0"]').setAttribute("tabindex", "-1");
    e.target.setAttribute("tabindex", "0");
  });
  const pieces = row.fen.split(" ")[0].replaceAll("/", "").replace(/\d/g, n => ".".repeat(n)).split("");
  for (let i = 0; i < 64; i++) {
    const x = i % 8, y = Math.floor(i / 8), square = "abcdefgh"[x] + (8 - y);
    const button = document.createElement("button");
    function mark() {
      const unsure = row.unsure.includes(square) && !checked.has(square);
      button.className = unsure ? "photo-mark" : checked.has(square) ? "photo-mark checked" : "";
      button.innerHTML = unsure ? "<span>?</span>" : "";
      button.setAttribute("aria-label", square + ", " + photoPiece(pieces[i]) + (unsure ? ", not sure" : ""));
    }
    mark();
    button.setAttribute("aria-expanded", "false");
    button.setAttribute("tabindex", square === (row.unsure[0] || "a8") ? "0" : "-1");
    button.onkeydown = e => {
      const step = { ArrowLeft: x && -1, ArrowRight: x < 7 && 1, ArrowUp: y && -8, ArrowDown: y < 7 && 8 }[e.key];
      if (step === undefined) return;
      e.preventDefault();
      if (step) grid.children[i + step].focus();
    };
    button.onclick = () => choosePiece(button, pieces[i], y < 4, letter => {
      pieces[i] = letter;
      row.fen = row.fen.replace(/^\S+/, pieces.join("").match(/.{8}/g).join("/").replace(/\.+/g, run => run.length));
      checked.add(square);
      mark();
      frame.firstElementChild.remove();
      frame.prepend(thumbnail(row.fen, "white"));
    });
    grid.append(button);
  }
}

function choosePiece(button, present, bottom, change) {
  if (button.getAttribute("aria-expanded") === "true") return closePieces();
  button.setAttribute("aria-expanded", "true");
  const choices = document.createElement("div");
  choices.className = "photo-pieces " + (bottom ? "bottom" : "top");
  for (const letter of "KQRBNPkqrbnp.") {
    const choice = document.createElement("button"), name = photoPiece(letter);
    choice.setAttribute("aria-pressed", present === letter);
    choice.setAttribute("aria-label", capitalize(name));
    choice.innerHTML = letter === "." ? "Empty" :
      `<span class="cg-wrap" aria-hidden="true"><piece class="${name.split(" ").reverse().join(" ")}"></piece></span>`;
    choice.onclick = () => {
      change(letter);
      closePieces();
      button.focus({ preventScroll: true });
    };
    choices.append(choice);
  }
  button.closest(".photo-board").append(choices);
  choices.querySelector('[aria-pressed="true"]').focus({ preventScroll: true });
}
